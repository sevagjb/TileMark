#!/usr/bin/env bash
# Installs or updates TileMark without Docker, inside a Debian 13 container (or machine).
# proxmox/tilemark.sh runs it in the container it makes; "tilemark update" runs it again later.
#
#   Code        /opt/tilemark/versions/<version>, with /opt/tilemark/current pointing at one
#   Your data   /var/lib/tilemark  (database, pictures, daily backups)
#   Options     /etc/tilemark/tilemark.env  (yours; an update never changes it)
#
# TILEMARK_VERSION=2.20.0 installs that version instead of the newest release.
# TILEMARK_REF=<branch> takes these scripts from a branch, to test a change to them.
set -Eeuo pipefail
umask 022

REPO="sevagjb/TileMark"
IMAGE="sevagjb/tilemark"
BASE=/opt/tilemark
DATA=/var/lib/tilemark
CONF=/etc/tilemark
SAFE=/var/lib/tilemark-before-update

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mNote:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

newest_release() {  # GitHub sends /releases/latest on to the page of the newest release
  local url
  url="$(curl -fsS --retry 3 -o /dev/null -w '%{redirect_url}' "https://github.com/$REPO/releases/latest")" || return 1
  printf '%s' "${url##*/v}"
}

packages() {
  export DEBIAN_FRONTEND=noninteractive
  local missing=() p
  for p in ca-certificates curl python3 python3-venv; do
    [ "$(dpkg-query -W -f='${db:Status-Status}' "$p" 2>/dev/null)" = installed ] || missing+=("$p")
  done
  [ "${#missing[@]}" -eq 0 ] && return 0
  say "Installing ${missing[*]}"
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends "${missing[@]}" >/dev/null
}

# TileMark's own registration at Microsoft and Google, for the cloud backup, is only built into
# the public image. This reads it from there (a few kilobytes of settings, not the image itself).
cloud_registration() {
  local reg="https://ghcr.io/v2/$IMAGE" arch token digest
  arch="$(dpkg --print-architecture)"
  token="$(curl -fsS --retry 2 "https://ghcr.io/token?scope=repository:$IMAGE:pull" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')" || return 1
  local get=(curl -fsSL --retry 2 -H "Authorization: Bearer $token"
    -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json")
  digest="$("${get[@]}" "$reg/manifests/latest" | python3 -c '
import json, sys
print(next(m["digest"] for m in json.load(sys.stdin)["manifests"] if m["platform"]["architecture"] == sys.argv[1]))' "$arch")" || return 1
  digest="$("${get[@]}" "$reg/manifests/$digest" | python3 -c 'import json,sys; print(json.load(sys.stdin)["config"]["digest"])')" || return 1
  "${get[@]}" "$reg/blobs/$digest" | python3 -c '
import json, re, sys
found = 0
for line in json.load(sys.stdin)["config"]["Env"]:
    if re.fullmatch(r"(ONEDRIVE_CLIENT_ID|GOOGLE_CLIENT_ID|GOOGLE_CLIENT_SECRET)=[\w.~-]+", line):
        print(line)
        found += 1
sys.exit(0 if found else 1)'
}

download() {  # the code of one release, with its own Python packages
  local dir="$BASE/versions/$1" tmp
  [ -e "$dir/.complete" ] && return 0
  rm -rf "$dir"
  mkdir -p "$dir"
  tmp="$(mktemp -d)"
  say "Downloading TileMark $1"
  if ! curl -fsSL --retry 3 -o "$tmp/code.tar.gz" "https://github.com/$REPO/archive/refs/tags/v$1.tar.gz"; then
    rm -rf "$dir" "$tmp"
    die "TileMark $1 could not be downloaded. Nothing was changed."
  fi
  tar -xzf "$tmp/code.tar.gz" -C "$tmp" --strip-components=1
  cp -R "$tmp/app.py" "$tmp/pages" "$tmp/requirements.txt" "$dir/"
  rm -rf "$tmp"
  say "Installing its Python packages (this can take a minute)"
  python3 -m venv "$dir/venv"
  if ! "$dir/venv/bin/pip" install --quiet --no-cache-dir --disable-pip-version-check -r "$dir/requirements.txt"; then
    rm -rf "$dir"
    die "The Python packages could not be installed. Nothing was changed."
  fi
  touch "$dir/.complete"
}

settings() {
  mkdir -p "$CONF"
  if [ ! -e "$CONF/tilemark.env" ]; then
    cat > "$CONF/tilemark.env" <<'ENV'
# Options for TileMark. After a change: systemctl restart tilemark
# What they mean: https://sevagjb.github.io/TileMark/getting-started.html#container-options
PORT=8080
#FETCH_WORKERS=4
#FRAME_ANCESTORS=https://ha.example.com
ENV
  fi
  local cloud
  if cloud="$(cloud_registration 2>/dev/null)"; then
    install -m 600 /dev/null "$CONF/cloud.env"
    printf '# Written by the installer; changes here are lost.\n%s\n' "$cloud" > "$CONF/cloud.env"
  elif [ ! -s "$CONF/cloud.env" ]; then
    warn "The registration for cloud backup could not be read, so OneDrive and Google Drive can't be chosen yet. The next 'tilemark update' tries again; everything else works."
  fi
}

service() {
  id tilemark >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir "$DATA" --shell /usr/sbin/nologin tilemark
  install -d -o tilemark -g tilemark -m 750 "$DATA"
  cat > /etc/systemd/system/tilemark.service <<UNIT
[Unit]
Description=TileMark
After=network-online.target
Wants=network-online.target

[Service]
User=tilemark
Group=tilemark
WorkingDirectory=$BASE/current
Environment=DATA_DIR=$DATA PORT=8080 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TILEMARK_PLATFORM=Proxmox
EnvironmentFile=-$CONF/cloud.env
EnvironmentFile=-$CONF/tilemark.env
EnvironmentFile=-$BASE/current/version.env
# One worker on purpose: thumbnail fetching runs in a thread pool inside it.
ExecStart=$BASE/current/venv/bin/gunicorn --bind 0.0.0.0:\${PORT} --workers 1 --threads 8 --timeout 120 app:app
Restart=always
RestartSec=3
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
UNIT
  cat > /usr/bin/tilemark <<'HELPER'
#!/usr/bin/env bash
# TileMark's commands on this machine. Written by the installer (proxmox/install.sh).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run this as root." >&2; exit 1; }
cli() { cd /opt/tilemark/current && DATA_DIR=/var/lib/tilemark ./venv/bin/python app.py "$@"; }
case "${1:-}" in
  update)
    raw=https://raw.githubusercontent.com/sevagjb/TileMark
    ref="${TILEMARK_REF:-}"
    if [ -z "$ref" ]; then
      ref="$(curl -fsS --retry 3 -o /dev/null -w '%{redirect_url}' https://github.com/sevagjb/TileMark/releases/latest)"
      ref="${ref##*/}"
    fi
    new="$(mktemp)"
    trap 'rm -f "$new"' EXIT
    curl -fsSL --retry 3 -o "$new" "$raw/$ref/proxmox/install.sh" || { echo "The update could not be downloaded. Nothing was changed." >&2; exit 1; }
    bash "$new" ;;
  setup-code | reset-login) cli "$@" ;;
  version) . /opt/tilemark/current/version.env; echo "$TILEMARK_VERSION" ;;
  log) shift; journalctl -u tilemark "$@" ;;
  *)
    cat <<'HELP'
