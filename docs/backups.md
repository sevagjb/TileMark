# Backups

TileMark has two kinds of backup. Use both, and your links are safe from a broken disk, a mistake or a bad update. Both can be **encrypted without an extra password to remember**: your login password is the key.

| | Your own backup | Daily backups of the installation |
| --- | --- | --- |
| **Holds** | Your links, groups, order, notes and pictures | Every account, with all links and settings, and who each group is shared with |
| **Made by** | You, when you press **Download backup** | TileMark, automatically every day |
| **Stored** | Wherever you save the download | The `data/backups` folder on the server, and your [cloud storage](#cloud-backup-admin) if you connect it |
| **Encrypted** | Yes, with your login password (by default) | When an admin turns it on |
| **Opens with** | Your login password | An admin's password, or the recovery key |
| **Restored by** | You, in **Backup and restore** | An admin, in **Restore the whole installation** |

> **Which file goes where?** A file you made with **Download backup** goes in **👤 Your account**. A daily backup (`tilemark-` and a date, also the ones in your cloud storage) goes in **⚙ Settings → Restore the whole installation**. An admin can also choose a daily backup in **👤 Your account**: TileMark sees what it is, and asks before it restores the whole installation.

## Your own backup

**👤 Your account → Backup and restore → Download backup**

The file is **encrypted with your login password**: only that password opens it. You don't have to type anything to make it. If you change your password later, both the old and the new password keep opening backups you made before.

> Accounts made before TileMark 2.4 are asked for their password **once**, the first time, to set this up.

Under **More options** you can choose differently:

| Option | When to use it |
| --- | --- |
| **A different password instead** | To give the file to someone, or to keep a password that has nothing to do with your login. A forgotten backup password can't be recovered. |
| **No encryption** | A plain `.zip` file that anyone can open. Only if you really need that. |

In the [Home Assistant app](home-assistant-app.md), accounts made by Home Assistant have no TileMark password until you set one in **Your account**. Until then, use **A different password** to encrypt your backup.

A backup holds your links, groups, subgroups, colours, order, notes, favourites and pictures. Accounts, passwords and API keys are never part of it.

### Restoring your own backup

1. In the same section, under **Restore**, choose the backup file.
2. Enter the password: your login password (from the day of the backup, or today's), or the backup's own password if you chose one.
3. Press **Restore from backup** and confirm.

This **replaces all your current links and groups** with those in the file. Other people's links are not touched, and neither is your account. It is all or nothing: a wrong password or a damaged file changes nothing.

Only web addresses (`http://` and `https://`, local ones like `http://192.168.1.10:8080` included) are restored, the same as when you add a link. An entry with any other kind of address, such as `javascript:`, is skipped: a backup file can be made by anyone, so only restore files you trust.

You can restore into another TileMark or another account, as long as you know the password. Older files work too, including unencrypted ones and backups from LinkBoard (TileMark's earlier name).

> Just want your links in another format? [Export](import-export.md#export) makes a readable TileMark or bookmarks file instead.

## Backups and shared groups

Who may see a [shared group](links-and-groups.md#sharing-a-group) is decided by its owner, never by a backup file. So the two kinds of backup treat sharing differently:

| Situation | What happens |
| --- | --- |
| **Your own backup**, when someone shared a group with you | Their group is **not** in your backup: those links are theirs. Restoring your backup never changes what is shared with you. Links you copied to your own links are in it. |
| **Your own backup**, of a group you share | The group, its subgroups and their links **are** in it, but **not who it was shared with**, and not the list of [changes by others](links-and-groups.md#undo-what-others-changed). |
| **Restoring your own backup on the same TileMark** | Sharing is **kept** for every main group that comes back with the **same name**, together with its subgroups, and with **View only** or **May change** as it was. The list of changes by others starts empty again. Sharing of a group that isn't in the backup ends, and TileMark tells you which. |
| **Restoring your own backup on another TileMark, or into another account** | Nothing is shared: on another server the same username can belong to someone else. Share the groups again yourself. |
| **Restoring the whole installation** (admin) | Everything comes back as it was on that day, **sharing included**: every account comes back together, so every share still points to the right person. |

## Daily backups of the whole installation

Every day TileMark copies the whole installation (every account with its links and settings, and the pictures people uploaded themselves) into `data/backups/`. The **last 7** are kept. Links that someone [put aside to follow another TileMark](follow.md#stopping) are in it too. Fetched pictures are left out to keep the files small; they come back by themselves.

A daily backup never holds the key that signs sign-in cookies, the list of signed-in devices, the MQTT broker password or the connection to your cloud storage, so a copy of it can't be used to sign in. A restore keeps this installation's own; if you set up a new installation from a copied backup, enter the MQTT password and connect the cloud storage there again.

The admin can switch this off in **⚙ Settings → Installation → Keep a daily backup of the whole installation**. In the Home Assistant app it is off by default, because Home Assistant's own backups already include TileMark.

> **Keep a copy elsewhere.** A backup on the same disk doesn't survive a broken disk. Let TileMark upload them to your own [OneDrive or Google Drive](#cloud-backup-admin), copy the `data/backups` folder to a NAS or another computer now and then, or let your server's backup tool include it. With encryption on, those copies are safe to store anywhere.

### Encrypting the daily backups (admin)

<img src="images/backup-encryption.webp" width="480" alt="Encrypted daily backups in Settings">

Without encryption, anyone who gets a copy of a daily backup can read every account's links. Turn encryption on in **⚙ Settings → Restore the whole installation → Turn on encryption**:

1. TileMark tells you exactly which existing backups will be **deleted**, because they are not encrypted, with their number and dates. Confirm to continue.
2. Enter your password.
3. TileMark makes a first encrypted backup straight away, then deletes the old unencrypted ones.
4. It shows a **recovery key** once, like `U3BW4-9VC7G-5PC8U-2YLGY-M4LM5`. **Download** it or write it down, keep it somewhere safe (a password manager, or printed), and press **I have saved it**.

From then on, every daily backup and every safety copy is encrypted (files ending in `.tmk`, marked 🔒 in the list).

**Who can open them?**

- **Every admin, with their own password.** Nobody has to share a password.
- **The recovery key**, when no admin password works: on a brand-new server, or when every admin forgot their password.

Each backup file carries what it needs to be opened, so it also works on a completely new installation. There you use the password an admin had **on the day of that backup**, or the recovery key.

**Changing passwords:**

| What happens | Effect on backups |
| --- | --- |
| You change your own password in **Your account** | Nothing changes: your new password opens all backups, the old one still opens the older ones. |
| An admin gives you a new password, or `reset-login` is used | Your password doesn't open the backups for a moment. Access comes back by itself the next time another admin signs in, or right away with **Recovery key → Get access again**. |
| Someone becomes admin | They get access the next time an existing admin signs in. |
| Someone stops being admin | Their access is taken away. |

**New recovery key** makes a new one (for example if the old one was seen by someone). It asks for your password or the current recovery key. Backups made before keep opening with the old key; new ones use the new key.

**Turn off encryption** makes future backups unencrypted again. The encrypted ones stay, and still open with a password or the recovery key.

> If every admin forgets their password **and** the recovery key is lost, encrypted backups can't be opened by anyone. That is what encryption means. Keep the recovery key safe.

## Cloud backup (admin)

The daily backup can also go to **your own OneDrive or Google Drive**, or to both. If the server's disk breaks, your backups are still there.

**⚙ Settings → Connections**

<img src="images/connections.webp" width="480" alt="OneDrive connected in the Connections card">

1. Turn on encryption first, as described [above](#encrypting-the-daily-backups-admin). **Only encrypted backups are uploaded.** You can connect before that, but uploading waits.
2. Press **Connect** next to OneDrive or Google Drive. TileMark shows a short code.
3. Press **Open the … sign-in page**, enter the code, sign in and allow TileMark. Your password goes to Microsoft or Google only; TileMark never sees it.
4. The card changes to **Connected** by itself, and the first backup is uploaded.

From then on it works by itself:

- Every new daily backup is uploaded right after it is made. Connecting also turns the daily backup on, if it was off.
- The **newest 30** are kept in the cloud, and the last 7 on the server. The oldest is removed only **after** a new one has arrived complete, so when uploading stops, nothing disappears.
- When an upload fails, TileMark tries again by itself. The card says what is wrong.

| What you see | Meaning |
| --- | --- |
| **Connected**, green | It works. Below it: the account, the last upload and the folder. |
| **Connected**, yellow | Uploading waits or failed. The text below says why. |
| **Not connected**, red | Three uploads in a row failed. The text below says why, and TileMark keeps trying. |
| **Sign in again** | Microsoft or Google ended the sign-in, for example after you changed your password. Press **Connect again**; the same account keeps its folder. |

**Upload now** sends the newest backup straight away. **Disconnect** stops uploading; the backups in the cloud stay.

**What TileMark can see.** In OneDrive only its own folder (**Apps → TileMark**), in Google Drive only the files it made itself (in the folder **TileMark**). Not your other files. OneDrive works with a **personal** Microsoft account, not with a work or school account. More in [Cloud backup privacy](cloud-privacy.md).

**Several TileMarks** can use the same account: each has its own folder, named after its address and a short code. If you copied the `data` folder to a second server, press **Disconnect** and **Connect** on one of them, so that it gets a folder of its own.

To take the access away completely, also remove TileMark in your account at [Microsoft](https://account.live.com/consent/Manage) or [Google](https://myaccount.google.com/connections). At Google this disconnects every TileMark that uses the account.

### Restoring from the cloud

**Connections → Restore** lists the backups in that cloud account, also those of your other TileMarks. Choose one and confirm as in [Restoring the whole installation](#restoring-the-whole-installation-admin).

On a **new server**: set up TileMark with a first account, connect the same cloud account, and restore. The backup opens with the password an admin had on that day, or with the recovery key. So keep the **recovery key** somewhere else than on the server. The new server uploads to a new folder; delete the old one yourself when you no longer need it.

### A message when uploading stops

With the [Home Assistant sensors](home-assistant-sensors.md#a-notification-when-cloud-uploads-stop) you can get a notification when nothing was uploaded for two days.

## Restoring the whole installation (admin)

**⚙ Settings → Restore the whole installation** lists the daily backups, newest first, each with:

- **Download**, to keep a copy elsewhere;
- **Restore**, to put **every account** back to that day.

**Make a backup now** adds a fresh one, for example right before an update.

To restore:

1. Press **Restore** next to the day you want.
2. **Type the date** of that backup to confirm. This prevents restoring the wrong day by accident.
3. For an encrypted backup, enter **your password**, or the **recovery key**.
4. TileMark first saves a **safety copy** of how things are now (listed as *Before restore*; the last 3 are kept), then restores.
5. Everyone signs in again, with the accounts and passwords of that day.

**Removed keys stay removed.** An API key, sync key or passkey that someone removed after that day doesn't start working again. This counts for keys removed with TileMark 2.19.2 or newer, on this TileMark: after a restore on a new server, or of a key removed before, check the lists in **👤 Your account**.

Changed your mind? Restore the safety copy, and you're back where you were.

**A backup that isn't in the list**, for example one you downloaded from your cloud storage or from an old server: choose it under **Restore from a file** in the same card, press **Restore from file** and type `RESTORE`. An encrypted one opens with the password an admin had on the day of that backup, or the recovery key.

When an admin [resets TileMark](accounts-and-security.md#resetting-tilemark-admin), a copy is kept too, listed as **Before reset**. Set up the new installation, then restore that copy to bring every account back. An encrypted one opens with the password an admin had before the reset, or the recovery key.

A restore keeps how the installation connects to the outside: the [Home Assistant sensors](home-assistant-sensors.md) settings, the device in Home Assistant and the connected cloud storage stay as they are.

## A complete copy by hand

With the container **stopped**, copying the whole `data` folder is a complete backup too. Put it back (with the container stopped) to restore everything exactly as it was. This copy is not encrypted; keep it somewhere only you can reach.
