# Sync with another TileMark

Do you have TileMark on your own server **and** in Home Assistant? Then let the one in Home Assistant **follow** your server. It shows the same links, groups, notes and pictures, and takes over every change by itself.

Don't need the whole app in Home Assistant? The [TileMark integration for Home Assistant](#the-tilemark-integration-for-home-assistant) shows the links of your server in a sidebar page, with the same sync key.

It goes **one way**: you change things on your server, and the copy is **view only**. So there are never two different versions to choose from. The copy also works while the server is off: it shows how things were at the last sync.

<img src="images/follow.webp" width="720" alt="TileMark in Home Assistant as a view-only copy of a server">

## Setting it up

Both need TileMark **2.17 or newer**. It works between any two TileMarks; here, the copy is in Home Assistant.

**On your server**

1. Open **👤 Your account → Sync with another TileMark**.
2. Under **Let others sync from this one**, press **Create sync key** and give it a name, such as *Home Assistant*.
3. Copy the key. It is shown only once.

**In Home Assistant**

1. Open TileMark from the sidebar, then **👤 Your account → Sync with another TileMark**.
2. Enter the **address** of your server and the **sync key**, and press **Follow**.
3. TileMark shows whose links it found and how many. Confirm, and the links appear; the pictures follow within a minute or so.

Each person does this for their own account. Other people on the same TileMark notice nothing.

### Which address?

Use the **https** address of your server if you have one, for example the one of your reverse proxy. Then nobody on the way can read the key or your links. A local address such as `http://192.168.1.10:8080` works too, but isn't encrypted, and TileMark warns you.

- A **local address** can be used by an admin, or by everyone when an admin turns on **Fetch titles and pictures for local network addresses** in **⚙ Settings → Installation**.
- `localhost` never works. If both run on the same machine, use its address on the network.
- If the address shows **another sign-in page first** (such as Cloudflare Access), TileMark can't get past it. Use the local address instead.

## The TileMark integration for Home Assistant

