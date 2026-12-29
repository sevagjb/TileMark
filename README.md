<p align="center">
  <img src="docs/logo.png" width="96" alt="TileMark logo">
</p>

<h1 align="center">TileMark</h1>

<p align="center">
  <b>Your web links, as picture tiles, on your own server.</b><br>
  Paste a link and it becomes a card with a picture. Sort your cards into coloured groups, open them from any device, and keep them private, for everyone in your home.
</p>

<p align="center">
  <a href="https://github.com/sevagjb/TileMark/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/sevagjb/TileMark?label=release"></a>
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fsevagjb%2Ftilemark"><img alt="Home Assistant app" src="https://img.shields.io/badge/Home%20Assistant-app-18bcf2?logo=homeassistant&logoColor=white"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/github/license/sevagjb/TileMark"></a>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="https://sevagjb.github.io/TileMark/"><b>Website</b></a> ·
  <a href="docs/README.md"><b>Guide</b></a> ·
  <a href="docs/faq.md"><b>FAQ</b></a>
</p>

![TileMark with groups on the left and the links of one group beside them](docs/images/side-panel.webp)

## Why TileMark

- **Links you can see.** Every link gets the picture and title its site publishes, so you find things at a glance instead of reading a list of names.
- **Organised your way.** Coloured groups in your own order, favourites on top, notes on cards, and two layouts to choose from.
- **Everywhere you are.** One page in any browser, on any device. Save from a browser button, your phone's Share menu, or a script.
- **Yours, and private.** Runs on your own server with one container and one data folder. No cloud service needed, no tracking. Each person in your home gets their own private links, shares a group only when they choose to, and backups are encrypted with your login password.
- **Tidy by itself.** Duplicates are recognised, tracking junk is stripped from addresses, and a weekly check finds links that stopped working.
- **At home in Home Assistant.** Install it as an app with its own sidebar page, and get sensors and notifications through MQTT. Or keep TileMark on your server and show its links in Home Assistant with the [TileMark integration](https://github.com/sevagjb/ha-tilemark); it can also get the sensors, without MQTT.

## Features

<table>
<tr>
<td width="50%" valign="top">

**Saving and organising**
- Paste a link: title, description and picture are fetched for you
- Coloured groups with subgroups, drag-and-drop order, favourites and notes
- Sort by your order, newest, oldest, name or site
- Select many links to move, refresh or delete together
- Search from anywhere with the magnifier or `/`: results while you type, across titles, addresses, notes and groups
- Your own picture for any card (upload or paste)
- Share a group with someone else on the same TileMark: view only, or let them change its links and undo what you don't want

</td>
<td width="50%" valign="top">

**Bringing links in and out**
- Import bookmarks from Edge, Chrome, Firefox, Brave or Safari
- Duplicates are listed for review, never dropped silently
- Export to a TileMark file or a browser bookmarks file
- Browser button, Android Share menu, iPhone Shortcut, and API keys (one per device or app)
- Browser extension for [Microsoft Edge](https://microsoftedge.microsoft.com/addons/detail/tilemark/eaffnfpceclklbengpeihgembfgjbghi), [Chrome](https://chromewebstore.google.com/detail/tilemark/jogjpcplbcpfmncikicpbppmnjfhokgb) and [Firefox](https://addons.mozilla.org/firefox/addon/tilemark/): toolbar button, right-click menu and keyboard shortcut. Brave and Vivaldi install it from the Chrome Web Store; see the [guide](docs/browser-extension.md#install)
- Recently added and recently opened lists
- [Sync with another TileMark](docs/follow.md): a view-only copy that stays up to date, in another TileMark or in Home Assistant through the [TileMark integration](https://github.com/sevagjb/ha-tilemark)

</td>
</tr>
<tr>
<td valign="top">

**Safe and private**
- Accounts for everyone in the home, links private per person
- Two-factor sign-in with any authenticator app, and passkeys
- See and sign out your signed-in devices
- Encrypted backups, unlocked with your login password or a recovery key
- Daily backups to your own OneDrive or Google Drive, if you want: 30 days kept, always encrypted
- Never visits addresses inside your network unless you allow it
- Hardened: runs as a normal user, not root, with strict browser security rules and upload limits
- Delete all your own links, or (admin) reset the whole installation, with a safety copy first

</td>
<td valign="top">

**Pleasant to use**
- Two layouts: side panel or large picture sections, with a calm start screen
- Two styles, Classic and Workshop, each light, dark or following your device
- Four tile sizes, Full width and Compact, remembered per device, and a group can have its own tile size
- English, Dutch, German, French, Spanish and Arabic (right to left)
- Made for phones too: a groups sheet and a round + button; installs as an app over HTTPS
- [Keyboard shortcuts](docs/links-and-groups.md#keyboard-shortcuts): `/` search, `n` add, `Esc` close or go back

</td>
</tr>
</table>

## Quick start

### Docker (Dockge, Portainer, plain Docker)

```yaml
services:
  tilemark:
    image: ghcr.io/sevagjb/tilemark:latest
    container_name: tilemark
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - ./data:/data
```

1. Paste this into a new stack in Dockge, or save it as `compose.yaml` and run `docker compose up -d`.
2. Open `http://<your-server>:8080`.
3. Create the first account. The setup code it asks for is in the container log (`docker logs tilemark`).

Full walkthrough: [Getting started](docs/getting-started.md).

### Proxmox

In the shell of your Proxmox VE server:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/sevagjb/TileMark/main/proxmox/tilemark.sh)"
```

It makes a small container with TileMark in it, without Docker, and shows the address and the setup code. More: [Proxmox](docs/proxmox.md).

### Home Assistant app

[![Add repository to my Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fsevagjb%2Ftilemark)

Add the repository, install **TileMark**, turn on **Show in sidebar** and start it. You're signed in with your Home Assistant account. More: [Home Assistant app](docs/home-assistant-app.md).

### Home Assistant integration

Already run TileMark on a server, and only want to see your links in Home Assistant? Install the **[TileMark integration for Home Assistant](https://github.com/sevagjb/ha-tilemark)** from the **[Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=sevagjb&repository=ha-tilemark&category=integration)** and connect it to your server with a sync key: a sidebar page in TileMark's own look, plus sensors. How: [Sync with another TileMark](docs/follow.md#the-tilemark-integration-for-home-assistant).

## A closer look

<table>
<tr>
<td width="50%"><img src="docs/images/sections-dark.webp" alt="All groups as sections, in dark mode"><br><sub><b>Sections layout</b>, in dark mode</sub></td>
<td width="50%"><img src="docs/images/import-review.webp" alt="Reviewing duplicates after an import"><br><sub><b>Import review</b>: duplicates are listed, never lost</sub></td>
</tr>
<tr>
<td><img src="docs/images/search.webp" alt="The search window with results while you type"><br><sub><b>Search</b>: press <code>/</code>, type, press Enter</sub></td>
<td><img src="docs/images/subgroups.webp" alt="A group with its subgroups"><br><sub><b>Subgroups</b>: groups inside a group, in matching colours</sub></td>
</tr>
<tr>
<td><img src="docs/images/settings.webp" alt="Your account as a side panel with cards"><br><sub><b>Your account</b>: a side panel with one card per topic</sub></td>
<td><img src="docs/images/arabic.webp" alt="TileMark in Arabic"><br><sub><b>Six languages</b>, including Arabic right to left</sub></td>
</tr>
</table>

## Guide

| | |
| --- | --- |
| [Getting started](docs/getting-started.md) | Install, first account, first links, updating, HTTPS |
| [Home Assistant app](docs/home-assistant-app.md) | Sidebar, accounts, own address, backups |
| [Sync with another TileMark](docs/follow.md) | A view-only copy in another TileMark, or your links in Home Assistant through the [TileMark integration](https://github.com/sevagjb/ha-tilemark) |
| [Links and groups](docs/links-and-groups.md) | Everything on the main page, subgroups, and sharing a group |
| [Import and export](docs/import-export.md) | Bookmarks in, files out, duplicates |
| [Save from anywhere](docs/save-from-anywhere.md) | Browser button, phone, API keys |
| [Browser extension](docs/browser-extension.md) | Toolbar button and right-click menu for Edge, Chrome and Firefox, from their stores |
| [Broken links](docs/broken-links.md) | The weekly check |
| [Accounts and security](docs/accounts-and-security.md) | People, what an admin can do, two-factor sign-in, passkeys, devices, passwords, reset, uploads, container user |
| [Backups](docs/backups.md) | Your own, daily, restoring, and what happens to shared groups |
| [Home Assistant sensors](docs/home-assistant-sensors.md) | Sensors and notifications over MQTT, and through the TileMark integration |
| [Settings](docs/settings.md) | Every option, card by card |
| [Questions and troubleshooting](docs/faq.md) | Common questions and fixes |
| [Glossary and rules](docs/glossary.md) | What each word means, the rules TileMark always follows, where each choice is kept |
| [Translating TileMark](docs/translating.md) | Add a language or improve one |
| [Working on TileMark](CONTRIBUTING.md) | The checklist that goes with every change |

The same guide, as a website with a search: **<https://sevagjb.github.io/TileMark/>**

## Roadmap and changes

What's coming next is in the [roadmap](ROADMAP.md); what changed in each version is in the [changelog](CHANGELOG.md). Ideas and bug reports are welcome in the [issues](https://github.com/sevagjb/tilemark/issues).

## Development

TileMark is a single Flask file (`app.py`) with a few static pages in `pages/`, and SQLite for storage.

```bash
pip install -r requirements.txt
DATA_DIR=./data python app.py                     # http://localhost:8080
pip install -r requirements-dev.txt && pytest -q
```

Translations are in `pages/lang/`, one file per language; see [Translating TileMark](docs/translating.md).

The website is built from `docs/` with `python scripts/build_site.py` (output in `_site/`).

## Licence

[MIT](LICENSE)
