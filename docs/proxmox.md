# Proxmox

One command on your Proxmox VE server makes a small container with TileMark in it, without Docker. It is the same TileMark as the Docker image, including the cloud backup.

## Install

1. In Proxmox, select your server and open **Shell**.
2. Paste this and press **Enter**:

    ```bash
    bash -c "$(curl -fsSL https://raw.githubusercontent.com/sevagjb/TileMark/main/proxmox/tilemark.sh)"
    ```

3. It shows what it is going to make. Press **y** to create it, **c** to change something first, or **n** to stop.
4. At the end it shows TileMark's address and the **setup code**. Open the address, enter the code and [create the first account](getting-started.md#create-the-first-account).

You need Proxmox VE with a Debian 13 template (Proxmox downloads it by itself), on a normal PC or server (amd64).

What it makes, unless you change it:

| | |
| --- | --- |
| **Container** | The next free number, called `tilemark`, Debian 13, unprivileged, starts with the server |
| **Size** | 1 core, 512 MB memory, 4 GB disk |
| **Network** | `vmbr0`, with an address from your router (DHCP) |

Many pictures need more room: make the disk larger in Proxmox under **Resources → Root Disk → Volume Action → Resize**.

> **Tip:** give the container a fixed address in your router, or choose **c** and enter one, so that TileMark stays at the same address.

## Update

In the shell of the Proxmox server, with the number of your container instead of `105`:

```bash
pct exec 105 -- tilemark update
```

This installs the newest release. Your data stays as it is. If the new version doesn't start, the old one comes back by itself, with the database as it was.

## Commands

Open the container's **Console** in Proxmox (it needs no password), or put `pct exec 105 --` in front:

| Command | What it does |
| --- | --- |
| `tilemark update` | Installs the newest release. |
| `tilemark setup-code` | Shows the code for creating the first account. |
| `tilemark reset-login` | Makes a new password for the first admin; add a name for another account. |
| `tilemark version` | Shows which version is installed. |
| `tilemark log` | Shows TileMark's log; add `-f` to keep following it. |

## Where everything is

| In the container | What it is |
| --- | --- |
| `/var/lib/tilemark` | Your data: the database, the pictures and the daily backups. |
| `/etc/tilemark/tilemark.env` | Your options, such as `PORT`. See [Container options](getting-started.md#container-options). After a change: `systemctl restart tilemark`. |
| `/opt/tilemark` | TileMark itself. An update replaces it. |

A Proxmox backup of the container has everything in it. TileMark's own [backups](backups.md) work as well.

## Moving from Docker

1. Take the newest [daily backup](backups.md#daily-backups-of-the-whole-installation) of your Docker TileMark: the newest file in `data/backups/`. It has every account in it. Only your own links? Then use **👤 Your account → Backup and restore → Download backup**.
2. Install TileMark on Proxmox and create the first account.
3. Restore the file there: a daily backup in **⚙ Settings → Restore the whole installation**, your own backup in **👤 Your account**. Check your links before you remove the old one.

## Remove it

This deletes the container **and all links in it**:

```bash
pct stop 105 && pct destroy 105
```