tilemark update               install the newest release
tilemark setup-code           show the code for creating the first account
tilemark reset-login [name]   a new password for an account (default: the first admin)
tilemark version              the version that is installed
tilemark log [-f]             TileMark's log
HELP
    [ "${1:-help}" = help ] ;;
esac
HELPER
  chmod 755 /usr/bin/tilemark
  systemctl daemon-reload
  systemctl enable --quiet tilemark
}

port() { sed -n 's/^PORT=\([0-9]\+\).*/\1/p' "$CONF/tilemark.env" | tail -n 1; }

answers() {  # does TileMark answer within a minute?
  local p
  p="$(port)"
  for _ in $(seq 60); do
    curl -fsS -o /dev/null --max-time 4 "http://127.0.0.1:${p:-8080}/healthz" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}

switch_to() { ln -sfn "versions/$1" "$BASE/current.new" && mv -T "$BASE/current.new" "$BASE/current"; }

main() {
  [ "$(id -u)" = 0 ] || die "Run this as root."
  command -v apt-get >/dev/null && command -v systemctl >/dev/null || die "This needs Debian 13 with systemd."
  packages
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 13))' || die "TileMark needs Python 3.13 or newer; use Debian 13."

  local version old=""
  version="${TILEMARK_VERSION:-$(newest_release)}" || die "GitHub can't be reached. Nothing was changed."
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "No TileMark release found (got '$version'). Nothing was changed."
  [ -L "$BASE/current" ] && old="$(basename "$(readlink "$BASE/current")")"
  if [ -n "$old" ] && [ "$old" != "$version" ] && [ "$(printf '%s\n' "$old" "$version" | sort -V | tail -n 1)" = "$old" ]; then
    die "TileMark $old is installed, which is newer than $version. Going back is not supported: the data may not fit."
  fi

  download "$version"
  echo "TILEMARK_VERSION=$version" > "$BASE/versions/$version/version.env"
  settings

  if [ -n "$old" ] && [ "$old" != "$version" ]; then
    systemctl stop tilemark || true
    rm -rf "$SAFE"
    install -d -m 700 "$SAFE"
    cp -a "$DATA"/tilemark.db* "$SAFE/" 2>/dev/null || true
  fi
  switch_to "$version"
  service
  systemctl restart tilemark

  if ! answers; then
    journalctl -u tilemark -n 30 --no-pager >&2 || true
    if [ -n "$old" ] && [ "$old" != "$version" ]; then
      warn "TileMark $version doesn't start. Going back to $old, with the database as it was."
      systemctl stop tilemark || true
      switch_to "$old"
      if [ -e "$SAFE/tilemark.db" ]; then
        rm -f "$DATA"/tilemark.db*
        cp -a "$SAFE"/tilemark.db* "$DATA/"
      fi
      systemctl restart tilemark
      answers || die "TileMark $old doesn't start either. Your data is in $DATA and $SAFE."
      rm -rf "$SAFE" "$BASE/versions/$version"
      die "The update to $version failed; TileMark $old is running again."
    fi
    die "TileMark was installed but doesn't answer. See the log above, or: tilemark log"
  fi

  rm -rf "$SAFE"
  local d
  for d in "$BASE"/versions/*; do
    [ "$(basename "$d")" = "$version" ] || rm -rf "$d"
  done
  if [ "$old" = "$version" ]; then say "TileMark $version is already the newest version, and it is running."
  elif [ -n "$old" ]; then say "TileMark is updated from $old to $version."
  else say "TileMark $version is installed."
  fi
}

# not when the tests load this file
if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
