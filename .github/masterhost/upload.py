"""Send the packed sites to Masterhost. Needs Python 3 and ssh (both are on a Mac).

    python3 upload.py u12345              only shows what it would do
    python3 upload.py u12345 --go         sends the files
    python3 upload.py u12345 --go louisa-stage tests          only these sites

u12345 is the login of your hosting. ssh asks for the SSH password (set in the control panel; it is not the FTP password).
    --folder    folder of the domain on the server          (default: sites.pet0s.com/www)
    --ftp       if the plan has no SSH: encrypted FTP. The password is asked for, or taken from FTP_PASSWORD
    --host, --port      if they differ from LOGIN.ssh.masterhost.ru:22 and LOGIN.ftp.masterhost.ru:21

It writes only into the folder of each site (<folder>/<site>/), sends only files that are new or changed,
deletes nothing, and stops if a site folder already holds something it did not put there (--over to go on).
If the line breaks, run the same command again: it goes on from where it was.
"""
import argparse
import ftplib
import getpass
import io
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tarfile
import tempfile

DIST = pathlib.Path(__file__).resolve().parent / "dist"
SITES = json.loads((DIST.parent / "sites.json").read_text())
MARK = ".ht_uploaded.json"              # what is on the server already; Apache never shows files named .ht*
PART = 3e6                             # bytes sent before the mark is renewed


class Ssh:
    def __init__(self, a):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="up")          # one connection, so the password is asked for once
        self.cmd = ["ssh", "-p", str(a.port or 22), "-o", "ControlMaster=auto", "-o", f"ControlPath={self.tmp.name}/c", "-o", "ControlPersist=60",
                    f"{a.login}@{a.host or a.login + '.ssh.masterhost.ru'}"]

    def run(self, command, **k):
        return subprocess.run([*self.cmd, command], stdout=subprocess.PIPE, **k)

    def open(self, folder):
        r = self.run(f"cd {shlex.quote(folder)} 2>/dev/null && pwd || {{ echo; pwd; ls; }}")
        if r.returncode:
            sys.exit("No connection by SSH. Is it on in the control panel? Without SSH use --ftp.")
        first, *rest = r.stdout.decode().split("\n")
        if not first:
            sys.exit(f"No folder {folder} on the server. SSH opens in {rest[0]}, which holds: {', '.join(x for x in rest[1:] if x) or 'nothing'}")
        self.base = first

    def state(self, name):
        d = shlex.quote(f"{self.base}/{name}")
        r = self.run(f"[ -d {d} ] || exit 0; ls -A {d} | head -9; echo //; cat {d}/{MARK} 2>/dev/null; true", check=True).stdout.decode()
        there, _, mark = r.partition("//\n")
        return there.split("\n")[:-1], json.loads(mark) if mark.strip() else None

    def send(self, name, files, done):
        d = shlex.quote(f"{self.base}/{name}")
        p = subprocess.Popen([*self.cmd, f"mkdir -p {d} && tar xf - -C {d}"], stdin=subprocess.PIPE)
        try:
            with tarfile.open(fileobj=p.stdin, mode="w|", format=tarfile.GNU_FORMAT) as t:
                for f in files:
                    i = tarfile.TarInfo(f)
                    i.size, i.mode, i.mtime = done[f][0], 0o644, int((DIST / "www" / name / f).stat().st_mtime)
                    with open(DIST / "www" / name / f, "rb") as h:
                        t.addfile(i, h)
                mark = json.dumps(done).encode()
                i = tarfile.TarInfo(MARK)
                i.size, i.mode = len(mark), 0o644
                t.addfile(i, io.BytesIO(mark))
            p.stdin.close()
        except BrokenPipeError:
            pass
        if p.wait():
            sys.exit(f"{name}: the sending stopped. Is there room on the server? Run the same command again, it goes on from here.")


class Tls(ftplib.FTP_TLS):
    def ntransfercmd(self, cmd, rest=None):         # many servers want the data connection to continue the first session
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session), size


