# Questions and troubleshooting

## General

**Is TileMark free?**
Yes. It is open source under the MIT licence, with no paid version, no tracking and no account anywhere.

**Does TileMark send my links anywhere?**
No. Your links stay on your own server. TileMark only visits the pages you save, to fetch their title and picture, and checks them once a week to find broken ones. The optional [Home Assistant sensors](home-assistant-sensors.md) send numbers only.

**How is this different from my browser's bookmarks?**
Your links have pictures, live in coloured groups, work in every browser and on every device, stay private per person, and get checked for broken pages. Your browser keeps working as before; [Import](import-export.md) copies your bookmarks in.

**Can my family use it too?**
Yes. The admin adds each person in **⚙ Settings → People**. Everyone gets their own private links. See [Accounts and security](accounts-and-security.md).

**Does it work on my phone?**
Yes, in any phone browser, with a Groups button that opens your groups from the bottom of the screen and a round + button to add links (see [On a phone](links-and-groups.md#on-a-phone)). With HTTPS you can also install it as an app, and on Android share links to it from other apps. See [Save from anywhere](save-from-anywhere.md#phone).

**There's empty space on both sides of the page on my big screen.**
That's on purpose: on a wide screen TileMark is a centred page at most 1500 pixels wide, so lines don't get too long. To use the whole screen, turn on **👤 Your account → Cards and tile size → Full width**. It's remembered on that device only.

**Can TileMark look different?**
Yes: **👤 Your account → Appearance → Style** has **Classic** and **Workshop**, each in light, dark or following your device. **Compact** (in Cards and tile size) fits more on the screen. See [Light, dark and languages](links-and-groups.md#light-dark-and-languages).

**Which languages?**
English, Dutch, German, French, Spanish and Arabic. Want to add yours? See [Translating TileMark](translating.md). TileMark follows your browser's language; you can choose another in **👤 Your account → Appearance**.

## Setting up

**Where is the setup code?**
In the container log: the stack's log in Dockge, or `docker logs tilemark`. Show it again with `docker exec tilemark python app.py setup-code`. On Proxmox: `tilemark setup-code` in the container. In the Home Assistant app there is none: open TileMark from the sidebar.

**Can I sign in without a password?**
Yes, with a passkey from your phone, computer or security key, on TileMark's HTTPS address. See [Passkeys](accounts-and-security.md#passkeys).

**How do I start over?**
To empty only your own library: **👤 Your account → Delete all my links**. To reset the whole installation (admin): **⚙ Settings → Reset TileMark**. Both are explained in [Accounts and security](accounts-and-security.md#resetting-tilemark-admin).

**I forgot my password.**
Another admin can set a new one in **People**. If you are the only admin, run `docker exec tilemark python app.py reset-login` on the server, or `tilemark reset-login` in a Proxmox container. See [Forgot your password?](accounts-and-security.md#forgot-your-password)

**Can TileMark keep its backups in the cloud?**
Yes, in your own OneDrive or Google Drive. An admin connects it in **⚙ Settings → Connections**; only encrypted backups are uploaded. See [Cloud backup](backups.md#cloud-backup-admin).

**Why can't I choose OneDrive or Google Drive?**
The official image has both. If you built the image yourself, register your own app at Microsoft or Google and set `ONEDRIVE_CLIENT_ID`, or `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, on the container. See [Container options](getting-started.md#container-options).

**Can Home Assistant show the links of my server?**
Yes, in two ways. Let the TileMark app in Home Assistant follow your server: it becomes a view-only copy that takes over every change. Or, without the app, install the [TileMark integration for Home Assistant](https://github.com/sevagjb/ha-tilemark): a sidebar page that shows the links of your server. Both use a sync key, and the integration can also show the sensors of the server. See [Sync with another TileMark](follow.md).

**Signing in on one TileMark signs me out of another. Why?**
Before 2.17, two TileMarks on the same address with different ports (`192.168.1.10:8080` and `:8081`) shared one sign-in cookie, because browsers ignore the port. Update both to 2.17 or newer.

**Are my backups encrypted?**
Your own backups are, with your login password. The daily backups of the whole installation are encrypted once an admin turns it on in **⚙ Settings → Restore the whole installation**. See [Backups](backups.md).

**Can the admin see my links?**
Not in TileMark: there is no screen for it. But an admin can set a new password for your account and sign in with it (you would notice, as your old password stops working), and the daily backups hold everyone's links. See [What an admin can do](accounts-and-security.md#what-an-admin-can-do).

**I lost the recovery key.**
As long as an admin still knows their password, nothing is lost: make a new one with **New recovery key**.

**I lost the phone with my authenticator app.**
Sign in with one of your recovery codes, or ask an admin to use **People → Turn off 2FA**.

**Which version am I running?**
It is shown under the TileMark name at the top left, and at the bottom of **👤 Your account**.

**The data folder's files now belong to user 1000.**
That's expected since 2.7.1: TileMark runs as a normal user instead of root. See [Container user](accounts-and-security.md#container-user).

**How do I update?**
Dockge: **Update**. Docker: `docker compose pull && docker compose up -d`. Proxmox: `tilemark update` in the container. Home Assistant: the app's update button. Your data is kept. See [Updating](getting-started.md#updating).

## Pictures and titles

**A card has no picture, only a letter.**
The site publishes no preview image, needs a sign-in (Instagram, for example), or blocks automated visits. Try **↻** on the card later, or set **your own picture**: **✎ → Picture**, or paste an image with Ctrl+V in the edit window.

**Links to my NAS or router have no picture.**
TileMark doesn't visit addresses inside your network unless the admin allows it in **⚙ Settings → Installation**. See [Local addresses](accounts-and-security.md#local-addresses).

**The title is wrong, or shows "Just a moment…".**
Some sites show a bot check instead of the page. TileMark recognises the common ones and keeps the address instead; set your own title with **✎** if needed.

**A big import is slow to fill in.**
Pictures are fetched a few at a time, so the server and the sites aren't overloaded. A few hundred links take a minute or two.

## Links

**A link shows "is blocked" or ERR_BLOCKED_BY_RESPONSE.**
Update TileMark: since 2.4.1, links opened from the Home Assistant sidebar open normally. Before, Home Assistant's sandboxed app frame was passed on to the new tab, and sites like YouTube refuse to load there. If it still happens on TileMark's own address, a browser extension is interfering; try a private window to confirm.

**I can't drag a card to reorder it.**
Reordering works inside one group, not in mixed lists like **All links**, **Favourites** or search results. Sorting must be on **My order**.

**TileMark says a link is already saved, but the address is different.**
They lead to the same page; TileMark ignores `www`, `https`, tracking parameters and redirects when comparing. See [Duplicates](import-export.md#duplicates). To save it anyway, use **Import** and tick it in the review.

**A working link is marked Broken.**
The site was unreachable twice during the last check. The label clears by itself when the next check (or **↻**) reaches it. If many working links were marked at once, TileMark's own connection was probably the problem (a VPN route or firewall on the machine it runs on); since 2.4.6 TileMark notices that and leaves the links alone. See [When TileMark itself can't get online](broken-links.md#when-tilemark-itself-cant-get-online).

**I can't edit or delete a link in a group someone shared with me.**
The owner shared it with you as **View only**. Ask them to choose **May change** next to your name, under **✎** of the group. Or copy the link to your own links with **⧉** (or **ⓘ → Copy all**); a copy is yours to change. See [Sharing a group](links-and-groups.md#sharing-a-group).

**A group someone shared with me is gone.**
The owner stopped sharing it, deleted it, or restored a backup without it. Links you copied to your own links are still there.

**Someone deleted or changed links in my shared group.**
Open **✎** next to the group → **Changes by others**, and press **Restore**. See [Undo what others changed](links-and-groups.md#undo-what-others-changed).

## Home Assistant

**The sidebar page shows "401: Unauthorized" when I come back to it.**
Update TileMark: since 2.15.1 it waits a moment and goes on by itself. Home Assistant ends the session of a sidebar page after 15 minutes asleep or in a background tab and renews it when you return; before, TileMark was too quick and ended up on Home Assistant's error page. Reloading the page also helps.

**The update doesn't show up in Home Assistant.**
Home Assistant checks for updates now and then. Force it: **Settings → Apps → App store → ⋮ → Check for updates**.

**The browser button or an API key doesn't work in Home Assistant.**
They need TileMark's own address, not the sidebar. See [TileMark's own address](home-assistant-app.md#tilemarks-own-address-optional).

**TileMark stays empty in a Webpage card on my dashboard.**
TileMark only lets its own address show it in a frame, so other sites can't trick you into clicking in it. Use the TileMark app's sidebar panel, which works as it is. To embed TileMark's Docker address anyway, add your Home Assistant address to the `FRAME_ANCESTORS` [container option](getting-started.md#container-options).

**I see only one TileMark device, but I run two.**
They share one device ID. Press **New ID** in one of them. See [Several TileMarks](home-assistant-sensors.md#several-tilemarks-in-one-home-assistant).

## Something else?

Ask a question or report a problem in the [issues](https://github.com/sevagjb/tilemark/issues). Mention your TileMark version (bottom of **👤 Your account**) and whether you use Docker or Home Assistant.
