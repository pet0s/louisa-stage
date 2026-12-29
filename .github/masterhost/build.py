"""Pack the websites from GitHub into folders that are ready to upload to shared hosting.

    python3 build.py                 all published sites, newest version from GitHub
    python3 build.py louisa-stage    only this one
    python3 build.py --here DIR louisa-stage    this site from a folder with its repository, without asking GitHub
    python3 build.py --cache DIR     where the copies of the repositories are kept (default: .cache)

Result: dist/www/<site>/ , dist/<site>.zip , dist/manifest.json
The repositories themselves are not changed. All that differs from GitHub is made here:
service files are left out, web fonts come from the site's own folder, .htaccess is added, PATCHES are applied.
"""
import argparse
import hashlib
import html
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.parse
import zipfile
from concurrent.futures import ProcessPoolExecutor

HERE = pathlib.Path(__file__).resolve().parent
SITES = json.loads((HERE / "sites.json").read_text())
SKIP = re.compile(r"^(\.git.*|\.nojekyll|README\.md)(/|$)")
FONT_CSS = {"Golos+Text": "golos-oranienbaum", "Sofia+Sans": "sofia-sans", "Old+Standard": "old-standard"}
GOOGLE_CSS = re.compile(r"https://fonts\.googleapis\.com/css2\?[^\"']+")
PRECONNECT = re.compile(r"<link\b[^>]*href=\"https://fonts\.(?:googleapis|gstatic)\.com\"[^>]*>\n?")
# site -> file -> [(old text, new text)]: small fixes for the hosting copy only
PATCHES = {
    "ARCHIVE_LAB": {            # names in the lists that did not match the files: these pictures never showed on GitHub either
        "kurilka/kurilka.json": [("DH8suKJFD1I", "CCxdzlPLRDs"), ("pyz5p7pT5LY", "bJftCYZORxE"), ("s450OU7nOIM", "utrmHgn2MvI")],
        "beliizal/beliizal.json": [("_ILjuQFsXyY", "_IUjuQFsXyY"), ("AN3NtHtK0xc", "AN3NtHKt0xc"), ("beviZjbtmfl", "beviZjbtmfI"), ("DXYK00wjQ-U", "DXYKO0wjQ-U"),
                                   ("Fl9w32mQ-oU", "FI9w32mQ-oU"), ("I23ellMbha4", "I23elIMbha4"), ("jfSyE8VOuVl", "jfSyE8VOuVI")],
        "drygoe.json": [("_r0LIRoPa_M", "_r0LlRoPa_M"), ("dHlID-RxETcE", "dHlD-RxETcE")],
        "baseaudio.json": [('"uvertyura.mp3",', '"uvertyura.mp3"'), ('    "Video_1.mp3"\n', "")],       # there is no such file
    },
}
# Not used by any page. dah.py could also be run by the server instead of being shown.
LEAVE_OUT = {"projection-room": {"dah.py", "clips/theo_in.mp4", "props/smeta.xlsx"}}
# Sound files whose tags name somebody's computer: the tags go, the sound stays byte for byte.
STRIP_TAGS = {"ARCHIVE_LAB": ["filter/brod version 3 OL.mp3"]}


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True).stdout


def fetch(name, cache):
    """Newest main branch of the repository; returns folder and commit."""
    d = cache / name
    if (d / ".git").exists():
        git("fetch", "-q", "--depth", "1", "origin", "HEAD", cwd=d)
    else:
        cache.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", "--no-checkout", "--depth", "1", SITES[name]["repo"], str(d.resolve()))
        git("fetch", "-q", "--depth", "1", "origin", "HEAD", cwd=d)
    return d, git("rev-parse", "FETCH_HEAD", cwd=d).decode().strip()


def export(d, commit, out, leave=()):
    """Copy the files of the commit, not of a working folder, so nothing uncommitted slips in."""
    out.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", commit, cwd=d))) as t:
        for m in t:
            if m.isfile() and not SKIP.match(m.name) and m.name not in leave:
                f = out / m.name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(t.extractfile(m).read())


def own_fonts(out):
    used = set()
    for f in sorted(out.rglob("*.html")):
        text = f.read_text("utf-8")
        up = "../" * (len(f.relative_to(out).parts) - 1)

        def local(m):
            name = next(v for k, v in FONT_CSS.items() if "family=" + k in m[0])
            used.add(name)
            return f"{up}fonts/{name}.css"
        new = PRECONNECT.sub("", GOOGLE_CSS.sub(local, text))
        if new != text:
            f.write_text(new, "utf-8")
    for name in used:
        (out / "fonts").mkdir(exist_ok=True)
        for p in [HERE / "fonts" / f"{name}.css", *(HERE / "fonts").glob(f"{name}-*.woff2")]:
            shutil.copyfile(p, out / "fonts" / p.name)
    return used


