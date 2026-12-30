# Browser extension

The TileMark extension adds a **Save to TileMark** button to your browser's toolbar. One click on any page opens a small window with the page's title and address; pick a group, add a note if you like, and press **Save**. It also adds **Save page to TileMark** and **Save link to TileMark** to the right-click menu.

It works with your **own** TileMark: the extension stores nothing itself and talks only to the address you give it.

| | |
| --- | --- |
| Browsers | Microsoft Edge, Chrome (also Brave, Vivaldi and other Chromium browsers) and Firefox 140 or later, each from its own store |
| Needs | A TileMark you can reach from that browser, and an [API key](save-from-anywhere.md#api-key) |
| Languages | English, Nederlands, Deutsch, Français, Español, العربية |
| Privacy | See [Extension privacy](extension-privacy.md) |

> **Browser button or extension?** In Edge, Chrome and Firefox, use the extension. It uses an API key, so it keeps working when your TileMark session has ended, and it adds the right-click menu and a keyboard shortcut. The [browser button](save-from-anywhere.md#browser-button) (a bookmark you drag to the bar) needs no installing, but needs you to be signed in to TileMark in that browser; keep it for browsers without the extension, such as Safari.

## Install

**Microsoft Edge:** install **[TileMark from Microsoft Edge Add-ons](https://microsoftedge.microsoft.com/addons/detail/tilemark/eaffnfpceclklbengpeihgembfgjbghi)** and press **Get**. Edge keeps it up to date by itself.

**Chrome, Brave, Vivaldi and other Chromium browsers:** install **[TileMark from the Chrome Web Store](https://chromewebstore.google.com/detail/tilemark/jogjpcplbcpfmncikicpbppmnjfhokgb)** and press **Add to Chrome**. Brave, Vivaldi and most other Chromium browsers install from the Chrome Web Store too. The browser keeps it up to date by itself.

**Firefox:** install **[TileMark from Firefox Add-ons](https://addons.mozilla.org/firefox/addon/tilemark/)** and press **Add to Firefox**. Firefox lists what the extension sends: your API key and the pages you save, both only to your own TileMark (see [Extension privacy](extension-privacy.md)). Firefox keeps it up to date by itself.

**From the zip** (to try a version before it's in the store): for Edge, Chrome, Brave or Vivaldi, download `tilemark-extension-<version>.zip` (not the `-firefox` one) from the [releases on GitHub](https://github.com/sevagjb/TileMark/releases) and unzip it. Open the extensions page (`edge://extensions` in Edge, `chrome://extensions` in Chrome, `brave://extensions` in Brave, `vivaldi:extensions` in Vivaldi), turn on **Developer mode**, press **Load unpacked** and choose the unzipped folder. A browser doesn't update an extension loaded this way, so load the new zip again after a new release. For Firefox, download the `-firefox.zip`, open `about:debugging#/runtime/this-firefox`, press **Load Temporary Add-on…** and choose the zip; it stays until Firefox restarts.

## Connect it to your TileMark

The settings page opens by itself after installing. Later you find it with **⚙** in the extension's window, or by right-clicking the toolbar icon → **Extension options**.

1. In TileMark, open **👤 Your account → Save from anywhere** and press **Create API key**. Name it after this browser (for example *Edge on the laptop*) and copy the key (it is shown only once).
2. In the extension's settings, fill in:
   - **TileMark address**: the address you open TileMark at, for example `https://tilemark.example.com`. Typing just `192.168.1.20:8080` works too: an IP address, `localhost` or a name ending in `.local`, `.lan`, `.home` or `.internal` is taken as `http://`, anything else as `https://`.
   - **API key**: paste the key.
3. Press **Save and test**. The browser asks whether the extension may reach that one address; allow it. *Connected. Groups found: …* means it works.

> **Home Assistant app:** use TileMark's **own address** (its direct port), not the Home Assistant sidebar. The sidebar needs a Home Assistant sign-in that the extension doesn't have. See [TileMark's own address](home-assistant-app.md#tilemarks-own-address-optional).

> **One key per browser.** Since TileMark 2.11 an account can have several API keys. Give the extension in each browser its own key, separate from your iPhone Shortcut and scripts: removing one key in TileMark then stops only that browser, and the list in TileMark shows when each key was last used. With TileMark 2.10 or earlier there is one key per account, shared by everything that uses it.

## Saving

- **Toolbar button** (or **Alt+Shift+S**; in Firefox **Ctrl+Shift+L**): the window shows the page's title (you can change it), its address, a **Group** list with the group you used last already chosen, and a **Note**. A subgroup is listed with its group in front, like *Work › Docs*. Choose **+ New group…** to make a group on the spot. **Ctrl+Enter** in the note saves.
- **Right-click** on a page → **Save page to TileMark**, or on a link → **Save link to TileMark**. This saves straight away, without the window, to the group set under **Right-click saves to** (by default the group you last used in the window). A mark on the toolbar icon shows how it went: **✓** saved, **=** already in TileMark, **!** something went wrong (hover over the icon to read what).
- **Already saved?** TileMark never keeps the same page twice. The window then says which group it is in. If the address only *looks* the same (another tracking code, `http` instead of `https`), **Save anyway** keeps both.

The extension's settings show the shortcut your browser uses: **Alt+Shift+S** in Edge and Chrome, **Ctrl+Shift+L** in Firefox (where Alt+S opens the History menu). To change the keyboard shortcut, use **Change it** in the extension's settings (or open `edge://extensions/shortcuts`, or `chrome://extensions/shortcuts` in Chrome). In Firefox, **Change it** opens **Manage Extension Shortcuts** in `about:addons`.

> **Bitwarden in Firefox?** Bitwarden uses **Ctrl+Shift+L** for autofill as well. Give one of the two another shortcut in **Manage Extension Shortcuts** (`about:addons` → ⚙ → **Manage Extension Shortcuts**).

## Settings

| Setting | What it does |
| --- | --- |
| TileMark address | Where links are sent. Changing it asks again for permission and drops the old one. |
| API key | Your key from TileMark. Kept in this browser only, never synced to other devices. |
| Right-click saves to | The group last used in the window (default), no group, or a fixed group. |
| Language | Same as the browser (default), or one of TileMark's languages. |
| Remove the address and key from this browser | Forgets everything the extension stored and gives back the permission. |

## When something doesn't work

| Message | What to do |
| --- | --- |
| Can't reach TileMark at … | Check the address, and that this computer can reach it (open it in a tab). In Firefox, an address with `http://` needs version 1.1.1 or later of the extension. |
| TileMark did not accept the API key | The key was removed in TileMark (or, before 2.11, replaced). Create a new one and paste it in the settings. |
| TileMark answered with a redirect | Something in front of TileMark sends the extension to a login page: an Authelia/Authentik/basic-auth rule on your reverse proxy, or the Home Assistant sidebar address. Use TileMark's own address, and let `/api/` through without that login (the API key protects it). |
| That address answered, but not like TileMark | The address points at something else. Use the address you open TileMark at. |
| TileMark refused this request | A proxy or firewall rule blocks the request, or the TileMark version is old. Let `/api/` through, or update TileMark. |
| The extension may not reach … yet | Open the settings and press **Save and test**, then allow access when the browser asks. |
| This page can't be saved | Only web pages (`http` and `https`) can be saved, not the browser's own pages such as `edge://`, `chrome://`, `about:` or the new-tab page. |
