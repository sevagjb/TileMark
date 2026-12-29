# Home Assistant sensors

TileMark can appear in Home Assistant as a **device** with its own sensors, set up by itself through MQTT discovery: no YAML and no custom integration. Use it on a dashboard, or to get a phone notification when links break.

**Do you use the TileMark integration?** From TileMark 2.19 it can get the same sensors through sync, without MQTT: [With the sensors of the server](follow.md#with-the-sensors-of-the-server-admin). This page is about MQTT, which stays as it is.

This works with the [Home Assistant app](home-assistant-app.md) **and** with TileMark in Docker.

## What you get

| Entity | Type | Shows |
| --- | --- | --- |
| **Links** | Sensor | The number of links, all accounts together. |
| **Broken links** | Sensor | How many links the last check couldn't reach. |
| **Last link check** | Sensor (time) | When all links were last checked: by the weekly check, or by an admin's **Check now**. |
| **Last backup** | Sensor (time) | When the newest daily backup of the whole installation was made. Only there while TileMark makes daily backups, or has some; in the Home Assistant app they are off by default, because Home Assistant's own backup holds TileMark. |
| **Backup encryption** | Binary sensor | On when the daily backups are encrypted, off when they are not. There together with **Last backup**. |
| **OneDrive**, **Google Drive** | Binary sensor | Connected or disconnected. It turns to disconnected when you must sign in again, or after three failed uploads in a row. Only there while you use [cloud backup](backups.md#cloud-backup-admin). |
| **OneDrive last upload**, **Google Drive last upload** | Sensor (time) | When the last backup was uploaded. |
| **Main server** | Binary sensor | Connected or disconnected, for an account that [syncs from another TileMark](follow.md). Disconnected after three failed tries in a row, or when a new key is needed. Only there while an account follows. |
| **Follows** | Sensor | The address of the TileMark it is a copy of, such as `links.example.com`. |
| **Last sync** | Sensor (time) | When the copy was last up to date, in whole hours, so that it doesn't fill your database. |
| **Follower …** | Binary sensor | On the main server: one for each sync key, with the name you gave it, such as *Follower Home Assistant*. Connected while that TileMark keeps asking for changes; disconnected when it hasn't for about 15 minutes, or for three checks of a Home Assistant integration that is set to check less often. Its `address` attribute says where it last asked from. |
| **Link check** | Event | Fires when a check of all links finishes (weekly, or an admin's **Check now**), with `checked`, `broken` and `new_broken`. |

**Nobody's links, titles or notes go to Home Assistant**, and neither does the name of your cloud account. What is sent are counts, times and on/off states, and, when one TileMark follows another: the address of the main server, the names you gave the sync keys, and the network address each follower last asked from.

The device page also shows the TileMark version, and a **Visit** link back to TileMark: the sidebar page in Home Assistant, or the address you use for Docker. In the Home Assistant app the link is there while **Show in sidebar** is on, on the app's Info tab.

## What you need

An **MQTT broker** that Home Assistant uses. Most people use the **Mosquitto broker** app with the **MQTT** integration. If you have other MQTT devices (Zigbee2MQTT, Shelly, Tasmota …), you already have one.

## Turning it on

![Home Assistant sensors in Settings](images/settings-mqtt.webp)

**In the Home Assistant app** it is on by default and uses Home Assistant's own broker by itself. Open **⚙ Settings → Home Assistant sensors** only to check that it says **Connected**, or to change the name.

**In Docker** (admin):

1. Open **⚙ Settings → Home Assistant sensors** and tick **Send to Home Assistant over MQTT**.
2. Fill in the broker:
   - **Broker**: the address of your MQTT broker, for example the address of your Home Assistant (`192.168.1.10`);
   - **Port**: usually `1883` (or `8883` with TLS);
   - **Username** and **Password**: an MQTT user. With the Mosquitto app, any Home Assistant user works, or one made for this in the app's settings;
   - **Encrypted connection (TLS)**: only if your broker uses it.
3. Press **Save and connect**. The line below says **Connected to …** within a few seconds.
4. In Home Assistant, the device appears under **Settings → Devices & services → Devices**.

### All options

| Option | Meaning |
| --- | --- |
| **Send to Home Assistant over MQTT** | Switches it all on or off. Off removes the device from Home Assistant. |
| **Device name in Home Assistant** | How the device is called. Empty uses the default: "TileMark (Home Assistant)" in Home Assistant, or "TileMark (address)" for Docker. |
| **Broker, Port** | Where the MQTT broker is. In Home Assistant, leave the broker empty to use Home Assistant's own. |
| **Username, Password** | The MQTT login. A stored password is kept when you leave the field empty. |
| **Encrypted connection (TLS)** | For brokers that use TLS. |
| **Discovery prefix** | Where Home Assistant looks for new devices. Leave it at `homeassistant` unless you changed it in the MQTT integration. |
| **Device ID / New ID** | See [below](#several-tilemarks-in-one-home-assistant). |

The status line explains what is happening: **Connected**, **Connecting…**, or **Not connected** with the reason (wrong password, broker not reachable …).

## A notification when links break

This automation sends a message to your phone when a check of all links finds newly broken links. Replace the entity with your TileMark's **Link check** entity (open the device page to find its name) and the notify action with your phone:

```yaml
alias: TileMark broken links
triggers:
  - trigger: state
    entity_id: event.tilemark_home_assistant_link_check
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.new_broken | int(0) > 0 }}"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: TileMark
      message: >-
        Found {{ trigger.to_state.attributes.new_broken }} new broken links
        ({{ trigger.to_state.attributes.broken }} in total).
```

## A notification when cloud uploads stop

This automation warns you when nothing was uploaded to your cloud storage for two days, whatever the cause: an expired sign-in, a full cloud, or a TileMark that isn't running. Replace the entity with your TileMark's **OneDrive last upload** or **Google Drive last upload** entity, and the notify action with your phone:

```yaml
alias: TileMark cloud backup stopped
triggers:
  - trigger: template  # two days without an upload
    value_template: >-
      {{ now() - as_datetime(states('sensor.tilemark_home_assistant_onedrive_last_upload'), now()) > timedelta(days=2) }}
  - trigger: state  # or TileMark itself not seen for two days
    entity_id: sensor.tilemark_home_assistant_onedrive_last_upload
    to: "unavailable"
    for: "48:00:00"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: TileMark
      message: No backup was uploaded to OneDrive for two days. Look in Settings, Connections.
```

## Several TileMarks in one Home Assistant

You can run more than one TileMark, for example one in Home Assistant and one in Docker. Each appears as its **own device**, as long as they have different device IDs.

Every installation makes up its own **device ID** the first time. But an installation made from another one's database (by copying the `data` folder, or restoring a daily backup into a fresh installation) **starts with the same ID**, and Home Assistant would show the two as one device.

The fix: on one of them, press **New ID** (under the status line) and confirm. Its old entities are removed from Home Assistant and new ones appear. Automations that used the old entities need the new ones. Then give each a clear **Device name**.

## Through sync, for programmers

The TileMark integration reads the same values with `GET /api/sync/status` and the header `Authorization: Bearer <key>`, with a sync key that an admin made [for the Home Assistant integration](follow.md#with-the-sensors-of-the-server-admin):

```json
{
  "format": "tilemark-status",
  "version": 1,
  "install": "0f3a…",
  "app": { "version": "2.19.0", "model": "Docker" },
  "links": 128,
  "broken": 2,
  "last_check": "2026-12-20T03:10:00Z",
  "link_check": { "finished": "2026-12-20T03:10:00Z", "checked": 128, "broken": 2, "new_broken": 1 },
  "backup": { "last": "2026-12-21T02:00:00Z", "encrypted": true },
  "clouds": [{ "id": "onedrive", "name": "OneDrive", "connected": true, "last_upload": "2026-12-21T02:01:00Z" }],
  "following": { "connected": true, "address": "links.example.com", "last_sync": "2026-12-21T09:00:00Z" },
  "followers": [{ "id": 3, "name": "Office Docker", "connected": true, "address": "203.0.113.7", "this_key": false }]
}
```

- What isn't in use is `null` or an empty list: `backup`, `link_check`, `following`, `clouds` and `followers`. A time is `null` when it hasn't happened yet.
- `model` is `Docker`, `Proxmox` or `Home Assistant app`. `install` is the same as in `/api/sync`. `this_key` marks the key that asks.
- `link_check` is the last finished check of all links. When `finished` changes, a new one was done: the **Link check** event.
- Send the `ETag` back as `If-None-Match`, and the answer is an empty 304 while nothing changed. It is separate from the one of `/api/sync`.
- Send how often you ask, in seconds, as `X-TileMark-Interval` (at most `86400`) when that is less often than every 5 minutes. TileMark then waits three times as long before it calls the key disconnected.
- **403** means that the key is valid but can't read the status, **401** with `"sync": 1` that the key isn't valid (any more). A TileMark older than 2.19 answers 401 without `sync`.

## Troubleshooting

- **Not connected: wrong username or password.** Check the MQTT user. With the Mosquitto app, the user must exist in Home Assistant or in the app's configuration.
- **Connected, but no device in Home Assistant.** Check that the MQTT integration is set up, and that the **Discovery prefix** matches its setting (default `homeassistant`).
- **Entities show "Unavailable".** TileMark is stopped, or lost its connection to the broker. It reconnects by itself.
- **Two TileMarks, one device.** See [above](#several-tilemarks-in-one-home-assistant).
