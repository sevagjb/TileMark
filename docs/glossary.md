# Glossary and rules

What the words in TileMark mean, the rules it always follows, and where each choice is kept. Use it to look something up, or to check that a new idea, a text or a translation fits the rest.

**On this page:** [Names](#names) · [Rules](#rules) · [Where each choice is kept](#where-each-choice-is-kept) · [Names in each language](#names-in-each-language) · [Names in the code](#names-in-the-code) · [Earlier names](#earlier-names)

What changed in each version is in the [changelog](../CHANGELOG.md); what is planned is in the [roadmap](../ROADMAP.md). What must be checked with every change is in [Working on TileMark](../CONTRIBUTING.md).

## Names

### Links and groups

| Name | Meaning |
| --- | --- |
| **Link** | One saved web address, with a title, a picture and, if you like, a note. |
| **Card** | How a link looks on the page. In the smallest size it is a line or a small tile. |
| **Picture** | The image on a card: the one the site publishes, the site's icon, or your **own picture**. Without any of these, a letter. |
| **Note** | Your own text on a card. Search finds it. |
| **Favourite** | A link with a ★. It comes first in its group and is listed in **Favourites**. |
| **Group** | A named, coloured place for links. A link is in one group, or in none. |
| **Main group** | A group that isn't inside another one. Only main groups can hold [subgroups](links-and-groups.md#subgroups), and only main groups can be shared. |
| **Subgroup** | A group inside a main group. Named on its own, it is written with both names: *Work › Docs*. |
| **Ungrouped** | The links that are in no group. |
| **Lists** | Views that TileMark fills by itself: Favourites, All links, Recently added, Recently opened, Broken links and Duplicates. Nothing is stored in them; each link stays in its own group. |
| **Duplicates** | Links that lead to the same page, even when the addresses look a little different. [How TileMark decides](import-export.md#duplicates). |
| **Broken link** | A link that the [link check](broken-links.md) couldn't reach twice in a row, or whose page no longer exists. |

### The screen

| Name | Meaning |
| --- | --- |
| **Layout** | How groups and links are arranged: **Side panel** (groups on the left, links beside them) or **Sections** (all groups on one page). |
| **Style** and **Mode** | The style is the set of colours: **Classic** or **Workshop**. The mode is light, dark or following your device. |
| **Tile size** | Extra small, Small, Medium or Large. A group can have a size of its own. |
| **Search window** | The window behind the magnifier, or the `/` key, that lists links while you type. Phones have a search field instead. |
| **Start screen** | What you see in the Side panel layout when no group is open. |
| **👤 Your account** | The panel for everyone: your sign-in, your own choices and your own links. |
| **⚙ Settings** | The panel for admins: the whole installation. |
| **Groups sheet** | On phones: the list of groups that slides up from the bottom. |

### People and sharing

| Name | Meaning |
| --- | --- |
| **Installation** | One running TileMark with everyone's accounts in it. |
| **Account** | One person's sign-in, with their own links, groups and choices. |
| **Admin** | An account that also manages the installation. There is always at least one. |
| **Owner** | The person whose group it is. The owner chooses who may see it, and who may change its links. |
| **View only** and **May change** | What someone may do in a group you share with them: only look and copy, or also add, change, move and delete links. |
| **Changes by others** | The list of what others did in a group you share, with **Restore** to undo it. Kept for 90 days. |
| **Shared with me** | Groups that other people share with you. You can look, open, copy and leave, put them in your own order, and change the links if the owner lets you. |
| **Copy to my links** | Makes a link of your own from a shared one. It stays when the sharing ends. |

### Getting links in and out

| Name | Meaning |
| --- | --- |
| **Browser extension** | The toolbar button for Edge, Chrome and Firefox. |
| **Browser button** | **Save to TileMark**, the button you drag to the favorites bar, for browsers without the extension. |
| **API key** | A key that lets one device or app add links and read your group names, and nothing else. |
| **Sync with another TileMark** | An account that shows the links of an account on another TileMark, and **follows** its changes: a **copy**, [view only](follow.md). The other way round, another TileMark or the **TileMark integration for Home Assistant** syncs from this account. |
| **Sync key** | The key with which another TileMark, or the TileMark integration for Home Assistant, may read one account, and nothing else. **With sensors**: made by an admin for the integration only, and also reads the sensors of the server. |
| **Main server** | The TileMark that a copy follows. |
| **Export** and **Import** | Readable files: a **TileMark file** (`.json`, everything) or a **bookmarks file** (`.html`, for browsers). |
| **Your own backup** | A file with your links and groups, made when you ask for it. Restoring it replaces your own links only. |
| **Daily backup** | A copy of the whole installation, every account included. Only admins can restore it. |
| **Cloud backup** | The daily backups, uploaded to the admin's own OneDrive or Google Drive as well. Always encrypted. |
| **Safety copy** | A backup of the installation that TileMark makes just before a restore or a reset. |

### Signing in

| Name | Meaning |
| --- | --- |
| **Setup code** | The code from the container log, needed once to make the first account. On Proxmox, `tilemark setup-code` shows it. The Home Assistant app doesn't use one. |
| **Two-factor sign-in** | A code from your phone after your password. |
| **Recovery codes** | Ten codes that each sign you in once, when your phone isn't at hand. |
| **Recovery key** | Something else: the key that opens encrypted **daily backups** when no admin password works. |
| **Passkey** | Signing in with your device's own unlock, without a password. |

## Rules

These hold everywhere in TileMark. A change that breaks one of them is a mistake, or a decision to write down here first.

### Your links are never lost quietly

- **Duplicates are never dropped silently.** An import lists them, and you decide. [Duplicates](import-export.md#when-you-import)
- **Deleting a group keeps its links.** A subgroup's links move up to its group; a main group's own links become ungrouped, and its subgroups become main groups. [Subgroups](links-and-groups.md#subgroups)
- **A restore is all or nothing.** A wrong password or a damaged file changes nothing. [Backups](backups.md#restoring-your-own-backup)
- **There is a way back.** Restoring the whole installation makes a safety copy first, and so does a reset, unless the admin chooses to delete every backup too.
- **Old cloud backups go only after a new one has arrived.** When uploading fails, nothing is removed. [Cloud backup](backups.md#cloud-backup-admin)
- **A bad connection doesn't break links.** When TileMark itself can't get online, it flags nothing. [Broken links](broken-links.md#when-tilemark-itself-cant-get-online)

### Private, unless you share

- **Everyone has their own links.** Nobody sees yours unless you share a group.
- **The admin is trusted.** There is no screen to browse someone's links, but an admin can set passwords and open the daily backups. TileMark says so openly. [What an admin can do](accounts-and-security.md#what-an-admin-can-do)
- **Usernames are private too.** Only admins see the list of accounts, unless an admin shows it to everyone.
- **Only encrypted backups go to the cloud**, to your own account, and TileMark sees only its own files there. [Cloud backup privacy](cloud-privacy.md)
- **Nothing goes to the maker of TileMark**, and Home Assistant never gets anyone's links, titles or notes: only counts, times and on/off states, and for [a copy](follow.md) the address of the main server and the names and addresses of its followers.

### Sharing

- **View only, unless you choose otherwise.** People you share with can look, open, copy and leave. With **May change** they can also add, change, move and delete links. They do see the notes. [Sharing a group](links-and-groups.md#sharing-a-group)
- **The group stays the owner's**, with every link in it, also the ones others added. Only the owner renames, shares or deletes it, or changes the order of its links.
- **What others change can be undone** by the owner, for 90 days. [Undo what others changed](links-and-groups.md#undo-what-others-changed)
- **Everyone's own order.** Putting the groups others share with you in another order changes it for you only.
- **Subgroups go with their group.** A subgroup can't be shared by itself, and a shared group can't be put inside another one.
- **TileMark asks first** when you put a group inside a shared one.
- **Favourites and Recently opened stay personal**, in a shared group too.
- **Stopping takes effect at once.** The group disappears for the other person; the copies they made are theirs.
- **The owner decides, never a file.** Your own backup doesn't say who a group was shared with. [Backups and shared groups](backups.md#backups-and-shared-groups)

### Sync with another TileMark

- **One way.** Changes are made on the main server only; the copy is view only. [Sync with another TileMark](follow.md)
- **Your own links are put aside**, never thrown away, when an account starts to follow. You choose whether they come back. The daily backups and the copy made before a reset hold them too.
- **A sync key only reads**, and only one account. Only one made by an admin for the Home Assistant integration also reads [the sensors of the server](follow.md#with-the-sensors-of-the-server-admin), and no other TileMark can follow with it. It goes to no other address than the one you typed, and into no backup.
- **A copy is not a backup:** what is deleted on the main server disappears from the copy too.

### Searching

- **One search, one result.** The search window and the cards on the page look in the same places: title, address, description, note and group name. The window only shows fewer and puts titles first. [Search](links-and-groups.md#search)

### Groups

- **One level deep.** A subgroup has no subgroups of its own.
- **A name is used once in each place:** once among the main groups, and once inside each group. Capital letters make no difference.
- **A subgroup follows its group's colour**, in its own shade, until you pick a colour for it.

### Safety

- **Every page needs signing in**, and nobody can sign up by themselves.
- **Only web addresses** (`http` and `https`) become links, whatever way they come in.
- **TileMark never visits its own machine**, and visits addresses inside your network only when an admin allows it. [Local addresses](accounts-and-security.md#local-addresses)
- **An API key can only add links and read group names.** It can't read, change or delete links.

## Where each choice is kept

| Kept | What |
| --- | --- |
| **With your account** (the same on every device) | Layout, style and mode, language, start screen, the default tile size, how links open, the group for new links, sort order per group, your own order of the groups shared with you, sets marked **These are different**, passkeys, two-factor sign-in, API keys, sync keys, and the TileMark this account follows |
| **On each device** | Tile size, tile size per group, Full width, Compact, which groups and sections are unfolded, and the group that was open last |
| **In the browser extension** | TileMark's address, its API key, the group used last, the group for right-click saves, and the extension's language |
| **For the whole installation** (admin) | The weekly link check, daily backups and their encryption, the list of accounts when sharing, local network addresses, the connections to cloud storage, and the Home Assistant sensors |

What is kept on a device is not on the server, so it isn't in any backup. The default tile size is the one you chose last on any device; a new device starts with it.

Your own backup holds links and groups, not these choices. The daily backup holds the choices kept with accounts and for the installation, except the MQTT password, the connections to cloud storage, the sync key of a copy and the list of signed-in devices.

## Names in each language

The names as they are in the interface, for whoever writes or translates a text. On a narrow screen the table scrolls sideways. How translating works: [Translating TileMark](translating.md).

| English | Nederlands | Deutsch | Français | Español | العربية |
| --- | --- | --- | --- | --- | --- |
| Group | Groep | Gruppe | Groupe | Grupo | المجموعة |
| New subgroup | Nieuwe subgroep | Neue Untergruppe | Nouveau sous-groupe | Nuevo subgrupo | مجموعة فرعية جديدة |
| Inside group | Binnen groep | In der Gruppe | Dans le groupe | Dentro del grupo | داخل المجموعة |
| Ungrouped | Zonder groep | Ohne Gruppe | Sans groupe | Sin grupo | بلا مجموعة |
| Favourites | Favorieten | Favoriten | Favoris | Favoritos | المفضلة |
| Note | Notitie | Notiz | Note | Nota | ملاحظة |
| Duplicates | Dubbele links | Duplikate | Doublons | Duplicados | التكرارات |
| Broken links | Kapotte links | Defekte Links | Liens cassés | Enlaces rotos | روابط معطّلة |
| Link check | Linkcontrole | Link-Prüfung | Vérification des liens | Comprobación de enlaces | فحص الروابط |
| Side panel | Zijpaneel | Seitenleiste | Panneau latéral | Panel lateral | لوحة جانبية |
| Sections | Secties | Abschnitte | Sections | Secciones | أقسام |
| Search | Zoeken | Suchen | Rechercher | Buscar | بحث |
| Start screen | Startscherm | Startbildschirm | Écran d'accueil | Pantalla de inicio | شاشة البدء |
| Tile size | Tegelgrootte | Kachelgröße | Taille des tuiles | Tamaño de los mosaicos | حجم البطاقات |
| Your account | Je account | Dein Konto | Votre compte | Tu cuenta | حسابك |
| Settings | Instellingen | Einstellungen | Paramètres | Ajustes | الإعدادات |
| Shared with me | Met mij gedeeld | Mit mir geteilt | Partagés avec moi | Compartidos conmigo | مشتركة معي |
| View only | Alleen bekijken | Nur ansehen | Lecture seule | Solo lectura | للعرض فقط |
| May change | Mag wijzigen | Darf ändern | Peut modifier | Puede modificar | يمكنه التعديل |
| Changes by others | Wijzigingen door anderen | Änderungen durch andere | Modifications par d'autres | Cambios de otras personas | تغييرات الآخرين |
| Copy to my links | Kopiëren naar mijn links | In meine Links kopieren | Copier dans mes liens | Copiar a mis enlaces | نسخ إلى روابطي |
| Backup and restore | Back-up en terugzetten | Sicherung und Wiederherstellung | Sauvegarde et restauration | Copia de seguridad y restauración | النسخ الاحتياطي والاستعادة |
| Connections | Verbindingen | Verbindungen | Connexions | Conexiones | الاتصالات |
| Recovery key | Herstelsleutel | Wiederherstellungsschlüssel | Clé de récupération | Clave de recuperación | مفتاح الاسترداد |
| Two-factor sign-in | Tweestapsaanmelding | Zwei-Faktor-Anmeldung | Connexion à deux facteurs | Inicio de sesión en dos pasos | تسجيل الدخول بخطوتين |
| Passkeys | Passkeys | Passkeys | Clés d'accès | Llaves de acceso | مفاتيح المرور |
| Sync with another TileMark | Synchroniseren met een andere TileMark | Mit einem anderen TileMark synchronisieren | Synchroniser avec un autre TileMark | Sincronizar con otro TileMark | المزامنة مع TileMark آخر |
| Sync key | Synchronisatiesleutel | Sync-Schlüssel | Clé de synchronisation | Clave de sincronización | مفتاح المزامنة |
| API keys | API-sleutels | API-Schlüssel | Clés API | Claves API | مفاتيح API |

## Names in the code

For anyone reading or changing the code. Database names are tables and columns; the others are values in the settings.

| Name | In the code |
| --- | --- |
| Group, subgroup | `groups`; a subgroup has its group's number in `parent_id` |
| A subgroup that follows its group's colour | an empty `color` |
| Favourite | `links.pinned` |
| Own picture | `links.custom_thumb` |
| Sharing | `group_shares`, with `can_edit` 1 for **May change** and `position` for the person's own order; a member's favourites and opened times on shared links are in `link_marks` |
| Changes by others | `share_changes` |
| Side panel, Sections | `layout`: `panel`, `sections` |
| Classic, Workshop | `style`: `classic`, `workshop` |
| Mode | `theme`: `system`, `light`, `dark` |
| Extra small to Large | `thumb`: `xs`, `s`, `m`, `l` |
| Signed-in devices | `sessions` |
| Choices kept with the account | `user_settings` |
| Choices for the installation | `settings` |
| Sync with another TileMark | `follow` in `user_settings`; `remote_id` says which link or group there it is |
| Sync key | a row in `api_keys` with `scope` `sync`; `status` 1 when it is for the Home Assistant integration, with the sensors |
| Connections to cloud storage | `cloud_onedrive` and `cloud_google` in `settings` |
| Home Assistant app | `HA_APP` (set by `TILEMARK_HA_APP`), and the folder `homeassistant-app` |

## Earlier names

Older release notes, posts and links may still use these.

| Earlier | Now | Since |
| --- | --- | --- |
| LinkBoard | **TileMark** | 2.0.0 |
| Home Assistant add-on | **Home Assistant app**. Since 2.19.1 also in web addresses, folders and the code; the old web address sends you on to the new one. Only a few addresses of Home Assistant itself still have the old name in them. | 2.4.4 |
| HACS, the store for the TileMark integration | **Home Assistant Marketplace** (**Settings → Marketplace**), part of Home Assistant itself since 2026.11 | 2.19.1 |
| Settings, one window for everyone | **👤 Your account** for yourself, **⚙ Settings** for admins | 2.8.0 |
| The API key, one per account | **API keys**, one per device or app. The old one is called **Default**. | 2.11.0 |
| Appearance: light or dark | **Style** and **Mode** | 2.12.0 |
| The search field in the top bar, on computers | The **magnifier** and the **search window** | 2.15.0 |

Firefox and Edge call browser extensions "add-ons" in their stores. In TileMark's own texts it is always the **browser extension**.
