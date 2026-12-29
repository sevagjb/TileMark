"""The Proxmox scripts, with stand-ins for Proxmox's own commands and for the internet."""
import json
import os
import re
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.path.join(ROOT, "proxmox", "tilemark.sh")
INSTALL = os.path.join(ROOT, "proxmox", "install.sh")
TEMPLATE = "debian-13-standard_13.1-2_amd64.tar.zst"

STUBS = {
    "id": "echo 0",
    "dpkg": "echo amd64",
    "sleep": "exit 0",
    "pvesh": "echo 105",
    "pvesm": 'echo "Name Type Status Total Used Available %"\n'
             'case "$3" in rootdir) echo "off dir disabled 0 0 0 0"; echo "local-lvm lvmthin active 9 1 8 1%";;'
             ' *) echo "local dir active 9 1 8 1%";; esac',
    "pveam": f'[ "$1" = available ] && printf "system debian-12-standard_12.9-1_amd64.tar.zst\\nsystem {TEMPLATE}\\n"; exit 0',
    "curl": 'while [ $# -gt 0 ]; do [ "$1" = -o ] && echo script > "$2"; shift; done',
    "pct": 'case "$1 $*" in\n status*) [ -n "$TAKEN" ];;\n *hostname*) echo "192.168.1.50 fd00::5";;\n'
           ' *setup-code*) echo "Setup code: AAAA-BBBB-CCCC";;\n *getent*) [ -z "$OFFLINE" ];;\n *) exit 0;; esac',
}


def _run(tmp_path, *args, **env):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "log"
    log.write_text("")
    for name, body in STUBS.items():
        (bin_ / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "{log}"\n{body}\n')
        (bin_ / name).chmod(0o755)
    r = subprocess.run(["bash", *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                       env={"PATH": f"{bin_}:{os.environ['PATH']}", "TMPDIR": str(tmp_path), **env})
    return r, log.read_text()


def _host():
    with open(HOST, encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("path", [HOST, INSTALL])
def test_scripts_are_valid(path):
    subprocess.run(["bash", "-n", path], check=True)


def test_creates_a_container(tmp_path):
    r, log = _run(tmp_path, "-c", _host(), YES="1")  # the way the README starts it
    assert r.returncode == 0, r.stderr
    create = next(line for line in log.splitlines() if line.startswith("pct create"))
    assert create.startswith(f"pct create 105 local:vztmpl/{TEMPLATE} ")
    assert "--unprivileged 1" in create and "--rootfs local-lvm:4" in create
    assert "--net0 name=eth0,bridge=vmbr0,ip=dhcp " in create
    assert "http://192.168.1.50:8080" in r.stdout and "AAAA-BBBB-CCCC" in r.stdout


def test_fixed_address(tmp_path):
    r, log = _run(tmp_path, HOST, YES="1", CTID="200", IP="192.168.1.20/24", GATEWAY="192.168.1.1", VLAN="7")
    assert r.returncode == 0, r.stderr
    assert "pct create 200 " in log and "ip=192.168.1.20/24,gw=192.168.1.1,tag=7 " in log


def test_number_in_use_creates_nothing(tmp_path):
    r, log = _run(tmp_path, HOST, YES="1", TAKEN="1")
    assert r.returncode == 1 and "already in use" in r.stderr
    assert "pct create" not in log


def test_no_internet_says_how_to_remove_it(tmp_path):
    r, log = _run(tmp_path, HOST, YES="1", OFFLINE="1")
    assert r.returncode == 1 and "pct destroy 105" in r.stderr
    assert "pct push" not in log


def test_cloud_registration_comes_from_the_image(tmp_path):
    """Only the three registration values are taken over from the image, nothing else in it."""
    answers = {
        "token": {"token": "t"},
        "manifests/latest": {"manifests": [{"digest": "sha256:arm", "platform": {"architecture": "arm64"}},
                                           {"digest": "sha256:amd", "platform": {"architecture": "amd64"}}]},
        "manifests/sha256:amd": {"config": {"digest": "sha256:conf"}},
        "blobs/sha256:conf": {"config": {"Env": ["PATH=/bin", "TILEMARK_VERSION=1.0.0", "ONEDRIVE_CLIENT_ID=ab-12",
                                                 "GOOGLE_CLIENT_ID=5.apps.example.com", "GOOGLE_CLIENT_SECRET=G-x_y"]}},
    }
    cases = "\n".join(f"  *{k}*) echo '{json.dumps(v)}';;" for k, v in answers.items() if k != "token")
    script = (f'source "{INSTALL}"\ndpkg() {{ echo amd64; }}\n'
              f"curl() {{ case \"$*\" in\n  *'/token?'*) echo '{json.dumps(answers['token'])}';;\n{cases}\n  *) return 22;; esac; }}\n"
              "cloud_registration")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["ONEDRIVE_CLIENT_ID=ab-12", "GOOGLE_CLIENT_ID=5.apps.example.com", "GOOGLE_CLIENT_SECRET=G-x_y"]


def test_the_service_starts_tilemark_like_the_image():
    """The image and the Proxmox service start the same command; only the port can be chosen."""
    with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
        image = json.loads(re.search(r"^CMD (\[.*\])$", f.read(), re.M)[1])
    with open(INSTALL, encoding="utf-8") as f:
        unit = re.search(r"^ExecStart=\S+/gunicorn (.*)$", f.read(), re.M)[1]
    assert unit.replace("\\${PORT}", "8080").split() == image[1:]
