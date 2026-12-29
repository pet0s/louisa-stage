#!/bin/bash
# Run by .github/workflows/masterhost.yml. MASTERHOST holds: a line "login uNNNNN", the known_hosts lines of the server, the private key.
set -euo pipefail
if [ -z "${MASTERHOST:-}" ]; then
  echo "::warning::The secret MASTERHOST is not set, so nothing was sent."
  exit 0
fi
name=${GITHUB_REPOSITORY#*/}
umask 077
mkdir -p ~/.ssh
text=$(printf '%s\n' "$MASTERHOST" | tr -d '\r')
login=$(sed -n 's/^login //p' <<<"$text")
sed -n '/^-----BEGIN/,/^-----END/p' <<<"$text" > ~/.ssh/masterhost
sed -e '/^-----BEGIN/,/^-----END/d' -e '/^login /d' <<<"$text" > ~/.ssh/masterhost_known
if [ -z "$login" ] || [ ! -s ~/.ssh/masterhost ] || [ ! -s ~/.ssh/masterhost_known ]; then
  echo "::error::The secret MASTERHOST is not complete: it needs the login, the server's known_hosts lines and the key."
  exit 1
fi
cat > ~/.ssh/config <<C
Host $login.ssh.masterhost.ru
  IdentityFile ~/.ssh/masterhost
  IdentitiesOnly yes
  UserKnownHostsFile ~/.ssh/masterhost_known
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 30
  ServerAliveInterval 30
C
cd "$(dirname "$0")"
python3 build.py --here "$GITHUB_WORKSPACE" "$name"
python3 upload.py "$login" --folder sites.pet0s.com/www --go "$name"
