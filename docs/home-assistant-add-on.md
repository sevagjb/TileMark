# Home Assistant app

TileMark also runs as a Home Assistant app: your links get their own page in the Home Assistant sidebar, and everyone signs in with their Home Assistant account. It is the same app as the Docker version, with the same features.

The app needs **Home Assistant OS** or a **Supervised** installation. With Home Assistant Container or Core there are no apps; use [Docker](getting-started.md) instead.

## Install

[![Add repository to my Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fsevagjb%2Ftilemark)

Click the button above, or add the repository by hand:

1. In Home Assistant, go to **Settings → Apps → App store**.
2. Open the **⋮** menu (top right) → **Repositories**, add `https://github.com/sevagjb/tilemark` and close the window.
3. Find **TileMark** in the store and press **Install**.
4. Turn on **Show in sidebar** and press **Start**.
5. Open **TileMark** from the sidebar.

There is no setup code and no separate password: Home Assistant has already signed you in.

## Accounts

- Every Home Assistant user who opens TileMark gets **their own TileMark account**, with their own links, groups and settings. Other users don't see them. TileMark admins (every Home Assistant administrator is one) are trusted with more; see [What an admin can do](accounts-and-security.md#what-an-admin-can-do).
- The **first person** to open TileMark becomes its admin, and so does every **Home Assistant administrator**.
- Two-factor sign-in is not asked in the sidebar, and passkeys aren't used there: Home Assistant's own sign-in, and its two-factor if you use it, already protects it.
- **⚙ Settings → Reset TileMark** (admin) works in the sidebar too, without a password. Afterwards, the first person to open TileMark from the sidebar becomes the admin of the new installation.

## TileMark's own address (optional)

Inside the sidebar the address changes every session. Three features need a fixed address: the **browser button**, the **phone app** and **API keys** (for the browser extension, iPhone Shortcuts and scripts). To use them:

1. In Home Assistant, open **Settings → Apps → TileMark → Configuration → Network**, enter a port for TileMark (for example `8080`) and restart TileMark.
2. In TileMark (from the sidebar), open **👤 Your account → Username and password** and **set a password**. Accounts made through Home Assistant have none until you set one.
3. Open `http://<your-home-assistant>:<port>` and sign in with your TileMark username and that password.
4. Set up the browser button, the phone app or your API keys from that page. See [Save from anywhere](save-from-anywhere.md).

Leave the port empty if you only use the sidebar. TileMark can then only be reached through Home Assistant. For the phone app the address must be HTTPS, for example through a reverse proxy.

## Backups

Everything TileMark stores is in the app's data folder, so **Home Assistant backups include TileMark**. The app pauses for a moment while Home Assistant makes a backup, so the copy is always consistent.

TileMark's own daily backup is **off** in the app, because Home Assistant already covers it, and Home Assistant can encrypt its backups itself. You can switch TileMark's on in **⚙ Settings → Installation** if you want both, and encrypt them as well. Do that to let TileMark upload its own backups to your [OneDrive or Google Drive](backups.md#cloud-backup-admin).

Each person can always download a backup of their own links. It is encrypted with their TileMark password; accounts made by Home Assistant have none until they set one in **Your account**, so until then use **More options → A different password**. See [Backups](backups.md).

## Sensors and notifications

If Home Assistant has an MQTT broker (for example the **Mosquitto broker** app with the **MQTT** integration), TileMark shows up by itself as a device called **TileMark (Home Assistant)**:

- sensors for the number of **links** and **broken links**, and the time of the **last link check**;
- with TileMark's own daily backup switched on: the time of the **last backup**, and whether **backup encryption** is on;
- with [cloud backup](backups.md#cloud-backup-admin): whether **OneDrive** or **Google Drive** is connected, and the time of the **last upload**;
- an **event** when a check of all links finishes (weekly, or an admin's **Check now**), for a notification;
- a **Visit** link on the device page that opens TileMark in the sidebar.

No setup is needed: the app uses Home Assistant's own broker. Details, and an example notification, are in [Home Assistant sensors](home-assistant-sensors.md).

## Moving from Docker to Home Assistant

1. In your Docker TileMark, each person downloads a backup: **👤 Your account → Backup and restore → Download backup**.
2. In Home Assistant, each person opens TileMark from the sidebar once (this creates their account) and restores their file in the same section.

**Want to keep using both?** Let the app follow your server instead, or show your links with the TileMark integration for Home Assistant: [Sync with another TileMark](follow.md).

If you keep both running, give one of them a new device ID so Home Assistant shows them as two devices; see [Several TileMarks](home-assistant-sensors.md#several-tilemarks-in-one-home-assistant).

## Updating

Home Assistant shows an update for TileMark like for any app. If a new version doesn't appear yet, open **Settings → Apps → App store → ⋮ → Check for updates**. What changed is shown in the app's **Changelog** tab.

## Local addresses

TileMark does not fetch titles and pictures for addresses inside your network (`192.168.x.x`, `homeassistant.local` …) unless the admin allows it. Local links can always be saved. See [Accounts and security](accounts-and-security.md#local-addresses).
