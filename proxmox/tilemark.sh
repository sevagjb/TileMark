#!/usr/bin/env bash
# Creates a small Debian container on a Proxmox VE server, with TileMark in it. Run it in the
# shell of the Proxmox server:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/sevagjb/TileMark/main/proxmox/tilemark.sh)"
#
# It asks before it creates anything. These variables change what it proposes:
#   CTID, CT_HOSTNAME, STORAGE, BRIDGE, VLAN, IP (dhcp, or 192.168.1.20/24), GATEWAY,
#   CORES, RAM (MB), DISK (GB), and YES=1 to skip the question.
set -Eeuo pipefail

RAW="https://raw.githubusercontent.com/sevagjb/TileMark/${TILEMARK_REF:-main}"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

first_storage() { pvesm status -content "$1" 2>/dev/null | awk 'NR > 1 && $3 == "active" && !found {print $1; found = 1}'; }

ask() {  # ask <variable> <question>: Enter keeps the value
  local answer
  read -r -p "  $2 [${!1}]: " answer </dev/tty
  [ -z "$answer" ] || printf -v "$1" '%s' "$answer"
}

show() {
  cat <<TXT

  Container    $CTID ($CT_HOSTNAME), Debian 13, unprivileged, starts with the server
  Size         $CORES core, $RAM MB memory, $DISK GB disk on $STORAGE
  Network      $BRIDGE${VLAN:+, VLAN $VLAN}, address: $IP${GATEWAY:+, gateway $GATEWAY}

TXT
}

main() {
  command -v pct >/dev/null && command -v pvesm >/dev/null || die "This is for the shell of a Proxmox VE server."
  [ "$(id -u)" = 0 ] || die "Run this as root."
  [ "$(dpkg --print-architecture)" = amd64 ] || die "Proxmox only offers its Debian template for amd64."

  CTID="${CTID:-$(pvesh get /cluster/nextid)}"
  CT_HOSTNAME="${CT_HOSTNAME:-tilemark}"
  STORAGE="${STORAGE:-$(first_storage rootdir)}"
  BRIDGE="${BRIDGE:-vmbr0}"
  VLAN="${VLAN:-}"
  IP="${IP:-dhcp}"
  GATEWAY="${GATEWAY:-}"
  CORES="${CORES:-1}"
  RAM="${RAM:-512}"
  DISK="${DISK:-4}"
  [ -n "$STORAGE" ] || die "No active storage for containers was found. Set one: STORAGE=<name>"

  say "TileMark for Proxmox: this creates a new container"
  show
  while [ -z "${YES:-}" ]; do
    read -r -p "  Create it? (y = yes, c = change something, n = no) " answer </dev/tty
    case "$answer" in
      [yY]*) break ;;
      [nN]*) echo "  Nothing was created."; exit 0 ;;
      [cC]*)
        ask CTID "Container number"
        ask CT_HOSTNAME "Name"
        ask STORAGE "Storage"
        ask DISK "Disk (GB)"
        ask RAM "Memory (MB)"
        ask CORES "Cores"
        ask BRIDGE "Network bridge"
        ask VLAN "VLAN (empty for none)"
        ask IP "Address (dhcp, or for example 192.168.1.20/24)"
        [ "$IP" = dhcp ] && GATEWAY="" || ask GATEWAY "Gateway"
        show ;;
    esac
  done
  if pct status "$CTID" >/dev/null 2>&1 || { command -v qm >/dev/null && qm status "$CTID" >/dev/null 2>&1; }; then
    die "Number $CTID is already in use. Nothing was created."
  fi

  local where template net  # not installer: the trap needs it after main
  where="$(first_storage vztmpl)"
  [ -n "$where" ] || die "No active storage for container templates was found (Datacenter > Storage > Content)."
  say "Getting the Debian 13 template"
  pveam update >/dev/null || true
  template="$(pveam available -section system | awk '$2 ~ /^debian-13-standard_.*amd64/ {print $2}' | sort -V | tail -n 1)"
  [ -n "$template" ] || die "Proxmox offers no Debian 13 template. Is this Proxmox VE up to date?"
  [[ "$(pveam list "$where")" == *"$template"* ]] || pveam download "$where" "$template" >/dev/null

  installer="$(mktemp)"
  trap 'rm -f "$installer"' EXIT
  curl -fsSL --retry 3 -o "$installer" "$RAW/proxmox/install.sh" || die "The installer could not be downloaded. Nothing was created."

  net="name=eth0,bridge=$BRIDGE,ip=$IP"
  [ -z "$GATEWAY" ] || net+=",gw=$GATEWAY"
  [ -z "$VLAN" ] || net+=",tag=$VLAN"
  say "Creating container $CTID"
  # nesting: Debian 13's systemd needs it in an unprivileged container.
  # cmode shell: the Console in Proxmox opens a shell, so no root password has to be made up.
  pct create "$CTID" "$where:vztmpl/$template" --hostname "$CT_HOSTNAME" --ostype debian \
    --unprivileged 1 --features nesting=1 --cmode shell --onboot 1 \
    --cores "$CORES" --memory "$RAM" --swap 256 --rootfs "$STORAGE:$DISK" --net0 "$net" \
    --description "TileMark: https://github.com/sevagjb/TileMark  Update: tilemark update" >/dev/null
  local undo="Container $CTID was left as it is, so you can look at it. To remove it: pct stop $CTID; pct destroy $CTID"
  pct start "$CTID" || die "The container doesn't start. $undo"

  say "Waiting for its network"
  local online=""
  for _ in $(seq 30); do
    if pct exec "$CTID" -- getent hosts github.com >/dev/null 2>&1; then online=1; break; fi
    sleep 2
  done
  [ -n "$online" ] || die "The container can't reach the internet. Check the bridge, VLAN and address. $undo"

  pct push "$CTID" "$installer" /root/install-tilemark.sh
  pct exec "$CTID" -- env "TILEMARK_VERSION=${TILEMARK_VERSION:-}" LC_ALL=C.UTF-8 bash /root/install-tilemark.sh || die "The installation stopped. $undo"
  pct exec "$CTID" -- rm -f /root/install-tilemark.sh

  local address code
  address="$(pct exec "$CTID" -- hostname -I | awk '{print $1}')"
  code="$(pct exec "$CTID" -- tilemark setup-code | sed -n 's/^Setup code: //p')"
  cat <<TXT

  TileMark is ready:   http://$address:8080
  Setup code:          $code   (for creating the first account)

  Update later:        pct exec $CTID -- tilemark update
  All commands:        pct exec $CTID -- tilemark help

TXT
}

main "$@"