def patch(name, out):
    for file, pairs in PATCHES.get(name, {}).items():
        f = out / file
        text = f.read_text("utf-8")
        for old, new in pairs:
            if text.count(old) != 1:
                sys.exit(f"{name}/{file}: the text to fix occurs {text.count(old)} times, not once. The site has changed: look at PATCHES in build.py\n  {old}")
            text = text.replace(old, new)
        f.write_text(text, "utf-8")


def untagged(mp3):
    if mp3[:3] == b"ID3":
        size = 0
        for b in mp3[6:10]:
            size = size << 7 | b
        mp3 = mp3[10 + size + (10 if mp3[5] & 16 else 0):].lstrip(b"\0")
    if mp3[-128:-125] == b"TAG":
        mp3 = mp3[:-128]
    if mp3[0] != 0xFF or mp3[1] & 0xE0 != 0xE0:
        sys.exit("no mp3 sound where it was expected after the tags")
    return mp3


def check(out):
    """Every local address in html and css must exist, letter case included."""
    bad = []
    for f in [*out.rglob("*.html"), *out.rglob("*.css")]:
        text = f.read_text("utf-8", "replace")
        markup = re.sub(r"<script\b(?![^>]*\bsrc=)[^>]*>.*?</script>", "", text, flags=re.S | re.I)
        refs = re.findall(r"\b(?:src|href|poster)=\"([^\"]+)\"", markup) if f.suffix == ".html" else re.findall(r"url\(\s*['\"]?([^'\")]+)", text)
        for r in refs:
            r = html.unescape(r)
            if re.match(r"[a-z][a-z0-9+.-]*:|//|#", r, re.I) or "${" in r:
                continue
            p = urllib.parse.unquote(re.split(r"[?#]", r)[0])
            if p.startswith("/"):
                bad.append(f"{f.relative_to(out)}: address from the root of the domain: {r}")
            elif p and not (f.parent / p).exists():
                bad.append(f"{f.relative_to(out)}: no such file: {r}")
        for host in re.findall(r"(?:github\.io|fonts\.g(?:oogleapis|static)\.com)", text):
            bad.append(f"{f.relative_to(out)}: still points to {host}")
    for f in out.rglob("*.json"):                   # lists of pictures and sounds: a file of that name must be there
        data = json.loads(f.read_text("utf-8"))
        if isinstance(data, list):
            near = {p.name for p in f.parent.rglob("*")}
            bad += [f"{f.relative_to(out)}: no such file: {x}" for x in data if isinstance(x, str) and re.search(r"\.\w{3,4}$", x) and x not in near]
    return bad


def pack(name, dist, cache, here=None):
    out = dist / "www" / name
    shutil.rmtree(out, ignore_errors=True)
    d, commit = (here, git("rev-parse", "HEAD", cwd=here).decode().strip()) if here else fetch(name, cache)
    export(d, commit, out, LEAVE_OUT.get(name, ()))
    if SITES[name]["fonts"]:
        own_fonts(out)
    patch(name, out)
    for f in STRIP_TAGS.get(name, ()):
        (out / f).write_bytes(untagged((out / f).read_bytes()))
    shutil.copyfile(HERE / "htaccess.txt", out / ".htaccess")
    files = sorted(p for p in out.rglob("*") if p.is_file())
    entry = {"commit": commit, "bytes": sum(p.stat().st_size for p in files),
             "files": {str(p.relative_to(out)): [p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()] for p in files}}
    with zipfile.ZipFile(dist / f"{name}.zip", "w") as z:
        for p in files:
            packed = p.suffix.lower() in {".mp4", ".mp3", ".jpg", ".png", ".webp", ".woff2", ".pdf", ".xlsx"}
            z.write(p, f"{name}/{p.relative_to(out)}", zipfile.ZIP_STORED if packed else zipfile.ZIP_DEFLATED)
    return name, entry, check(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sites", nargs="*", metavar="site")
    ap.add_argument("--cache", type=pathlib.Path, default=HERE / ".cache")
    ap.add_argument("--here", type=pathlib.Path)
    a = ap.parse_args()
    if a.here and len(a.sites) != 1:
        ap.error("--here needs the name of one site")
    if set(a.sites) - set(SITES):
        ap.error("no such site: " + ", ".join(sorted(set(a.sites) - set(SITES))))
    dist = HERE / "dist"
    mf = dist / "manifest.json"
    manifest = json.loads(mf.read_text()) if mf.exists() else {}
    failed = False
    with ProcessPoolExecutor(4) as pool:
        for name, entry, bad in pool.map(pack, a.sites or [n for n in SITES if not SITES[n].get("only_if_named")], [dist] * len(SITES), [a.cache] * len(SITES), [a.here] * len(SITES)):
            manifest[name] = entry
            print(f"{name}: {len(entry['files'])} files, {entry['bytes'] / 1e6:.1f} MB, version {entry['commit'][:7]}" + ("" if not bad else f", {len(bad)} PROBLEMS"))
            for x in bad:
                print("   ", x)
            failed |= bool(bad)
    mf.write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    sys.exit(failed)


if __name__ == "__main__":
    main()
