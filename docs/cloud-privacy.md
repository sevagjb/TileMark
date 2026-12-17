# Cloud backup privacy

*Privacy policy of TileMark's cloud backup. Last updated: 17 December 2026.*

TileMark is a program you run on **your own server**. It can upload its backups to **your own** OneDrive or Google Drive, when an admin of that TileMark connects one. The developer of TileMark has no server in between, and receives nothing.

## What TileMark can access

| Service | Access | What that means |
| --- | --- | --- |
| **OneDrive** | Its own app folder (`Files.ReadWrite.AppFolder`) | Only the folder **Apps → TileMark**. |
| **Google Drive** | Files made with TileMark (`drive.file`) | Only the folder and files TileMark made itself. |

TileMark can't see your other files. It also learns the **email address** of the account you connect, to show you which one it is.

## What it does with it

- **Uploads** the daily backup of your TileMark. It is encrypted before it leaves your server; only an admin's password or the recovery key opens it.
- **Lists** its own backups, and **downloads** one when an admin restores it.
- **Deletes** its own backups when there are more than 30.

Nothing else, and at no other moment.

## What is stored, and where

On your own TileMark server only: the email address, the name of the folder, the time of the last upload, and the key with which Microsoft or Google recognises the connection. TileMark never sees your password. The key is left out of TileMark's backups.

## What it does not do

- Nothing is sent to the developer or to any third party. Your server talks directly to Microsoft or Google.
- No analytics, tracking or advertising, and no selling or sharing of data.
- No use for anything other than making and restoring your backups.

TileMark's use of information received from Google APIs follows the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

## Stopping

**⚙ Settings → Connections → Disconnect** deletes the key and the email address from your server. The backups stay in your cloud storage until you delete them. To withdraw the access itself, remove TileMark in your account at [Microsoft](https://account.live.com/consent/Manage) or [Google](https://myaccount.google.com/connections).

## Contact

Questions about this policy: open an issue in the [TileMark repository on GitHub](https://github.com/sevagjb/TileMark/issues).