The [TileMark integration](https://github.com/sevagjb/ha-tilemark) is a separate project for Home Assistant, installed from the **Home Assistant Marketplace**. It adds a sidebar page that shows the links, groups, notes and pictures of one account on your server, in TileMark's own look, plus sensors such as **Last sync** and **Server reachable**. It doesn't run a TileMark of its own; you add and change links on your server.

1. On your server, under **Let others sync from this one**, press **Create sync key** and give it a name, such as *Home Assistant integration*.
2. In Home Assistant, [open TileMark in the Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=sevagjb&repository=ha-tilemark&category=integration) and install it. Or go to **Settings → Marketplace** and add `https://github.com/sevagjb/ha-tilemark` as a custom repository, category **Integration**. Then restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → TileMark**, and enter the address of your server and the key.

### With the sensors of the server (admin)

The integration can also get the [sensors](home-assistant-sensors.md) that TileMark otherwise sends over MQTT, so that everything is in one place and you need no MQTT broker. This needs TileMark **2.19 or newer** on the server and version **0.5 or newer** of the integration.

<img src="images/sync-key.webp" width="480" alt="Making a sync key for the Home Assistant integration, with the sensors of this server">

1. On your server, as an admin, tick **For the Home Assistant integration, with the sensors of this server**, and then press **Create sync key**.
2. Enter that key in the TileMark integration. Do you use the integration already? Its old key can't get the sensors: make a new one, enter it with **Reconfigure**, and remove the old one.

- **Only for the integration.** Another TileMark can't follow with this key, and a key without this choice never gets the sensors. The choice is made when you create the key and can't be changed later.
- **Only an admin** can make one, because the sensors are about the whole installation. If you stop being an admin, the key reads only your links.
- What Home Assistant gets is the same as [over MQTT](home-assistant-sensors.md#what-you-get). You can use both, or turn MQTT off.

Everything else is in [its own guide](https://github.com/sevagjb/ha-tilemark#readme). On the server, it is listed with your other sync keys, under [Who syncs from this server?](#who-syncs-from-this-server)

## How it works

- Every **5 minutes** the copy asks whether anything changed. If not, almost nothing is sent. **Sync now** asks straight away.
- Copied are your own links with their groups and subgroups, order, titles, notes, favourites, broken labels and pictures. **Not** copied are groups that other people share with you, and your choices such as layout, language and tile size; those can differ per TileMark.
- In the copy you can search, open, share and export links. Everything that would change them is hidden, and refused if something tries anyway, such as the browser extension. Connect the [extension](browser-extension.md) and your phone to your server.
- The weekly [link check](broken-links.md) is done by the server only; the copy shows its results.

## When something is wrong

The bar at the top says **View only · … is not connected**, and the card says why.

| What you see | What to do |
| --- | --- |
| **The other TileMark can't be reached.** | Nothing, if the server is off for a moment: TileMark keeps trying, and the copy stays as it was. Otherwise check the address. |
| **The links could not be saved here.** | The fault is in the copy, not on the server. Look in its log for the reason, and please [report it](https://github.com/sevagjb/TileMark/issues). |
| **New key needed** | The sync key was removed on the server, or TileMark was restored on a new machine. Make a new key on the server and enter it. |
| **That sync key is for the TileMark integration for Home Assistant.** | Make another key on the server, without the choice for the Home Assistant integration. |
| **There is no TileMark 2.17 or newer at that address.** | Update the server, or check the address: is it TileMark's own page? |

With the [Home Assistant sensors](home-assistant-sensors.md), the copy also has **Main server** (connected or not), **Follows** (its address) and **Last sync**. The main server has a **Follower** sensor for each sync key, so you see there whether the copy still follows.

## Who syncs from this server?

On the server, **👤 Your account → Sync with another TileMark** lists your sync keys, and so does **⚙ Settings → Connections**:

| Status | Meaning |
| --- | --- |
| **Not used yet** | Nothing has used this key. It changes by itself when one does. |
| **Connected** | It asked for changes in the last 15 minutes or so. The TileMark integration for Home Assistant may ask less often, as set there: then it may skip two of its checks. |
| **Not connected** | It hasn't: it is off, can't reach the server, or stopped following. |

Below it you see what it is, its version, and the address it asks from, such as *Docker 2.18.0 · 203.0.113.7*. Two TileMarks behind one internet connection have the same address, so make **one key for each**, with a name that tells them apart: *Office Docker*, *Home Assistant at work*. With a shared key they count as one, and removing it ends both.

## Stopping

**In the copy:** **Stop following**. The copied links stay, and become your own: you can change them again, and the server is not touched. If you had links of your own before, they were put aside, and TileMark asks: **Keep the copied links**, or **Bring back my own links**? What you don't choose is deleted in the copy. If bringing them back fails, nothing is lost: the account still follows, and you can try again. You can follow again at any time.

**On the server:** press **Remove** next to the copy's name, in **⚙ Settings → Connections** or in **👤 Your account → Sync with another TileMark**. The copy keeps what it has, gets nothing new, and says **New key needed**.

Either side can end it, and they don't need each other for that. Did you throw the copy away, or install it again? Then its key is still on the server: remove it there, and make a new one for the new copy.

## Is it safe?

A sync key can **read** the links, notes and pictures of one account, and nothing else: it can't change anything, sign in, or see other accounts. Only a key that an admin made [for the Home Assistant integration](#with-the-sensors-of-the-server-admin) also reads the sensors of the server: counts, times and on/off states, and the names and addresses of what syncs from it. TileMark can't tell who holds a key, so give that one to Home Assistant only. Treat it like a password all the same, and make one key per TileMark, so that you can remove one without the other. The server only stores a fingerprint of it, and it is never part of a backup. TileMark sends the key only to the address you typed, also when that address tries to send it on.

> **A copy is not a backup.** What you delete on the server disappears from the copy too. Keep [backups](backups.md) as well.