class Ftp:
    def __init__(self, a):
        self.a, self.password, self.made = a, os.environ.get("FTP_PASSWORD") or getpass.getpass("FTP password: "), set()
        self.connect()

    def connect(self):
        self.ftp = Tls(timeout=60, encoding="utf-8")
        self.ftp.connect(self.a.host or self.a.login + ".ftp.masterhost.ru", self.a.port or 21)
        self.ftp.login(self.a.login, self.password)
        self.ftp.prot_p()

    def names(self, path):
        try:
            return [n for n in (x.rsplit("/", 1)[-1] for x in self.ftp.nlst(path)) if n not in (".", "..")]
        except ftplib.error_perm:
            return []

    def open(self, folder):
        try:
            self.ftp.cwd(folder)
        except ftplib.error_perm:
            sys.exit(f"No folder {folder} on the server. FTP opens in {self.ftp.pwd()}, which holds: {', '.join(self.names('.')) or 'nothing'}")
        self.base = self.ftp.pwd().rstrip("/")

    def state(self, name):
        buf = io.BytesIO()
        try:
            self.ftp.retrbinary(f"RETR {self.base}/{name}/{MARK}", buf.write)
        except ftplib.error_perm:
            return self.names(f"{self.base}/{name}"), None
        return [MARK], json.loads(buf.getvalue())

    def folder(self, p):
        if p in self.made or p == self.base:
            return
        self.folder(p.rsplit("/", 1)[0])
        try:
            self.ftp.mkd(p)
        except ftplib.error_perm:
            pass                                    # it is there already
        self.made.add(p)

    def send(self, name, files, done):
        root = f"{self.base}/{name}"
        for f in [*files, MARK]:
            self.folder(f"{root}/{f}".rsplit("/", 1)[0])
            data = json.dumps(done).encode() if f == MARK else (DIST / "www" / name / f).read_bytes()
            for attempt in (1, 2, 3):
                try:
                    self.ftp.storbinary(f"STOR {root}/{f}", io.BytesIO(data), 1 << 18)
                    break
                except (OSError, EOFError, ftplib.Error) as e:
                    if attempt == 3:
                        sys.exit(f"{name}/{f}: {e}. Run the same command again, it goes on from here.")
                    self.connect()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("login")
    ap.add_argument("sites", nargs="*", metavar="site")
    ap.add_argument("--folder", default="sites.pet0s.com/www")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--go", action="store_true")
    ap.add_argument("--over", action="store_true")
    ap.add_argument("--ftp", action="store_true")
    a = ap.parse_intermixed_args()
    manifest = json.loads((DIST / "manifest.json").read_text())
    names = a.sites or [n for n in manifest if not SITES[n].get("only_if_named")]
    if set(names) - set(manifest):
        ap.error("not packed: " + ", ".join(sorted(set(names) - set(manifest))))
    server = (Ftp if a.ftp else Ssh)(a)
    server.open(a.folder)
    for name in names:
        files = manifest[name]["files"]
        there, done = server.state(name)
        if there and done is None and not a.over:
            sys.exit(f"{server.base}/{name} already holds files that this script did not put there: {', '.join(there[:8])}. Nothing was changed in it. Look at them, then use --over or another --folder.")
        done = done or {}
        todo = sorted((f for f, v in files.items() if done.get(f) != v), key=lambda f: f.endswith(".html"))      # pages last, when all they need is there
        size = sum(files[f][0] for f in todo)
        print(f"{name}: {len(todo)} of {len(files)} files to send, {size / 1e6:.1f} MB" + ("" if a.go else "  (nothing sent: add --go)"), flush=True)
        gone = sorted(set(done) - set(files))
        if gone:
            print(f"    no longer part of the site, left on the server: {', '.join(gone[:8])}{' ...' if len(gone) > 8 else ''}")
        if not a.go or not todo:
            continue
        server.send(name, [], done)                 # from here on the folder is known as ours
        part, sent = [], 0
        for f in todo:
            part.append(f)
            done[f] = files[f]
            sent += files[f][0]
            if f == todo[-1] or sum(files[x][0] for x in part) > PART:
                server.send(name, part, done)
                part = []
                print(f"    {sent / 1e6:.0f} of {size / 1e6:.0f} MB", flush=True)


if __name__ == "__main__":
    main()
