"""TileMark - a tiny self-hosted page for your links, with thumbnails and groups."""
import base64
import functools
import glob
import hmac
import html
import ipaddress
import hashlib
import struct
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import tempfile
import zipfile
import sys
import threading
import time
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urljoin, urlparse, urlsplit

import requests
import segno
import paho.mqtt.client as paho
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from bs4 import BeautifulSoup
from flask import Flask, Response, after_this_request, g, jsonify, redirect, request, send_from_directory, session
from itsdangerous import BadSignature, URLSafeSerializer
import webauthn
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash
from PIL import Image
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

DATA_DIR = os.environ.get("DATA_DIR", "/data")
THUMB_DIR = os.path.join(DATA_DIR, "thumbs")
DB_PATH = os.path.join(DATA_DIR, "tilemark.db")


def _cli_as_data_owner():
    """`docker exec tilemark python app.py reset-login` runs as root, while TileMark itself
    runs as the user who owns the data folder (see docker-entrypoint.sh). The command first
    becomes that user, so no database file it touches ends up owned by root."""
    if os.name != "posix" or os.getuid() != 0 or sys.argv[1:2] not in (["reset-login"], ["setup-code"]):
        return
    try:
        st = os.stat(DATA_DIR)
    except OSError:
        return
    if st.st_uid != 0:
        os.setgroups([])
        os.setgid(st.st_gid)
        os.setuid(st.st_uid)


_cli_as_data_owner()
os.makedirs(THUMB_DIR, exist_ok=True)
Image.MAX_IMAGE_PIXELS = 50_000_000  # refuse "decompression bomb" pictures early
# The picture formats websites actually use. Pillow can read dozens more (old, rare formats
# whose readers are seldom looked at); a fetched or uploaded file is only opened as one of these.
IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "ICO") + (("AVIF",) if "AVIF" in Image.registered_extensions().values() else ())

UA = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/130.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8",
    "Accept-Language": "en,nl;q=0.8,ar;q=0.6",
}
# Many sites (YouTube in the EU, Instagram, X, ...) answer a normal browser with a
# consent or login page, but give link-preview crawlers the real title and image.
BOT_UA = {
    "User-Agent": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Accept": "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8",
    "Accept-Language": "en",
}
OEMBED = [
    (re.compile(r"^https?://((www|m|music)\.)?youtube\.com/(watch|shorts/|live/|playlist)|^https?://youtu\.be/", re.I),
     "https://www.youtube.com/oembed"),
    (re.compile(r"^https?://(www\.)?vimeo\.com/", re.I), "https://vimeo.com/api/oembed.json"),
    (re.compile(r"^https?://(www\.|vm\.)?tiktok\.com/", re.I), "https://www.tiktok.com/oembed"),
]
COLORS = ["#4c8bf5", "#e5534b", "#e0a31b", "#3fa55a", "#d6589f", "#8e6ad8", "#2aa7b8", "#e8793a", "#7d8590"]
SCHEMA = 2  # 1 = TileMark 1.0 (one owner), 2 = several users
APP_VERSION = os.environ.get("TILEMARK_VERSION", "dev")  # set when the image is built

app = Flask(__name__, static_folder=None)
PAGES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pages")
# How much one request may send. Most need little (a picture for a card is at most 20 MB);
# an import and a backup to restore may be larger, and get their own limit below.
MB = 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = 25 * MB
UPLOAD_LIMITS = {"import_links": 100 * MB,  # a bookmarks file or a TileMark file with pictures
                 "api_restore": 500 * MB,   # a personal backup holds every thumbnail
                 "restore_backup_file": 500 * MB}
OLD_COOKIE = "tilemark"  # the sign-in cookie's name until 2.17


class _Sessions(SecureCookieSessionInterface):
    # A browser keeps cookies per address and ignores the port. So two TileMarks on one
    # machine (:8080 and :8081) shared one cookie name, and signing in on one signed you out
    # of the other. Now the name is different for every installation.
    def get_cookie_name(self, app):
        return f"{OLD_COOKIE}_{_install_mark()[:8]}"

    def open_session(self, app, request):
        s = super().open_session(app, request)
        if s is not None and not s and self.get_cookie_name(app) not in request.cookies and request.cookies.get(OLD_COOKIE):
            try:  # signed in before 2.17: carried over, so nobody has to sign in again
                data = self.get_signing_serializer(app).loads(request.cookies[OLD_COOKIE], max_age=int(app.permanent_session_lifetime.total_seconds()))
                s.update(data)
            except BadSignature:  # another TileMark's, or too old
                pass
        return s

    def get_cookie_secure(self, app):
        # https visitors get an https-only cookie, whether they reach the app directly
        # or through a reverse proxy (which reports the scheme in X-Forwarded-Proto).
        # A forged header only changes the forger's own cookie, so it needs no setting.
        return _over_https()


def _over_https():
    return request.is_secure or request.headers.get("X-Forwarded-Proto", "").split(",")[-1].strip() == "https"


app.session_interface = _Sessions()
pool = ThreadPoolExecutor(max_workers=int(os.environ.get("FETCH_WORKERS", "4")))


# ---------------------------------------------------------------- database
class _Connection(sqlite3.Connection):
    """Closes at the end of its "with db() as c:". By itself Python only commits there, and the
    files stay open until its next clean-up: with more than about a thousand of them open, the
    MQTT connection can't be used any more, and a container can run out of them."""
    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def db():
    con = sqlite3.connect(DB_PATH, timeout=30, factory=_Connection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db():
    with db() as c:
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        schema = c.execute("SELECT value FROM settings WHERE key='schema'").fetchone()
    if not (schema and int(schema["value"]) >= SCHEMA):
        _upgrade_v1()
        _migrate_v2()
    _migrate_subgroups()
    with db() as c:  # columns and tables added after 1.1.0 (plain additions, no rebuild)
        ucols = [r["name"] for r in c.execute("PRAGMA table_info(users)")]
        for col, ddl in (("ha_user", "TEXT NOT NULL DEFAULT ''"), ("totp_secret", "TEXT NOT NULL DEFAULT ''"),
                         ("totp_last", "INTEGER NOT NULL DEFAULT 0"), ("recovery", "TEXT NOT NULL DEFAULT ''"),
                         ("uk_pub", "TEXT NOT NULL DEFAULT ''"), ("uk_priv", "TEXT NOT NULL DEFAULT ''"),
                         ("pk_handle", "TEXT NOT NULL DEFAULT ''")):
            if col not in ucols:
                c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
        lcols = [r["name"] for r in c.execute("PRAGMA table_info(links)")]
        for col in ("ukey", "final_key"):
            if col not in lcols:
                c.execute(f"ALTER TABLE links ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE INDEX IF NOT EXISTS links_ukey ON links(user_id, ukey)")
        c.execute("CREATE INDEX IF NOT EXISTS links_final ON links(user_id, final_key)")
        # 2.17: in an account that is a copy of one on another TileMark, which link, group
        # and picture there each one is (0 and empty for everything that is one's own)
        if "remote_id" not in lcols:
            c.execute("ALTER TABLE links ADD COLUMN remote_id INTEGER NOT NULL DEFAULT 0")
            c.execute("ALTER TABLE links ADD COLUMN remote_thumb TEXT NOT NULL DEFAULT ''")
        if "remote_id" not in [x["name"] for x in c.execute("PRAGMA table_info(groups)")]:
            c.execute("ALTER TABLE groups ADD COLUMN remote_id INTEGER NOT NULL DEFAULT 0")
        c.execute("""CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at INTEGER NOT NULL,
            last_seen INTEGER NOT NULL,
            ua TEXT NOT NULL DEFAULT '',
            ip TEXT NOT NULL DEFAULT '')""")
        c.execute("""CREATE TABLE IF NOT EXISTS passkeys (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            public_key TEXT NOT NULL,
            sign_count INTEGER NOT NULL DEFAULT 0,
            rp_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            last_used INTEGER NOT NULL DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS bk_grants (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            uk_pub TEXT NOT NULL,
            sealed TEXT NOT NULL)""")
        # 2.9: shared groups. A group stays its owner's (and so do its links); this only
        # says who else may look at it. can_edit (used since 2.21) lets that person add, change,
        # move and delete its links too; position is the person's own order of such groups.
        c.execute("""CREATE TABLE IF NOT EXISTS group_shares (
            group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            can_edit INTEGER NOT NULL DEFAULT 0,
            position INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (group_id, user_id))""")
        c.execute("CREATE INDEX IF NOT EXISTS group_shares_user ON group_shares(user_id)")
        # Favourite and "recently opened" of someone a group is shared with, on the owner's
        # links: personal, so they never change what the owner (or anyone else) sees.
        c.execute("""CREATE TABLE IF NOT EXISTS link_marks (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            link_id INTEGER NOT NULL REFERENCES links(id) ON DELETE CASCADE,
            pinned INTEGER NOT NULL DEFAULT 0,
            opened_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, link_id))""")
        # 2.21: what people who may change a shared group did to its links, so that the owner
        # can undo it. before (JSON) holds what is needed for that: the values that were changed,
        # or the whole link when it was deleted. thumb is the picture it had: that file stays
        # as long as this row does (see _remove_thumb).
        c.execute("""CREATE TABLE IF NOT EXISTS share_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            by_name TEXT NOT NULL,
            at INTEGER NOT NULL,
            kind TEXT NOT NULL,
            link_id INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            before TEXT NOT NULL DEFAULT '{}',
            thumb TEXT NOT NULL DEFAULT '')""")
        c.execute("CREATE INDEX IF NOT EXISTS share_changes_group ON share_changes(group_id, at)")
        c.execute("CREATE INDEX IF NOT EXISTS share_changes_thumb ON share_changes(thumb)")
        # 2.11: several API keys per account (one per phone, Shortcut, browser), each with a
        # name, its own "last used" and its own Remove. Only a hash of each key is kept; the
        # prefix ("tm_Ab12…") is the start of the key, so it can be recognised in the list.
        c.execute("""CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            hash TEXT NOT NULL UNIQUE,
            prefix TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            last_used INTEGER NOT NULL DEFAULT 0)""")
        c.execute("CREATE INDEX IF NOT EXISTS api_keys_user ON api_keys(user_id)")
        # 2.17: a key is for adding links (''), or for reading the library ('sync'); never both
        kcols = [x["name"] for x in c.execute("PRAGMA table_info(api_keys)")]
        if "scope" not in kcols:
            c.execute("ALTER TABLE api_keys ADD COLUMN scope TEXT NOT NULL DEFAULT ''")
        if "last_ip" not in kcols:  # checked by itself: a test version of 2.17 had only the first
            c.execute("ALTER TABLE api_keys ADD COLUMN last_ip TEXT NOT NULL DEFAULT ''")  # where a follower asks from
        if "last_app" not in kcols:  # 2.18
            c.execute("ALTER TABLE api_keys ADD COLUMN last_app TEXT NOT NULL DEFAULT ''")  # and what it says it is
        if "status" not in kcols:  # 2.19: 1 = made for the Home Assistant integration, also reads the server's status
            c.execute("ALTER TABLE api_keys ADD COLUMN status INTEGER NOT NULL DEFAULT 0")
        if "every" not in kcols:  # 2.19.2: how often the one that uses a sync key asks, in seconds, when it says so
            c.execute("ALTER TABLE api_keys ADD COLUMN every INTEGER NOT NULL DEFAULT 0")
        # 2.19.2: keys and passkeys someone removed (only a hash), so that restoring an older
        # backup doesn't make them work again
        c.execute("CREATE TABLE IF NOT EXISTS removed_keys (hash TEXT PRIMARY KEY, removed_at INTEGER NOT NULL)")
        # The one key of 2.10 and earlier (also in an older backup that was just restored)
        # becomes the account's first key, so Shortcuts and the extension keep working.
        for r in c.execute("SELECT id, api_key_hash FROM users WHERE api_key_hash != ''").fetchall():
            c.execute("INSERT OR IGNORE INTO api_keys (user_id, name, hash, created_at) VALUES (?,?,?,?)",
                      (r["id"], OLD_KEY_NAME, r["api_key_hash"], int(time.time())))
            c.execute("UPDATE users SET api_key_hash='' WHERE id=?", (r["id"],))
        for r in c.execute("SELECT id, url FROM links WHERE ukey = ''").fetchall():  # links saved before 2.1
            c.execute("UPDATE links SET ukey=? WHERE id=?", (url_key(r["url"]), r["id"]))


def _upgrade_v1():
    """The 1.0 tables and every column 1.0 added over time (a no-op on a current 1.0 database)."""
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            color TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            thumb TEXT NOT NULL DEFAULT '',
            thumb_kind TEXT NOT NULL DEFAULT '',
            group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            custom_title INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        """)
        cols = [r["name"] for r in c.execute("PRAGMA table_info(groups)")]
        if "position" not in cols:
            c.execute("ALTER TABLE groups ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
            c.execute("UPDATE groups SET position = id")
        if "position" not in [r["name"] for r in c.execute("PRAGMA table_info(links)")]:
            c.execute("ALTER TABLE links ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
            c.execute("UPDATE links SET position = -id")  # keeps the old look: newest first
        have = [r["name"] for r in c.execute("PRAGMA table_info(links)")]
        for col, ddl in (("pinned", "INTEGER NOT NULL DEFAULT 0"), ("note", "TEXT NOT NULL DEFAULT ''"),
                         ("opened_at", "INTEGER NOT NULL DEFAULT 0"), ("custom_thumb", "INTEGER NOT NULL DEFAULT 0"),
                         ("broken", "INTEGER NOT NULL DEFAULT 0"), ("checked_at", "INTEGER NOT NULL DEFAULT 0")):
            if col not in have:
                c.execute(f"ALTER TABLE links ADD COLUMN {col} {ddl}")


LINK_COLS = ("id", "url", "title", "description", "thumb", "thumb_kind", "group_id", "status", "custom_title",
             "created_at", "position", "pinned", "note", "opened_at", "custom_thumb", "broken", "checked_at")
LEGACY_KEYS = ("auth_user", "auth_hash", "auth_ver", "api_key_hash")


def _migrate_v2():
    """Give links and groups an owner. SQLite cannot change a UNIQUE constraint in
    place, so both tables are rebuilt, inside one transaction: a failure leaves the
    1.0 database exactly as it was. The 1.0 login (if any) becomes the first admin
    and owns everything; without one, the rows wait for the first account."""
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = OFF")  # only effective outside a transaction
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT value FROM settings WHERE key='schema'").fetchone()
        if row and int(row["value"]) >= SCHEMA:  # another process got here first
            con.execute("ROLLBACK")
            return
        for stmt in (
            """CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                pw_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                ver TEXT NOT NULL,
                api_key_hash TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (user_id, key))""",
            """CREATE TABLE groups_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL COLLATE NOCASE,
                color TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                UNIQUE (user_id, name))""",
            """CREATE TABLE links_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                thumb TEXT NOT NULL DEFAULT '',
                thumb_kind TEXT NOT NULL DEFAULT '',
                group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                custom_title INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                pinned INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                opened_at INTEGER NOT NULL DEFAULT 0,
                custom_thumb INTEGER NOT NULL DEFAULT 0,
                broken INTEGER NOT NULL DEFAULT 0,
                checked_at INTEGER NOT NULL DEFAULT 0,
                UNIQUE (user_id, url))""",
        ):
            con.execute(stmt)
        legacy = {r["key"]: r["value"] for r in
                  con.execute(f"SELECT key, value FROM settings WHERE key IN ({','.join('?' * len(LEGACY_KEYS))})", LEGACY_KEYS)}
        owner = None
        if legacy.get("auth_hash"):
            owner = con.execute(
                "INSERT INTO users (username, pw_hash, is_admin, ver, api_key_hash, created_at) VALUES (?,?,1,?,?,?)",
                ((legacy.get("auth_user") or "admin")[:60], legacy["auth_hash"], secrets.token_hex(16),
                 legacy.get("api_key_hash", ""), int(time.time()))).lastrowid
        con.execute("INSERT INTO groups_v2 (id, user_id, name, color, position) "
                    "SELECT id, ?, name, color, position FROM groups", (owner,))
        cols = ",".join(LINK_COLS)
        con.execute(f"INSERT INTO links_v2 (user_id, {cols}) SELECT ?, {cols} FROM links", (owner,))
        for stmt in ("DROP TABLE links", "DROP TABLE groups",
                     "ALTER TABLE groups_v2 RENAME TO groups", "ALTER TABLE links_v2 RENAME TO links",
                     "CREATE INDEX IF NOT EXISTS links_user ON links(user_id, position)",
                     "CREATE INDEX IF NOT EXISTS groups_user ON groups(user_id, position)"):
            con.execute(stmt)
        con.execute(f"DELETE FROM settings WHERE key IN ({','.join('?' * len(LEGACY_KEYS))})", LEGACY_KEYS)
        con.execute("INSERT INTO settings (key, value) VALUES ('schema', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA),))
        bad = con.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"database check failed after upgrade: {[tuple(b) for b in bad][:5]}")
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _migrate_subgroups():
    """2.14: a group can lie inside another one (parent_id, one level deep), and its name
    only has to be unique within that group. The old table had UNIQUE (user_id, name),
    which SQLite cannot change in place, so the table is rebuilt in one transaction: a
    failure leaves the database exactly as it was. Group ids stay the same."""
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = OFF")  # only effective outside a transaction
    try:
        con.execute("BEGIN IMMEDIATE")
        if "parent_id" in [r["name"] for r in con.execute("PRAGMA table_info(groups)")]:
            con.execute("ROLLBACK")
            return
        last = con.execute("SELECT seq FROM sqlite_sequence WHERE name='groups'").fetchone()
        con.execute("""CREATE TABLE groups_v3 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            parent_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
            name TEXT NOT NULL COLLATE NOCASE,
            color TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0)""")
        con.execute("INSERT INTO groups_v3 (id, user_id, name, color, position) "
                    "SELECT id, user_id, name, color, position FROM groups")
        con.execute("DROP TABLE groups")
        con.execute("ALTER TABLE groups_v3 RENAME TO groups")
        if last:  # a deleted group's number is never used again
            con.execute("DELETE FROM sqlite_sequence WHERE name='groups'")
            con.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('groups', ?)", (last["seq"],))
        con.execute("CREATE INDEX IF NOT EXISTS groups_user ON groups(user_id, position)")
        con.execute("CREATE INDEX IF NOT EXISTS groups_parent ON groups(parent_id)")
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS groups_name ON groups(user_id, COALESCE(parent_id, 0), name)")
        bad = con.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"database check failed after upgrade: {[tuple(b) for b in bad][:5]}")
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _is_local(hostish):
    """Bare LAN addresses (192.168.x.x, localhost, nas.local) default to http."""
    h = re.split(r"[/:?#]", hostish, maxsplit=1)[0].lower()
    try:
        return not ipaddress.ip_address(h).is_global
    except ValueError:
        return "." not in h or h.endswith((".local", ".lan", ".home", ".internal", ".home.arpa"))


def normalize_url(raw):
    raw = (raw or "").strip()
    if not raw or re.search(r"\s", raw):
        return None
    if "://" not in raw:
        if re.match(r"^(javascript|data|mailto|file|about|tel|chrome|edge|blob|vbscript):", raw, re.I):
            return None
        raw = ("http://" if _is_local(raw) else "https://") + raw
    try:
        p = urlparse(raw)
        p.port  # raises on a malformed port
    except ValueError:
        return None
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        return None
    if p.path == "/" and not p.query and not p.fragment:
        raw = raw.rstrip("/")
    return clean_url(raw)


# Tracking parameters say who shared a link or which campaign it came from; they do
# not change the page. They are removed when a link is saved, so the same page saved
# twice (once from a newsletter, once from a friend) is recognised as one.
TRACKING = re.compile(r"^(utm_[\w.-]*|fbclid|gclid|gclsrc|dclid|gbraid|wbraid|msclkid|yclid|twclid|ttclid|li_fat_id|"
                      r"mc_cid|mc_eid|_hsenc|_hsmi|mkt_tok|igshid|igsh|ref_src|ref_url|vero_id|oly_anon_id|"
                      r"oly_enc_id|wt\.mc_id|_ga|_gl)$", re.I)
# Only meaningful as tracking on these sites ("si" is a real parameter elsewhere).
SITE_TRACKING = {"youtube.com": ("si", "feature", "pp"), "youtu.be": ("si", "feature"), "spotify.com": ("si", "context"),
                 "instagram.com": ("igsh",), "x.com": ("s", "t"), "twitter.com": ("s", "t")}


def _host_of(p):
    h = (p.hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _tracking(name, host):
    name = unquote(name).strip()
    if TRACKING.match(name):
        return True
    return any((host == site or host.endswith("." + site)) and name.lower() in names for site, names in SITE_TRACKING.items())


def _query_parts(query, host):
    """The query split into its original pieces, without tracking parameters (encoding untouched)."""
    return [part for part in query.split("&") if part and not _tracking(part.split("=", 1)[0], host)]


def clean_url(url):
    p = urlsplit(url)
    if not p.query:
        return url
    parts = _query_parts(p.query, _host_of(p))
    if len(parts) == len([x for x in p.query.split("&") if x]):
        return url
    return p._replace(query="&".join(parts)).geturl()


def url_key(url):
    """What two addresses must share to count as the same page: the scheme, a leading
    "www.", the default port, a trailing slash, tracking parameters and the order of
    the parameters do not matter, and YouTube's short forms are the same video."""
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        return url
    host = _host_of(p)
    path, query, frag = p.path.rstrip("/"), p.query, p.fragment
    if host in ("m.youtube.com", "music.youtube.com"):
        host = "youtube.com"
    if host == "youtu.be" and path.strip("/"):
        host, query, path = "youtube.com", "v=" + path.strip("/").split("/")[0], "/watch"
    elif host == "youtube.com":
        m = re.match(r"^/(shorts|live|embed)/([\w-]+)", path)
        if m:
            query, path = "v=" + m.group(2), "/watch"
        if path == "/watch":  # a video is its v= parameter; a start time is still the same video
            query = "&".join(x for x in query.split("&") if x.split("=", 1)[0] in ("v", "list"))
    parts = sorted(_query_parts(query, host))
    port_part = f":{port}" if port and port not in (80, 443) else ""
    key = host + port_part + path + ("?" + "&".join(parts) if parts else "")
    if frag.startswith(("/", "!")):  # page routes in single-page apps; other #anchors are the same page
        key += "#" + frag
    return key


def own_group(c, uid, gid):
    """The group id if it exists and belongs to this user, else None."""
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        return None
    return gid if c.execute("SELECT 1 FROM groups WHERE id=? AND user_id=?", (gid, uid)).fetchone() else None


# Subgroups (2.14). A group can lie inside another group, one level deep: a group with
# parent_id set is a subgroup, and only a group without one can be a parent. A subgroup
# with an empty colour follows its group (the page draws it in a shade of that colour).
# PATH_SEP joins the two names wherever a group is named in one line of text.
PATH_SEP = " \u203a "
GROUP_PATH = f"(COALESCE(p.name || '{PATH_SEP}', '') || g.name)"  # g = groups, p = its parent (LEFT JOIN)


def main_group(c, uid, gid):
    """The group id if it is this user's own group and not a subgroup, else None."""
    gid = own_group(c, uid, gid)
    if gid is None or c.execute("SELECT parent_id FROM groups WHERE id=?", (gid,)).fetchone()["parent_id"]:
        return None
    return gid


def find_group(c, uid, name, parent=None):
    """The id of this user's group with that name, among the main groups or inside one group."""
    row = c.execute("SELECT id FROM groups WHERE user_id=? AND COALESCE(parent_id, 0)=? AND name=?",
                    (uid, parent or 0, (name or "").strip()[:60])).fetchone()
    return row["id"] if row else None


def free_group_name(c, uid, name, skip=0):
    """The name, or "name 2", "name 3"… when a main group already has it."""
    new, n = name, 1
    while c.execute("SELECT 1 FROM groups WHERE user_id=? AND parent_id IS NULL AND name=? AND id != ?",
                    (uid, new, skip)).fetchone():
        n += 1
        new = f"{name[:56]} {n}"
    return new


# Shared groups (2.9). Changing a group itself always goes through own_group, which only
# ever matches the user's own rows. Someone a group is shared with can look, open, copy,
# mark a favourite for themselves, put it in their own order and leave. With "may change"
# (can_edit, 2.21) they can also add, change, move and delete the links in it: those stay
# the owner's, and every such change is written down for the owner (note_change). The
# functions below are the only ways a user reaches another user's links.
# Only a main group is ever shared; its subgroups go with it, so every lookup goes from
# a link's group to the group it lies in (SHARE_OF) and never needs a share of its own.
SHARE_OF = "JOIN group_shares s ON s.group_id = COALESCE(g.parent_id, g.id) "
SHARED_LINK_COLS = ("id", "url", "title", "description", "thumb", "thumb_kind", "group_id", "status",
                    "created_at", "position", "note", "broken", "checked_at", "ukey", "final_key")


def shared_link(c, uid, link_id):
    """The link if it lies in a group shared with this user, else None."""
    return c.execute("SELECT l.* FROM links l JOIN groups g ON g.id = l.group_id AND g.user_id = l.user_id " + SHARE_OF +
                     "WHERE l.id=? AND s.user_id=? AND l.user_id != ?", (link_id, uid, uid)).fetchone()


def visible_link(c, uid, link_id):
    """The user's own link, or one in a group shared with them (to read or copy)."""
    return (c.execute("SELECT * FROM links WHERE id=? AND user_id=?", (link_id, uid)).fetchone()
            or shared_link(c, uid, link_id))


def shared_with_me(c, uid):
    """(groups, links) shared with this user, with their own favourites and opened times."""
    groups = [dict(r) for r in c.execute(
        "SELECT g.id, g.parent_id, g.name, g.color, u.username AS owner, s.position AS share_position, s.can_edit, s.created_at AS shared_at "
        "FROM groups g " + SHARE_OF + "JOIN users u ON u.id = g.user_id LEFT JOIN groups p ON p.id = g.parent_id "
        "WHERE s.user_id=? AND g.user_id != ? ORDER BY s.position, COALESCE(p.name, g.name) COLLATE NOCASE, s.group_id, "
        "g.parent_id IS NOT NULL, g.position, g.id", (uid, uid))]
    cols = ", ".join("l." + k for k in SHARED_LINK_COLS)
    links = [dict(r) | {"shared": 1} for r in c.execute(
        f"SELECT {cols}, COALESCE(m.pinned, 0) AS pinned, COALESCE(m.opened_at, 0) AS opened_at "
        "FROM links l JOIN groups g ON g.id = l.group_id AND g.user_id = l.user_id " + SHARE_OF + "AND s.user_id = ? AND g.user_id != ? "
        "LEFT JOIN link_marks m ON m.link_id = l.id AND m.user_id = ? "
        "ORDER BY l.position, l.id DESC", (uid, uid, uid))]
    return groups, links


def edit_group(c, uid, gid):
    """(id, owner_id, share_id) of a group someone shared with this user and lets them change,
    else None. share_id is the main group, the one that is shared."""
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        return None
    return c.execute("SELECT g.id, g.user_id AS owner_id, s.group_id AS share_id FROM groups g " + SHARE_OF +
                     "WHERE g.id=? AND s.user_id=? AND s.can_edit=1 AND g.user_id != ?", (gid, uid, uid)).fetchone()


def edit_link(c, uid, link_id):
    """(link, None) for the user's own link, (link, its group as in edit_group) for a link in
    a group they may change, and (None, None) for any other."""
    row = c.execute("SELECT * FROM links WHERE id=?", (link_id,)).fetchone()
    if row and row["user_id"] == uid:
        return row, None
    share = edit_group(c, uid, row["group_id"]) if row else None
    return (row, share) if share and share["owner_id"] == row["user_id"] else (None, None)


# How long the owner can undo what others did in a shared group
KEEP_CHANGES = 90 * 24 * 3600


def note_change(c, share, kind, link, before=None, pictures=False):
    """Write down what the signed-in user did to a link in someone else's group. kind: add,
    edit, move or delete; before: what to put back; pictures: it needs the link's picture."""
    c.execute("INSERT INTO share_changes (owner_id, group_id, by_id, by_name, at, kind, link_id, title, before, thumb) "
              "VALUES (?,?,?,?,?,?,?,?,?,?)",
              (share["owner_id"], share["share_id"], me(), g.user["username"], int(time.time()), kind, link["id"],
               link["title"] or link["url"], json.dumps(before or {}), link["thumb"] if pictures else ""))


def change_thumbs(c, where, args):
    """The pictures that are kept for these changes only, to remove once the changes are gone."""
    return [r["thumb"] for r in c.execute(
        f"SELECT DISTINCT thumb FROM share_changes WHERE {where} AND thumb != '' "
        "AND NOT EXISTS (SELECT 1 FROM links l WHERE l.thumb = share_changes.thumb)", args)]


def forget_old_changes(now=None):
    old = ("at < ?", (int(now or time.time()) - KEEP_CHANGES,))
    with db() as c:
        thumbs = change_thumbs(c, *old)
        c.execute(f"DELETE FROM share_changes WHERE {old[0]}", old[1])
    for name in thumbs:
        _remove_thumb(name)


def end_share(c, gid, uid):
    """Stop sharing group gid (and its subgroups) with user uid, and drop that user's marks on its links."""
    c.execute("DELETE FROM link_marks WHERE user_id=? AND link_id IN (SELECT l.id FROM links l JOIN groups g ON g.id = l.group_id "
              "WHERE g.id=? OR g.parent_id=?)", (uid, gid, gid))
    return c.execute("DELETE FROM group_shares WHERE group_id=? AND user_id=?", (gid, uid)).rowcount


def get_or_create_group(c, uid, name, parent=None):
    """A main group by name, or with parent a subgroup of that group; made if it is new."""
    name = (name or "").strip()[:60]
    if not name:
        return None
    gid = find_group(c, uid, name, parent)
    if gid:
        return gid
    n = c.execute("SELECT COUNT(*) FROM groups WHERE user_id=? AND parent_id IS NULL", (uid,)).fetchone()[0]
    last = c.execute("SELECT COALESCE(MAX(position), 0) FROM groups WHERE user_id=?", (uid,)).fetchone()[0]
    return c.execute("INSERT INTO groups (user_id, parent_id, name, color, position) VALUES (?, ?, ?, ?, ?)",
                     (uid, parent, name, "" if parent else COLORS[n % len(COLORS)], last + 1)).lastrowid


def group_by_text(c, uid, text):
    """The group meant by a name from a Shortcut, a script or the extension: a main group
    with that name, "Group \u203a Subgroup", or a subgroup with that name (so a Shortcut keeps
    working when its group moves into another one). Made if there is none."""
    text = (text or "").strip()
    gid = find_group(c, uid, text)
    if gid:
        return gid
    parent, sep, name = text.partition(PATH_SEP.strip())
    if sep and parent.strip() and name.strip():
        return get_or_create_group(c, uid, name, get_or_create_group(c, uid, parent))
    row = c.execute("SELECT id FROM groups WHERE user_id=? AND name=? ORDER BY position, id", (uid, text[:60])).fetchone()
    return row["id"] if row else get_or_create_group(c, uid, text)


def add_link(c, uid, url, group_id=None, title="", top=True):
    """Insert a link, first in the list (or last, for imports, so a file keeps its
    order). Returns the new id, or None if this user already has it."""
    title = (title or "").strip()[:300]
    # two lookups: together in one, SQLite reads every link instead of the ends of the index
    lo, hi = (c.execute(f"SELECT COALESCE({end}(position), 0) FROM links WHERE user_id=?", (uid,)).fetchone()[0]
              for end in ("MIN", "MAX"))
    try:
        return c.execute(
            "INSERT INTO links (user_id, url, title, group_id, custom_title, created_at, position, ukey) VALUES (?,?,?,?,?,?,?,?)",
            (uid, url, title, group_id, 0, int(time.time()), lo - 1 if top else hi + 1, url_key(url))).lastrowid
    except sqlite3.IntegrityError:
        return None


def find_duplicate(c, uid, key, exclude_id=0):
    """A link of this user that is the same page (same key, or one that ended up there after redirects)."""
    return c.execute(f"SELECT l.id, l.url, l.title, {GROUP_PATH} AS group_name FROM links l "
                     "LEFT JOIN groups g ON g.id = l.group_id LEFT JOIN groups p ON p.id = g.parent_id "
                     # two searches: with an "or" SQLite reads every link of the user instead of the indexes
                     "WHERE l.id IN (SELECT id FROM links WHERE user_id=? AND ukey=? UNION ALL "
                     "SELECT id FROM links WHERE user_id=? AND final_key=?) AND l.id != ? ORDER BY l.id LIMIT 1",
                     (uid, key, uid, key, exclude_id)).fetchone()


def _dup_info(row):
    return {"id": row["id"], "url": row["url"], "title": row["title"], "group": row["group_name"] or ""}


# ------------------------------------------------------- safe outgoing fetch
# Every request the server makes on behalf of a link (page, picture, link check)
# goes through safe_get. Links and their og:image addresses come from pages anyone
# can write, so without this a page could point TileMark at http://homeassistant
# .local:8123/... or a cloud metadata address and have the answer stored as a
# thumbnail. Rules:
#  - loopback, link-local (incl. 169.254.169.254), multicast and reserved
#    addresses are never fetched;
#  - private LAN addresses only when the admin turns on "fetch_private";
#  - redirects are followed one hop at a time and every hop is checked again;
#  - the address actually connected to is checked as well, so a name that
#    resolves differently a second time (DNS rebinding) is caught too.
class Blocked(Exception):
    """The address is not one TileMark is allowed to fetch."""


_guard = threading.local()
_NET0 = ipaddress.ip_network("0.0.0.0/8")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(a):
    """The IPv4 address inside an IPv6 one that only stands for it: ::ffff:a.b.c.d (mapped),
    64:ff9b::a.b.c.d (NAT64, RFC 6052) and 2002:aabb:ccdd:: (6to4). Such an address is
    judged by the IPv4 address it leads to, so 64:ff9b::127.0.0.1 counts as loopback and
    2002:a9fe:a9fe:: as the cloud metadata address, while on an IPv6-only network with
    NAT64 an ordinary site (64:ff9b::93.184.215.14) is public, as it really is."""
    if a.version != 6:
        return a
    if a.ipv4_mapped:
        return a.ipv4_mapped
    if a in _NAT64:
        return ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)
    if a.sixtofour:
        return a.sixtofour
    return a


def _addr_allowed(addr, allow_private):
    try:
        a = ipaddress.ip_address(str(addr).split("%")[0])
    except ValueError:
        return False
    a = _embedded_ipv4(a)
    if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
        return False
    if a.version == 4 and a in _NET0:
        return False
    return a.is_global or bool(allow_private)


def _host_allowed(host, port, allow_private):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise requests.ConnectionError(f"Cannot find {host}")
    return bool(infos) and all(_addr_allowed(i[4][0], allow_private) for i in infos)


class _PeerCheck:
    def _new_conn(self):
        sock = super()._new_conn()
        try:
            peer = sock.getpeername()[0]
        except OSError:
            peer = ""
        if not _addr_allowed(peer, getattr(_guard, "allow_private", False)):
            sock.close()
            raise Blocked(f"Connecting to {peer} is not allowed")
        return sock


class _GuardHTTPConnection(_PeerCheck, HTTPConnection):
    pass


class _GuardHTTPSConnection(_PeerCheck, HTTPSConnection):
    pass


class _GuardHTTPPool(HTTPConnectionPool):
    ConnectionCls = _GuardHTTPConnection


class _GuardHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _GuardHTTPSConnection


class _GuardAdapter(HTTPAdapter):
    """Direct connections get the peer check. (Through a configured HTTP proxy the
    peer is the proxy itself; there the per-hop name check still applies.)"""
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _GuardHTTPPool, "https": _GuardHTTPSPool}


# Google/YouTube show EU visitors a "Before you continue" consent page instead of
# the real one. This cookie is what the "Reject all" button sets (no tracking).
CONSENT_HOSTS = ("youtube.com", "youtu.be", "google.com")
CONSENT_COOKIES = {"SOCS": "CAI", "CONSENT": "YES+cb"}
MAX_REDIRECTS = 5


def fetch_private():
    return get_setting("fetch_private", "off") == "on"


def share_list_for(user):
    """May this user pick from the list of accounts when sharing a group? Admins always
    (they see every account under People anyway); everyone else only when an admin has
    turned on "share_list" - off by default, so usernames stay private."""
    return bool(user and (user["is_admin"] or get_setting("share_list", "off") == "on"))


def safe_get(url, headers=UA, timeout=12, params=None):
    """Like requests.get(url, stream=True), with the rules above. The caller closes
    the response. Raises Blocked for a refused address."""
    allow = fetch_private()
    _guard.allow_private = allow
    s = requests.Session()
    s.mount("http://", _GuardAdapter())
    s.mount("https://", _GuardAdapter())
    for _ in range(MAX_REDIRECTS + 1):
        p = urlparse(url)
        try:
            port = p.port or (443 if p.scheme == "https" else 80)
        except ValueError:
            raise Blocked("Not a valid address")
        if p.scheme not in ("http", "https") or not p.hostname:
            raise Blocked("Not a web address")
        if not _host_allowed(p.hostname, port, allow):
            raise Blocked(f"{p.hostname} is a local or reserved address")
        host = p.hostname.lower()
        r = s.get(url, headers=headers, params=params, timeout=timeout, stream=True, allow_redirects=False,
                  cookies=CONSENT_COOKIES if host.endswith(CONSENT_HOSTS) else None)
        params = None
        if r.is_redirect:
            url = urljoin(r.url, r.headers["Location"])
            r.close()
            continue
        return r
    raise requests.TooManyRedirects("Too many redirects")


# ------------------------------------------------------- metadata fetching
def _download(url, limit, headers=UA):
    r = safe_get(url, headers)
    try:
        r.raise_for_status()
        if (urlparse(r.url).hostname or "").lower().startswith("consent."):
            raise RuntimeError("consent wall")
        data = r.raw.read(limit + 1, decode_content=True)
        return data[:limit], r.headers.get("Content-Type", "").lower(), r.url
    finally:
        r.close()


def _save_thumb(link_id, data, kind):
    """Store image bytes as a small thumbnail. Returns the file name or None."""
    try:
        img = Image.open(io.BytesIO(data), formats=IMAGE_FORMATS)
        img.load()
    except Exception:
        return None
    name = f"{link_id}-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
    if kind == "image":
        if img.width < 80 or img.height < 60:
            return None
        img = img.convert("RGB")
        img.thumbnail((640, 640))
        name += ".webp"
        img.save(os.path.join(THUMB_DIR, name), "WEBP", quality=80)
    else:
        img = img.convert("RGBA")
        img.thumbnail((128, 128))
        name += ".png"
        img.save(os.path.join(THUMB_DIR, name), "PNG")
    return name


def _meta(soup, *keys):
    for key in keys:
        for attr in ("property", "name"):
            tag = soup.find("meta", attrs={attr: re.compile(f"^{re.escape(key)}$", re.I)})
            if tag and tag.get("content", "").strip():
                return tag["content"].strip()
    return ""


def _oembed(url):
    """Title and thumbnail from the site's official embed API, where one exists."""
    for rx, endpoint in OEMBED:
        if rx.search(url):
            try:
                r = safe_get(endpoint, UA, timeout=10, params={"url": url, "format": "json"})
                try:
                    r.raise_for_status()
                    d = json.loads(r.raw.read(1_000_000, decode_content=True))
                finally:
                    r.close()
                return (d.get("title") or "").strip(), (d.get("thumbnail_url") or "").strip()
            except Exception:
                return "", ""
    return "", ""


# Bot-protection and consent screens ("Just a moment...", "Security Check") answer
# with their own title instead of the page's. Saving that would replace a real
# title with a meaningless one, so such pages count as "no information": the
# previous title is kept, or the site name is used.
WALL_TITLE = re.compile(
    r"^\s*(just a moment|one moment,? please|please wait|attention required|security check|"
    r"checking (your|if the site connection is secure|your browser)|verify(ing)? you are (a )?human|"
    r"are you a (robot|human)|access denied|ddos[- ]guard|bot verification|human verification|"
    r"captcha|redirecting|request blocked|before you continue|too many requests)\b[\s.!…|:-]*"
    r"(\|\s*cloudflare)?[\s.!…]*$", re.I)


def is_wall_title(title):
    return bool(title) and bool(WALL_TITLE.match(title))


def _scrape(url, headers):
    data, ctype, final = _download(url, 2_000_000, headers)
    out = {"title": "", "desc": "", "images": [], "icons": [], "final": final}
    if ctype.startswith("image/"):
        out["images"].append(final)
        return out
    soup = BeautifulSoup(data, "html.parser")
    out["title"] = _meta(soup, "og:title", "twitter:title") or (soup.title.get_text(strip=True) if soup.title else "")
    out["desc"] = _meta(soup, "og:description", "twitter:description", "description")
    for key in ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src"):
        v = _meta(soup, key)
        if v:
            out["images"].append(urljoin(final, v))
    for tag in soup.find_all("link", href=True):
        rel = " ".join(tag.get("rel") or []).lower()
        if "apple-touch-icon" in rel:
            out["icons"].insert(0, urljoin(final, tag["href"]))
        elif "icon" in rel:
            out["icons"].append(urljoin(final, tag["href"]))
    if is_wall_title(out["title"]):  # the wall's own picture and text say nothing about the page
        out.update(title="", desc="", images=[])
    return out


def fetch_meta(link_id):
    with db() as c:
        row = c.execute("SELECT * FROM links WHERE id = ?", (link_id,)).fetchone()
    if not row:
        return
    url = row["url"]
    info = None
    for headers in (UA, BOT_UA):  # second try only when the first gave no picture
        try:
            cur = _scrape(url, headers)
        except Blocked:
            break  # a local address: the second try would be refused the same way
        except Exception:
            continue
        if info is None or cur["images"]:
            if info and not cur["icons"]:
                cur["icons"] = info["icons"]
            info = cur
        if info["images"]:
            break
    o_title, o_image = _oembed(url)
    status = "ok" if (info or o_title or o_image) else "error"
    info = info or {"title": "", "desc": "", "images": [], "icons": [], "final": url}
    title, desc = o_title or info["title"], info["desc"]
    images = ([o_image] if o_image else []) + info["images"]
    icons = info["icons"] + [urljoin(info["final"], "/favicon.ico")]

    thumb, kind = None, ""
    own = row["custom_thumb"]  # the user's own picture is never replaced by a fetched one
    for candidates, k in (() if own else ((images, "image"), (icons, "icon"))):
        for u in dict.fromkeys(candidates):
            try:
                img_data, _, _ = _download(u, 8_000_000)
            except Exception:
                continue
            thumb = _save_thumb(link_id, img_data, k)
            if thumb:
                kind = k
                break
        if thumb:
            break

    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        cur = c.execute("SELECT * FROM links WHERE id = ?", (link_id,)).fetchone()
        if not cur or cur["url"] != url:  # gone, or its address was changed meanwhile: that has its own fetch
            if thumb:
                _remove_thumb(thumb)
            return
        keep_old = cur["title"] and not is_wall_title(cur["title"])
        new_title = cur["title"] if (cur["custom_title"] or (not title and keep_old)) else title
        new_title = (new_title or urlparse(url).netloc)[:300]
        old = cur["thumb"]
        if not thumb:  # keep whatever we had before
            thumb, kind = cur["thumb"], cur["thumb_kind"]
        if cur["custom_thumb"]:
            if thumb and thumb != cur["thumb"]:
                _remove_thumb(thumb)
            thumb, kind = cur["thumb"], cur["thumb_kind"]
        final_key = url_key(clean_url(info["final"])) if info.get("final") else ""
        final_key = "" if final_key == cur["ukey"] else final_key  # only kept when a redirect led elsewhere
        c.execute("UPDATE links SET title=?, description=?, thumb=?, thumb_kind=?, status=?, final_key=? WHERE id=?",
                  (new_title, desc[:500] or cur["description"], thumb, kind, status, final_key, link_id))
        if status == "ok":
            c.execute("UPDATE links SET broken=0, checked_at=? WHERE id=?", (int(time.time()), link_id))
    if old and old != thumb:
        _remove_thumb(old)


def _remove_thumb(name):
    """Removes a picture nobody needs any more. One that belongs to a change the owner of a
    shared group can still undo stays; it goes together with that change."""
    with db() as c:
        if c.execute("SELECT 1 FROM share_changes WHERE thumb=? LIMIT 1", (name,)).fetchone():
            return
    try:
        os.remove(os.path.join(THUMB_DIR, os.path.basename(name)))
    except OSError:
        pass


def queue(link_id):
    pool.submit(_safe_fetch, link_id)


def _safe_fetch(link_id):
    try:
        fetch_meta(link_id)
    except Exception:
        app.logger.exception("fetch failed for link %s", link_id)
        with db() as c:
            c.execute("UPDATE links SET status='error' WHERE id=? AND status='pending'", (link_id,))


# -------------------------------------------------------------- link check
# Marks links that no longer work. "Broken" means: the address could not be reached
# on two tries, or the site answered "not found" (404) or "gone" (410). Login walls,
# bot blocks, server errors and addresses TileMark may not fetch are NOT counted,
# to avoid false alarms.
#
# "Could not be reached" can also be TileMark's own connection failing (no internet,
# a VPN or firewall swallowing traffic). So a check first makes sure TileMark can reach
# the internet at all, and stops without changing anything when it can't. As a second
# guard, when most links of a larger check can't be reached, that is taken as a
# connection problem too and those links are left as they were.
_check = {"running": False, "done": 0, "total": 0, "uid": None, "new_broken": 0,
          "problem": "", "problem_at": 0, "problem_n": 0, "problem_uid": None}
_check_lock = threading.Lock()
CHECK_EVERY = 7 * 24 * 3600
ONLINE_TEST = ("https://www.google.com/generate_204", "https://www.cloudflare.com/cdn-cgi/trace",
               "https://www.wikipedia.org/")
UNREACHABLE_MIN = 10       # the second guard looks at checks of at least this many links ...
UNREACHABLE_SHARE = 0.5    # ... where more than this share could not be reached


def _online():
    """True when TileMark can open at least one well-known site over HTTPS. Any answer
    counts, even an error page: it shows the connection itself works."""
    for url in ONLINE_TEST:
        try:
            safe_get(url, UA, timeout=10).close()
            return True
        except (requests.exceptions.RequestException, Blocked):
            continue
    return False


def _probe(url):
    """ok, gone (404/410), unreachable (no answer at all) or unknown (anything else)."""
    try:
        r = safe_get(url, UA, timeout=15)
        code = r.status_code
        r.close()
    except Blocked:
        return "unknown"
    except requests.exceptions.RequestException:
        return "unreachable"
    return "gone" if code in (404, 410) else "ok" if code < 400 else "unknown"


def _mark(link_id, url, broken):
    """Store the outcome for one link; True when it is newly broken. Nothing is stored when
    its address was changed during the check: the outcome is about the old one."""
    with db() as c:
        if broken is None:
            c.execute("UPDATE links SET checked_at=? WHERE id=? AND url=?", (int(time.time()), link_id, url))
            return False
        c.execute("BEGIN IMMEDIATE")
        was = c.execute("SELECT broken FROM links WHERE id=? AND url=?", (link_id, url)).fetchone()
        c.execute("UPDATE links SET broken=?, checked_at=? WHERE id=? AND url=?",
                  (1 if broken else 0, int(time.time()), link_id, url))
        return bool(broken) and was is not None and not was["broken"]


def _check_one(link_id, url, unreachable=None):
    """Check one link: a failure is tried again after a pause. With a list for
    `unreachable`, a link that gives no answer twice is put on that list for the end
    of the check instead of being marked broken right away."""
    result = _probe(url)
    if result in ("gone", "unreachable"):
        time.sleep(8)
        result = _probe(url)
    newly = False
    if result == "unreachable" and unreachable is not None:
        with _check_lock:
            unreachable.append(link_id)
    else:
        newly = _mark(link_id, url, None if result == "unknown" else result in ("gone", "unreachable"))
    with _check_lock:
        _check["done"] += 1
        _check["new_broken"] += 1 if newly else 0


def _problem(kind, uid, n=0):
    with _check_lock:
        _check.update(problem=kind, problem_at=int(time.time()), problem_n=n, problem_uid=uid)


def run_link_check(uid=None):
    """Check links in the background: one user's ("Check now" of a normal account) or
    everyone's (the weekly run and an admin's "Check now", uid None). Only a check of
    everyone counts as the installation's check: it resets the weekly timer and goes to
    Home Assistant. False if a check is already running."""
    with _check_lock:
        if _check["running"]:
            return False
        _check.update(running=True, done=0, total=0, uid=uid, new_broken=0)

    def work():
        try:
            if not _online():
                # nothing is changed and the weekly timer isn't reset: the scheduler tries again later
                app.logger.warning("link check skipped: TileMark cannot reach the internet")
                _problem("offline", uid)
                return
            with db() as c:
                rows = c.execute("SELECT id, url FROM links WHERE remote_id=0" + (" AND user_id=?" if uid else ""),
                                 (uid,) if uid else ()).fetchall()
            with _check_lock:
                _check["total"] = len(rows)
            unreachable, urls = [], {r["id"]: r["url"] for r in rows}
            with ThreadPoolExecutor(max_workers=4) as ex:
                for r in rows:
                    ex.submit(_check_one, r["id"], r["url"], unreachable)
            if len(rows) >= UNREACHABLE_MIN and len(unreachable) > UNREACHABLE_SHARE * len(rows):
                app.logger.warning("link check: %d of %d links unreachable, taken as a connection problem",
                                   len(unreachable), len(rows))
                for link_id in unreachable:
                    _mark(link_id, urls[link_id], None)  # left as they were
                _problem("unreachable", uid, len(unreachable))
            else:
                newly = sum(_mark(link_id, urls[link_id], True) for link_id in unreachable)
                with _check_lock:
                    _check["new_broken"] += newly
                _problem("", uid)
            now = str(int(time.time()))
            if uid:
                set_user_setting(uid, "linkcheck_last", now)
            else:
                set_setting("linkcheck_last", now)
                with _check_lock:
                    checked, new_broken = _check["total"], _check["new_broken"]
                with db() as c:
                    broken = c.execute("SELECT COUNT(*) FROM links WHERE broken=1").fetchone()[0]
                set_setting("linkcheck_result", json.dumps(
                    {"finished": int(now), "checked": checked, "broken": broken, "new_broken": new_broken}))
                mqtt.check_finished(checked, new_broken)  # a check of every account (weekly or an admin's)
        except Exception:
            app.logger.exception("link check failed")
        finally:
            with _check_lock:
                _check["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return True


def _check_scheduler():
    time.sleep(120)
    while True:
        try:
            if get_setting("linkcheck", "on") == "on" and time.time() - int(get_setting("linkcheck_last", "0")) > CHECK_EVERY:
                run_link_check()
        except Exception:
            app.logger.exception("link check scheduler")
        try:
            if daily_backup_on() and time.time() - int(get_setting("backup_last", "0")) > BACKUP_EVERY:
                daily_backup()
        except Exception:
            app.logger.exception("daily backup failed")
        try:
            forget_old_changes()
        except Exception:
            app.logger.exception("changes in shared groups")
        time.sleep(1800)


# ------------------------------------------------------------------ import
# Read from front to back, once. One pattern for a whole link or folder, up to its closing tag,
# looks ahead to the end of the file again and again when closing tags are missing.
TAG = re.compile(r"<(/?)(h3|dl|a)\b", re.I)
HREF = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.I)
ROOT_FOLDERS = {"favorites bar", "favourites bar", "bookmarks bar", "bookmarks toolbar",
                "bookmarks menu", "other favorites", "other bookmarks", "bookmarks", "favorites"}


def _text(s):
    return html.unescape(re.sub(r"<[^<>]+>", "", s or "")).strip()


def parse_bookmarks_html(text):
    """Browser bookmark export (Edge/Chrome/Firefox). Yields (url, title, path): the names of
    the folder it is in and of the one around that, as (group,) or (group, subgroup), or ().
    A folder deeper than that counts as part of the subgroup it lies in."""
    stack, pending, pos = [], None, 0
    link = folder = None  # what is open: a link as (address, where its title starts), a folder name as where it starts

    def path():
        named = [f for f in stack if f]
        if named and named[0].lower() in ROOT_FOLDERS:  # the browser's own top folder says nothing
            named = named[1:]
        return tuple(named[:2])

    while m := TAG.search(text, pos):
        end = text.find(">", m.end())
        if end < 0:
            break
        pos, closing, tag = end + 1, bool(m.group(1)), m.group(2).lower()
        if link and tag == "h3":  # part of the title
            continue
        if link:  # its closing tag, or the next link or list when that is missing
            yield link[0], _text(text[link[1]:m.start()]), path()
            link = None
        if tag == "h3" and not closing:
            folder = pos
        elif tag == "h3" and folder is not None:
            pending, folder = _text(text[folder:m.start()]), None
        elif tag == "dl" and not closing:
            stack.append(pending)
            pending = folder = None
        elif tag == "dl":
            if stack:
                stack.pop()
        elif tag == "a" and not closing and (href := HREF.search(text, m.end(), end)):
            link = html.unescape(href.group(1)), pos
    if link:
        yield link[0], _text(text[link[1]:]), path()


def parse_plain(text):
    """One link per line; anything that looks like a URL is picked up."""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        found = re.findall(r"https?://[^\s<>\"']+", line)
        if found:
            for u in found:
                yield u.rstrip(".,;)"), "", ""
        elif re.match(r"^[\w.-]+\.[a-zA-Z]{2,}(/\S*)?$", line):
            yield line, "", ""


# ---------------------------------------------------------------- settings
def get_setting(key, default=None):
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with db() as c:
        if value is None:
            c.execute("DELETE FROM settings WHERE key=?", (key,))
        else:
            c.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def get_user_setting(uid, key, default=None):
    with db() as c:
        row = c.execute("SELECT value FROM user_settings WHERE user_id=? AND key=?", (uid, key)).fetchone()
    return row["value"] if row else default


def set_user_setting(uid, key, value):
    with db() as c:
        c.execute("INSERT INTO user_settings (user_id, key, value) VALUES (?, ?, ?) "
                  "ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value", (uid, key, value))



# ------------------------------------------------------- Home Assistant via MQTT
# With MQTT on, TileMark appears in Home Assistant as a device "TileMark" (MQTT
# discovery, no YAML): sensors for the number of links and broken links (all
# accounts together; counts only, never links), the time of the last check of every
# account (weekly, or an admin's "Check now"), and an event entity that fires when it finishes, for automations
# such as a notification. As an app, Home Assistant's own broker is used when no
# broker is filled in (the app asks the Supervisor for it).
def supervisor_mqtt():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not (HA_APP and token):
        return None
    try:
        r = requests.get("http://supervisor/services/mqtt", headers={"Authorization": f"Bearer {token}"}, timeout=5)
        data = r.json().get("data") if r.ok else None
        return data if isinstance(data, dict) and data.get("host") else None
    except (requests.RequestException, ValueError):
        return None


def supervisor_panel():
    """The address of the app's sidebar page in Home Assistant (/abcd1234_tilemark), for the
    link back from the device page; empty when the app isn't shown in the sidebar."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not (HA_APP and token):
        return ""
    try:
        r = requests.get("http://supervisor/addons/self/info", headers={"Authorization": f"Bearer {token}"}, timeout=5)
        data = r.json().get("data") if r.ok else None
    except (requests.RequestException, ValueError):
        return ""
    if not isinstance(data, dict) or not data.get("slug") or not data.get("ingress_panel"):
        return ""
    # Home Assistant registers the sidebar page under the app's slug. The older
    # /hassio/ingress/<slug> route no longer exists and lands on the default dashboard.
    return f"homeassistant://{data['slug']}"


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None


def server_status(kid=0):
    """What Home Assistant gets to know about this installation: counts, times and on/off states.
    The one source for both ways there, MQTT and GET /api/sync/status, so that they always say
    the same. What isn't in use is None or an empty list. `kid`: the sync key that asks."""
    with db() as c:
        links, broken = c.execute("SELECT COUNT(*), COALESCE(SUM(broken), 0) FROM links").fetchone()
    # the newest daily backup of the whole installation (not the safety copies made before a restore)
    daily = [b["made_at"] for b in all_backups() if b["kind"] == "daily"]
    copies = [f for _, f in followers()]  # several accounts: good only when all are, and the one longest ago
    sync = min((f["last"] for f in copies), default=0)
    try:
        check = json.loads(get_setting("linkcheck_result", "") or "null")
    except ValueError:
        check = None
    return {
        "links": links, "broken": broken, "last_check": _iso(int(get_setting("linkcheck_last", "0"))),
        # the last finished check of all links: the "Link check" event
        "link_check": {**check, "finished": _iso(check["finished"])} if check else None,
        "backup": {"last": _iso(max(daily, default=0)), "encrypted": backup_encryption_on()} if daily or daily_backup_on() else None,
        "clouds": [{"id": c.key, "name": c.name, "connected": c.connected(), "last_upload": _iso(st["last"])}
                   for c in CLOUDS.values() if (st := c.state())],
        "following": {"connected": all(map(_follow_ok, copies)),
                      "address": ", ".join(sorted({urlsplit(f["url"]).netloc for f in copies}))[:250],
                      "last_sync": _iso(sync - sync % 3600)} if copies else None,  # whole hours: not a new value every 5 minutes
        "followers": [{"id": r["id"], "name": r["name"], "connected": _still_asks(r),
                       "address": r["last_ip"], "this_key": r["id"] == kid} for r in sync_key_rows()],
    }


class MqttBridge:
    STATE_EVERY = 60  # seconds between checks for changed counts

    def __init__(self):
        self.client = None
        self.cfg = None
        self.status = {"state": "off", "error": "", "broker": "", "source": ""}
        self.last_payload = None
        self.wake = threading.Event()
        self._sup = (0, None)
        self._panel = (0, "")
        # announcing (on connect, in paho's thread) and taking away (on disconnect) never
        # run at the same time: otherwise a late "online" or state could land on topics
        # that were just cleared, leaving stale entities in Home Assistant
        self._io = threading.Lock()
        self.failed = False
        self.announced = set()

    # -- configuration
    def node(self):
        n = get_setting("node_id")
        if not n:
            n = secrets.token_hex(3)
            set_setting("node_id", n)
        return n

    def forget(self):
        """Takes TileMark's device out of Home Assistant now (for a reset of the installation).
        After the reset the settings start fresh; the background loop picks them up."""
        self._disconnect(remove=True)
        self.cfg = None
        self.last_payload = None
        self.status = {"state": "off", "error": "", "broker": "", "source": ""}

    def new_node(self):
        """A fresh device ID, for an installation copied from another one (same database, same
        ID: Home Assistant would see the two as one device). The old entities are removed."""
        set_setting("node_id", secrets.token_hex(3))
        self.reload()

    def link(self):
        """Where this TileMark is opened: Home Assistant shows it as "Visit" on the device page."""
        if HA_APP:
            # asked again every 10 minutes: "Show in sidebar" can be switched on the app's page
            if time.time() - self._panel[0] > 600:
                self._panel = (time.time(), supervisor_panel())
            return self._panel[1]
        return get_setting("mqtt_url", "")

    def default_name(self):
        if HA_APP:
            return "TileMark (Home Assistant)"
        host = urlparse(get_setting("mqtt_url", "")).hostname
        return f"TileMark ({host})" if host else "TileMark"

    def name(self):
        return get_setting("mqtt_name", "") or self.default_name()

    def enabled(self):
        return get_setting("mqtt_enabled", "on" if HA_APP else "off") == "on"

    def config(self):
        if not self.enabled():
            return None
        cfg = {"host": get_setting("mqtt_host", ""), "port": int(get_setting("mqtt_port", "1883") or 1883),
               "user": get_setting("mqtt_user", ""), "password": get_setting("mqtt_pass", ""),
               "tls": get_setting("mqtt_tls", "off") == "on", "prefix": get_setting("mqtt_prefix", "") or "homeassistant",
               "source": "settings"}
        cfg.update(node=self.node(), name=self.name(), link=self.link())  # a change republishes the device
        if not cfg["host"]:
            if time.time() - self._sup[0] > 600:  # ask the Supervisor at most every 10 minutes
                self._sup = (time.time(), supervisor_mqtt())
            svc = self._sup[1]
            if svc:
                cfg.update(host=svc["host"], port=int(svc.get("port") or 1883), user=svc.get("username") or "",
                           password=svc.get("password") or "", tls=bool(svc.get("ssl")), source="home-assistant")
        return cfg if cfg["host"] else {"missing": True, "node": cfg["node"]}

    # -- topics
    def base(self, node=None):
        return f"tilemark/{node or self.node()}"

    def device(self, node=None):
        node = node or self.node()
        dev = {"identifiers": [f"tilemark_{node}"], "name": self.name(), "manufacturer": "TileMark",
               "model": INSTALL_KIND, "sw_version": APP_VERSION}
        if self.link():
            dev["configuration_url"] = self.link()
        return dev

    def discovery(self, prefix, node=None, every=False):
        """The entities. A cloud's two are there while it is connected, and the main server's two
        while an account here is a copy of another TileMark; every=True also gives
        the topics of the others, to take them away."""
        node = node or self.node()
        base, dev = self.base(node), self.device(node)
        common = {"availability_topic": f"{base}/availability", "device": dev}
        state = f"{base}/state"
        clouds = {}
        for c in CLOUDS.values():
            if every or c.state():
                clouds[f"{prefix}/binary_sensor/{node}/{c.key}/config"] = {**common, "name": c.name,
                    "unique_id": f"tilemark_{node}_{c.key}", "state_topic": state, "device_class": "connectivity",
                    "value_template": "{{ value_json." + c.key + " }}", "payload_on": "ON", "payload_off": "OFF"}
                clouds[f"{prefix}/sensor/{node}/{c.key}_last/config"] = {**common, "name": f"{c.name} last upload",
                    "unique_id": f"tilemark_{node}_{c.key}_last", "state_topic": state, "device_class": "timestamp",
                    "value_template": "{{ value_json." + c.key + "_last }}", "icon": "mdi:cloud-upload"}
        # one entity for each TileMark that follows an account here. Which ones were announced is
        # kept, so that a removed one can still be taken away.
        rows = {r["id"]: r["name"] for r in sync_key_rows()}
        known = [int(i) for i in get_setting("mqtt_followers", "").split(",") if i]
        for i in sorted({*rows, *known} if every else rows):
            item = "value_json.followers['%d']" % i
            clouds[f"{prefix}/binary_sensor/{node}/follower_{i}/config"] = {**common, "name": f"Follower {rows.get(i, i)}",
                "unique_id": f"tilemark_{node}_follower_{i}", "state_topic": state, "device_class": "connectivity",
                "value_template": "{{ " + item + ".state }}", "payload_on": "ON", "payload_off": "OFF",
                "json_attributes_topic": state, "json_attributes_template": "{{ {'address': " + item + ".address} | tojson }}"}
        if every or followers():
            clouds[f"{prefix}/sensor/{node}/follows/config"] = {**common, "name": "Follows",
                "unique_id": f"tilemark_{node}_follows", "state_topic": state, "value_template": "{{ value_json.follows }}",
                "icon": "mdi:server-network"}
            clouds[f"{prefix}/binary_sensor/{node}/main_server/config"] = {**common, "name": "Main server",
                "unique_id": f"tilemark_{node}_main_server", "state_topic": state, "device_class": "connectivity",
                "value_template": "{{ value_json.main_server }}", "payload_on": "ON", "payload_off": "OFF"}
            clouds[f"{prefix}/sensor/{node}/last_sync/config"] = {**common, "name": "Last sync",
                "unique_id": f"tilemark_{node}_last_sync", "state_topic": state, "device_class": "timestamp",
                "value_template": "{{ value_json.last_sync }}", "icon": "mdi:sync"}
        # only while TileMark makes daily backups itself, or has some: in the Home Assistant app that
        # is off, because Home Assistant's backup holds TileMark, and "unknown" looked like a fault
        backups = {
            f"{prefix}/sensor/{node}/last_backup/config": {**common, "name": "Last backup", "unique_id": f"tilemark_{node}_last_backup",
                "state_topic": state, "value_template": "{{ value_json.last_backup }}", "device_class": "timestamp",
                "icon": "mdi:backup-restore"},
            f"{prefix}/binary_sensor/{node}/backup_encryption/config": {**common, "name": "Backup encryption",
                "unique_id": f"tilemark_{node}_backup_encryption", "state_topic": state,
                "value_template": "{{ value_json.backup_encryption }}", "payload_on": "ON", "payload_off": "OFF",
                "icon": "mdi:shield-lock"}}
        return {
            **clouds,
            f"{prefix}/sensor/{node}/links/config": {**common, "name": "Links", "unique_id": f"tilemark_{node}_links",
                "state_topic": state, "value_template": "{{ value_json.links }}", "unit_of_measurement": "links",
                "state_class": "measurement", "icon": "mdi:bookmark-multiple"},
            f"{prefix}/sensor/{node}/broken/config": {**common, "name": "Broken links", "unique_id": f"tilemark_{node}_broken",
                "state_topic": state, "value_template": "{{ value_json.broken }}", "unit_of_measurement": "links",
                "state_class": "measurement", "icon": "mdi:link-off"},
            f"{prefix}/sensor/{node}/last_check/config": {**common, "name": "Last link check", "unique_id": f"tilemark_{node}_last_check",
                "state_topic": state, "value_template": "{{ value_json.last_check }}", "device_class": "timestamp",
                "icon": "mdi:calendar-check"},
            **(backups if every or daily_backup_on() or any(b["kind"] == "daily" for b in all_backups()) else {}),
            f"{prefix}/event/{node}/link_check/config": {**common, "name": "Link check", "unique_id": f"tilemark_{node}_link_check",
                "state_topic": f"{base}/event", "event_types": ["finished"], "icon": "mdi:link-variant"},
        }

    def stats(self):
        """What server_status() says, in the shape of the MQTT messages."""
        st = server_status()
        on, f = (lambda x: "ON" if x else "OFF"), st["following"]
        more = {"main_server": on(f["connected"]), "last_sync": f["last_sync"], "follows": f["address"]} if f else {}
        if st["followers"]:
            more["followers"] = {str(x["id"]): {"state": on(x["connected"]), "address": x["address"]} for x in st["followers"]}
        for c in st["clouds"]:
            more.update({c["id"]: on(c["connected"]), c["id"] + "_last": c["last_upload"]})
        backup = st["backup"] or {"last": None, "encrypted": backup_encryption_on()}
        return {**more, "links": st["links"], "broken": st["broken"], "last_check": st["last_check"],
                "last_backup": backup["last"], "backup_encryption": on(backup["encrypted"])}

    # -- connection
    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def reload(self):
        self.wake.set()

    def connected(self):
        return bool(self.client and self.client.is_connected())

    def _run(self):
        while True:
            try:
                self.step()
            except Exception as e:  # never let MQTT trouble stop TileMark
                app.logger.exception("MQTT")
                self.status = {**self.status, "state": "error", "error": str(e)[:200]}
            self.wake.wait(self.STATE_EVERY)
            self.wake.clear()

    def step(self):
        """One round: (re)connect when the settings changed, otherwise publish changed counts."""
        cfg = self.config()
        if self.failed:
            self.failed = False
            self._disconnect()
            self.cfg = None
        if cfg != self.cfg:
            old = self.cfg or {}
            # entities go away when MQTT is turned off or the device gets a new ID
            self._disconnect(remove=bool(old) and (not cfg or cfg.get("node") != old.get("node")))
            self.cfg = cfg
            if not cfg:
                self.status = {"state": "off", "error": "", "broker": "", "source": ""}
            elif cfg.get("missing"):
                self.status = {"state": "error", "broker": "", "source": "",
                               "error": "No broker set and Home Assistant has no MQTT broker." if HA_APP else "No broker set."}
            else:
                self._connect(cfg)
        elif self.connected():
            if set(self.discovery(cfg["prefix"])) != self.announced:  # an entity came or went
                self.reannounce()
            else:
                self.publish_state()

    def _connect(self, cfg):
        self.status = {"state": "connecting", "error": "", "broker": f"{cfg['host']}:{cfg['port']}", "source": cfg["source"]}
        cl = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=f"tilemark-{self.node()}-{secrets.token_hex(3)}")
        # the random part: two TileMarks never push each other off the broker, even with the same ID
        if cfg["user"]:
            cl.username_pw_set(cfg["user"], cfg["password"] or None)
        if cfg["tls"]:
            cl.tls_set()
        cl.will_set(f"{self.base(cfg['node'])}/availability", "offline", retain=True)
        cl.on_connect = self._on_connect
        cl.on_disconnect = self._on_disconnect
        cl.on_message = self._on_message
        cl.reconnect_delay_set(5, 300)
        self.client = cl
        cl.connect_async(cfg["host"], cfg["port"], keepalive=60)
        cl.loop_start()

    def _on_connect(self, client, userdata, flags, reason, properties=None):
        if reason.is_failure:
            self.status = {**self.status, "state": "error", "error": f"Broker refused the connection: {reason}"}
            return
        with self._io:
            if client is not self.client:  # replaced while connecting: say nothing on the old topics
                return
            try:
                self._announce(client)
            except Exception as e:  # would end the connection's own thread without a word, and every entity with it
                app.logger.exception("MQTT")
                self.status = {**self.status, "state": "error", "error": str(e)[:200]}
                self.failed = True  # the next round connects again

    def reannounce(self):
        """After a cloud was connected or disconnected: its entities appear or go."""
        with self._io:
            if self.connected() and self.cfg and not self.cfg.get("missing"):
                self._announce(self.client)

    def _announce(self, client):
        now = self.discovery(self.cfg["prefix"])
        everything = self.discovery(self.cfg["prefix"], every=True)
        set_setting("mqtt_followers", ",".join(str(r["id"]) for r in sync_key_rows()))
        for topic in everything:  # an empty message takes an entity away
            client.publish(topic, json.dumps(now[topic]) if topic in now else "", qos=1, retain=True)
        client.publish(f"{self.base()}/availability", "online", qos=1, retain=True)
        self.last_payload = None
        self.publish_state()
        # What the broker still keeps for this ID but isn't in the list: entities from before a
        # backup was restored, or from another version. Asked again at every announcement.
        self.announced = set(now)
        client.subscribe(f"{self.cfg['prefix']}/+/{self.node()}/+/config", qos=1)
        self.status = {**self.status, "state": "connected", "error": ""}

    def _on_message(self, client, userdata, msg):
        # only what was kept (retain): a message of this moment is an announcement that just happens.
        # And only this ID, also when a broker sends more than was asked for.
        own = msg.topic.endswith("/config") and msg.topic.split("/")[-3:-2] == [self.node()]
        if client is self.client and own and msg.retain and msg.payload and msg.topic not in self.announced:
            client.publish(msg.topic, "", qos=1, retain=True)

    def _on_disconnect(self, client, userdata, flags, reason, properties=None):
        if self.client is client and self.status.get("state") == "connected":
            self.status = {**self.status, "state": "connecting", "error": f"Connection lost ({reason}); retrying."}

    def _disconnect(self, remove=False):
        with self._io:
            cl, self.client = self.client, None
        if not cl:
            return
        try:  # QoS 1 and wait for each, so nothing is lost when the connection closes right after
            sent, old = [], (self.cfg or {}).get("node")
            if remove and self.cfg and not self.cfg.get("missing"):  # take the entities of the old ID away
                for topic in self.discovery(self.cfg["prefix"], old, every=True):
                    sent.append(cl.publish(topic, "", qos=1, retain=True))
                for topic in ("state", "event"):  # and their retained values
                    sent.append(cl.publish(f"{self.base(old)}/{topic}", "", qos=1, retain=True))
            sent.append(cl.publish(f"{self.base(old)}/availability", "offline", qos=1, retain=True))
            deadline = time.time() + 10  # one shared deadline: a slow broker gets time, a dead one costs 10 s at most
            for info in sent:
                info.wait_for_publish(max(0.1, deadline - time.time()))
        except Exception:
            pass
        cl.disconnect()
        cl.loop_stop()

    # -- messages
    def publish_state(self, force=False):
        if not self.connected():
            return
        payload = json.dumps(self.stats())
        if force or payload != self.last_payload:
            self.client.publish(f"{self.base()}/state", payload, retain=True)
            self.last_payload = payload

    def check_finished(self, checked, new_broken):
        if not self.connected():
            return
        st = self.stats()
        self.client.publish(f"{self.base()}/event", json.dumps(
            {"event_type": "finished", "checked": checked, "broken": st["broken"], "new_broken": new_broken}))
        self.publish_state(force=True)


mqtt = MqttBridge()


@app.route("/api/mqtt", methods=["GET", "POST"])
def mqtt_settings():
    """Admin: MQTT settings and connection status. An empty password keeps the stored one."""
    if request.method == "POST":
        d = request.get_json(force=True, silent=True) or {}
        if "enabled" in d:
            set_setting("mqtt_enabled", "on" if d["enabled"] else "off")
        for key, field, limit in (("host", "mqtt_host", 200), ("user", "mqtt_user", 200), ("prefix", "mqtt_prefix", 100)):
            if key in d:
                set_setting(field, str(d[key] or "").strip()[:limit])
        if "port" in d:
            try:
                port = int(d["port"] or 1883)
            except (TypeError, ValueError):
                return jsonify(error="The port must be a number."), 400
            if not 1 <= port <= 65535:
                return jsonify(error="The port must be between 1 and 65535."), 400
            set_setting("mqtt_port", str(port))
        if d.get("password"):
            set_setting("mqtt_pass", str(d["password"])[:500])
        if d.get("clear_password"):
            set_setting("mqtt_pass", "")
        if "tls" in d:
            set_setting("mqtt_tls", "on" if d["tls"] else "off")
        if "name" in d:
            set_setting("mqtt_name", str(d["name"] or "").strip()[:80])
        if not HA_APP and not request.headers.get("X-Ingress-Path"):
            set_setting("mqtt_url", f"{'https' if _over_https() else 'http'}://{request.host}")  # the address the admin uses: the "Visit" link
        if d.get("new_id"):
            mqtt.new_node()
        mqtt.reload()
    return jsonify(enabled=mqtt.enabled(), host=get_setting("mqtt_host", ""), port=int(get_setting("mqtt_port", "1883") or 1883),
                   user=get_setting("mqtt_user", ""), has_password=bool(get_setting("mqtt_pass", "")),
                   tls=get_setting("mqtt_tls", "off") == "on", prefix=get_setting("mqtt_prefix", "") or "homeassistant",
                   ha_app=HA_APP, status=mqtt.status, node=mqtt.node(), name=get_setting("mqtt_name", ""),
                   default_name=mqtt.default_name(), link=mqtt.link())


# ------------------------------------------------------------------- login
def _hash(password):
    return generate_password_hash(password, method="pbkdf2:sha256:600000")


_DUMMY_HASH = _hash(secrets.token_hex(8))  # so a wrong username takes as long as a wrong password


def setup_needed():
    with db() as c:
        return c.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None


# The welcome screen of a new installation asks for this one-time code, which is
# only printed in the container log. Without it, whoever reaches a fresh install
# first (someone else on the network, or anyone if it is exposed) could create the
# admin account. It is removed as soon as the first account exists.
SETUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I


def setup_code():
    code = get_setting("setup_code")
    if not code:
        code = "-".join("".join(secrets.choice(SETUP_ALPHABET) for _ in range(4)) for _ in range(3))
        set_setting("setup_code", code)
    return code


def _same_code(sent, code):
    norm = lambda s: re.sub(r"[^A-Z0-9]", "", str(s).upper())
    return secrets.compare_digest(norm(sent).encode(), norm(code).encode())


def print_setup_code():
    line = "=" * 64
    if HA_APP:  # inside Home Assistant the sidebar creates the first account; the code is only for the direct port
        print(f"\n{line}\n  TileMark has no account yet.\n  Open TileMark from the Home Assistant sidebar: the first person\n"
              f"  to open it becomes the admin. (Only if you set up TileMark through\n  its own port instead, it asks for this code: {setup_code()})\n{line}\n", flush=True)
        return
    print(f"\n{line}\n  TileMark has no account yet.\n  Open it in your browser and enter this setup code:\n\n"
          f"      {setup_code()}\n\n  (Show it again: {'tilemark setup-code' if INSTALL_KIND == 'Proxmox' else 'docker exec tilemark python app.py setup-code'})\n{line}\n", flush=True)


# ------------------------------------------------- Home Assistant app
# As an app (TILEMARK_HA_APP=1, set by the app's config.yaml) TileMark
# also opens in the Home Assistant sidebar through "ingress". There, Home Assistant
# has already signed the person in and tells the app who it is in X-Remote-User-*
# headers; the Supervisor removes any copies a browser tries to send. Those headers
# are believed only in app mode and only from the Supervisor's own address, so a
# request on the direct port can never use them. Every HA user gets their own
# TileMark account on first visit: the first one, and HA admins, become admins.
HA_APP = os.environ.get("TILEMARK_HA_APP") == "1"
# What this installation says it is, to the TileMark it follows and in the sensors. proxmox/install.sh sets Proxmox.
INSTALL_KIND = "Home Assistant app" if HA_APP else "Proxmox" if os.environ.get("TILEMARK_PLATFORM") == "Proxmox" else "Docker"
HA_PROXY = "172.30.32.2"
HA_ADMIN_GROUP = "system-admin"


def via_ingress():
    return HA_APP and request.remote_addr == HA_PROXY and bool(request.headers.get("X-Remote-User-Id", "").strip())


def base_path():
    """The path prefix the browser sees: /api/hassio_ingress/<token> through ingress, else ''."""
    if HA_APP and request.remote_addr == HA_PROXY:
        p = request.headers.get("X-Ingress-Path", "")
        if re.fullmatch(r"/api/hassio_ingress/[\w-]+", p):
            return p
    return ""


def ingress_user():
    hid = request.headers.get("X-Remote-User-Id", "").strip()[:64]
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE ha_user=?", (hid,)).fetchone()
    if row:
        return row
    name = (request.headers.get("X-Remote-User-Name") or request.headers.get("X-Remote-User-Display-Name") or "user")
    name = re.sub(r"\s+", " ", name).strip()[:50] or "user"
    ha_admin = HA_ADMIN_GROUP in request.headers.get("X-Remote-User-Groups", "").split(",")
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM users WHERE ha_user=?", (hid,)).fetchone()
        if not row:
            first = con.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None
            username, n = name, 1
            while con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                n += 1
                username = f"{name}-{n}"
            uid = con.execute(
                "INSERT INTO users (username, pw_hash, is_admin, ver, created_at, ha_user) VALUES (?,?,?,?,?,?)",
                (username, _hash(secrets.token_urlsafe(24)), 1 if (first or ha_admin) else 0, secrets.token_hex(16),
                 int(time.time()), hid)).lastrowid
            if first:  # same as the welcome screen: existing links become this account's
                con.execute("UPDATE groups SET user_id=? WHERE user_id IS NULL", (uid,))
                con.execute("UPDATE links SET user_id=? WHERE user_id IS NULL", (uid,))
                con.execute("DELETE FROM settings WHERE key='setup_code'")
            row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        con.execute("COMMIT")
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()
    return row


def current_user():
    """The signed-in user's row: through Home Assistant ingress, or because this
    browser holds a session made with the user's current password (changing it
    signs every other device out)."""
    if via_ingress():
        return ingress_user()
    uid, sid = session.get("uid"), session.get("sid")
    if not uid or not sid:
        return None
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row or not secrets.compare_digest(str(session.get("ver", "")), row["ver"]):
            return None
        s_row = c.execute("SELECT last_seen FROM sessions WHERE id=? AND user_id=?", (_sid_hash(sid), uid)).fetchone()
        if not s_row:  # signed out from another device
            return None
        if time.time() - s_row["last_seen"] > 300:
            c.execute("UPDATE sessions SET last_seen=? WHERE id=?", (int(time.time()), _sid_hash(sid)))
    return row


def _key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _remember_removed(c, digest):
    """A key or passkey its owner removed: restoring an older backup must not bring it back."""
    c.execute("INSERT OR IGNORE INTO removed_keys (hash, removed_at) VALUES (?, ?)", (digest, int(time.time())))


def _drop_removed(c, removed):
    """After a restore: remove again what was removed since that backup. removed: rows of removed_keys."""
    c.executemany("INSERT OR IGNORE INTO removed_keys (hash, removed_at) VALUES (?, ?)", removed)
    c.execute("DELETE FROM api_keys WHERE hash IN (SELECT hash FROM removed_keys)")
    gone = {r["hash"] for r in c.execute("SELECT hash FROM removed_keys")}
    for r in c.execute("SELECT id FROM passkeys").fetchall():
        if _key_hash(r["id"]) in gone:
            c.execute("DELETE FROM passkeys WHERE id=?", (r["id"],))


def _follower_app(agent):
    """What a follower says it is: "Docker 2.18.0", or only the version (2.17). "" for anything else."""
    m = re.fullmatch(r"TileMark/([\w.+-]{1,30})(?: \((Docker|Proxmox|Home Assistant app)\))?", agent or "")
    return f"{m[2] or ''} {m[1]}".strip() if m else ""


def _asks_every():
    """How often the one that uses a sync key asks, in seconds, or 0 when it doesn't say. The
    Home Assistant integration does, because its interval can be anything up to a day."""
    sent = request.headers.get("X-TileMark-Interval", "")
    return min(int(sent), 24 * 3600) if re.fullmatch(r"[0-9]{1,6}", sent) else 0


def key_user(scope=""):
    """The user whose API key (or with scope "sync", whose sync key) this request carries ("Authorization: Bearer <key>"). Any of
    the account's keys will do; the key that was used gets its "last used" updated."""
    sent = request.headers.get("Authorization", "")
    if not sent.startswith("Bearer ") or not sent[7:].strip():
        return None
    digest = _key_hash(sent[7:].strip())
    with db() as c:
        k = c.execute("SELECT id, user_id, hash, last_used, status FROM api_keys WHERE hash=? AND scope=?", (digest, scope)).fetchone()
        if not k or not secrets.compare_digest(k["hash"], digest):
            return None
        if k["status"] and (request.headers.get("User-Agent") or "").startswith("TileMark/"):
            g.wrong_kind = True  # made for the Home Assistant integration: no other TileMark may follow with it
            return None
        g.sync_key = k
        now = int(time.time())
        if now - k["last_used"] > 60:
            c.execute("UPDATE api_keys SET last_used=?, last_ip=?, last_app=?, every=? WHERE id=?",
                      (now, *((_visitor_ip(), _follower_app(request.headers.get("User-Agent")), _asks_every()) if scope else ("", "", 0)), k["id"]))
        return c.execute("SELECT * FROM users WHERE id=?", (k["user_id"],)).fetchone()


def me():
    return g.user["id"]


# Every sign-in is a row in "sessions", so "Your account" can list the devices that
# are signed in and sign any of them out. The cookie holds a random id; the row holds only
# its hash, so a copy of the database (a backup, a snapshot) gives nobody a usable cookie.
SESSION_DAYS = 31


def _sid_hash(sid):
    return hashlib.sha256(str(sid).encode()).hexdigest()


def _current_sid_hash():
    """This browser's session row id, or "" (inside Home Assistant there is none)."""
    sid = session.get("sid")
    return _sid_hash(sid) if sid and not via_ingress() else ""


def _visitor():
    return (request.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or request.remote_addr or "")[:64]


def _sign_in(user):
    sid, now = secrets.token_hex(16), int(time.time())
    with db() as c:
        c.execute("DELETE FROM sessions WHERE last_seen < ?", (now - SESSION_DAYS * 86400,))
        c.execute("INSERT INTO sessions (id, user_id, created_at, last_seen, ua, ip) VALUES (?,?,?,?,?,?)",
                  (_sid_hash(sid), user["id"], now, now, request.headers.get("User-Agent", "")[:250], _visitor()))
    session.clear()
    session["uid"] = user["id"]
    session["ver"] = user["ver"]
    session["sid"] = sid


def _end_other_sessions(uid, keep=""):
    with db() as c:
        c.execute("DELETE FROM sessions WHERE user_id=? AND id != ?", (uid, keep))


# ------------------------------------------------------- two-factor sign-in
# Optional per account: after the password, a 6-digit code from an authenticator app
# (TOTP, RFC 6238: HMAC-SHA1, 30 s steps), or one of ten single-use recovery codes.
# A code is accepted once only (the last used time step is stored). Not asked inside
# the Home Assistant sidebar, where Home Assistant has signed the person in already.
TOTP_STEP, TOTP_DIGITS = 30, 6
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _hotp(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** TOTP_DIGITS
    return str(code).zfill(TOTP_DIGITS)


def totp_check(secret, code, last_step=0, now=None):
    """The time step the code belongs to (one step of clock drift allowed either way),
    or None. Steps at or before last_step are refused, so a code works only once."""
    code = re.sub(r"\s", "", str(code or ""))
    if not secret or not re.fullmatch(rf"\d{{{TOTP_DIGITS}}}", code):
        return None
    step = int((time.time() if now is None else now) // TOTP_STEP)
    for s in (step - 1, step, step + 1):
        if s > last_step and hmac.compare_digest(_hotp(secret, s), code):
            return s
    return None


def _recovery_hash(code):
    return hashlib.sha256(re.sub(r"[^A-Z0-9]", "", str(code).upper()).encode()).hexdigest()


def _new_recovery_codes():
    codes = ["-".join("".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(5)) for _ in range(2)) for _ in range(10)]
    return codes, json.dumps([_recovery_hash(c) for c in codes])


def _use_recovery_code(c, user, code):
    """Consumes a recovery code. True if it was one of the user's unused codes."""
    try:
        left = json.loads(user["recovery"] or "[]")
    except ValueError:
        left = []
    h = _recovery_hash(code)
    if not re.sub(r"[^A-Z0-9]", "", str(code).upper()) or h not in left:
        return False
    left.remove(h)
    c.execute("UPDATE users SET recovery=? WHERE id=?", (json.dumps(left), user["id"]))
    return True


def _recovery_left(user):
    try:
        return len(json.loads(user["recovery"] or "[]"))
    except ValueError:
        return 0


# Wrong-password throttle. It works the same with or without a reverse proxy, so no
# setting is needed:
#  - per visitor: 5 free tries, then a growing wait. Behind a proxy the visitor is the
#    last X-Forwarded-For entry (the one the proxy itself adds), otherwise the peer.
#  - per connecting address: at most 20 wrong tries a minute. This caps anyone who
#    connects directly and invents X-Forwarded-For values to look like many visitors.
#  - per account: at most 10 wrong passwords or codes in 15 minutes, from wherever they
#    come, so guessing one account's password (or its two-factor code, once the password
#    is known) can't be spread over many addresses.
# Behind a reverse proxy every visitor arrives from the proxy's address, so the second
# and third rule could let a stranger lock everyone out. A browser that has signed in to
# an account before (it holds a signed "known device" cookie for it) is therefore exempt
# from those two rules for that account: the owner can always sign in from their own
# devices, while the per-visitor rule still applies to them.
_fails, _peer_fails, _acct_fails, _fails_lock = {}, {}, {}, threading.Lock()
PEER_LIMIT, PEER_WINDOW = 20, 60
ACCOUNT_LIMIT, ACCOUNT_WINDOW = 10, 15 * 60
KNOWN_DAYS = 400


def _known_cookie():
    return "tilemark_device_" + _install_mark()[:8]  # its own name too, see _Sessions


def _client():
    peer = request.remote_addr or "?"
    fwd = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
    return peer, f"{peer}|{fwd}" if fwd else peer


def _visitor_ip():
    """The address a request came from, to show to people: never used to decide anything."""
    peer, visitor = _client()
    return visitor.split("|")[-1][:64]


def _account_key(username):
    return str(username or "").strip().lower()[:60]


def _wait_seconds(client, account=None, known=False):
    peer, visitor = client
    now = time.time()
    with _fails_lock:
        until = _fails.get(visitor, (0, 0))[1]
        recent = [t for t in _peer_fails.get(peer, []) if now - t < PEER_WINDOW]
        _peer_fails[peer] = recent
        tries = [t for t in _acct_fails.get(account, []) if now - t < ACCOUNT_WINDOW] if account else []
        if account:
            _acct_fails[account] = tries
    wait = int(until - now) + 1 if until > now else 0
    if known:
        return wait
    if len(recent) >= PEER_LIMIT:
        wait = max(wait, int(recent[0] + PEER_WINDOW - now) + 1)
    if len(tries) >= ACCOUNT_LIMIT:
        wait = max(wait, int(tries[-ACCOUNT_LIMIT] + ACCOUNT_WINDOW - now) + 1)
    return wait


def _note_login(client, ok, account=None):
    peer, visitor = client
    with _fails_lock:
        if ok:
            _fails.pop(visitor, None)
            return
        count = _fails.get(visitor, (0, 0))[0] + 1
        until = time.time() + min(300, 15 * 2 ** (count - 5)) if count >= 5 else 0
        _fails[visitor] = (count, until)
        _peer_fails.setdefault(peer, []).append(time.time())
        if account:
            _acct_fails.setdefault(account, []).append(time.time())
        for store in (_fails, _peer_fails, _acct_fails):
            if len(store) > 5000:
                store.clear()


def _devices():
    return URLSafeSerializer(app.secret_key, salt="tilemark-known-device")


def _known_device(uid):
    """True when this browser has signed in to account `uid` before."""
    try:
        uids = _devices().loads(request.cookies.get(_known_cookie(), ""))
    except BadSignature:
        return False
    return isinstance(uids, list) and uid in uids


def _remember_device(uid):
    """Marks this browser as one of the account's own devices (see the throttle above)."""
    try:
        old = _devices().loads(request.cookies.get(_known_cookie(), ""))
    except BadSignature:
        old = []
    uids = [uid] + [i for i in (old if isinstance(old, list) else []) if isinstance(i, int) and i != uid][:4]
    value, secure = _devices().dumps(uids), app.session_interface.get_cookie_secure(app)

    @after_this_request
    def _set(resp):
        resp.set_cookie(_known_cookie(), value, max_age=KNOWN_DAYS * 86400, httponly=True, samesite="Lax", secure=secure)
        return resp


def _check_new_credentials(username, password, need_password=True):
    if not username or len(username) > 60:
        return "Choose a username (at most 60 characters)."
    if need_password and len(password) < 8:
        return "The password needs at least 8 characters."
    return None


OPEN_ENDPOINTS = {"login_page", "api_login", "api_login_totp", "passkey_login_options", "passkey_login", "auth_status", "api_setup", "icon", "save_page", "manifest",
                  "service_worker", "healthz", "i18n_script", "passkey_script"}
KEY_ENDPOINTS = {"create_link", "list_groups"}  # all an API key may do: add links, read group names
SYNC_ENDPOINTS = {"sync_library", "sync_picture", "sync_status"}  # all a sync key may do: read its account's library (and the last one: see there)
# Everything that changes one's own links, groups or pictures: refused while the account is a
# view-only copy of another TileMark.
LIBRARY_ENDPOINTS = {"create_link", "set_thumb", "drop_thumb", "order_links", "bulk_links", "update_link", "refresh_link", "delete_link",
                     "create_group", "order_groups", "update_group", "delete_group", "add_share", "change_share", "remove_share",
                     "restore_changes", "copy_links",
                     "import_links", "merge_duplicates", "api_restore", "clear_my_links"}


def _view_only():
    if request.method not in SAFE_METHODS and request.endpoint in LIBRARY_ENDPOINTS and following(me()):
        return jsonify(error="This is a view-only copy of another TileMark. Make the change there."), 409
    return None
ADMIN_ENDPOINTS = {"list_users", "create_user", "update_user", "delete_user", "save_settings", "list_full_backups",
                   "make_full_backup_now", "download_full_backup", "restore_full_backup_api", "restore_backup_file", "mqtt_settings",
                   "backup_encryption", "reset_installation", "cloud_status", "cloud_action", "cloud_backups", "cloud_restore"}


# Requests that change something must come from TileMark's own pages (or from a client
# with no browser, such as a Shortcut with an API key). Without this, another site the
# browser counts as "the same site" (another app on the same machine on a different port,
# or a sibling subdomain) could make a signed-in browser add links, restore a backup or
# change settings, because the sign-in cookie goes along with such requests.
#  - Browsers say where a request comes from in Sec-Fetch-Site; only "same-origin" (and
#    "none": typed or bookmarked by the person) is accepted.
#  - Older browsers without it always send Origin with a request from another site; that
#    must then name the address the request went to (behind a reverse proxy the address
#    the proxy reports in X-Forwarded-Host counts too).
#  - No header at all is not a browser, and has no cookie to misuse; it passes.
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _foreign_request():
    if request.method in SAFE_METHODS:
        return False
    site = request.headers.get("Sec-Fetch-Site", "").strip().lower()
    if site:
        return site not in ("same-origin", "none")
    origin = request.headers.get("Origin", "").strip()
    if not origin:
        return False
    if origin == "null":
        return True
    o = urlsplit(origin)
    hosts = {request.host.lower()}
    hosts.update(h.strip().lower() for h in request.headers.get("X-Forwarded-Host", "").split(",") if h.strip())
    return o.netloc.lower() not in hosts


# Big uploads (more than the normal limit) are read into memory to be opened, so only one
# of them is handled at a time; a second one meanwhile is asked to try again shortly.
_big_upload = threading.Lock()


def one_big_upload(view):
    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        if (request.content_length or 0) <= app.config["MAX_CONTENT_LENGTH"]:
            return view(*args, **kwargs)
        if not _big_upload.acquire(blocking=False):
            return jsonify(error="Another large file is being handled. Try again in a moment."), 429
        try:
            return view(*args, **kwargs)
        finally:
            _big_upload.release()
    return wrapper


@app.errorhandler(413)
def too_large(e):
    limit = request.max_content_length or app.config["MAX_CONTENT_LENGTH"]
    return jsonify(error=f"This file is too large (at most {limit // MB} MB)."), 413


@app.before_request
def require_login():
    if request.endpoint in UPLOAD_LIMITS:
        request.max_content_length = UPLOAD_LIMITS[request.endpoint]
    # A request that carries an API key (the browser extension, a Shortcut, a script) is
    # judged by that key alone: the sign-in cookie is never looked at, so the cross-site
    # check below has nothing to protect. A browser never adds an Authorization header by
    # itself, so another website cannot send one it doesn't know. Edge and Chrome label the
    # browser extension's requests "Sec-Fetch-Site: none" already; this keeps the extension
    # working whatever a browser calls them, and a request with a key never falls back to
    # the cookie when the key is wrong.
    if request.endpoint in KEY_ENDPOINTS and request.headers.get("Authorization", "").startswith("Bearer "):
        g.user = key_user()
        if g.user is None:
            return jsonify(error="This API key is not valid. Create a new one in Your account → Save from anywhere."), 401
        return _view_only()
    if request.endpoint in SYNC_ENDPOINTS:  # by key only: a browser has no use for these
        g.user = key_user("sync")
        if g.user is None and g.get("wrong_kind"):
            return jsonify(error=FOLLOW_HA_KEY, sync=1, integration=1), 401
        return None if g.user else (jsonify(error="This sync key is not valid.", sync=1), 401)
    if _foreign_request():
        return jsonify(error="This request came from another website and was refused."), 403
    g.user = current_user()
    if request.endpoint in OPEN_ENDPOINTS:
        return None
    if g.user is None:
        if request.path.startswith("/api/"):
            return jsonify(error="Please sign in.", setup=setup_needed()), 401
        return redirect(base_path() + "/login")
    if request.endpoint in ADMIN_ENDPOINTS and not g.user["is_admin"]:
        return jsonify(error="Only an admin can do this."), 403
    return _view_only()


# Security headers on every answer:
#  - Content-Security-Policy: scripts only from TileMark itself. The one inline script in
#    each page is allowed by its hash (worked out once at start, from the files themselves),
#    so nothing a scraped title or a planted backup might smuggle in can run. Pictures come
#    from TileMark (thumbnails), a chosen file (blob:) or data: (the QR code); styles may be
#    inline, as the pages use style attributes. No plugins, no foreign <base>, and forms
#    only submit to TileMark.
#  - frame-ancestors 'self' / X-Frame-Options: only TileMark's own address may show it in a
#    frame. The Home Assistant sidebar counts as that address (ingress runs on Home
#    Assistant's own address). FRAME_ANCESTORS adds other addresses for anyone who embeds
#    TileMark on purpose, for example "https://ha.example.com".
#  - nosniff: a file is only ever read as the type it is sent as.
def _inline_script_hashes():
    hashes = set()
    for page in ("index.html", "login.html", "save.html"):
        with open(os.path.join(PAGES, page), encoding="utf-8") as f:
            for body in re.findall(r"<script>(.*?)</script>", f.read(), re.S):
                hashes.add("'sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode() + "'")
    return " ".join(sorted(hashes))


_FRAME_EXTRA = " ".join(a for a in os.environ.get("FRAME_ANCESTORS", "").split()
                        if re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:*]+", a))
CSP = ("default-src 'self'; script-src 'self' " + _inline_script_hashes() + "; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; connect-src 'self'; worker-src 'self'; manifest-src 'self'; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
       + (" " + _FRAME_EXTRA if _FRAME_EXTRA else ""))


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("Content-Security-Policy", CSP)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if not _FRAME_EXTRA:  # X-Frame-Options can't name other addresses; the CSP line above does
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


@app.get("/healthz")
def healthz():
    """For the Docker health check and the Home Assistant watchdog: the app answers
    and its database can be read. Says nothing else."""
    try:
        with db() as c:
            c.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
    except sqlite3.Error:
        return Response("database unavailable\n", status=503, mimetype="text/plain")
    return Response("ok\n", mimetype="text/plain")


@app.get("/login")
def login_page():
    if current_user():
        nxt = request.args.get("next", "")
        return redirect(base_path() + (nxt if nxt.startswith("/save") else "/"))
    return send_from_directory(PAGES, "login.html", max_age=0)


@app.get("/save")
def save_page():
    """The small "Save to TileMark" window (browser button, phone share). The page
    itself holds nothing private; saving still needs a sign-in."""
    return send_from_directory(PAGES, "save.html", max_age=0)


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(PAGES, "manifest.webmanifest", mimetype="application/manifest+json", max_age=0)


@app.get("/sw.js")
def service_worker():
    return send_from_directory(PAGES, "sw.js", mimetype="text/javascript", max_age=0)


@app.get("/passkey.js")
def passkey_script():
    return send_from_directory(PAGES, "passkey.js", mimetype="text/javascript", max_age=0)


LANG_DIR = os.path.join(PAGES, "lang")


def _languages():
    """The interface languages, in menu order, from pages/lang/languages.json. English is the
    base language; every other one has its own pages/lang/<code>.json with the translations."""
    with open(os.path.join(LANG_DIR, "languages.json"), encoding="utf-8") as f:
        return json.load(f)


LANG_CODES = tuple(l["code"] for l in _languages())


def _ui_language():
    """The language to show: the account's choice once signed in, otherwise the one this
    browser chose on the sign-in page (cookie), otherwise the browser's own languages.
    Returns (code, pref, source); pref is the stored choice, "" for "follow my browser"."""
    pref, source = None, "browser"
    if g.get("user"):
        prefs = _prefs(g.user["id"])
        if "lang" in prefs:
            pref, source = prefs["lang"], "account"
    if pref is None and "tm_lang" in request.cookies:
        pref, source = request.cookies["tm_lang"], "cookie"
    pref = pref if pref in LANG_CODES else ""
    code = pref or request.accept_languages.best_match(LANG_CODES) or "en"
    return code, pref, source


@app.get("/i18n.js")
def i18n_script():
    """The translation code with only the chosen language's texts in front of it."""
    code, pref, source = _ui_language()
    dictionary = {}
    if code != "en":
        with open(os.path.join(LANG_DIR, code + ".json"), encoding="utf-8") as f:
            dictionary = json.load(f)
    data = {"lang": code, "pref": pref, "from": source, "languages": _languages(), "dict": dictionary}
    with open(os.path.join(PAGES, "i18n.js"), encoding="utf-8") as f:
        code_js = f.read()
    body = "self.TM_I18N_DATA = " + json.dumps(data, ensure_ascii=False).replace("</", "<\\/") + ";\n" + code_js
    resp = app.response_class(body, mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Vary"] = "Cookie, Accept-Language"
    return resp


@app.get("/icon-<name>.png")
def icon(name):
    if not re.fullmatch(r"[a-z0-9-]+", name):
        return jsonify(error="Not found"), 404
    return send_from_directory(PAGES, f"icon-{name}.png", max_age=86400)


@app.get("/api/auth")
def auth_status():
    u = g.user
    return jsonify(signed_in=bool(u), setup=not u and setup_needed(),
                   username=u["username"] if u else "", is_admin=bool(u and u["is_admin"]),
                   has_key=bool(u) and _key_count(u["id"]) > 0, api_keys=_key_count(u["id"]) if u else 0, ha=bool(u) and via_ingress(), ha_app=HA_APP,
                   totp=bool(u and u["totp_secret"]), recovery_left=_recovery_left(u) if u else 0, version=APP_VERSION,
                   personal_key=bool(u and u["uk_pub"]), passkeys=_passkey_count(u["id"]) if u else 0)


@app.post("/api/setup")
def api_setup():
    """Create the first account (an admin). Only possible while there is no account;
    links saved before (an open 1.0 installation) become this account's."""
    d = request.get_json(force=True, silent=True) or {}
    user, pw = str(d.get("username", "")).strip(), str(d.get("password", ""))
    problem = _check_new_credentials(user, pw)
    if problem:
        return jsonify(error=problem), 400
    if not setup_needed():
        return jsonify(error="TileMark is already set up. Sign in instead."), 409
    ip = _client()
    wait = _wait_seconds(ip)
    if wait:
        return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
    ok = _same_code(d.get("code", ""), setup_code())
    _note_login(ip, ok)
    if not ok:
        return jsonify(error="That setup code is not right. It is shown in the container log "
                             "(docker logs tilemark, or the log in Dockge). On Proxmox: tilemark setup-code.", code=True), 403
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("BEGIN IMMEDIATE")  # two browsers racing: only one wins
        if con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            con.execute("ROLLBACK")
            return jsonify(error="TileMark is already set up. Sign in instead."), 409
        uid = con.execute("INSERT INTO users (username, pw_hash, is_admin, ver, created_at) VALUES (?,?,1,?,?)",
                          (user, _hash(pw), secrets.token_hex(16), int(time.time()))).lastrowid
        personal_key_set(con, uid, pw)
        con.execute("UPDATE groups SET user_id=? WHERE user_id IS NULL", (uid,))
        con.execute("UPDATE links SET user_id=? WHERE user_id IS NULL", (uid,))
        con.execute("DELETE FROM settings WHERE key='setup_code'")
        row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        con.execute("COMMIT")
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()
    _sign_in(row)
    _remember_device(row["id"])
    session.permanent = True
    return jsonify(ok=True), 201


@app.post("/api/login")
def api_login():
    d = request.get_json(force=True, silent=True) or {}
    ip, name = _client(), str(d.get("username", "")).strip()
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
    account = _account_key(name)
    wait = _wait_seconds(ip, account, known=bool(row) and _known_device(row["id"]))
    if wait:
        return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
    ok = check_password_hash(row["pw_hash"] if row else _DUMMY_HASH, str(d.get("password", ""))) and row is not None
    _note_login(ip, ok, account)
    if not ok:
        return jsonify(error="Wrong username or password."), 401
    keys_on_sign_in(row["id"], str(d.get("password", "")))  # the only moment the password is known
    if row["totp_secret"]:  # password right; the code comes next (5 minutes to enter it)
        session.clear()
        session["pending"] = {"uid": row["id"], "ver": row["ver"], "exp": int(time.time()) + 300,
                              "remember": bool(d.get("remember"))}
        return jsonify(totp=True)
    _sign_in(row)
    _remember_device(row["id"])
    session.permanent = bool(d.get("remember"))  # otherwise the cookie ends with the browser session
    return jsonify(ok=True)


@app.post("/api/login/totp")
def api_login_totp():
    d = request.get_json(force=True, silent=True) or {}
    pend = session.get("pending") or {}
    if not pend or pend.get("exp", 0) < time.time():
        session.pop("pending", None)
        return jsonify(error="That took too long. Enter your password again.", restart=True), 401
    ip = _client()
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (pend["uid"],)).fetchone()
    if not row or row["ver"] != pend["ver"] or not row["totp_secret"]:
        session.pop("pending", None)
        return jsonify(error="Enter your password again.", restart=True), 401
    account = _account_key(row["username"])
    wait = _wait_seconds(ip, account, known=_known_device(row["id"]))
    if wait:
        return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("BEGIN IMMEDIATE")  # two requests with the same code: only the first one counts
        row = con.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        step = totp_check(row["totp_secret"], d.get("code"), row["totp_last"])
        if step is not None:
            con.execute("UPDATE users SET totp_last=? WHERE id=?", (step, row["id"]))
        ok = step is not None or _use_recovery_code(con, row, d.get("code"))
        con.execute("COMMIT")
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()
    _note_login(ip, ok, account)
    if not ok:
        return jsonify(error="That code is not right."), 401
    _sign_in(row)
    _remember_device(row["id"])
    session.permanent = bool(pend.get("remember"))
    return jsonify(ok=True)


@app.post("/api/logout")
def api_logout():
    if session.get("sid"):
        with db() as c:
            c.execute("DELETE FROM sessions WHERE id=?", (_sid_hash(session["sid"]),))
    session.clear()
    return jsonify(ok=True)


@app.get("/api/sessions")
def list_sessions():
    with db() as c:
        rows = c.execute("SELECT id, created_at, last_seen, ua, ip FROM sessions WHERE user_id=? ORDER BY last_seen DESC",
                         (me(),)).fetchall()
    cur = _current_sid_hash()
    return jsonify(sessions=[dict(r) | {"current": bool(cur) and r["id"] == cur} for r in rows])


@app.delete("/api/sessions/<sid>")
def end_session(sid):
    with db() as c:
        n = c.execute("DELETE FROM sessions WHERE id=? AND user_id=?", (sid, me())).rowcount
    return (jsonify(ok=True), 200) if n else (jsonify(error="Not found"), 404)


@app.post("/api/sessions/others")
def end_other_sessions():
    """Signs out every other device of this account (this one stays signed in)."""
    _end_other_sessions(me(), _current_sid_hash())
    return jsonify(ok=True)


@app.post("/api/totp/setup")
def totp_setup():
    """Starts turning on two-factor sign-in: a new secret, shown as a QR code. It only
    takes effect after a code from the app has been confirmed (totp/enable)."""
    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    set_user_setting(me(), "totp_pending", json.dumps({"secret": secret, "exp": int(time.time()) + 900}))
    label = f"TileMark:{g.user['username']}"
    uri = f"otpauth://totp/{requests.utils.quote(label)}?secret={secret}&issuer=TileMark&digits={TOTP_DIGITS}&period={TOTP_STEP}"
    qr = segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#000", light="#fff")
    return jsonify(secret=secret, uri=uri, qr=qr)


@app.post("/api/totp/enable")
def totp_enable():
    d = request.get_json(force=True, silent=True) or {}
    try:
        pend = json.loads(get_user_setting(me(), "totp_pending", "{}"))
    except ValueError:
        pend = {}
    if not pend.get("secret") or pend.get("exp", 0) < time.time():
        return jsonify(error="Start again: the QR code has expired."), 400
    step = totp_check(pend["secret"], d.get("code"))
    if step is None:
        return jsonify(error="That code is not right. Check that the time on your phone is correct."), 400
    codes, hashes = _new_recovery_codes()
    with db() as c:
        c.execute("UPDATE users SET totp_secret=?, totp_last=?, recovery=? WHERE id=?", (pend["secret"], step, hashes, me()))
        c.execute("DELETE FROM user_settings WHERE user_id=? AND key='totp_pending'", (me(),))
    return jsonify(ok=True, recovery=codes)


def _password_or_ha(d):
    return via_ingress() or check_password_hash(g.user["pw_hash"], str(d.get("current_password", "")))


@app.delete("/api/totp")
def totp_disable():
    d = request.get_json(force=True, silent=True) or {}
    if not _password_or_ha(d):
        return jsonify(error="The current password is not correct."), 403
    with db() as c:
        c.execute("UPDATE users SET totp_secret='', totp_last=0, recovery='' WHERE id=?", (me(),))
    return jsonify(ok=True)


@app.post("/api/totp/recovery")
def totp_new_recovery():
    """New recovery codes; the old ones stop working."""
    d = request.get_json(force=True, silent=True) or {}
    if not g.user["totp_secret"]:
        return jsonify(error="Two-factor sign-in is not on."), 400
    if not _password_or_ha(d):
        return jsonify(error="The current password is not correct."), 403
    codes, hashes = _new_recovery_codes()
    with db() as c:
        c.execute("UPDATE users SET recovery=? WHERE id=?", (hashes, me()))
    return jsonify(ok=True, recovery=codes)


# ---------------------------------------------------------------- passkeys
# Sign in without a password: the phone, computer or security key proves it's you with its
# own unlock (face, fingerprint or PIN). That counts as two factors at once, so the
# authenticator-app code isn't asked after a passkey. The password keeps working.
#
# Browsers allow passkeys only on an HTTPS address with a name (or http://localhost), never
# on an IP address or plain http, and a passkey belongs to the exact name it was made on
# (its "RP ID"): one made on links.example.org doesn't work on another address. Inside the
# Home Assistant sidebar they aren't offered (Home Assistant has signed the person in).
#
# Where a request comes from is taken from the browser's Origin header. The check on
# requests from other sites (_foreign_request) has already made sure it is this page.
PASSKEY_TIMEOUT = 180  # seconds to finish a passkey ceremony


def _passkey_origin():
    """(origin, rp_id) of the page asking, or None where browsers don't allow passkeys."""
    origin = request.headers.get("Origin", "").strip()
    try:
        o = urlsplit(origin)
        host = (o.hostname or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    if o.scheme != "https" and not (o.scheme == "http" and host == "localhost"):
        return None
    return origin, host


NO_PASSKEY_HERE = "Passkeys only work on TileMark's HTTPS address with a name, not on an IP address or plain http."


def _key_count(uid):
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM api_keys WHERE user_id=? AND scope=''", (uid,)).fetchone()[0]


def _passkey_count(uid):
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM passkeys WHERE user_id=?", (uid,)).fetchone()[0]


def _user_handle(uid):
    """The random id a passkey stores for its account (never the username or the row id)."""
    with db() as c:
        row = c.execute("SELECT pk_handle FROM users WHERE id=?", (uid,)).fetchone()
        if row and row["pk_handle"]:
            return row["pk_handle"]
        handle = bytes_to_base64url(secrets.token_bytes(16))
        c.execute("UPDATE users SET pk_handle=? WHERE id=?", (handle, uid))
        return handle


_used_challenges, _used_lock = {}, threading.Lock()


def _pending(key):
    """A passkey ceremony started by this browser, taken out of the session. Each challenge
    works once: the session lives in the browser's cookie, so the server also remembers the
    challenges already used until they expire (an old copy of the cookie can't replay one)."""
    pend = session.pop(key, None) or {}
    now = time.time()
    if pend.get("exp", 0) < now or not pend.get("challenge"):
        return None
    with _used_lock:
        for ch in [c for c, exp in _used_challenges.items() if exp < now]:
            del _used_challenges[ch]
        if pend["challenge"] in _used_challenges:
            return None
        _used_challenges[pend["challenge"]] = pend["exp"]
    return pend


@app.post("/api/passkeys/options")
def passkey_register_options():
    """Starts adding a passkey to your account. Needs the current password: a new way into
    the account must not be addable by whoever finds a signed-in browser."""
    d = request.get_json(force=True, silent=True) or {}
    if via_ingress():
        return jsonify(error="Add passkeys on TileMark's own HTTPS address; inside Home Assistant they are not used."), 400
    if not check_password_hash(g.user["pw_hash"], str(d.get("current_password", ""))):
        return jsonify(error="The current password is not correct."), 403
    where = _passkey_origin()
    if not where:
        return jsonify(error=NO_PASSKEY_HERE), 400
    origin, rp_id = where
    with db() as c:
        mine = [r["id"] for r in c.execute("SELECT id FROM passkeys WHERE user_id=? AND rp_id=?", (me(), rp_id))]
    opts = webauthn.generate_registration_options(
        rp_id=rp_id, rp_name="TileMark", user_name=g.user["username"], user_display_name=g.user["username"],
        user_id=base64url_to_bytes(_user_handle(me())), timeout=PASSKEY_TIMEOUT * 1000,
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(i)) for i in mine],
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                               user_verification=UserVerificationRequirement.REQUIRED))
    session["pk_reg"] = {"challenge": bytes_to_base64url(opts.challenge), "origin": origin, "rp_id": rp_id,
                         "uid": me(), "exp": int(time.time()) + PASSKEY_TIMEOUT}
    return Response(options_to_json(opts), mimetype="application/json")


@app.post("/api/passkeys")
def passkey_register():
    """Finishes adding a passkey: checks what the device sent and stores its public key."""
    d = request.get_json(force=True, silent=True) or {}
    pend = _pending("pk_reg")
    where = _passkey_origin()
    if not pend or pend.get("uid") != me() or not where or where[0] != pend["origin"]:
        return jsonify(error="That took too long. Start again."), 400
    try:
        v = webauthn.verify_registration_response(
            credential=d.get("credential"), expected_challenge=base64url_to_bytes(pend["challenge"]),
            expected_rp_id=pend["rp_id"], expected_origin=pend["origin"], require_user_verification=True)
    except Exception as e:
        app.logger.info("passkey registration refused: %s", e)
        return jsonify(error="The passkey could not be checked. Try again."), 400
    name = re.sub(r"\s+", " ", str(d.get("name") or "")).strip()[:60] or "Passkey"
    try:
        with db() as c:
            c.execute("INSERT INTO passkeys (id, user_id, public_key, sign_count, rp_id, name, created_at) VALUES (?,?,?,?,?,?,?)",
                      (bytes_to_base64url(v.credential_id), me(), bytes_to_base64url(v.credential_public_key), v.sign_count,
                       pend["rp_id"], name, int(time.time())))
    except sqlite3.IntegrityError:
        return jsonify(error="This passkey is already added."), 409
    return jsonify(ok=True), 201


@app.get("/api/passkeys")
def list_passkeys():
    with db() as c:
        rows = c.execute("SELECT id, name, rp_id, created_at, last_used FROM passkeys WHERE user_id=? ORDER BY created_at",
                         (me(),)).fetchall()
    return jsonify(passkeys=[dict(r) for r in rows])


@app.patch("/api/passkeys/<cid>")
def rename_passkey(cid):
    d = request.get_json(force=True, silent=True) or {}
    name = re.sub(r"\s+", " ", str(d.get("name") or "")).strip()[:60]
    if not name:
        return jsonify(error="Give the passkey a name."), 400
    with db() as c:
        n = c.execute("UPDATE passkeys SET name=? WHERE id=? AND user_id=?", (name, cid, me())).rowcount
    return (jsonify(ok=True), 200) if n else (jsonify(error="Not found"), 404)


@app.delete("/api/passkeys/<cid>")
def delete_passkey(cid):
    with db() as c:
        n = c.execute("DELETE FROM passkeys WHERE id=? AND user_id=?", (cid, me())).rowcount
        if n:
            _remember_removed(c, _key_hash(cid))
    return (jsonify(ok=True), 200) if n else (jsonify(error="Not found"), 404)


@app.post("/api/login/passkey/options")
def passkey_login_options():
    """Starts signing in with a passkey. No username: the device offers the passkeys it
    holds for this address, and the one chosen says which account it belongs to."""
    where = _passkey_origin()
    if not where:
        return jsonify(error=NO_PASSKEY_HERE), 400
    origin, rp_id = where
    opts = webauthn.generate_authentication_options(rp_id=rp_id, timeout=PASSKEY_TIMEOUT * 1000,
                                                    user_verification=UserVerificationRequirement.REQUIRED)
    session["pk_auth"] = {"challenge": bytes_to_base64url(opts.challenge), "origin": origin,
                          "exp": int(time.time()) + PASSKEY_TIMEOUT}
    return Response(options_to_json(opts), mimetype="application/json")


@app.post("/api/login/passkey")
def passkey_login():
    d = request.get_json(force=True, silent=True) or {}
    pend = _pending("pk_auth")
    where = _passkey_origin()
    if not pend or not where or where[0] != pend["origin"]:
        return jsonify(error="That took too long. Try again."), 400
    ip = _client()
    wait = _wait_seconds(ip)
    if wait:
        return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
    cred = d.get("credential") if isinstance(d.get("credential"), dict) else {}
    with db() as c:
        row = c.execute("SELECT p.*, u.username, u.pk_handle FROM passkeys p JOIN users u ON u.id = p.user_id WHERE p.id=?",
                        (str(cred.get("id", "")),)).fetchone()
    if not row:
        _note_login(ip, False)
        return jsonify(error="This passkey isn't known here. It may have been removed, or it belongs to another TileMark."), 401
    account = _account_key(row["username"])
    wait = _wait_seconds(ip, account, known=_known_device(row["user_id"]))
    if wait:
        return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
    handle = str((cred.get("response") or {}).get("userHandle") or "")
    host = where[1]
    try:
        # the page must be on the passkey's own address (or below it): browsers already
        # guarantee this, and TileMark checks it as well
        if host != row["rp_id"] and not host.endswith("." + row["rp_id"]):
            raise ValueError(f"passkey for {row['rp_id']} used on {host}")
        if handle and not secrets.compare_digest(handle.rstrip("="), row["pk_handle"]):
            raise ValueError("user handle does not match")
        v = webauthn.verify_authentication_response(
            credential=cred, expected_challenge=base64url_to_bytes(pend["challenge"]), expected_rp_id=row["rp_id"],
            expected_origin=pend["origin"], credential_public_key=base64url_to_bytes(row["public_key"]),
            credential_current_sign_count=row["sign_count"], require_user_verification=True)
    except Exception as e:
        app.logger.info("passkey sign-in refused: %s", e)
        _note_login(ip, False, account)
        return jsonify(error="The passkey could not be checked. Try again."), 401
    with db() as c:
        c.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?", (v.new_sign_count, int(time.time()), row["id"]))
        user = c.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
    _note_login(ip, True, account)
    _sign_in(user)
    _remember_device(user["id"])
    session.permanent = bool(d.get("remember"))
    return jsonify(ok=True)


@app.post("/api/account")
def update_account():
    """Change your own username and/or password. Needs the current password, except
    inside Home Assistant (already signed in there; an account made by HA has none
    until one is set here, for the direct port)."""
    d = request.get_json(force=True, silent=True) or {}
    if not via_ingress() and not check_password_hash(g.user["pw_hash"], str(d.get("current_password", ""))):
        return jsonify(error="The current password is not correct."), 403
    user, pw = str(d.get("username", "")).strip(), str(d.get("password", ""))
    problem = _check_new_credentials(user, pw, need_password=bool(pw))
    if problem:
        return jsonify(error=problem), 400
    with db() as c:
        try:
            c.execute("UPDATE users SET username=? WHERE id=?", (user, me()))
        except sqlite3.IntegrityError:
            return jsonify(error="That username is already taken."), 409
        if pw:  # new value signs every other device out
            c.execute("UPDATE users SET pw_hash=?, ver=? WHERE id=?", (_hash(pw), secrets.token_hex(16), me()))
            # with the old password the personal key is only re-locked, so backups and access stay
            personal_key_set(c, me(), pw, None if via_ingress() else str(d.get("current_password", "")))
        row = c.execute("SELECT * FROM users WHERE id=?", (me(),)).fetchone()
    if not via_ingress():
        _sign_in(row)
        session.permanent = True
    if pw:  # a new password signs out every other device
        _end_other_sessions(me(), _current_sid_hash())
    return jsonify(ok=True)


# API keys: an account can have several, one for each thing that saves links (the iPhone
# Shortcut, the browser extension on each computer, a script), so one can be removed
# without breaking the others. Every key can do the same two things (add a link, read
# group names); a key is shown once, and only its hash is stored.
MAX_API_KEYS = 20
OLD_KEY_NAME = "Default"  # name of a key made before 2.11, when there was only one


def _key_scope(d):
    return "sync" if d.get("scope") == "sync" else ""  # a sync key reads this account's library, see "a copy of another TileMark"


def _key_name(d):
    return re.sub(r"\s+", " ", str(d.get("name", ""))).strip()[:60]


@app.get("/api/apikeys")
def list_api_keys():
    with db() as c:
        rows = c.execute("SELECT id, name, prefix, created_at, last_used, last_ip, last_app, status, every FROM api_keys WHERE user_id=? AND scope=? ORDER BY created_at, id",
                         (me(), _key_scope(request.args))).fetchall()
    # connected: by this server's clock, which the browser's may differ from
    return jsonify(keys=[{**dict(r), "connected": _still_asks(r)} for r in rows], max=MAX_API_KEYS)


@app.post("/api/apikeys")
def make_api_key():
    """Create a new key next to the ones you have. It is shown once; only its hash is stored."""
    d = request.get_json(force=True, silent=True) or {}
    name = _key_name(d)
    if not name:
        return jsonify(error="Give the key a name, for example iPhone or Edge on the laptop."), 400
    scope = _key_scope(d)
    # chosen when the key is made and never changed: a key another TileMark may have can't become one
    status = scope == "sync" and d.get("status") is True
    if status and not g.user["is_admin"]:  # the status is about the whole installation
        return jsonify(error="Only an admin can do this."), 403
    key = ("tmsync_" if scope else "tm_") + secrets.token_urlsafe(32)
    with db() as c:
        if c.execute("SELECT COUNT(*) FROM api_keys WHERE user_id=? AND scope=?", (me(), scope)).fetchone()[0] >= MAX_API_KEYS:
            return jsonify(error="You have the most API keys an account can have. Remove one you no longer use first."), 400
        if c.execute("SELECT 1 FROM api_keys WHERE user_id=? AND name=? COLLATE NOCASE AND scope=?", (me(), name, scope)).fetchone():
            return jsonify(error="You already have a key with that name."), 409
        kid = c.execute("INSERT INTO api_keys (user_id, name, hash, prefix, created_at, scope, status) VALUES (?,?,?,?,?,?,?)",
                        (me(), name, _key_hash(key), key[:11] if scope else key[:7], int(time.time()), scope, int(status))).lastrowid
    if scope:
        mqtt.reannounce()  # the follower gets its own entity
    return jsonify(key=key, id=kid, name=name)


@app.patch("/api/apikeys/<int:kid>")
def rename_api_key(kid):
    name = _key_name(request.get_json(force=True, silent=True) or {})
    if not name:
        return jsonify(error="Give the key a name, for example iPhone or Edge on the laptop."), 400
    with db() as c:
        if c.execute("SELECT 1 FROM api_keys WHERE user_id=? AND name=? COLLATE NOCASE AND id != ? "
                     "AND scope=(SELECT scope FROM api_keys WHERE id=?)", (me(), name, kid, kid)).fetchone():
            return jsonify(error="You already have a key with that name."), 409
        n = c.execute("UPDATE api_keys SET name=? WHERE id=? AND user_id=?", (name, kid, me())).rowcount
    mqtt.reannounce()
    return (jsonify(ok=True), 200) if n else (jsonify(error="Not found"), 404)


@app.delete("/api/apikeys/<int:kid>")
def drop_api_key(kid):
    """Removes one key: whatever uses it stops working, the other keys keep working."""
    with db() as c:
        row = c.execute("SELECT hash FROM api_keys WHERE id=? AND user_id=?", (kid, me())).fetchone()
        if row:
            _remember_removed(c, row["hash"])
        n = c.execute("DELETE FROM api_keys WHERE id=? AND user_id=?", (kid, me())).rowcount
    mqtt.reannounce()
    return (jsonify(ok=True), 200) if n else (jsonify(error="Not found"), 404)


@app.post("/api/account/clear")
def clear_my_links():
    """Deletes all your own links, groups and pictures; the account itself stays. Needs the
    current password (inside Home Assistant, Home Assistant has signed you in already)."""
    d = request.get_json(force=True, silent=True) or {}
    if not _password_or_ha(d):
        return jsonify(error="The current password is not correct."), 403
    with db() as c:
        thumbs = [r["thumb"] for r in c.execute("SELECT thumb FROM links WHERE user_id=? AND thumb != ''", (me(),))]
        thumbs += change_thumbs(c, "owner_id=?", (me(),))
        links = c.execute("DELETE FROM links WHERE user_id=?", (me(),)).rowcount
        groups = c.execute("SELECT COUNT(*) FROM groups WHERE user_id=?", (me(),)).fetchone()[0]
        c.execute("DELETE FROM groups WHERE user_id=?", (me(),))
    prefs = _prefs(me())  # choices that point at links or groups that are gone
    for key in ("defgroup", "dupok", "sorts"):
        prefs.pop(key, None)
    set_user_setting(me(), "ui", json.dumps(prefs))
    for name in thumbs:
        _remove_thumb(name)
    return jsonify(ok=True, links=links, groups=groups)


# ------------------------------------------------------------ admin: users
def _admins(c):
    return c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0]


@app.get("/api/users")
def list_users():
    with db() as c:
        rows = c.execute("SELECT u.id, u.username, u.is_admin, u.created_at, u.totp_secret != '' AS totp, "
                         "(SELECT COUNT(*) FROM links l WHERE l.user_id=u.id) AS links "
                         "FROM users u ORDER BY u.username").fetchall()
    return jsonify(users=[dict(r) | {"me": r["id"] == me()} for r in rows])


@app.post("/api/users")
def create_user():
    d = request.get_json(force=True, silent=True) or {}
    user, pw = str(d.get("username", "")).strip(), str(d.get("password", ""))
    problem = _check_new_credentials(user, pw)
    if problem:
        return jsonify(error=problem), 400
    with db() as c:
        try:
            uid = c.execute("INSERT INTO users (username, pw_hash, is_admin, ver, created_at) VALUES (?,?,?,?,?)",
                            (user, _hash(pw), 1 if d.get("is_admin") else 0, secrets.token_hex(16),
                             int(time.time()))).lastrowid
        except sqlite3.IntegrityError:
            return jsonify(error="That username is already taken."), 409
        personal_key_set(c, uid, pw)
    return jsonify(id=uid), 201


@app.patch("/api/users/<int:uid>")
def update_user(uid):
    """Rename, set a new password (signs that user out everywhere), change admin rights,
    or turn off their two-factor sign-in ("totp": false, for a lost phone)."""
    d = request.get_json(force=True, silent=True) or {}
    user = str(d.get("username") or "").strip() if "username" in d else None
    pw = str(d.get("password") or "")
    make = (1 if d["is_admin"] else 0) if "is_admin" in d else None
    if user is not None and _check_new_credentials(user, "", need_password=False):
        return jsonify(error=_check_new_credentials(user, "", need_password=False)), 400
    if pw and len(pw) < 8:
        return jsonify(error="The password needs at least 8 characters."), 400
    with db() as c:  # everything is checked before the first change
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            return jsonify(error="Not found"), 404
        if make == 0 and row["is_admin"] and _admins(c) <= 1:
            return jsonify(error="TileMark needs at least one admin."), 400
        if user is not None and c.execute("SELECT 1 FROM users WHERE username=? AND id != ?", (user, uid)).fetchone():
            return jsonify(error="That username is already taken."), 409
        if user is not None:
            c.execute("UPDATE users SET username=? WHERE id=?", (user, uid))
        if pw:  # a new personal key: the old one was locked with a password nobody here knows
            c.execute("UPDATE users SET pw_hash=?, ver=? WHERE id=?", (_hash(pw), secrets.token_hex(16), uid))
            personal_key_set(c, uid, pw)
        if make is not None:
            c.execute("UPDATE users SET is_admin=? WHERE id=?", (make, uid))
            if not make:
                c.execute("DELETE FROM bk_grants WHERE user_id=?", (uid,))
        if d.get("totp") is False:
            c.execute("UPDATE users SET totp_secret='', totp_last=0, recovery='' WHERE id=?", (uid,))
        if pw:
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        fresh = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if uid == me() and pw and not via_ingress():  # keep the admin who changed their own password signed in here
        _sign_in(fresh)
    return jsonify(ok=True)


@app.delete("/api/users/<int:uid>")
def delete_user(uid):
    """Removes the account with all its links, groups and pictures."""
    if uid == me():
        return jsonify(error="You cannot remove your own account."), 400
    with db() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
            return jsonify(error="Not found"), 404
        thumbs = [r["thumb"] for r in c.execute("SELECT thumb FROM links WHERE user_id=? AND thumb != ''", (uid,))]
        thumbs += change_thumbs(c, "owner_id=?", (uid,))
        c.execute("DELETE FROM links WHERE user_id=?", (uid,))
        c.execute("DELETE FROM groups WHERE user_id=?", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
    for name in thumbs:
        _remove_thumb(name)
    _forget_aside(uid)
    for path in glob.glob(os.path.join(glob.escape(FOLLOW_DIR), f"{int(uid)}-*.zip")):
        os.remove(path)
    return jsonify(ok=True)


# --------------------------------------------------------------------- api
@app.get("/")
def index():
    return send_from_directory(PAGES, "index.html", max_age=0)


@app.get("/thumbs/<path:name>")
def thumbs(name):
    name = os.path.basename(name)
    with db() as c:
        mine = c.execute("SELECT 1 FROM links WHERE thumb=? AND user_id=?", (name, me())).fetchone() or c.execute(
            "SELECT 1 FROM links l JOIN groups g ON g.id = l.group_id AND g.user_id = l.user_id " + SHARE_OF +
            "WHERE l.thumb=? AND s.user_id=?",
            (name, me())).fetchone()  # a picture of a link in a group shared with this user
    if not mine:
        return jsonify(error="Not found"), 404
    resp = send_from_directory(THUMB_DIR, name, max_age=31536000)
    resp.cache_control.public = False  # never kept by a shared cache: it belongs to one user
    resp.cache_control.private = True
    return resp


PREF_KEYS = {"layout": ("panel", "sections"), "theme": ("system", "light", "dark"), "style": ("classic", "workshop"),
             "start": ("empty", "last"),
             "thumb": ("xs", "s", "m", "l"), "open": ("new", "same"),
             "lang": ("",) + LANG_CODES}  # "" = follow the browser
SORT_MODES = ("manual", "newest", "oldest", "name", "site")


def _prefs(uid):
    try:
        return json.loads(get_user_setting(uid, "ui", "{}"))
    except ValueError:
        return {}


@app.get("/api/state")
def state():
    uid = me()
    with db() as c:
        groups = [dict(r) for r in c.execute(
            "SELECT g.*, (SELECT COUNT(*) FROM group_shares s WHERE s.group_id = g.id) AS shares, "
            "(SELECT COUNT(*) FROM share_changes h WHERE h.group_id = g.id) AS changes "
            "FROM groups g WHERE g.user_id=? ORDER BY g.position, g.id", (uid,))]
        links = [dict(r) for r in c.execute("SELECT * FROM links WHERE user_id=? ORDER BY position, id DESC", (uid,))]
        shared_groups, shared_links = shared_with_me(c, uid)
    with _check_lock:
        check = dict(_check)
    if not (check["uid"] == uid or (check["uid"] is None and g.user["is_admin"])):
        check.update(done=0, total=0)  # someone else's check: only say that one is running
    if not (check["problem_uid"] == uid or (check["problem_uid"] is None and g.user["is_admin"])):
        check.update(problem="", problem_at=0, problem_n=0)  # a problem with someone else's check
    for key in ("uid", "problem_uid"):
        check.pop(key)
    check.update(enabled=get_setting("linkcheck", "on") == "on",
                 last=max(int(get_setting("linkcheck_last", "0")), int(get_user_setting(uid, "linkcheck_last", "0"))))
    out = dict(groups=groups, links=links, shared_groups=shared_groups, shared_links=shared_links, check=check, prefs=_prefs(uid), version=APP_VERSION,
               following=_follow_status(uid),
               me={"username": g.user["username"], "is_admin": bool(g.user["is_admin"]),
                   "share_list": share_list_for(g.user)})
    if g.user["is_admin"]:
        out["admin"] = {"fetch_private": fetch_private(), "share_list": get_setting("share_list", "off") == "on",
                        "daily_backup": daily_backup_on(),
                        "backup_last": int(get_setting("backup_last", "0")), "backups": len(list_backups()),
                        "ha_app": HA_APP}
    return jsonify(out)


@app.put("/api/prefs")
def save_prefs():
    """Layout, appearance and sort choices, kept on the server so every device of
    this user sees the same."""
    d = request.get_json(force=True, silent=True) or {}
    prefs = _prefs(me())
    for key, allowed in PREF_KEYS.items():
        if d.get(key) in allowed:
            prefs[key] = d[key]
    if "defgroup" in d:  # default group of the "add" box: one of your groups, or none
        with db() as c:
            gid = own_group(c, me(), d["defgroup"]) if d["defgroup"] else None
        prefs["defgroup"] = str(gid) if gid else ""
    if isinstance(d.get("dupok"), list):  # sets of links marked "not duplicates" in the Duplicates list
        prefs["dupok"] = [sorted({int(i) for i in grp if isinstance(i, int)})[:50]
                          for grp in d["dupok"][:500] if isinstance(grp, list)]
    if isinstance(d.get("sorts"), dict):
        prefs["sorts"] = {str(k)[:40]: v for k, v in list(d["sorts"].items())[:500] if v in SORT_MODES}
    set_user_setting(me(), "ui", json.dumps(prefs))
    return jsonify(ok=True, prefs=prefs)


@app.post("/api/settings")
def save_settings():
    """Settings for the whole installation (admin only)."""
    d = request.get_json(force=True, silent=True) or {}
    if "linkcheck" in d:
        set_setting("linkcheck", "on" if d["linkcheck"] else "off")
    if "fetch_private" in d:
        set_setting("fetch_private", "on" if d["fetch_private"] else "off")
    if "daily_backup" in d:
        set_setting("daily_backup", "on" if d["daily_backup"] else "off")
        mqtt.reload()  # its sensors appear or leave
    if "share_list" in d:
        set_setting("share_list", "on" if d["share_list"] else "off")
    return jsonify(ok=True)


@app.post("/api/linkcheck")
def start_link_check():
    """"Check now". For an admin it checks every account, the same as the weekly run, so
    Home Assistant's "Last link check" and "Link check" event always mean all links were
    checked. Other accounts check only their own links, which Home Assistant doesn't report."""
    if not run_link_check(None if g.user["is_admin"] else me()):
        return jsonify(error="A check is already running."), 409
    return jsonify(ok=True)


PICTURE_COLS = ("thumb", "thumb_kind", "custom_thumb")
PAGE_COLS = ("url", "ukey", "final_key", "title", "custom_title", "description") + PICTURE_COLS  # all that comes with an address


def _before(row, cols):
    return {k: row[k] for k in cols}


def _taken(c, share, url, key, skip=0):
    """Why someone can't put this address in a shared group, as an error response, or None. Only
    a link inside that group is named: where else the owner has a page is not theirs to see."""
    dup = c.execute("SELECT l.id, l.url, l.title, l.group_id FROM links l JOIN groups g ON g.id = l.group_id "
                    "WHERE COALESCE(g.parent_id, g.id)=? AND (l.ukey=? OR l.final_key=?) AND l.id != ? ORDER BY l.id LIMIT 1",
                    (share["share_id"], key, key, skip)).fetchone()
    if dup:
        return jsonify(error=f"This page is already saved in this group: {dup['title'] or dup['url']}"), 409
    if c.execute("SELECT 1 FROM links WHERE user_id=? AND url=? AND id != ?", (share["owner_id"], url, skip)).fetchone():
        return jsonify(error="The owner of this group already has this link in another place, so it can't be added here."), 409
    return None


def own_link(c, link_id):
    return c.execute("SELECT * FROM links WHERE id=? AND user_id=?", (link_id, me())).fetchone()


@app.post("/api/links/<int:link_id>/thumb")
def set_thumb(link_id):
    """Use an uploaded picture for this link, in place of the fetched one."""
    f = request.files.get("file")
    with db() as c:
        row, _ = edit_link(c, me(), link_id)
    if not row or not f:
        return jsonify(error="Not found" if not row else "Choose a picture."), 404 if not row else 400
    name = _save_thumb(link_id, f.read(20_000_000), "image")
    if not name:
        return jsonify(error="That file is not a usable picture (it may be too small or not an image)."), 400
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row, share = edit_link(c, me(), link_id)  # again: saving the picture took a moment
        if row:
            c.execute("UPDATE links SET thumb=?, thumb_kind='image', custom_thumb=1 WHERE id=?", (name, link_id))
            if share:
                note_change(c, share, "edit", row, _before(row, PICTURE_COLS), pictures=True)
    if not row:
        _remove_thumb(name)
        return jsonify(error="Not found"), 404
    if row["thumb"] and row["thumb"] != name:
        _remove_thumb(row["thumb"])
    return jsonify(ok=True)


@app.delete("/api/links/<int:link_id>/thumb")
def drop_thumb(link_id):
    """Forget the own picture and fetch the site's one again."""
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row, share = edit_link(c, me(), link_id)
        if not row:
            return jsonify(error="Not found"), 404
        c.execute("UPDATE links SET custom_thumb=0, status='pending' WHERE id=?", (link_id,))
        if share and row["custom_thumb"]:
            note_change(c, share, "edit", row, _before(row, PICTURE_COLS), pictures=True)
    queue(link_id)
    return jsonify(ok=True)


@app.post("/api/links")
def create_link():
    d = request.get_json(force=True, silent=True) or {}
    url = normalize_url(d.get("url"))
    if not url:
        return jsonify(error="That does not look like a web link."), 400
    title, note = str(d.get("title") or "").strip()[:300], str(d.get("note") or "").strip()[:2000]
    uid = me()
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        share = edit_group(c, uid, d.get("group_id")) if d.get("group_id") else None
        if share:  # into a group someone else shared: the link is its owner's from then on
            error = _taken(c, share, url, url_key(url))
            if error:
                return error
            link_id = add_link(c, share["owner_id"], url, share["id"], title)
            c.execute("UPDATE links SET note=? WHERE id=?", (note, link_id))
            note_change(c, share, "add", {"id": link_id, "title": title, "url": url})
    if share:
        queue(link_id)
        return jsonify(id=link_id), 201
    with db() as c:
        dup = find_duplicate(c, uid, url_key(url))
        if dup and (not d.get("allow_duplicate") or dup["url"] == url):  # an identical address is never saved twice
            where = f' in "{dup["group_name"]}"' if dup["group_name"] else ""
            return jsonify(error=f"This page is already saved{where}: {dup['title'] or dup['url']}",
                           existing=_dup_info(dup)), 409
        gid = own_group(c, uid, d.get("group_id")) if d.get("group_id") else None
        if gid is None and str(d.get("group") or "").strip():  # by name; created if it is new
            gid = group_by_text(c, uid, str(d["group"]))
        link_id = add_link(c, uid, url, gid, title)
        if link_id is not None and note:
            c.execute("UPDATE links SET note=? WHERE id=?", (note, link_id))
    if link_id is None:
        return jsonify(error="This link is already saved."), 409
    queue(link_id)
    return jsonify(id=link_id), 201


@app.get("/api/groups")
def list_groups():
    """Group names only - what the "Save to TileMark" window and API-key clients need. A
    subgroup comes right after its group and is named "Group \u203a Subgroup"."""
    with db() as c:
        return jsonify(groups=[dict(r) for r in c.execute(
            f"SELECT g.id, {GROUP_PATH} AS name, COALESCE(NULLIF(g.color, ''), p.color) AS color, g.parent_id "
            "FROM groups g LEFT JOIN groups p ON p.id = g.parent_id WHERE g.user_id=? "
            "ORDER BY COALESCE(p.position, g.position), COALESCE(p.id, g.id), g.parent_id IS NOT NULL, g.position, g.id", (me(),))])


@app.post("/api/links/<int:link_id>/opened")
def opened_link(link_id):
    with db() as c:
        n = c.execute("UPDATE links SET opened_at=? WHERE id=? AND user_id=?", (int(time.time()), link_id, me())).rowcount
        if not n and shared_link(c, me(), link_id):  # someone else's link: the time is kept for this user only
            c.execute("INSERT INTO link_marks (user_id, link_id, opened_at) VALUES (?,?,?) "
                      "ON CONFLICT(user_id, link_id) DO UPDATE SET opened_at=excluded.opened_at",
                      (me(), link_id, int(time.time())))
    return jsonify(ok=True)


def _ids(d):
    return list(dict.fromkeys(int(i) for i in d.get("ids", []) if str(i).isdigit()))


def _own_ids(c, ids):
    """Keep only the ids of this user's links (order kept)."""
    if not ids:
        return []
    mine = {r["id"] for r in c.execute(
        f"SELECT id FROM links WHERE user_id=? AND id IN ({','.join('?' * len(ids))})", [me()] + ids)}
    return [i for i in ids if i in mine]


@app.post("/api/links/order")
def order_links():
    """Body: {"ids": [...]} - these links, in the order they should appear. They
    swap places among themselves only, so other links keep their position."""
    with db() as c:
        ids = _own_ids(c, _ids(request.get_json(force=True, silent=True) or {}))
        rows = {r["id"]: r["position"] for r in
                c.execute(f"SELECT id, position FROM links WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
        slots = sorted(rows.values())
        if len(set(slots)) < len(slots):  # ties: spread them out below the smallest
            slots = list(range(slots[0], slots[0] + len(slots))) if slots else []
        for link_id, pos in zip(ids, slots):
            c.execute("UPDATE links SET position=? WHERE id=?", (pos, link_id))
    return jsonify(ok=True)


STAYS_INSIDE = "A link in a shared group can only move inside that group. Copy it instead."


@app.post("/api/links/bulk")
def bulk_links():
    """Body: {"ids": [...], "group_id": 3 or null} to move, or {"ids": [...], "delete": true}."""
    d = request.get_json(force=True, silent=True) or {}
    thumbs = []
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        found = [(row, share) for row, share in (edit_link(c, me(), i) for i in _ids(d)) if row]
        if not found:
            return jsonify(error="Nothing selected."), 400
        ids = [row["id"] for row, _ in found]
        if d.get("delete"):
            thumbs = [row["thumb"] for row, _ in found if row["thumb"]]
            for row, share in found:
                if share:
                    note_change(c, share, "delete", row, dict(row), pictures=True)
            c.executemany("DELETE FROM links WHERE id=?", [(i,) for i in ids])
        elif "group_id" in d:
            gid, into = None, None
            if d["group_id"]:
                gid = own_group(c, me(), d["group_id"])
                into = edit_group(c, me(), d["group_id"]) if gid is None else None
                if gid is None and into is None:
                    return jsonify(error="That group no longer exists."), 404
            if any((share["share_id"] if share else None) != (into["share_id"] if into else None) for _, share in found):
                return jsonify(error=STAYS_INSIDE), 400
            for row, share in found:
                if share and row["group_id"] != into["id"]:
                    note_change(c, share, "move", row, _before(row, ("group_id",)))
            c.executemany("UPDATE links SET group_id=? WHERE id=?", [(into["id"] if into else gid, i) for i in ids])
        elif d.get("refresh"):
            c.executemany("UPDATE links SET status='pending' WHERE id=?", [(i,) for i in ids])
        else:
            return jsonify(error="Nothing to do."), 400
    for name in thumbs:
        _remove_thumb(name)
    if d.get("refresh") and not d.get("delete"):
        for link_id in ids:
            queue(link_id)
    return jsonify(ok=True, count=len(ids))


@app.patch("/api/links/<int:link_id>")
def update_link(link_id):
    d = request.get_json(force=True, silent=True) or {}
    refetch = False
    with db() as c:  # everything is checked before the first change
        c.execute("BEGIN IMMEDIATE")
        row, share = edit_link(c, me(), link_id)
        if not row:
            return jsonify(error="Not found"), 404
        gid = own_group(c, me(), d.get("group_id")) if d.get("group_id") else None
        if share and "group_id" in d:
            into = edit_group(c, me(), d["group_id"])
            if into is None or into["share_id"] != share["share_id"]:
                return jsonify(error=STAYS_INSIDE), 400
            gid = into["id"]
        if d.get("group_id") and gid is None:
            return jsonify(error="That group no longer exists."), 404
        url = normalize_url(d["url"]) if "url" in d else row["url"]
        if not url:
            return jsonify(error="That does not look like a web link."), 400
        if url != row["url"] and share:
            error = _taken(c, share, url, url_key(url), link_id)
            if error:
                return error
        elif url != row["url"] and (find_duplicate(c, me(), url_key(url), link_id)
                                    or c.execute("SELECT 1 FROM links WHERE user_id=? AND url=?", (me(), url)).fetchone()):
            return jsonify(error="This page is already saved."), 409
        before = {}  # for the owner, when someone else changes the link
        if "title" in d:
            t = str(d["title"] or "").strip()[:300]
            if t != row["title"]:
                before.update(_before(row, ("title", "custom_title")))
                c.execute("UPDATE links SET title=?, custom_title=? WHERE id=?", (t, 1 if t else 0, link_id))
                refetch = refetch or not t
        if "group_id" in d and gid != row["group_id"]:
            before.update(_before(row, ("group_id",)))
            c.execute("UPDATE links SET group_id=? WHERE id=?", (gid, link_id))
        if "note" in d:
            note = str(d["note"] or "").strip()[:2000]
            if note != row["note"]:
                before.update(_before(row, ("note",)))
                c.execute("UPDATE links SET note=? WHERE id=?", (note, link_id))
        if "pinned" in d and share:
            _mark_pinned(c, link_id, d["pinned"])
        elif "pinned" in d:
            c.execute("UPDATE links SET pinned=? WHERE id=?", (1 if d["pinned"] else 0, link_id))
        if url != row["url"]:
            before.update(_before(row, PAGE_COLS))
            c.execute("UPDATE links SET url=?, ukey=?, final_key='', status='pending' WHERE id=?", (url, url_key(url), link_id))
            refetch = True
        if share and before:
            note_change(c, share, "move" if set(before) == {"group_id"} else "edit", row, before, pictures="thumb" in before)
    if refetch:
        queue(link_id)
    return jsonify(ok=True)


@app.post("/api/links/<int:link_id>/refresh")
def refresh_link(link_id):
    with db() as c:
        row, _ = edit_link(c, me(), link_id)
        if not row:
            return jsonify(error="Not found"), 404
        c.execute("UPDATE links SET status='pending' WHERE id=?", (link_id,))
    queue(link_id)
    return jsonify(ok=True)


@app.delete("/api/links/<int:link_id>")
def delete_link(link_id):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row, share = edit_link(c, me(), link_id)
        if row:
            if share:
                note_change(c, share, "delete", row, dict(row), pictures=True)
            c.execute("DELETE FROM links WHERE id=?", (link_id,))
    if row and row["thumb"]:
        _remove_thumb(row["thumb"])
    return jsonify(ok=True)


def _color(value):
    """Only plain #rrggbb colours are stored."""
    return isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None


@app.post("/api/groups")
def create_group():
    d = request.get_json(force=True, silent=True) or {}
    with db() as c:
        parent = None
        if d.get("parent_id"):
            parent = main_group(c, me(), d["parent_id"])
            if parent is None:
                return jsonify(error="A subgroup can only be made inside one of your main groups."), 400
        gid = get_or_create_group(c, me(), d.get("name"), parent)
        if gid is None:
            return jsonify(error="Give the group a name."), 400
        if _color(d.get("color")):
            c.execute("UPDATE groups SET color=? WHERE id=?", (d["color"], gid))
    return jsonify(id=gid), 201


@app.post("/api/groups/order")
def order_groups():
    """Body: {"ids": [3, 1, 2]} - the group ids in the order they should appear."""
    d = request.get_json(force=True, silent=True) or {}
    ids = [int(i) for i in d.get("ids", []) if str(i).isdigit()]
    with db() as c:
        known = [r["id"] for r in c.execute("SELECT id FROM groups WHERE user_id=? ORDER BY position, id", (me(),))]
        ordered = [i for i in dict.fromkeys(ids) if i in known] + [i for i in known if i not in ids]
        for pos, gid in enumerate(ordered, 1):
            c.execute("UPDATE groups SET position=? WHERE id=?", (pos, gid))
    return jsonify(ok=True)


def _move_group(c, row, parent_id, confirmed):
    """Put a group inside another one, or take it out (parent_id None). Returns an error
    response, or None. Sharing is the owner's decision, so nothing changes hands quietly:
    a shared group is not moved, and moving one into a shared group has to be confirmed."""
    gid, uid = row["id"], row["user_id"]
    if not parent_id:
        if row["parent_id"]:
            colour = row["color"] or c.execute("SELECT color FROM groups WHERE id=?", (row["parent_id"],)).fetchone()["color"]
            c.execute("UPDATE groups SET parent_id=NULL, color=? WHERE id=?", (colour, gid))
        return None
    parent = main_group(c, uid, parent_id)
    if parent is None or parent == gid:
        return jsonify(error="A group can only go inside one of your main groups."), 400
    if parent == row["parent_id"]:
        return None
    if c.execute("SELECT 1 FROM groups WHERE parent_id=?", (gid,)).fetchone():
        return jsonify(error="This group has subgroups, so it can't go inside another group."), 409
    if c.execute("SELECT 1 FROM group_shares WHERE group_id=?", (gid,)).fetchone():
        return jsonify(error="This group is shared. Stop sharing it before you put it inside another group."), 409
    if not confirmed and c.execute("SELECT 1 FROM group_shares WHERE group_id=?", (parent,)).fetchone():
        return jsonify(error="That group is shared: the people you share it with will see this group's links too.",
                       confirm_shared=True), 409
    c.execute("UPDATE groups SET parent_id=? WHERE id=?", (parent, gid))
    return None


@app.patch("/api/groups/<int:gid>")
def update_group(gid):
    """Body: any of name, color ("" = a subgroup follows its group) and parent_id (a main
    group to go inside, or null), with confirm_shared when that group is shared."""
    d = request.get_json(force=True, silent=True) or {}
    with db() as c:
        row = c.execute("SELECT * FROM groups WHERE id=? AND user_id=?", (gid, me())).fetchone()
        if not row:
            return jsonify(error="Not found"), 404
        try:
            # the name first and only together with the move, so that a group can get a new
            # name and a new place in one go without clashing with a neighbour in between
            name = str(d.get("name") or "").strip()[:60] or row["name"]
            parent = (d["parent_id"] or 0) if "parent_id" in d else (row["parent_id"] or 0)
            if c.execute("SELECT 1 FROM groups WHERE user_id=? AND COALESCE(parent_id, 0)=? AND name=? AND id != ?",
                         (me(), parent if isinstance(parent, int) else 0, name, gid)).fetchone():
                return jsonify(error="A group with that name already exists."), 409
            if "parent_id" in d:
                c.execute("UPDATE groups SET name=? WHERE id=?", (f"\0{gid}", gid))  # out of the way while it moves
                error = _move_group(c, row, d["parent_id"], bool(d.get("confirm_shared")))
                if error:
                    c.rollback()
                    return error
            c.execute("UPDATE groups SET name=? WHERE id=?", (name, gid))
            if _color(d.get("color")):
                c.execute("UPDATE groups SET color=? WHERE id=?", (d["color"], gid))
            elif d.get("color") == "":
                c.execute("UPDATE groups SET color='' WHERE id=? AND parent_id IS NOT NULL", (gid,))
        except sqlite3.IntegrityError:
            c.rollback()
            return jsonify(error="A group with that name already exists."), 409
    return jsonify(ok=True)


@app.delete("/api/groups/<int:gid>")
def delete_group(gid):
    """Deletes the group; its links stay (or go too with ?links=1). The links of a subgroup
    move up to its group, those of a main group become ungrouped, and the subgroups of a
    main group become main groups themselves, no longer shared with anyone."""
    with db() as c:
        row = c.execute("SELECT * FROM groups WHERE id=? AND user_id=?", (gid, me())).fetchone()
        if not row:
            return jsonify(error="Not found"), 404
        thumbs = change_thumbs(c, "group_id=?", (gid,))
        if request.args.get("links") == "1":
            thumbs += [r["thumb"] for r in c.execute("SELECT thumb FROM links WHERE group_id=? AND user_id=? AND thumb != ''", (gid, me()))]
            c.execute("DELETE FROM links WHERE group_id=? AND user_id=?", (gid, me()))
        c.execute("UPDATE links SET group_id=? WHERE group_id=? AND user_id=?", (row["parent_id"], gid, me()))
        for sub in c.execute("SELECT * FROM groups WHERE parent_id=? ORDER BY position, id", (gid,)).fetchall():
            # its own name is free again when the group being deleted had it
            name = sub["name"] if sub["name"].lower() == row["name"].lower() else free_group_name(c, me(), sub["name"])
            c.execute("UPDATE groups SET name=? WHERE id=?", (f"\0{gid}", gid))
            c.execute("UPDATE groups SET parent_id=NULL, name=?, color=? WHERE id=?",
                      (name, sub["color"] or row["color"], sub["id"]))
        c.execute("DELETE FROM groups WHERE id=? AND user_id=?", (gid, me()))
    for name in thumbs:
        _remove_thumb(name)
    return jsonify(ok=True)


# ------------------------------------------------------------ shared groups (2.9)
# The owner shares a group with another account by typing its exact username (there is
# no list of accounts to pick from, so nobody learns the other usernames on the server),
# and chooses for each person: view only, or may change (its links, not the group itself).
SHARE_MISSES, SHARE_WINDOW = 10, 600  # unknown usernames allowed per account per 10 minutes
_share_misses, _share_lock = {}, threading.Lock()


def _share_wait(uid):
    now = time.time()
    with _share_lock:
        recent = [t for t in _share_misses.get(uid, []) if now - t < SHARE_WINDOW]
        _share_misses[uid] = recent
    return int(recent[0] + SHARE_WINDOW - now) + 1 if len(recent) >= SHARE_MISSES else 0


def _share_miss(uid):
    with _share_lock:
        if len(_share_misses) > 5000:
            _share_misses.clear()
        _share_misses.setdefault(uid, []).append(time.time())


@app.get("/api/share/accounts")
def share_accounts():
    """The other accounts' usernames, for picking who to share with: admins always,
    everyone else only when the admin turned the list on. Usernames only."""
    if not share_list_for(g.user):
        return jsonify(error="Type the username of the account to share with."), 403
    with db() as c:
        rows = c.execute("SELECT username FROM users WHERE id != ? ORDER BY username COLLATE NOCASE", (me(),)).fetchall()
    return jsonify(accounts=[r["username"] for r in rows])


@app.get("/api/groups/<int:gid>/shares")
def list_shares(gid):
    with db() as c:
        if own_group(c, me(), gid) is None:
            return jsonify(error="Not found"), 404
        rows = c.execute("SELECT u.id, u.username, s.can_edit, s.created_at FROM group_shares s JOIN users u ON u.id = s.user_id "
                         "WHERE s.group_id=? ORDER BY u.username COLLATE NOCASE", (gid,)).fetchall()
    return jsonify(shares=[dict(r) for r in rows])


@app.post("/api/groups/<int:gid>/shares")
def add_share(gid):
    """Body: {"username": "robin", "can_edit": false}. For someone it is shared with already,
    this only changes what they may do, and only when can_edit is given."""
    d = request.get_json(force=True, silent=True) or {}
    name = str(d.get("username") or "").strip()
    if not name:
        return jsonify(error="Type the username of the account to share with."), 400
    wait = _share_wait(me())
    if wait:  # trying many names to find out which accounts exist is slowed down
        return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
    with db() as c:
        if own_group(c, me(), gid) is None:
            return jsonify(error="Not found"), 404
        if main_group(c, me(), gid) is None:
            return jsonify(error="A subgroup is shared together with its group. Share the group instead."), 400
        row = c.execute("SELECT id, username FROM users WHERE username=?", (name[:60],)).fetchone()
        if not row:
            _share_miss(me())
            return jsonify(error="There is no account with that username."), 404
        if row["id"] == me():
            return jsonify(error="This group is already yours."), 400
        last = c.execute("SELECT COALESCE(MAX(position), 0) FROM group_shares WHERE user_id=?", (row["id"],)).fetchone()[0]
        c.execute("INSERT INTO group_shares (group_id, user_id, can_edit, position, created_at) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(group_id, user_id) DO NOTHING", (gid, row["id"], 1 if d.get("can_edit") is True else 0, last + 1, int(time.time())))
        if "can_edit" in d:
            c.execute("UPDATE group_shares SET can_edit=? WHERE group_id=? AND user_id=?", (1 if d["can_edit"] is True else 0, gid, row["id"]))
    return jsonify(ok=True, id=row["id"], username=row["username"]), 201


@app.patch("/api/groups/<int:gid>/shares/<int:uid>")
def change_share(gid, uid):
    """Body: {"can_edit": true or false}: what this person may do in the group from now on."""
    d = request.get_json(force=True, silent=True) or {}
    if not isinstance(d.get("can_edit"), bool):
        return jsonify(error="Nothing to do."), 400
    with db() as c:
        if own_group(c, me(), gid) is None or not c.execute(
                "UPDATE group_shares SET can_edit=? WHERE group_id=? AND user_id=?", (int(d["can_edit"]), gid, uid)).rowcount:
            return jsonify(error="Not found"), 404
    return jsonify(ok=True)


@app.delete("/api/groups/<int:gid>/shares/<int:uid>")
def remove_share(gid, uid):
    """The owner stops sharing: the group and its links disappear for that person."""
    with db() as c:
        if own_group(c, me(), gid) is None:
            return jsonify(error="Not found"), 404
        end_share(c, gid, uid)
    return jsonify(ok=True)


@app.get("/api/groups/<int:gid>/changes")
def list_changes(gid):
    """What others did to the links of this shared group, newest first, for its owner. "was"
    says what a change replaced; "gone" that its link no longer exists, so that there is
    nothing to put the old values back into."""
    with db() as c:
        if own_group(c, me(), gid) is None:
            return jsonify(error="Not found"), 404
        names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM groups WHERE user_id=?", (me(),))}
        rows = c.execute("SELECT h.*, COALESCE(u.username, h.by_name) AS who, l.id IS NULL AS gone, l.title AS now FROM share_changes h "
                         "LEFT JOIN users u ON u.id = h.by_id LEFT JOIN links l ON l.id = h.link_id "
                         "WHERE h.group_id=? ORDER BY h.id DESC", (gid,)).fetchall()
    out = []
    for r in rows:
        before = json.loads(r["before"])
        was = {k: before[k] for k in ("title", "url", "note") if k in before}
        if "group_id" in before:
            was["group"] = names.get(before["group_id"], "")
        if "thumb" in before and "url" not in before:
            was["picture"] = True
        out.append({"id": r["id"], "by": r["who"], "at": r["at"], "kind": r["kind"],
                    "title": r["now"] or r["title"], "was": was, "gone": bool(r["gone"])})
    return jsonify(changes=out, days=KEEP_CHANGES // 86400)


@app.post("/api/groups/<int:gid>/changes/restore")
def restore_changes(gid):
    """Body: {"ids": [...]}. Undo these changes: a deleted link comes back as it was, a changed
    one gets the values from before that change. An undone change leaves the list."""
    want, restored, fetch, taken, thumbs = set(_ids(request.get_json(force=True, silent=True) or {})), 0, [], [], []
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if own_group(c, me(), gid) is None:
            return jsonify(error="Not found"), 404
        cols = {r["name"] for r in c.execute("PRAGMA table_info(links)")}
        for r in c.execute("SELECT * FROM share_changes WHERE group_id=? ORDER BY id DESC", (gid,)).fetchall():
            if r["id"] not in want or r["kind"] == "add":
                continue
            before = {k: v for k, v in json.loads(r["before"]).items() if k in cols}
            if before.get("group_id") and own_group(c, me(), before["group_id"]) is None:
                before["group_id"] = gid  # its subgroup is gone
            if before.get("thumb") and not os.path.isfile(os.path.join(THUMB_DIR, os.path.basename(before["thumb"]))):
                before.update(thumb="", thumb_kind="", custom_thumb=0, status="pending")
            elif "thumb" in before:
                before["status"] = "ok" if before["thumb"] else "pending"
            now = c.execute("SELECT thumb FROM links WHERE id=?", (r["link_id"],)).fetchone()
            try:
                if r["kind"] == "delete":
                    if now:
                        continue
                    c.execute(f"INSERT INTO links ({', '.join(before)}) VALUES ({', '.join('?' * len(before))})", list(before.values()))
                elif not now or not before:
                    continue
                else:
                    c.execute(f"UPDATE links SET {', '.join(k + '=?' for k in before)} WHERE id=?", [*before.values(), r["link_id"]])
                    if "thumb" in before and now["thumb"] and now["thumb"] != before["thumb"]:
                        thumbs.append(now["thumb"])
            except sqlite3.IntegrityError:  # the owner has that address again meanwhile
                taken.append(r["title"])
                continue
            c.execute("DELETE FROM share_changes WHERE id=?", (r["id"],))
            restored += 1
            if before.get("status") == "pending":
                fetch.append(r["link_id"])
    for name in thumbs:
        _remove_thumb(name)
    for link_id in fetch:
        queue(link_id)
    if not restored:
        return jsonify(error="You already have a link with that address, so the old one can't come back next to it." if taken
                       else "That link no longer exists."), 409
    return jsonify(ok=True, restored=restored, taken=len(taken))


@app.post("/api/shared/order")
def order_shared():
    """Body: {"ids": [3, 1, 2]}: the groups others share with you, in your own order. Nobody
    else sees it, and the owner's order stays as it is."""
    ids = _ids(request.get_json(force=True, silent=True) or {})
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        known = [g_["id"] for g_ in shared_with_me(c, me())[0] if not g_["parent_id"]]
        ordered = [i for i in ids if i in known] + [i for i in known if i not in ids]
        c.executemany("UPDATE group_shares SET position=? WHERE group_id=? AND user_id=?",
                      [(pos, gid, me()) for pos, gid in enumerate(ordered, 1)])
    return jsonify(ok=True)


@app.delete("/api/shared/<int:gid>")
def leave_share(gid):
    """Someone a group is shared with leaves it. Their copies stay theirs."""
    with db() as c:
        if not end_share(c, gid, me()):
            return jsonify(error="Not found"), 404
    return jsonify(ok=True)


def _mark_pinned(c, link_id, on):
    c.execute("INSERT INTO link_marks (user_id, link_id, pinned) VALUES (?,?,?) "
              "ON CONFLICT(user_id, link_id) DO UPDATE SET pinned=excluded.pinned", (me(), link_id, 1 if on else 0))


@app.post("/api/shared/links/<int:link_id>/pin")
def pin_shared(link_id):
    """A favourite on a link someone shared with you: yours only, the owner never sees it."""
    d = request.get_json(force=True, silent=True) or {}
    with db() as c:
        if not shared_link(c, me(), link_id):
            return jsonify(error="Not found"), 404
        _mark_pinned(c, link_id, d.get("pinned"))
    return jsonify(ok=True)


@app.post("/api/links/copy")
def copy_links():
    """Body: {"ids": [...], "group_id": 3 or null}. Copies links (your own, or ones in a
    group shared with you) into your own links, or into a shared group you may change. A page
    that is there already is not copied again; how many were left out is returned, never
    dropped without saying so."""
    d = request.get_json(force=True, silent=True) or {}
    uid, copied, already, fetch = me(), 0, [], []
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        gid, share = None, None
        if d.get("group_id"):
            gid = own_group(c, uid, d["group_id"])
            share = edit_group(c, uid, d["group_id"]) if gid is None else None
            if gid is None and share is None:
                return jsonify(error="That group no longer exists."), 404
        rows = [r for r in (visible_link(c, uid, i) for i in _ids(d)[:2000]) if r]
        if not rows:
            return jsonify(error="Nothing selected."), 400
        if share:
            gid, uid = share["id"], share["owner_id"]
        for r in rows:
            if _taken(c, share, r["url"], url_key(r["url"])) if share else find_duplicate(c, uid, url_key(r["url"])) or c.execute(
                    "SELECT 1 FROM links WHERE user_id=? AND url=?", (uid, r["url"])).fetchone():
                already.append(r["title"] or r["url"])
                continue
            new_id = add_link(c, uid, r["url"], gid, r["title"])
            if new_id is None:
                already.append(r["title"] or r["url"])
                continue
            if share:
                note_change(c, share, "add", {"id": new_id, "title": r["title"], "url": r["url"]})
            thumb = ""
            src = os.path.join(THUMB_DIR, os.path.basename(r["thumb"])) if r["thumb"] else ""
            if src and os.path.isfile(src):  # its own copy of the picture: the owner may change or delete theirs
                thumb = f"{new_id}-{int(time.time() * 1000)}-{secrets.token_hex(3)}{os.path.splitext(src)[1]}"
                shutil.copyfile(src, os.path.join(THUMB_DIR, thumb))
            c.execute("UPDATE links SET description=?, note=?, custom_title=?, thumb=?, thumb_kind=?, "
                      "custom_thumb=?, status=? WHERE id=?",
                      (r["description"], r["note"], r["custom_title"], thumb, r["thumb_kind"] if thumb else "",
                       r["custom_thumb"] if thumb else 0, r["status"] if thumb else "pending", new_id))
            if not thumb:
                fetch.append(new_id)
            copied += 1
    for link_id in fetch:
        queue(link_id)
    return jsonify(ok=True, copied=copied, already=len(already), already_titles=already[:20])


# Import never drops a duplicate silently. Links that are new are added; links that
# are the same page as one already saved (or as one earlier in the same file) are
# returned in "duplicates", each next to the link it matches, so the person can
# download them, keep some as separate links, and discard the rest.
EXPORT_FORMAT = "tilemark-export"


def _parse_export(text):
    """A TileMark export file (JSON) as (groups, links), or None if the text is not one."""
    head = text.lstrip()[:200]
    if not head.startswith("{") or EXPORT_FORMAT not in head:
        return None
    try:
        d = json.loads(text)
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("format") != EXPORT_FORMAT:
        return None
    groups = [g for g in d.get("groups", []) if isinstance(g, dict)]
    links = [l for l in d.get("links", []) if isinstance(l, dict) and isinstance(l.get("url"), str)]
    return groups, links


def _path(parent, name):
    """Group names from a file as (group,) or (group, subgroup), or () for no group."""
    return tuple(n for n in (str(x or "").strip()[:60] for x in (parent, name)) if n)


@app.post("/api/import")
@one_big_upload
def import_links():
    text = request.form.get("text", "")
    f = request.files.get("file")
    if f:
        text += ("\n" if text else "") + f.read().decode("utf-8", errors="replace")
    export = _parse_export(text)
    if export:
        groups, rich = export
        items = [(l["url"], str(l.get("title") or ""), _path(l.get("group_parent"), l.get("group")), l)
                 for l in sorted(rich, key=lambda l: (l.get("position", 0) if isinstance(l.get("position"), int) else 0))]
    else:
        groups = []
        is_bookmarks = bool(re.search(r"<a\b[^<>]*href", text, re.I))
        items = [(u, t, path, None) for u, t, path in (parse_bookmarks_html(text) if is_bookmarks else parse_plain(text))]
    added, skipped, new_ids, pictures, dups, uid = 0, 0, [], [], [], me()
    with db() as c:
        target = own_group(c, uid, request.form.get("group_id")) if request.form.get("group_id") else None
        colours = {tuple(n.lower() for n in _path(g.get("parent"), g.get("name"))): g for g in groups}

        def place(path):
            """The group for a path in the file, made when it is new (in the file's colour)."""
            gid = None
            for depth in range(1, len(path) + 1):
                known = find_group(c, uid, path[depth - 1], gid)
                if not known:
                    known = get_or_create_group(c, uid, path[depth - 1], gid)
                    colour = colours.get(tuple(n.lower() for n in path[:depth]), {}).get("color")
                    if _color(colour):
                        c.execute("UPDATE groups SET color=? WHERE id=?", (colour, known))
                gid = known
            return gid

        if target is None:  # an export's groups come first, in their order and colours (empty ones too)
            for g in sorted(groups, key=lambda g: g.get("position", 0) if isinstance(g.get("position"), int) else 0):
                place(_path(g.get("parent"), g.get("name")))
        seen = {}  # key -> the link earlier in this same import
        for raw, title, path, extra in items:
            folder = PATH_SEP.join(path)
            url = normalize_url(raw)
            if not url:
                skipped += 1
                continue
            key = url_key(url)
            match = find_duplicate(c, uid, key)
            earlier = seen.get(key)
            if match or earlier:
                dups.append({"url": url, "title": title.strip()[:300], "folder": folder, "note": str((extra or {}).get("note") or "")[:2000],
                             "existing": {"id": None, "earlier": True, **earlier} if earlier else _dup_info(match),
                             "same_address": (earlier["url"] if earlier else match["url"]) == url})
                continue
            gid = target
            if gid is None and path:
                gid = place(path)
            link_id = add_link(c, uid, url, gid, title, top=False)
            if link_id is None:
                skipped += 1
                continue
            seen[key] = {"url": url, "title": title.strip()[:300], "group": folder}
            if extra:
                _apply_export_fields(c, link_id, extra)
                if isinstance(extra.get("picture"), str) and extra["picture"]:
                    pictures.append((link_id, extra["picture"]))
            added += 1
            new_ids.append(link_id)
    for link_id, picture in pictures:  # after the links are saved: this is slow, and nobody else could save meanwhile
        _import_picture(link_id, picture)
    for link_id in new_ids:
        queue(link_id)
    return jsonify(added=added, skipped=skipped, duplicates=dups)


def _apply_export_fields(c, link_id, d):
    """Notes, favourite, dates and own title from a TileMark export."""
    def num(v):
        return v if isinstance(v, int) and v >= 0 else 0
    c.execute("UPDATE links SET description=?, note=?, pinned=?, created_at=COALESCE(NULLIF(?, 0), created_at), "
              "opened_at=?, custom_title=? WHERE id=?",
              (str(d.get("description") or "")[:500], str(d.get("note") or "")[:2000], 1 if d.get("pinned") else 0,
               num(d.get("created_at")), num(d.get("opened_at")), 1 if d.get("custom_title") and d.get("title") else 0, link_id))


def _import_picture(link_id, picture):
    """The own picture of a link in a TileMark export."""
    try:
        name = _save_thumb(link_id, base64.b64decode(picture, validate=True), "image")
    except (ValueError, TypeError):
        return
    if name:
        with db() as c:
            n = c.execute("UPDATE links SET thumb=?, thumb_kind='image', custom_thumb=1 WHERE id=?", (name, link_id)).rowcount
        if not n:  # deleted meanwhile
            _remove_thumb(name)


@app.post("/api/duplicates/merge")
def merge_duplicates():
    """Keep one link of a set of duplicates and remove the others. With "merge", the
    kept link takes over what the others had: notes, favourite, own title and own
    picture (if it has none), a group (if it has none), the earliest saved date."""
    d = request.get_json(force=True, silent=True) or {}
    keep = d.get("keep")
    remove = [i for i in _ids({"ids": d.get("remove", [])}) if i != keep]
    with db() as c:
        k = own_link(c, keep) if isinstance(keep, int) else None
        others = [own_link(c, i) for i in remove]
        if not k or not others or not all(others):
            return jsonify(error="Those links were not found."), 404
        moved = None
        if d.get("merge"):
            notes = [n for n in dict.fromkeys(x["note"].strip() for x in [k] + others) if n]
            upd = {"note": "\n\n".join(notes)[:2000], "pinned": max(x["pinned"] for x in [k] + others),
                   "created_at": min(x["created_at"] for x in [k] + others), "opened_at": max(x["opened_at"] for x in [k] + others)}
            if not k["custom_title"]:
                t = next((x for x in others if x["custom_title"]), None)
                if t:
                    upd.update(title=t["title"], custom_title=1)
            if not k["custom_thumb"]:
                t = next((x for x in others if x["custom_thumb"] and x["thumb"]), None)
                if t:
                    moved = t["thumb"]
                    upd.update(thumb=t["thumb"], thumb_kind="image", custom_thumb=1)
            if k["group_id"] is None:
                g = next((x["group_id"] for x in others if x["group_id"] is not None), None)
                if g is not None:
                    upd["group_id"] = g
            c.execute(f"UPDATE links SET {', '.join(f'{col}=?' for col in upd)} WHERE id=?", [*upd.values(), keep])
        thumbs = [x["thumb"] for x in others if x["thumb"] and x["thumb"] != moved]
        if moved and k["thumb"] and k["thumb"] != moved:
            thumbs.append(k["thumb"])
        c.execute(f"DELETE FROM links WHERE user_id=? AND id IN ({','.join('?' * len(remove))})", [me()] + remove)
    for name in thumbs:
        _remove_thumb(name)
    return jsonify(ok=True, removed=len(remove))


@app.get("/api/export")
def export_links():
    """Standard bookmarks file (re-importable here and in any browser), or with
    ?format=json a TileMark file with everything: notes, favourites, order, colours,
    dates and own pictures (fetched thumbnails are left out; they come back by themselves)."""
    if request.args.get("format") == "json":
        return _export_json()
    e = html.escape
    out = ["<!DOCTYPE NETSCAPE-Bookmark-file-1>",
           '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
           "<TITLE>Bookmarks</TITLE>", "<H1>Bookmarks</H1>", "<DL><p>"]
    with db() as c:
        groups = c.execute("SELECT * FROM groups WHERE user_id=? ORDER BY position, id", (me(),)).fetchall()
        links = c.execute("SELECT * FROM links WHERE user_id=? ORDER BY position, id DESC", (me(),)).fetchall()

    def rows(gid, pad):
        return [f'{pad}<DT><A HREF="{e(l["url"])}" ADD_DATE="{l["created_at"]}">{e(l["title"] or l["url"])}</A>'
                for l in links if l["group_id"] == gid]

    def folder(grp, pad):
        subs = [line for sub in groups if sub["parent_id"] == grp["id"] for line in folder(sub, pad + "    ")]
        return [f'{pad}<DT><H3>{e(grp["name"])}</H3>', f"{pad}<DL><p>", *rows(grp["id"], pad + "    "), *subs, f"{pad}</DL><p>"]

    for grp in groups:
        if not grp["parent_id"]:
            out += folder(grp, "    ")
    out += rows(None, "    ") + ["</DL><p>", ""]
    return Response("\n".join(out), mimetype="text/html",
                    headers={"Content-Disposition": "attachment; filename=tilemark-bookmarks.html"})


def _export_json():
    with db() as c:
        groups = c.execute("SELECT g.id, g.name, g.color, g.position, p.name AS parent FROM groups g LEFT JOIN groups p ON p.id = g.parent_id "
                           "WHERE g.user_id=? ORDER BY g.position, g.id", (me(),)).fetchall()
        links = c.execute("SELECT * FROM links WHERE user_id=? ORDER BY position, id DESC", (me(),)).fetchall()
    by_id = {g["id"]: g for g in groups}
    out_links = []
    for pos, l in enumerate(links):
        item = {"url": l["url"], "title": l["title"], "custom_title": bool(l["custom_title"]), "description": l["description"],
                "note": l["note"], "pinned": bool(l["pinned"]), "group": by_id[l["group_id"]]["name"] if l["group_id"] in by_id else "", "position": pos,
                "created_at": l["created_at"], "opened_at": l["opened_at"]}
        if l["group_id"] in by_id and by_id[l["group_id"]]["parent"]:
            item["group_parent"] = by_id[l["group_id"]]["parent"]
        if l["custom_thumb"] and l["thumb"]:
            try:
                with open(os.path.join(THUMB_DIR, os.path.basename(l["thumb"])), "rb") as f:
                    item["picture"] = base64.b64encode(f.read()).decode()
            except OSError:
                pass
        out_links.append(item)
    body = json.dumps({"format": EXPORT_FORMAT, "version": 1, "exported_at": int(time.time()),
                       "groups": [{"name": g["name"], "color": g["color"], "position": i, **({"parent": g["parent"]} if g["parent"] else {})}
                                  for i, g in enumerate(groups)],
                       "links": out_links}, ensure_ascii=False, indent=1)
    return Response(body, mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=tilemark-export-" + time.strftime("%Y-%m-%d") + ".json"})


# ---------------------------------------------------------------- encryption keys
# Backups are encrypted without an extra password to remember:
#
# * Every account with a password has a personal key pair (X25519). The private
#   half is stored locked with the login password (scrypt + AES-GCM), so only that
#   password opens it. Personal backups are sealed to the public half.
# * When an admin turns on encrypted backups, the installation gets a backup key
#   pair. Daily backups and safety copies are sealed to its public half, so they
#   can be made at night with nobody signed in. The private half is stored only
#   sealed, once per admin to that admin's personal key ("grants"), and once
#   locked with a recovery key shown a single time.
# * Each backup file carries those locked copies in its header, so it opens on a
#   brand-new installation with an admin's password from that day, or the
#   recovery key.
# * A password changed by its owner re-locks the same personal key, so nothing is
#   lost. A password reset by someone else (admin, reset-login) gives a new
#   personal key; access to backups comes back the next time an admin with access
#   signs in, or with the recovery key.
SEAL_INFO = b"tilemark-seal-1"
KEY_AAD = b"tilemark-key-1"
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: easy to copy by hand


def _b64(b):
    return base64.b64encode(b).decode("ascii")


def _unb64(s):
    return base64.b64decode(s.encode("ascii")) if s else b""


def _raw_priv(k):
    return k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())


def _raw_pub(k):
    return k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _pub_of(priv_raw):
    return _raw_pub(X25519PrivateKey.from_private_bytes(priv_raw))


def _lock(secret, password):
    """secret locked with a password: 16-byte salt + 12-byte nonce + AES-GCM."""
    salt, nonce = os.urandom(16), os.urandom(12)
    return salt + nonce + AESGCM(_key(password, salt)).encrypt(nonce, secret, KEY_AAD)


def _unlock(blob, password):
    if len(blob) < 29 or not password:
        return None
    try:
        return AESGCM(_key(password, blob[:16])).decrypt(blob[16:28], blob[28:], KEY_AAD)
    except InvalidTag:
        return None


def _seal(data, pub_raw, aad=b""):
    """data sealed to a public key: 32-byte one-time public key + 12-byte nonce + AES-GCM."""
    eph = X25519PrivateKey.generate()
    eph_pub = _raw_pub(eph)
    shared = eph.exchange(X25519PublicKey.from_public_bytes(pub_raw))
    key = HKDF(hashes.SHA256(), 32, salt=None, info=SEAL_INFO + eph_pub + pub_raw).derive(shared)
    nonce = os.urandom(12)
    return eph_pub + nonce + AESGCM(key).encrypt(nonce, data, aad)


def _open(blob, priv_raw, aad=b""):
    """The other side of _seal. Raises InvalidTag when the key or the data is wrong."""
    if len(blob) < 44:
        raise InvalidTag()
    priv = X25519PrivateKey.from_private_bytes(priv_raw)
    shared = priv.exchange(X25519PublicKey.from_public_bytes(blob[:32]))
    key = HKDF(hashes.SHA256(), 32, salt=None, info=SEAL_INFO + blob[:32] + _raw_pub(priv)).derive(shared)
    return AESGCM(key).decrypt(blob[32:44], blob[44:], aad)


def new_recovery_key():
    return "-".join("".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(5)) for _ in range(5))


def _recovery_norm(text):
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


# -- personal keys
def personal_key_set(c, uid, password, old_password=None):
    """Give this account a personal key locked with `password`. With the old password
    the existing key is kept and only re-locked, so backups and grants stay valid."""
    row = c.execute("SELECT uk_pub, uk_priv FROM users WHERE id=?", (uid,)).fetchone()
    priv = _unlock(_unb64(row["uk_priv"]), old_password) if (row and row["uk_priv"] and old_password) else None
    if priv is None:
        priv = _raw_priv(X25519PrivateKey.generate())
    c.execute("UPDATE users SET uk_pub=?, uk_priv=? WHERE id=?", (_b64(_pub_of(priv)), _b64(_lock(priv, password)), uid))
    return priv


def personal_key_open(row, password):
    return _unlock(_unb64(row["uk_priv"]), password) if row["uk_priv"] else None


# -- the installation's backup key
def backup_encryption_on():
    return get_setting("bk_on", "off") == "on" and bool(get_setting("bk_pub", ""))


def _grant_valid(c, row):
    g_ = c.execute("SELECT * FROM bk_grants WHERE user_id=?", (row["id"],)).fetchone()
    return g_ if (g_ and row["uk_pub"] and g_["uk_pub"] == row["uk_pub"]) else None


def backup_key_with_password(c, row, password):
    """The backup key's private half, opened with this admin's password (or None)."""
    grant = _grant_valid(c, row)
    priv = personal_key_open(row, password) if grant else None
    if not priv:
        return None
    try:
        bk = _open(_unb64(grant["sealed"]), priv)
    except InvalidTag:
        return None
    return bk if _b64(_pub_of(bk)) == get_setting("bk_pub", "") else None


def backup_key_with_recovery(recovery, blob=None, pub=None):
    bk = _unlock(blob if blob is not None else _unb64(get_setting("bk_recovery", "")), _recovery_norm(recovery))
    return bk if bk and _b64(_pub_of(bk)) == (pub or get_setting("bk_pub", "")) else None


def share_backup_key(c, bk):
    """Seal the backup key to every admin who has a personal key but no valid grant;
    take it away from accounts that are no longer admin."""
    c.execute("DELETE FROM bk_grants WHERE user_id NOT IN (SELECT id FROM users WHERE is_admin=1)")
    n = 0
    for row in c.execute("SELECT id, uk_pub FROM users WHERE is_admin=1 AND uk_pub != ''").fetchall():
        if not _grant_valid(c, row):
            c.execute("INSERT INTO bk_grants (user_id, uk_pub, sealed) VALUES (?,?,?) ON CONFLICT(user_id) "
                      "DO UPDATE SET uk_pub=excluded.uk_pub, sealed=excluded.sealed",
                      (row["id"], row["uk_pub"], _b64(_seal(bk, _unb64(row["uk_pub"])))))
            n += 1
    return n


def keys_on_sign_in(uid, password):
    """Called whenever a password is known to be right: makes sure the account has a
    personal key, and lets an admin with access pass access on to other admins."""
    try:
        with db() as c:
            row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not row:
                return
            if not personal_key_open(row, password):  # none yet (made before 2.4), or reset by someone else
                personal_key_set(c, uid, password)
                row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if row["is_admin"] and backup_encryption_on():
                bk = backup_key_with_password(c, row, password)
                if bk:
                    share_backup_key(c, bk)
    except Exception:  # never let key upkeep stop anyone from signing in
        app.logger.exception("keys on sign-in")


# ------------------------------------------------------- backup and restore
# A backup holds one user's links, groups and thumbnails: a zip with a small
# database (tables "groups" and "links") and the thumbnails. With a password it is
# wrapped as: MAGIC + 16-byte salt + 12-byte nonce + AES-256-GCM(zip), key =
# scrypt(password). Accounts, passwords and API keys are never in a backup.
# Backups made under the app's previous name use LEGACY_MAGIC and a database named
# LEGACY_DB in the zip; they restore exactly like new ones.
MAGIC = b"TILEMARK-BACKUP-1\n"
# Since 2.4 a backup is by default sealed to the account's personal key instead:
# MAGIC2 + 4-byte header length + header (JSON: the personal key's public half and
# its private half, locked with the login password of that day) + the sealed zip.
# It opens with that password, or with today's password when it was changed since.
MAGIC2 = b"TILEMARK-BACKUP-2\n"
BACKUP_DB = "tilemark.db"
LEGACY_MAGIC = b"LINK" + b"BOARD-BACKUP-1\n"
LEGACY_DB = "link" + "board.db"
MAX_BACKUP_DB = 512 * 1024 * 1024


def _key(password, salt):
    return Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(password.encode("utf-8"))


def make_backup(uid, password="", personal=True):
    """password: lock with that password (format 1). Otherwise, with personal=True and
    a personal key, seal to it (format 2). Otherwise a plain zip."""
    with tempfile.TemporaryDirectory() as tmp:
        snap = os.path.join(tmp, "tilemark.db")
        cols = ",".join(LINK_COLS)
        con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            con.execute("ATTACH DATABASE ? AS b", (snap,))
            con.execute("BEGIN")  # one transaction: a consistent copy, even while the app is in use
            con.execute("CREATE TABLE b.groups AS SELECT id, parent_id, name, color, position FROM main.groups WHERE user_id=?", (uid,))
            con.execute(f"CREATE TABLE b.links AS SELECT {cols} FROM main.links WHERE user_id=?", (uid,))
            con.execute("CREATE TABLE b.settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            thumbs = [r["thumb"] for r in con.execute("SELECT thumb FROM b.links WHERE thumb != ''")]
            con.execute("COMMIT")
            con.execute("DETACH DATABASE b")
        finally:
            con.close()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, BACKUP_DB)
            for name in sorted(set(thumbs)):
                path = os.path.join(THUMB_DIR, os.path.basename(name))
                if os.path.isfile(path):
                    z.write(path, "thumbs/" + os.path.basename(name), zipfile.ZIP_STORED)
    data = buf.getvalue()
    if password:
        salt, nonce = os.urandom(16), os.urandom(12)
        return MAGIC + salt + nonce + AESGCM(_key(password, salt)).encrypt(nonce, data, MAGIC)
    with db() as c:
        row = c.execute("SELECT uk_pub, uk_priv FROM users WHERE id=?", (uid,)).fetchone()
    if personal and row and row["uk_pub"]:
        header = json.dumps({"v": 2, "uk_pub": row["uk_pub"], "uk_priv": row["uk_priv"]}).encode("utf-8")
        return MAGIC2 + struct.pack(">I", len(header)) + header + _seal(data, _unb64(row["uk_pub"]), MAGIC2 + header)
    return data


class RestoreError(Exception):
    pass


WHOLE_NOT_OWN = "This is a backup of the whole installation. An admin restores it in Settings, under Restore the whole installation."


def _open_personal_backup(uid, data, password):
    try:
        n = struct.unpack(">I", data[len(MAGIC2):len(MAGIC2) + 4])[0]
        header_raw = data[len(MAGIC2) + 4:len(MAGIC2) + 4 + n]
        header, body = json.loads(header_raw), data[len(MAGIC2) + 4 + n:]
    except (struct.error, ValueError):
        raise RestoreError("This is not a TileMark backup file.")
    if not password:
        raise RestoreError("This backup is protected. Enter its password.")
    uk = _unlock(_unb64(header.get("uk_priv", "")), password)  # the password of the day it was made
    if not uk:
        with db() as c:  # or today's, when the owner changed it since (the key stayed the same)
            row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        uk = personal_key_open(row, password) if row and row["uk_pub"] == header.get("uk_pub") else None
    if not uk:
        raise RestoreError("Wrong password. Use your password from the day of the backup, or today's.")
    try:
        return _open(body, uk, MAGIC2 + header_raw)
    except InvalidTag:
        raise RestoreError("Wrong password, or the backup file is damaged.")


def restore_backup(uid, data, password="", report=None):
    """Replace this user's links and groups with the ones in the backup. Ids are
    given anew (other users' ids may be taken), so groups and pictures are mapped.

    A personal backup never holds who a group was shared with: a file can be restored
    on any server, into any account, and must not hand out access by itself. Sharing
    that exists on this server right now is kept for every group that comes back
    with the same name; for the others it ends. `report` (a dict) gets the names."""
    if data.startswith(MAGIC_FULL):  # a daily backup, for example from the cloud
        raise RestoreError(WHOLE_NOT_OWN)
    if data.startswith(MAGIC2):
        data = _open_personal_backup(uid, data, password)
    magic = next((m for m in (MAGIC, LEGACY_MAGIC) if data.startswith(m)), None)
    if magic:
        if not password:
            raise RestoreError("This backup is protected. Enter its password.")
        salt, nonce, body = data[len(magic):len(magic) + 16], data[len(magic) + 16:len(magic) + 28], data[len(magic) + 28:]
        try:
            data = AESGCM(_key(password, salt)).decrypt(nonce, body, magic)
        except InvalidTag:
            raise RestoreError("Wrong password, or the backup file is damaged.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        db_name = next((n for n in (BACKUP_DB, LEGACY_DB) if n in names), None)
        if db_name is None:
            raise KeyError(BACKUP_DB)
        if z.getinfo(db_name).file_size > MAX_BACKUP_DB:
            raise RestoreError("The backup's database is too large.")
    except (zipfile.BadZipFile, KeyError):
        raise RestoreError("This is not a TileMark backup file.")
    with tempfile.TemporaryDirectory() as tmp:
        snap = os.path.join(tmp, "restore.db")
        with open(snap, "wb") as f:
            f.write(z.read(db_name))
        try:
            old = sqlite3.connect(snap)
            old.row_factory = sqlite3.Row
            if old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
                old.close()  # an unencrypted daily backup: it holds everyone's links, never to be put in one account
                raise RestoreError(WHOLE_NOT_OWN)
            groups = [dict(r) for r in old.execute("SELECT * FROM groups")]
            links = [dict(r) for r in old.execute("SELECT * FROM links")]
            old.close()
        except sqlite3.Error:
            raise RestoreError("The backup's database cannot be read.")
        files = {}
        for info in z.infolist():
            name = os.path.basename(info.filename)
            if (info.filename.startswith("thumbs/") and re.fullmatch(r"[\w.-]+\.(webp|png)", name)
                    and info.file_size <= 20_000_000):
                files[name] = info
        moves = []
        with db() as c:  # one transaction: either everything is replaced or nothing
            l_cols = [r["name"] for r in c.execute("PRAGMA table_info(links)")
                      if r["name"] not in ("id", "user_id", "group_id", "thumb")]
            old_thumbs = [r["thumb"] for r in c.execute("SELECT thumb FROM links WHERE user_id=? AND thumb != ''", (uid,))]
            old_thumbs += change_thumbs(c, "owner_id=?", (uid,))
            shares = c.execute("SELECT g.name, s.user_id, s.can_edit, s.position, s.created_at FROM group_shares s "
                               "JOIN groups g ON g.id = s.group_id WHERE g.user_id=?", (uid,)).fetchall()
            c.execute("DELETE FROM links WHERE user_id=?", (uid,))
            c.execute("DELETE FROM groups WHERE user_id=?", (uid,))
            gmap = {}
            mains = {grp["id"] for grp in groups if not grp.get("parent_id")}
            # main groups first, so that a subgroup's group is there; one that lies in anything
            # else than a main group (a file can be made by anyone) becomes a main group
            for grp in sorted(groups, key=lambda r: (r.get("parent_id") in mains, r.get("position", r["id"]), r["id"])):
                name = str(grp.get("name") or "").strip()[:60]
                if not name:
                    continue
                parent = gmap.get(grp["parent_id"]) if grp.get("parent_id") in mains else None
                gid = get_or_create_group(c, uid, name, parent)
                c.execute("UPDATE groups SET position=? WHERE id=?", (grp.get("position", grp["id"]), gid))
                if _color(grp.get("color")):
                    c.execute("UPDATE groups SET color=? WHERE id=?", (grp["color"], gid))
                gmap[grp["id"]] = gid
            restored, skipped = 0, 0
            for row in links:
                # the same check as every other way in: a backup file can be made by anyone,
                # so a javascript: or other non-web address in it never becomes a link
                url = normalize_url(row.get("url") if isinstance(row.get("url"), str) else "")
                if not url:
                    skipped += 1
                    continue
                row.update(url=url, ukey=url_key(url), final_key="")
                row.setdefault("position", -row["id"])
                use = [k for k in l_cols if k in row]
                try:
                    new_id = c.execute(
                        f"INSERT INTO links (user_id, group_id, {','.join(use)}) VALUES (?,?,{','.join('?' * len(use))})",
                        [uid, gmap.get(row.get("group_id"))] + [row[k] for k in use]).lastrowid
                except sqlite3.IntegrityError:  # the same address twice in the file
                    continue
                restored += 1
                thumb = row.get("thumb") or ""
                if thumb in files:
                    new_name = f"{new_id}-{int(time.time() * 1000)}-{secrets.token_hex(3)}{os.path.splitext(thumb)[1]}"
                    path = os.path.join(tmp, new_name)
                    with open(path, "wb") as f:
                        f.write(z.read(files[thumb]))
                    moves.append((path, new_name))
                    c.execute("UPDATE links SET thumb=? WHERE id=?", (new_name, new_id))
                elif thumb:
                    c.execute("UPDATE links SET thumb='', thumb_kind='', custom_thumb=0 WHERE id=?", (new_id,))
            c.execute("UPDATE links SET status='error' WHERE status='pending' AND user_id=?", (uid,))
            kept, ended = set(), set()
            for sh in shares:
                back = find_group(c, uid, sh["name"])  # among the main groups only: a subgroup is never shared by itself
                if back:
                    c.execute("INSERT OR IGNORE INTO group_shares (group_id, user_id, can_edit, position, created_at) "
                              "VALUES (?,?,?,?,?)", (back, sh["user_id"], sh["can_edit"], sh["position"], sh["created_at"]))
                    kept.add(sh["name"])
                else:
                    ended.add(sh["name"])
            if report is not None and shares:
                report.update(shares_kept=sorted(kept, key=str.lower), shares_ended=sorted(ended, key=str.lower))
            for path, new_name in moves:  # inside the transaction: a failed copy undoes the restore
                shutil.move(path, os.path.join(THUMB_DIR, new_name))
        for name in old_thumbs:
            _remove_thumb(name)
    return restored, len(gmap), skipped


# Daily copy of the whole installation (all accounts) in data/backups, the last
# KEEP_BACKUPS kept. It holds the database and the pictures people uploaded
# themselves; fetched thumbnails are left out (they come back with ↻) so seven
# copies stay small. Restoring: stop TileMark, unzip one into the data folder,
# start it again. In the Home Assistant app it is off by default, because HA's
# own backups already contain the app's data.
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
BACKUP_EVERY = 24 * 3600 - 600
KEEP_BACKUPS = 7


def daily_backup_on():
    return get_setting("daily_backup", "off" if HA_APP else "on") == "on"


def list_backups():
    try:
        return sorted(n for n in os.listdir(BACKUP_DIR) if re.fullmatch(r"tilemark-\d{4}-\d{2}-\d{2}\.(zip|tmk)", n))
    except OSError:
        return []


SAFETY_PREFIX, KEEP_SAFETY = "tilemark-before-restore-", 3
RESET_PREFIX = "tilemark-before-reset-"  # the copy kept when the installation is reset
ASIDE_IN_BACKUP = "before-copy/"  # as in the data folder: see _follow_aside
KEEP_ON_RESTORE = ("node_id", "secret_key", "cookie_key_v2", "mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_pass", "mqtt_tls",
                   "mqtt_prefix", "mqtt_name", "mqtt_url", "mqtt_followers", "cloud_onedrive", "cloud_google")


def daily_backup():
    final = _write_full_backup(time.strftime("tilemark-%Y-%m-%d"))
    for old in list_backups()[:-KEEP_BACKUPS]:
        try:
            os.remove(os.path.join(BACKUP_DIR, old))
        except OSError:
            pass
    set_setting("backup_last", str(int(time.time())))
    try:
        mqtt.publish_state()  # Home Assistant's "Last backup" follows right away
        mqtt.reload()  # the first one: the sensor itself appears
    except Exception:
        app.logger.exception("MQTT")
    _cloud_wake.set()  # and to the cloud, when one is connected
    return final


# With encryption on, a backup file is: MAGIC_FULL + 4-byte header length + header
# (JSON: the backup key's public half, and its private half locked per admin and
# with the recovery key) + the zip sealed to the backup key, with MAGIC_FULL and
# the header as associated data, so neither can be changed unnoticed.
MAGIC_FULL = b"TILEMARK-FULL-1\n"


def _full_header():
    with db() as c:
        keys = [{"uk_priv": r["uk_priv"], "sealed": r["sealed"]} for r in c.execute(
            "SELECT u.uk_priv, g.sealed FROM bk_grants g JOIN users u ON u.id = g.user_id "
            "WHERE u.is_admin = 1 AND u.uk_pub = g.uk_pub AND u.uk_priv != ''")]
    return json.dumps({"v": 1, "bk_pub": get_setting("bk_pub", ""), "keys": keys,
                       "recovery": get_setting("bk_recovery", "")}).encode("utf-8")


# What a backup file never holds: the key that signs sign-in cookies, the list of signed-in
# devices, the MQTT password, the connections to cloud storage, the sync key of an account that
# follows another TileMark, a half-finished two-factor setup and a setup code. With the
# first two, anyone holding the file could sign in as a user of that day without a password.
# None of them is needed for a restore: a restore keeps this installation's own key and MQTT
# settings, and everyone signs in again afterwards. (A new installation made from a copied
# backup makes its own key at start; an MQTT broker password is entered again there.)
BACKUP_LEAVE_OUT = ("secret_key", "mqtt_pass", "setup_code", "cloud_onedrive", "cloud_google")


def _strip_secrets(con):
    """Removes the items above from a database copy, and wipes them from its free space too."""
    con.execute(f"DELETE FROM settings WHERE key IN ({','.join('?' * len(BACKUP_LEAVE_OUT))})", BACKUP_LEAVE_OUT)
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
        con.execute("DELETE FROM sessions")
    con.execute("DELETE FROM user_settings WHERE key IN ('totp_pending', 'follow_key')")
    con.commit()
    con.execute("VACUUM")  # deleted rows stay readable in the file until it is rebuilt


def _write_full_backup(base):
    """Write a backup of the whole installation: base + ".tmk" when encryption is on, else ".zip"."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    encrypt = backup_encryption_on()
    final = os.path.join(BACKUP_DIR, base + (".tmk" if encrypt else ".zip"))
    part = final + ".part"
    with tempfile.TemporaryDirectory() as tmp:
        snap = os.path.join(tmp, "tilemark.db")
        src, dst = sqlite3.connect(DB_PATH, timeout=30), sqlite3.connect(snap)
        with dst:
            src.backup(dst)  # consistent copy, even while the app is in use
        src.close()
        _strip_secrets(dst)
        own = [r[0] for r in dst.execute("SELECT thumb FROM links WHERE custom_thumb=1 AND thumb != ''")]
        own += [thumb for thumb, before in dst.execute("SELECT thumb, before FROM share_changes WHERE thumb != ''")
                if json.loads(before).get("custom_thumb")]
        dst.close()
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, BACKUP_DB)
            for name in sorted(set(own)):
                path = os.path.join(THUMB_DIR, os.path.basename(name))
                if os.path.isfile(path):
                    z.write(path, "thumbs/" + os.path.basename(name), zipfile.ZIP_STORED)
            for uid, path in sorted(_asides().items()):  # the own links of accounts that follow another TileMark
                try:
                    z.write(path, f"{ASIDE_IN_BACKUP}{uid}.zip", zipfile.ZIP_STORED)
                except FileNotFoundError:  # brought back just now
                    pass
    if encrypt:
        with open(part, "rb") as f:
            plain = f.read()
        header = _full_header()
        with open(part, "wb") as f:
            f.write(MAGIC_FULL + struct.pack(">I", len(header)) + header
                    + _seal(plain, _unb64(get_setting("bk_pub", "")), MAGIC_FULL + header))
    os.replace(part, final)
    return final


def read_full_backup(path, secret="", uid=None):
    """The zip inside a backup of the whole installation. An encrypted one opens with
    the password of an admin (the current one, or theirs on the day of the backup) or
    with the recovery key."""
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(MAGIC_FULL):
        return data
    try:
        n = struct.unpack(">I", data[len(MAGIC_FULL):len(MAGIC_FULL) + 4])[0]
        header_raw = data[len(MAGIC_FULL) + 4:len(MAGIC_FULL) + 4 + n]
        header, body = json.loads(header_raw), data[len(MAGIC_FULL) + 4 + n:]
        pub = header["bk_pub"]
    except (struct.error, ValueError, KeyError, TypeError):
        raise FullRestoreError("That file is not a TileMark backup.")
    if not secret:
        raise FullRestoreError("This backup is encrypted. Enter your password or the recovery key.")
    fits = lambda k: k if (k and _b64(_pub_of(k)) == pub) else None
    bk = None
    if uid:  # the current admin's password, through their access today
        with db() as c:
            row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if row and check_password_hash(row["pw_hash"], secret):
                grant = _grant_valid(c, row)
                uk = personal_key_open(row, secret) if grant else None
                try:
                    bk = fits(_open(_unb64(grant["sealed"]), uk)) if uk else None
                except InvalidTag:
                    bk = None
    for k in header.get("keys", []) if not bk else []:  # an admin's password on the day of the backup
        uk = _unlock(_unb64(k.get("uk_priv", "")), secret)
        if uk:
            try:
                bk = fits(_open(_unb64(k.get("sealed", "")), uk))
            except InvalidTag:
                bk = None
            if bk:
                break
    if not bk:
        bk = backup_key_with_recovery(secret, _unb64(header.get("recovery", "")), pub)
    if not bk:
        raise FullRestoreError("That password or recovery key does not open this backup.")
    try:
        return _open(body, bk, MAGIC_FULL + header_raw)
    except InvalidTag:
        raise FullRestoreError("The backup file is damaged.")


def all_backups():
    """Daily backups and the safety copies made before a restore, newest first."""
    out = []
    try:
        names = os.listdir(BACKUP_DIR)
    except OSError:
        names = []
    for n in names:
        m = re.fullmatch(r"tilemark-(\d{4}-\d{2}-\d{2})\.(zip|tmk)", n) or re.fullmatch(
            "(?:" + re.escape(SAFETY_PREFIX) + "|" + re.escape(RESET_PREFIX) + r")(\d{4}-\d{2}-\d{2})-\d{6}\.(zip|tmk)", n)
        if m:
            st = os.stat(os.path.join(BACKUP_DIR, n))
            kind = "safety" if n.startswith(SAFETY_PREFIX) else "reset" if n.startswith(RESET_PREFIX) else "daily"
            out.append({"name": n, "date": m.group(1), "size": st.st_size, "made_at": int(st.st_mtime),
                        "kind": kind, "encrypted": n.endswith(".tmk")})
    return sorted(out, key=lambda b: b["made_at"], reverse=True)


class FullRestoreError(Exception):
    pass


def restore_full_backup(name, secret="", uid=None):
    """Replace the whole installation (every account) with a daily backup. A safety
    copy of the current state is made first, so a restore can itself be undone."""
    entry = next((b for b in all_backups() if b["name"] == name), None)
    if not entry:
        raise FullRestoreError("That backup was not found.")
    return restore_full_file(os.path.join(BACKUP_DIR, name), secret, uid)


def restore_full_file(path, secret="", uid=None):
    """The same, from a file anywhere (a daily backup, or one fetched from the cloud)."""
    with open(path, "rb") as f:
        start = f.read(32)
    if start.startswith((MAGIC, MAGIC2, LEGACY_MAGIC)):
        raise FullRestoreError("This is a backup of one account. Restore it in Your account, under Backup and restore.")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            z = zipfile.ZipFile(io.BytesIO(read_full_backup(path, secret, uid)))
            info = z.getinfo(BACKUP_DB)
        except (zipfile.BadZipFile, KeyError, OSError):
            raise FullRestoreError("That file is not a TileMark backup.")
        if info.file_size > MAX_BACKUP_DB:
            raise FullRestoreError("The backup's database is too large.")
        snap = os.path.join(tmp, "restore.db")
        with open(snap, "wb") as f:
            f.write(z.read(info))
        try:
            chk = sqlite3.connect(snap)
            if not chk.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
                chk.close()
                raise FullRestoreError("This is a backup of one account. Restore it in Your account, under Backup and restore.")
            ok = chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            users = chk.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            links = chk.execute("SELECT COUNT(*) FROM links").fetchone()[0]
            chk.close()
        except sqlite3.Error:
            raise FullRestoreError("The backup's database cannot be read.")
        if not ok or users < 1:  # a backup without accounts would lock everyone out
            raise FullRestoreError("The backup's database is damaged or has no accounts.")
        safety = _write_full_backup(SAFETY_PREFIX + time.strftime("%Y-%m-%d-%H%M%S"))
        for old in [b["name"] for b in all_backups() if b["kind"] == "safety"][KEEP_SAFETY:]:
            try:
                os.remove(os.path.join(BACKUP_DIR, old))
            except OSError:
                pass
        with db() as c:  # how this installation connects (MQTT, its device id in HA, its key) stays as it is now
            keep = c.execute(f"SELECT key, value FROM settings WHERE key IN ({','.join('?' * len(KEEP_ON_RESTORE))})",
                             KEEP_ON_RESTORE).fetchall()
            # sync keys too, for an account that still follows the same TileMark afterwards
            sync_keys = [(r["user_id"], r["username"], json.loads(r["follow"])["url"], r["value"]) for r in c.execute(
                "SELECT k.user_id, u.username, f.value AS follow, k.value FROM user_settings k JOIN users u ON u.id = k.user_id "
                "JOIN user_settings f ON f.user_id = k.user_id AND f.key='follow' WHERE k.key='follow_key'")]
            removed = [tuple(r) for r in c.execute("SELECT hash, removed_at FROM removed_keys")]
            old_thumbs = {r["thumb"] for r in c.execute(
                "SELECT thumb FROM links WHERE thumb != '' UNION SELECT thumb FROM share_changes WHERE thumb != ''")}
            old_names = {r["id"]: r["username"] for r in c.execute("SELECT id, username FROM users")}
        src, dst = sqlite3.connect(snap), sqlite3.connect(DB_PATH, timeout=60)
        try:
            src.backup(dst)  # replaces the live database in one step, while the app keeps running
        finally:
            src.close()
            dst.close()
        for member in z.infolist():
            fname = os.path.basename(member.filename)
            if (member.filename.startswith("thumbs/") and re.fullmatch(r"[\w.-]+\.(webp|png)", fname)
                    and member.file_size <= 20_000_000 and not os.path.exists(os.path.join(THUMB_DIR, fname))):
                with open(os.path.join(THUMB_DIR, fname), "wb") as f:
                    f.write(z.read(member))
        # the links that accounts had put aside that day. Those of now are in the safety copy.
        asides = {}
        for member in z.infolist():
            m = re.fullmatch(re.escape(ASIDE_IN_BACKUP) + r"(\d+)\.zip", member.filename)
            if m:
                os.makedirs(FOLLOW_DIR, mode=0o700, exist_ok=True)
                asides[int(m.group(1))] = path_ = _follow_aside(m.group(1)) + ".part"
                with z.open(member) as src, open(path_, "wb") as out:
                    shutil.copyfileobj(src, out)
    init_db()  # an older backup gets today's columns
    pending = []
    with db() as c:
        for r in keep:
            c.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (r["key"], r["value"]))
        for uid_, username, url, key in sync_keys:
            row = c.execute("SELECT u.username, f.value FROM users u JOIN user_settings f ON f.user_id = u.id AND f.key='follow' WHERE u.id=?", (uid_,)).fetchone()
            if row and row["username"] == username and json.loads(row["value"])["url"] == url:
                c.execute("INSERT OR REPLACE INTO user_settings (user_id, key, value) VALUES (?, 'follow_key', ?)", (uid_, key))
        for row in c.execute("SELECT user_id, value FROM user_settings WHERE key='follow'").fetchall():  # ask for everything again
            c.execute("UPDATE user_settings SET value=? WHERE user_id=? AND key='follow'", (json.dumps({**json.loads(row["value"]), "tag": "", "next": 0}), row["user_id"]))
        for r in c.execute("SELECT id, thumb, custom_thumb, remote_id FROM links WHERE thumb != ''").fetchall():
            if not os.path.isfile(os.path.join(THUMB_DIR, os.path.basename(r["thumb"]))):
                if r["remote_id"]:  # comes from the TileMark it is a copy of, not from the website
                    c.execute("UPDATE links SET thumb='', thumb_kind='', custom_thumb=0, remote_thumb='' WHERE id=?", (r["id"],))
                    continue
                c.execute("UPDATE links SET thumb='', thumb_kind='', custom_thumb=0, status='pending' WHERE id=?", (r["id"],))
                pending.append(r["id"])
        c.execute("DELETE FROM sessions")  # everyone signs in again, with the restored accounts
        _drop_removed(c, removed)
        thumbs = {r["thumb"] for r in c.execute("SELECT thumb FROM links WHERE thumb != ''")}
        names = {r["id"]: r["username"] for r in c.execute("SELECT id, username FROM users")}
    for thumb in old_thumbs - thumbs:
        _remove_thumb(thumb)
    for uid_ in _asides():  # a backup from before 2.19.2 has none: then only the same person's file stays
        if uid_ not in asides and names.get(uid_) != old_names.get(uid_):
            _forget_aside(uid_)
    for uid_, path_ in asides.items():
        os.replace(path_, _follow_aside(uid_))
    for link_id in pending:
        queue(link_id)
    mqtt.last_payload = None  # publish the restored counts
    mqtt.reload()
    return {"links": links, "users": users, "safety": os.path.basename(safety)}


def _encryption_status():
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (me(),)).fetchone()
        access = bool(_grant_valid(c, row))
        admins_without = c.execute("SELECT COUNT(*) FROM users u WHERE is_admin=1 AND NOT EXISTS "
                                   "(SELECT 1 FROM bk_grants g WHERE g.user_id=u.id AND g.uk_pub=u.uk_pub AND u.uk_pub != '')").fetchone()[0]
    return {"on": backup_encryption_on(), "access": access, "personal_key": bool(row["uk_pub"]),
            "admins_without_access": admins_without}


@app.get("/api/backups")
def list_full_backups():
    return jsonify(backups=all_backups(), daily=daily_backup_on(), encryption=_encryption_status())


@app.post("/api/backups")
def make_full_backup_now():
    """Make today's daily backup now (replaces an earlier one from today)."""
    daily_backup()
    return jsonify(ok=True, backups=all_backups())


@app.get("/api/backups/<name>")
def download_full_backup(name):
    if not any(b["name"] == name for b in all_backups()):
        return jsonify(error="Not found"), 404
    return send_from_directory(BACKUP_DIR, name, as_attachment=True, max_age=0)


@app.post("/api/backups/restore")
def restore_full_backup_api():
    d = request.get_json(force=True, silent=True) or {}
    name = str(d.get("name", ""))
    entry = next((b for b in all_backups() if b["name"] == name), None)
    if not entry:
        return jsonify(error="That backup was not found."), 404
    if str(d.get("confirm", "")).strip() != entry["date"]:
        return jsonify(error=f"To confirm, type the date of the backup: {entry['date']}"), 400
    try:
        result = restore_full_backup(name, str(d.get("secret", "")), me())
    except FullRestoreError as e:
        return jsonify(error=str(e), need_secret=entry["encrypted"]), 400
    session.clear()
    return jsonify(ok=True, **result)


@app.post("/api/backups/file")
@one_big_upload
def restore_backup_file():
    """Admin: restore the whole installation from a daily backup that isn't on this server,
    such as one downloaded from the cloud or from an old server."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose a backup file."), 400
    if request.form.get("confirm", "").strip() != "RESTORE":
        return jsonify(error="To confirm, type RESTORE in capital letters."), 400
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "upload")
        f.save(path)
        try:
            result = restore_full_file(path, request.form.get("secret", ""), me())
        except FullRestoreError as e:
            return jsonify(error=str(e)), 400
    session.clear()
    return jsonify(ok=True, **result)


@app.post("/api/backups/encryption")
def backup_encryption():
    """Admin: turn encryption of the whole-installation backups on or off, make a new
    recovery key, or get access again with the recovery key."""
    d = request.get_json(force=True, silent=True) or {}
    action, secret = d.get("action"), str(d.get("password", ""))
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (me(),)).fetchone()
    password_ok = via_ingress() or check_password_hash(row["pw_hash"], secret)
    if action == "on":
        if not password_ok:
            return jsonify(error="The current password is not correct."), 403
        if backup_encryption_on():
            return jsonify(error="Backups are already encrypted."), 409
        bk, recovery = _raw_priv(X25519PrivateKey.generate()), new_recovery_key()
        with db() as c:
            for key, value in (("bk_pub", _b64(_pub_of(bk))), ("bk_recovery", _b64(_lock(bk, _recovery_norm(recovery)))),
                               ("bk_on", "on")):
                c.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, value))
            c.execute("DELETE FROM bk_grants")
            share_backup_key(c, bk)
        if daily_backup_on():
            daily_backup()  # the first encrypted one, before the old ones go
        removed = 0
        for b in all_backups():  # the unencrypted ones: confirmed by the admin before turning this on
            if not b["encrypted"]:
                try:
                    os.remove(os.path.join(BACKUP_DIR, b["name"]))
                    removed += 1
                except OSError:
                    pass
        return jsonify(ok=True, recovery=recovery, removed=removed, encryption=_encryption_status(), backups=all_backups())
    if action == "off":
        if not password_ok:
            return jsonify(error="The current password is not correct."), 403
        with db() as c:
            c.execute("DELETE FROM settings WHERE key IN ('bk_pub', 'bk_recovery', 'bk_on')")
            c.execute("DELETE FROM bk_grants")
        return jsonify(ok=True, encryption=_encryption_status())
    if action in ("recovery", "unlock"):
        if not backup_encryption_on():
            return jsonify(error="Backups are not encrypted."), 400
        with db() as c:
            bk = (backup_key_with_password(c, row, secret) if check_password_hash(row["pw_hash"], secret) else None) \
                or backup_key_with_recovery(secret)
            if not bk:
                return jsonify(error="That password or recovery key is not right."), 403
            share_backup_key(c, bk)  # you (and any admin without access) can open the backups again
            if action == "recovery":
                recovery = new_recovery_key()
                c.execute("UPDATE settings SET value=? WHERE key='bk_recovery'", (_b64(_lock(bk, _recovery_norm(recovery))),))
                return jsonify(ok=True, recovery=recovery, encryption=_encryption_status())
        return jsonify(ok=True, encryption=_encryption_status())
    return jsonify(error="Nothing to do."), 400


# ------------------------------------------------------------ cloud backup
# The daily backup of the whole installation can also go to the admin's own OneDrive or
# Google Drive. How it works:
#
# * Signing in uses the "device" way (as a TV does): TileMark shows a short code, the admin
#   types it on Microsoft's or Google's own page. No password passes through TileMark, and
#   it works behind any address, without a public one.
# * TileMark asks for the smallest access there is: its own app folder in OneDrive, and only
#   the files it made itself in Google Drive.
# * Only encrypted backups (.tmk) are uploaded. With encryption off, uploading waits.
# * Every installation has its own folder, so two TileMarks never overwrite each other. A
#   new connection gets a new folder; signing in again to the same account keeps it.
# * The newest KEEP_CLOUD files in that folder are kept. Old ones are only removed right
#   after a new one has arrived complete, so when uploading stops, nothing disappears.
# * The connection (a refresh token) is kept in the settings. It never goes into a backup,
#   and a restore keeps this installation's own.
#
# The registered names of TileMark at Microsoft and Google (client IDs) are put in when the
# image is built, from the repository's secrets. Someone who builds TileMark themselves can
# set their own. Google's "client secret" for this kind of app is not really a secret (it
# ships with the app, as Google expects); it only says which app is asking.
KEEP_CLOUD = 30
CLOUD_RETRY = (900, 3600, 3 * 3600, 6 * 3600)  # wait after the 1st, 2nd, 3rd and every later failure
CLOUD_LOST_AFTER = 3  # failures in a row before it counts as disconnected (one hiccup doesn't)
CLOUD_FILE = re.compile(r"tilemark-(\d{4}-\d{2}-\d{2})\.tmk")


class CloudError(Exception):
    def __init__(self, message, login=False):
        super().__init__(message)
        self.login = login  # only signing in again helps


def _cloud_http(method, url, **kw):
    kw.setdefault("timeout", (10, 120))
    try:
        return requests.request(method, url, **kw)
    except requests.RequestException as e:
        app.logger.warning("cloud backup: %s", type(e).__name__)  # the message can hold a private address
        raise CloudError("The cloud service can't be reached.")


def _cloud_json(r):
    try:
        d = r.json()
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


class CloudDrive:
    """What OneDrive and Google Drive have in common: signing in, and the kept connection."""
    key = name = sign_in = scope = device_url = token_url = ""

    def __init__(self, client_id, client_secret=""):
        self.client_id, self.client_secret = client_id.strip(), client_secret.strip()
        self.pending = None      # a sign-in that is waiting for the admin
        self.sign_in_error = ""  # why the last one didn't work out
        self.uploading = False
        self._access = ("", "", 0)  # connection, access token, good until
        self._lock = threading.RLock()

    def available(self):
        return bool(self.client_id)

    # -- the kept connection
    def state(self):
        try:
            return json.loads(get_setting("cloud_" + self.key, "") or "null")
        except ValueError:
            return None

    def update(self, cid, **changes):
        """Change the kept connection, unless it was replaced or removed in the meantime."""
        with self._lock:
            st = self.state()
            if not st or st["cid"] != cid:
                return False
            set_setting("cloud_" + self.key, json.dumps({**st, **changes}))
            return True

    def connected(self):
        st = self.state()
        return bool(st and not st["login"] and st["fails"] < CLOUD_LOST_AFTER)

    # -- signing in
    def _extra(self):
        return {"client_secret": self.client_secret} if self.client_secret else {}

    def start_sign_in(self, label):
        r = _cloud_http("POST", self.device_url, data={"client_id": self.client_id, "scope": self.scope}, timeout=(10, 30))
        d = _cloud_json(r)
        url = str(d.get("verification_uri") or d.get("verification_url") or "")
        if not r.ok or not d.get("device_code") or not url.startswith("https://"):
            app.logger.warning("cloud backup: %s sign-in refused: %s %s", self.name, r.status_code, str(d.get("error", ""))[:200])
            raise CloudError("The cloud service refused to start the sign-in.")
        self.sign_in_error = ""
        self.pending = {"id": secrets.token_hex(6), "device_code": d["device_code"], "code": str(d.get("user_code", "")), "url": url,
                        "until": time.time() + int(d.get("expires_in") or 900), "every": max(1, int(d.get("interval") or 5)),
                        "label": label}
        return self.pending

    def poll_sign_in(self):
        """Ask once whether the admin has finished. True while there is something to wait for."""
        p = self.pending
        if not p:
            return False
        if time.time() > p["until"]:
            return self._sign_in_failed(p, "The code has expired. Try again.")
        try:
            r = _cloud_http("POST", self.token_url, timeout=(10, 30), data={
                "client_id": self.client_id, **self._extra(), "device_code": p["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        except CloudError:
            return True  # a hiccup: ask again
        d = _cloud_json(r)
        if not r.ok:
            error = d.get("error")
            if error == "slow_down":
                p["every"] += 5
            if error in ("authorization_pending", "slow_down") or r.status_code >= 500:
                return True
            app.logger.warning("cloud backup: %s sign-in ended: %s", self.name, str(error)[:200])
            return self._sign_in_failed(p, "Access was refused." if error in ("access_denied", "authorization_declined")
                                        else "The code has expired. Try again." if error == "expired_token"
                                        else "The cloud service refused the sign-in.")
        if not d.get("refresh_token") or not d.get("access_token"):
            return self._sign_in_failed(p, "The cloud service refused the sign-in.")
        try:
            account = self.account(d)
        except CloudError as e:
            return self._sign_in_failed(p, str(e))
        with self._lock:
            if self.pending is not p:  # cancelled meanwhile
                return False
            old, cid = self.state() or {}, secrets.token_hex(6)
            same = bool(old) and bool(account) and old["account"] == account
            set_setting("cloud_" + self.key, json.dumps({
                "cid": cid, "refresh": d["refresh_token"], "account": account,
                "folder": old["folder"] if same else f"{p['label']} {secrets.token_hex(3)}",
                "last": old["last"] if same else 0, "mark": old["mark"] if same else "",
                "fails": 0, "retry": 0, "problem": "", "login": False}))
            self._access = (cid, d["access_token"], time.time() + int(d.get("expires_in") or 3600) - 120)
            self.pending = None
        cloud_connected()
        return False

    def _sign_in_failed(self, p, why):
        with self._lock:
            if self.pending is p:
                self.pending, self.sign_in_error = None, why
        return False

    def _wait_for_sign_in(self, p):
        while self.pending is p:
            time.sleep(p["every"])
            try:
                if self.pending is not p or not self.poll_sign_in():
                    return
            except Exception:
                app.logger.exception("cloud sign-in")
                self._sign_in_failed(p, "The cloud service refused the sign-in.")

    def forget(self):
        # Only forgotten here, not withdrawn at the provider: withdrawing takes the access
        # away from every TileMark that is connected to the same account.
        with self._lock:
            self.pending, self.sign_in_error, self._access = None, "", ("", "", 0)
            set_setting("cloud_" + self.key, None)

    # -- requests with the kept connection
    def token(self, fresh=False):
        with self._lock:
            st = self.state()
            if not st:
                raise CloudError("Not connected.")
            cid, token, until = self._access
            if not fresh and cid == st["cid"] and time.time() < until:
                return token
            r = _cloud_http("POST", self.token_url, timeout=(10, 30), data={
                "client_id": self.client_id, **self._extra(), "refresh_token": st["refresh"], "grant_type": "refresh_token"})
            d = _cloud_json(r)
            if not r.ok or not d.get("access_token"):
                app.logger.warning("cloud backup: %s refused the connection: %s %s", self.name, r.status_code, str(d.get("error", ""))[:200])
                if d.get("error") in ("invalid_grant", "interaction_required", "consent_required"):
                    raise CloudError("The sign-in has expired. Connect again.", login=True)
                raise CloudError("The cloud service can't be reached." if r.status_code >= 500 or r.status_code == 429
                                 else "The cloud service refused the connection.")
            if d.get("refresh_token"):  # Microsoft gives a new one every time, which is good for another 90 days
                self.update(st["cid"], refresh=d["refresh_token"])
            self._access = (st["cid"], d["access_token"], time.time() + int(d.get("expires_in") or 3600) - 120)
            return d["access_token"]

    def call(self, method, url, ok=(), **kw):
        headers = kw.pop("headers", {})
        for fresh in (False, True):
            r = _cloud_http(method, url, headers={**headers, "Authorization": "Bearer " + self.token(fresh)}, **kw)
            if r.status_code != 401:
                break
        return self.checked(r, ok, f"{method} {urlsplit(url).path}")

    def checked(self, r, ok=(), what="an upload"):
        if r.ok or r.status_code in ok:
            return r
        why = r.text[:400] if not r.headers.get("Content-Type", "").startswith("application/octet-stream") else ""
        app.logger.warning("cloud backup: %s answered %s to %s: %s", self.name, r.status_code, what, why)
        if r.status_code == 507 or re.search(r"quotaLimitReached|storageQuotaExceeded|insufficientStorage", why):
            raise CloudError("The cloud storage is full.")
        if r.status_code == 429 or r.status_code >= 500:
            raise CloudError("The cloud service can't be reached.")
        raise CloudError("The cloud service refused the request.")

    def download(self, file_id, target):
        with self.call("GET", self.content_url(file_id), stream=True) as r:
            try:
                for chunk in r.iter_content(1 << 20):
                    target.write(chunk)
            except requests.RequestException:
                raise CloudError("The cloud service can't be reached.")


class OneDrive(CloudDrive):
    key, name, sign_in = "onedrive", "OneDrive", "Microsoft"
    scope = "Files.ReadWrite.AppFolder offline_access openid profile email"
    device_url = "https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode"
    token_url = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"
    api = "https://graph.microsoft.com/v1.0/me/drive"
    CHUNK = 32 * 320 * 1024  # Microsoft wants pieces of a multiple of 320 kB
    SMALL = 4 * MB           # up to this size a file goes in one request

    def account(self, tokens):
        try:  # who signed in, from the ID token (it came straight from Microsoft over HTTPS)
            part = tokens["id_token"].split(".")[1]
            d = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
            return str(d.get("email") or d.get("preferred_username") or "")[:200]
        except (KeyError, IndexError, ValueError, AttributeError):
            return ""

    def _pages(self, url, **kw):
        while url:
            r = self.call("GET", url, ok=(404,), **kw)
            d = _cloud_json(r) if r.status_code != 404 else {}
            yield from d.get("value", [])
            url, kw = d.get("@odata.nextLink"), {}

    def files(self, folder=None):
        want = {"$select": "id,name,size,folder", "$top": "200"}
        folders = [folder] if folder else [f["name"] for f in self._pages(self.api + "/special/approot/children", params=want) if "folder" in f]
        out = []
        for name in folders:
            for f in self._pages(f"{self.api}/special/approot:/{quote(name)}:/children", params=want):
                m = CLOUD_FILE.fullmatch(f.get("name", ""))
                if m and "folder" not in f:
                    out.append({"id": f["id"], "folder": name, "name": f["name"], "date": m.group(1), "size": int(f.get("size") or 0)})
        return out

    def upload(self, f, size, folder, name):
        # The folder is never made by itself: Microsoft answers "invalidRequest" to that inside an
        # app folder (since the autumn of 2026). Writing a file to its path makes the folder too.
        self.call("GET", self.api + "/special/approot")  # makes TileMark's app folder the first time
        path = f"{self.api}/special/approot:/{quote(folder)}/{quote(name)}:"
        if size <= self.SMALL:  # replaces an earlier one of the same day
            d = _cloud_json(self.call("PUT", path + "/content", data=f.read(), headers={"Content-Type": "application/octet-stream"}))
            return d.get("id"), int(d.get("size") or -1)
        r = self.call("POST", path + "/createUploadSession", json={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        url, start = _cloud_json(r).get("uploadUrl", ""), 0
        if not url:
            raise CloudError("The cloud service refused the request.")
        while start < size:
            piece = f.read(min(self.CHUNK, size - start))
            if not piece:
                raise CloudError("The upload did not arrive complete.")
            r = self.checked(_cloud_http("PUT", url, data=piece, headers={  # this address needs no sign-in
                "Content-Range": f"bytes {start}-{start + len(piece) - 1}/{size}"}))
            start += len(piece)
        d = _cloud_json(r)
        return d.get("id"), int(d.get("size") or -1)

    def delete(self, file_id):
        self.call("DELETE", f"{self.api}/items/{quote(file_id, safe='!')}", ok=(404,))

    def content_url(self, file_id):
        return f"{self.api}/items/{quote(file_id, safe='!')}/content"


class GoogleDrive(CloudDrive):
    key, name, sign_in = "google", "Google Drive", "Google"
    scope = "https://www.googleapis.com/auth/drive.file"
    device_url = "https://oauth2.googleapis.com/device/code"
    token_url = "https://oauth2.googleapis.com/token"
    api = "https://www.googleapis.com/drive/v3"
    upload_api = "https://www.googleapis.com/upload/drive/v3"
    FOLDER = "application/vnd.google-apps.folder"

    def available(self):
        return bool(self.client_id and self.client_secret)

    def account(self, tokens):
        if self.scope not in str(tokens.get("scope", self.scope)).split():
            raise CloudError("Access was refused.")
        r = _cloud_http("GET", self.api + "/about", params={"fields": "user(emailAddress)"},
                        headers={"Authorization": "Bearer " + tokens["access_token"]})
        return str((_cloud_json(self.checked(r)).get("user") or {}).get("emailAddress") or "")[:200]

    # Names are not unique in Google Drive, so TileMark finds its files by a mark it puts on
    # them ("appProperties", which only this app can see).
    def _find(self, kind, folder=None):
        q = f"trashed = false and appProperties has {{ key='tilemark' and value='{kind}' }}"
        if folder:
            q += f" and appProperties has {{ key='folder' and value='{folder}' }}"
        page, out = None, []
        while True:
            d = _cloud_json(self.call("GET", self.api + "/files", params={
                "q": q, "pageSize": 1000, "orderBy": "createdTime", "fields": "nextPageToken,files(id,name,size,appProperties)",
                **({"pageToken": page} if page else {})}))
            out += d.get("files", [])
            page = d.get("nextPageToken")
            if not page:
                return out

    def files(self, folder=None):
        out = []
        for f in self._find("backup", folder):
            m = CLOUD_FILE.fullmatch(f.get("name", ""))
            if m:
                out.append({"id": f["id"], "folder": (f.get("appProperties") or {}).get("folder", ""), "name": f["name"],
                            "date": m.group(1), "size": int(f.get("size") or 0)})
        return out

    def _folder(self, kind, name, parent=None):
        found = self._find(kind, name if kind == "folder" else None)
        if found:
            return found[0]["id"]
        body = {"name": name, "mimeType": self.FOLDER, "appProperties": {"tilemark": kind, "folder": name}}
        if parent:
            body["parents"] = [parent]
        return _cloud_json(self.call("POST", self.api + "/files", params={"fields": "id"}, json=body))["id"]

    def upload(self, f, size, folder, name):
        parent = self._folder("folder", folder, self._folder("root", "TileMark"))
        r = self.call("POST", self.upload_api + "/files", params={"uploadType": "resumable", "fields": "id,size"},
                      headers={"X-Upload-Content-Type": "application/octet-stream", "X-Upload-Content-Length": str(size)},
                      json={"name": name, "parents": [parent], "appProperties": {"tilemark": "backup", "folder": folder}})
        url = r.headers.get("Location", "")
        if not url:
            raise CloudError("The cloud service refused the request.")
        d = _cloud_json(self.checked(_cloud_http("PUT", url, data=f, headers={"Content-Type": "application/octet-stream"},
                                                 timeout=(10, 600))))
        return d.get("id"), int(d.get("size") or -1)

    def delete(self, file_id):
        self.call("DELETE", f"{self.api}/files/{quote(file_id, safe='')}", ok=(404,))

    def content_url(self, file_id):
        return f"{self.api}/files/{quote(file_id, safe='')}?alt=media"


CLOUDS = {c.key: c for c in (
    OneDrive(os.environ.get("ONEDRIVE_CLIENT_ID", "")),
    GoogleDrive(os.environ.get("GOOGLE_CLIENT_ID", ""), os.environ.get("GOOGLE_CLIENT_SECRET", "")))}
_cloud_wake = threading.Event()
_cloud_uploads = threading.Lock()


def cloud_backup_file():
    """The newest daily backup that may be uploaded: an encrypted one, while encryption is on."""
    names = [n for n in list_backups() if n.endswith(".tmk")] if backup_encryption_on() else []
    return os.path.join(BACKUP_DIR, names[-1]) if names else None


def cloud_connected():
    """After signing in: daily backups are on from now, and the first upload starts."""
    set_setting("daily_backup", "on")
    if backup_encryption_on() and not cloud_backup_file():
        daily_backup()
    mqtt.reannounce()  # its sensors appear in Home Assistant
    _cloud_wake.set()


def cloud_upload(c, now=None):
    """Upload the newest backup when it isn't there yet. Returns True when it was uploaded."""
    now = now or time.time()
    st, path = c.state(), cloud_backup_file()
    if not st or st["login"] or st["retry"] > now or not path:
        return False
    c.uploading = True
    try:
        with open(path, "rb") as f:
            info, name = os.fstat(f.fileno()), os.path.basename(path)
            mark = f"{name}:{info.st_mtime_ns}:{info.st_size}"
            if mark == st["mark"]:
                return False
            new_id, size = c.upload(f, info.st_size, st["folder"], name)
        if not new_id or size != info.st_size:
            raise CloudError("The upload did not arrive complete.")
        if not c.update(st["cid"], mark=mark, last=int(time.time()), fails=0, retry=0, problem=""):
            return False  # disconnected meanwhile
        try:
            cloud_clean_up(c, st["folder"], name, new_id)
        except CloudError as e:  # the backup is safe; too many old ones is no failure, and the next upload tries again
            app.logger.warning("cloud backup: old files not removed: %s", e)
        return True
    except (CloudError, OSError) as e:
        fails = st["fails"] + 1
        c.update(st["cid"], fails=fails, retry=int(now + CLOUD_RETRY[min(fails, len(CLOUD_RETRY)) - 1]),
                 login=bool(getattr(e, "login", False)),
                 problem=str(e) if isinstance(e, CloudError) else "The backup file can't be read.")
        return False
    finally:
        c.uploading = False
        try:
            mqtt.publish_state()
        except Exception:
            app.logger.exception("MQTT")


def cloud_clean_up(c, folder, name, new_id):
    """Keep the newest KEEP_CLOUD backups in this installation's own folder."""
    files = [f for f in c.files(folder) if f["folder"] == folder]
    if not any(f["id"] == new_id for f in files):  # the new one isn't listed yet: next time
        return
    for f in files:
        if f["name"] == name and f["id"] != new_id:  # an earlier one of the same day
            c.delete(f["id"])
    keep = set(sorted({f["name"] for f in files})[-KEEP_CLOUD:])
    for f in files:
        if f["name"] not in keep and f["id"] != new_id:
            c.delete(f["id"])


def cloud_step():
    with _cloud_uploads:  # one upload at a time
        for c in CLOUDS.values():
            try:
                cloud_upload(c)
            except Exception:
                app.logger.exception("cloud backup")


def _cloud_loop():
    while True:
        _cloud_wake.wait(900)
        _cloud_wake.clear()
        cloud_step()


def _cloud_label():
    """What an installation's folder starts with, so you recognise it in the cloud."""
    host = "Home Assistant" if HA_APP else request.host.split(":")[0]
    return re.sub(r"[^A-Za-z0-9. -]", "", host).strip(" .-")[:40] or "TileMark"


def _cloud_status(c):
    st, p = c.state(), c.pending
    if not st:
        state = "off"
    elif st["login"]:
        state = "login"
    elif st["fails"]:
        state = "error"
    else:
        state = "connected"
    return {"id": c.key, "name": c.name, "sign_in": c.sign_in, "available": c.available(), "state": state, "connected": c.connected(), "uploading": c.uploading,
            "account": st["account"] if st else "", "folder": st["folder"] if st else "", "last": st["last"] if st else 0,
            "problem": st["problem"] if st else "", "sign_in_error": c.sign_in_error,
            "pending": {"code": p["code"], "url": p["url"]} if p else None}


def _cloud_answer(**more):
    return jsonify(clouds=[_cloud_status(c) for c in CLOUDS.values()], keep=KEEP_CLOUD, encryption=backup_encryption_on(),
                   daily=daily_backup_on(), **more)


@app.get("/api/cloud")
def cloud_status():
    return _cloud_answer()


@app.post("/api/cloud/<key>")
def cloud_action(key):
    """Admin: connect, cancel (a sign-in that is waiting), upload (now), disconnect."""
    c = CLOUDS.get(key)
    if not c:
        return jsonify(error="Not found"), 404
    action = (request.get_json(force=True, silent=True) or {}).get("action")
    if action == "connect":
        if not c.available():
            return jsonify(error="This TileMark was built without a sign-in for this service."), 400
        try:
            p = c.start_sign_in(_cloud_label())
        except CloudError as e:
            return jsonify(error=str(e)), 409  # not 502: a reverse proxy may replace that with its own page
        if not os.environ.get("TILEMARK_NO_WORKERS"):
            threading.Thread(target=c._wait_for_sign_in, args=(p,), daemon=True).start()
    elif action == "cancel":
        c.pending, c.sign_in_error = None, ""
    elif action == "upload":
        st = c.state()
        if not st or st["login"]:
            return jsonify(error="Connect first."), 400
        if not backup_encryption_on():
            return jsonify(error="Turn on encryption first: only encrypted backups are uploaded."), 400
        c.update(st["cid"], retry=0, mark="")
        if cloud_backup_file():
            _cloud_wake.set()
        else:
            daily_backup()  # starts the upload too
    elif action == "disconnect":
        c.forget()
        mqtt.reannounce()  # its sensors leave Home Assistant
    else:
        return jsonify(error="Nothing to do."), 400
    return _cloud_answer(ok=True)


def _cloud_problem(c, e):
    st = c.state()
    if e.login and st:  # so the card and the sensor say it too
        c.update(st["cid"], login=True, problem=str(e))
        mqtt.reload()
    return jsonify(error=str(e)), 409  # not 502: a reverse proxy may replace that with its own page


@app.get("/api/cloud/<key>/backups")
def cloud_backups(key):
    """Every TileMark backup in this cloud account, also from other installations: that is
    what you need on a new server."""
    c = CLOUDS.get(key)
    if not c or not c.state():
        return jsonify(error="Connect first."), 400
    try:
        files = c.files()
    except CloudError as e:
        return _cloud_problem(c, e)
    own = c.state()
    own = own["folder"] if own else ""
    return jsonify(backups=sorted(({**f, "own": f["folder"] == own} for f in files),
                                  key=lambda f: (f["own"], f["date"], f["folder"]), reverse=True))


@app.post("/api/cloud/<key>/restore")
def cloud_restore(key):
    c = CLOUDS.get(key)
    if not c or not c.state():
        return jsonify(error="Connect first."), 400
    d = request.get_json(force=True, silent=True) or {}
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cloud.tmk")
        try:
            entry = next((f for f in c.files() if f["id"] == str(d.get("id", ""))), None)
            if not entry:
                return jsonify(error="That backup was not found."), 404
            if str(d.get("confirm", "")).strip() != entry["date"]:
                return jsonify(error=f"To confirm, type the date of the backup: {entry['date']}"), 400
            with open(path, "wb") as f:
                c.download(entry["id"], f)
        except CloudError as e:
            return _cloud_problem(c, e)
        if os.path.getsize(path) != entry["size"]:
            return jsonify(error="The download did not arrive complete. Try again."), 409
        try:
            result = restore_full_file(path, str(d.get("secret", "")), me())
        except FullRestoreError as e:
            return jsonify(error=str(e), need_secret=True), 400
    session.clear()
    return jsonify(ok=True, **result)


# ------------------------------------------------------------ a copy of another TileMark
# An account can be a view-only copy of an account on another TileMark: the Home Assistant
# app then shows what is on your own server. It goes one way only, so there are never two
# different versions to choose from.
#
# On the server being followed: the person makes a sync key. With that key another TileMark
# can read this one account's links, groups and pictures (GET /api/sync), and nothing else.
# An admin can make one for the Home Assistant integration instead (api_keys.status): it also
# reads the status of the server (GET /api/sync/status), and no TileMark can follow with it.
#
# On the follower:
# * Every FOLLOW_EVERY seconds it asks whether anything changed (an ETag: when nothing did,
#   the answer is empty), and takes over the differences. Links and groups keep their own
#   ids here (remote_id says which one they are there), so choices per device keep working.
# * While an account follows, nothing in its library can be changed here (LIBRARY_ENDPOINTS).
# * The account's own links are put aside in a file first, and can come back afterwards.
# * The address is fetched under the same rules as any page. A private address needs an
#   admin (or the setting for local addresses), and a redirect is never followed, so the
#   key goes to no other address than the one that was typed in.
FOLLOW_EVERY = 300
FOLLOW_AGENT = f"TileMark/{APP_VERSION} ({INSTALL_KIND})"  # shown on the side that is followed
FOLLOW_NOT_SAVED = "The links could not be saved here. The log of this TileMark says why."
FOLLOW_LOST_AFTER = 3  # failures in a row before it counts as disconnected
FOLLOW_MAX = 100 * MB
FOLLOW_DIR = os.path.join(DATA_DIR, "before-copy")
FOLLOW_HA_KEY = "That sync key is for the TileMark integration for Home Assistant. Make another one for this TileMark."
SYNC_FORMAT = "tilemark-sync"
STATUS_FORMAT = "tilemark-status"
SYNC_LINK_COLS = ("id", "url", "title", "description", "group_id", "custom_title", "created_at", "position", "pinned",
                  "note", "opened_at", "custom_thumb", "broken", "thumb", "thumb_kind", "final_key")
_follow_wake = threading.Event()
_follow_lock = threading.Lock()  # one copy at a time
_follow_busy = set()


class FollowError(Exception):
    def __init__(self, message, key=False):
        super().__init__(message)
        self.key = key  # only a new key helps


def following(uid):
    """How this account follows another TileMark, or None."""
    try:
        return json.loads(get_user_setting(uid, "follow", "") or "null")
    except ValueError:
        return None


def followers():
    with db() as c:
        ids = [r["user_id"] for r in c.execute("SELECT user_id FROM user_settings WHERE key='follow' ORDER BY user_id")]
    return [(i, f) for i in ids if (f := following(i))]


def _still_asks(key):
    """A follower that skipped three rounds counts as disconnected."""
    return time.time() - key["last_used"] < 3 * max(key["every"], FOLLOW_EVERY) + 60


def sync_key_rows():
    """The TileMarks that may follow an account here: one per sync key."""
    with db() as c:
        return c.execute("SELECT id, name, last_used, last_ip, every FROM api_keys WHERE scope='sync' ORDER BY id").fetchall()


def _install_mark():
    """Tells this installation from others, without saying anything about it."""
    return hashlib.sha256(b"tilemark-install" + str(app.secret_key).encode()).hexdigest()[:16]


# -- the side that is followed
def _sync_answer(data):
    """As JSON, or empty (304) when the one who asks has exactly this already. A proxy that
    compresses answers marks the tag as weak (W/"…"): the same tag for this."""
    body = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    tag = hashlib.sha256(body).hexdigest()[:32]
    resp = Response(status=304) if request.if_none_match.contains_weak(tag) else Response(body, mimetype="application/json")
    resp.set_etag(tag)
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.get("/api/sync")
def sync_library():
    """Everything in this account's library, for the holder of a sync key."""
    if following(me()):
        return jsonify(error="That account is itself a copy of another TileMark. Follow the original.", sync=1), 409
    with db() as c:
        groups = [dict(r) for r in c.execute("SELECT id, parent_id, name, color, position FROM groups WHERE user_id=? ORDER BY id", (me(),))]
        links = [dict(r) for r in c.execute(f"SELECT {', '.join(SYNC_LINK_COLS)} FROM links WHERE user_id=? ORDER BY id", (me(),))]
    return _sync_answer({"format": SYNC_FORMAT, "version": 1, "install": _install_mark(), "username": g.user["username"],
                         "groups": groups, "links": links})


@app.get("/api/sync/status")
def sync_status():
    """The sensors of this installation, for the TileMark integration for Home Assistant only: with a
    key an admin made for it, and as long as they are an admin. Apart from /api/sync, because these
    values change often and the library would be sent again each time."""
    if not g.sync_key["status"] or not g.user["is_admin"]:
        return jsonify(error="This sync key can't read the status of the server.", sync=1), 403
    return _sync_answer({"format": STATUS_FORMAT, "version": 1, "install": _install_mark(),
                         "app": {"version": APP_VERSION, "model": INSTALL_KIND},
                         **server_status(g.sync_key["id"])})


@app.get("/api/sync/pictures/<name>")
def sync_picture(name):
    name = os.path.basename(name)
    with db() as c:
        if not c.execute("SELECT 1 FROM links WHERE thumb=? AND user_id=?", (name, me())).fetchone():
            return jsonify(error="Not found", sync=1), 404
    resp = send_from_directory(THUMB_DIR, name)
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# -- the follower
def _follow_base(text):
    """The address of the other TileMark, as people copy it: without /login or a #part."""
    url = normalize_url(str(text or ""))
    p = urlsplit(url) if url else None
    if not p or p.username or p.password:
        return None
    path = re.sub(r"/(login|save)?/?$", "", p.path)
    return f"{p.scheme.lower()}://{p.netloc}{path}"


def _follow_get(session, base, path, key, private, etag=""):
    url = base + path
    p = urlsplit(url)
    _guard.allow_private = private
    try:
        if not _host_allowed(p.hostname, p.port or (443 if p.scheme == "https" else 80), private):
            raise FollowError("TileMark may not open that address. An admin can allow local addresses under Installation.")
        return session.get(url, headers={"Authorization": "Bearer " + key, "User-Agent": FOLLOW_AGENT,
                                         **({"If-None-Match": f'"{etag}"'} if etag else {})},
                           timeout=(10, 60), stream=True, allow_redirects=False)
    except Blocked:
        raise FollowError("TileMark may not open that address. An admin can allow local addresses under Installation.")
    except requests.exceptions.SSLError:
        raise FollowError("The certificate of that address is not valid.")
    except requests.RequestException:
        raise FollowError("The other TileMark can't be reached.")


def _follow_body(r, limit):
    out, n = [], 0
    try:
        for chunk in r.iter_content(1 << 16):
            n += len(chunk)
            if n > limit:
                raise FollowError("The other TileMark sent too much.")
            out.append(chunk)
    except requests.RequestException:
        raise FollowError("The other TileMark can't be reached.")
    return b"".join(out)


def _follow_session():
    s = requests.Session()
    s.mount("http://", _GuardAdapter())
    s.mount("https://", _GuardAdapter())
    return s


def _follow_fetch(session, base, key, private, etag=""):
    """(library, its tag), or (None, tag) when nothing changed."""
    with _follow_get(session, base, "/api/sync", key, private, etag) as r:
        if r.status_code == 304:
            return None, etag
        if r.status_code >= 500 or r.status_code == 429:
            raise FollowError("The other TileMark can't be reached.")
        try:
            d = json.loads(_follow_body(r, FOLLOW_MAX))
        except ValueError:
            d = None
        if not isinstance(d, dict):
            d = {}
        if d.get("integration") and r.status_code == 401:
            raise FollowError(FOLLOW_HA_KEY, key=True)
        if d.get("sync") and r.status_code == 401:
            raise FollowError("The sync key is not valid. Make a new one on the other TileMark.", key=True)
        if d.get("sync") and r.status_code == 409:
            raise FollowError("That account is itself a copy of another TileMark. Follow the original.")
        if r.status_code != 200 or d.get("format") != SYNC_FORMAT or not isinstance(d.get("links"), list) or not isinstance(d.get("groups"), list):
            raise FollowError("There is no TileMark 2.17 or newer at that address.")
        if d.get("install") == _install_mark():
            raise FollowError("That is this TileMark itself.")
        return d, r.headers.get("ETag", "").replace("W/", "").strip('"')[:64]


def _text_of(v, limit):
    return v[:limit] if isinstance(v, str) else ""


def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and abs(v) < 2 ** 53 else 0


def _follow_apply(uid, cid, data):
    """Make this account's library the same as `data`, in one transaction. Nothing of what
    comes in is trusted more than an imported file. Returns {link id here: picture there}
    for every picture that has to be fetched, or None when following ended meanwhile."""
    gone, want = [], {}
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT value FROM user_settings WHERE user_id=? AND key='follow'", (uid,)).fetchone()
        if not row or json.loads(row["value"])["cid"] != cid:
            return None
        # groups: main ones first, so that a subgroup's group is there
        have = {r["remote_id"]: r["id"] for r in c.execute("SELECT id, remote_id FROM groups WHERE user_id=? AND remote_id != 0", (uid,))}
        groups = [x for x in data["groups"] if isinstance(x, dict) and _num(x.get("id")) > 0 and _text_of(x.get("name"), 60).strip()]
        mains, gmap = {x["id"] for x in groups if not x.get("parent_id")}, {}
        # Names may have changed places, or belong to a group of one's own from before: make room
        # first. Every group gets a name nobody has, and the ones that aren't there (any more) go.
        c.execute("UPDATE groups SET parent_id=NULL, name=? || id WHERE user_id=?", (secrets.token_hex(12), uid))
        coming = {x["id"] for x in groups}
        for r in c.execute("SELECT id, remote_id FROM groups WHERE user_id=?", (uid,)).fetchall():
            if r["remote_id"] not in coming:
                c.execute("DELETE FROM groups WHERE id=?", (r["id"],))
        for x in sorted(groups, key=lambda x: bool(x.get("parent_id"))):
            parent = gmap.get(x["parent_id"]) if x.get("parent_id") in mains else None
            vals = (parent, _text_of(x["name"], 60).strip(), x["color"] if _color(x.get("color")) else "" if parent else COLORS[0], _num(x.get("position")))
            if x["id"] in have:
                c.execute("UPDATE groups SET parent_id=?, name=?, color=?, position=? WHERE id=?", (*vals, have[x["id"]]))
                gmap[x["id"]] = have[x["id"]]
            elif x["id"] not in gmap:
                gmap[x["id"]] = c.execute("INSERT INTO groups (user_id, remote_id, parent_id, name, color, position) VALUES (?,?,?,?,?,?)",
                                          (uid, x["id"], *vals)).lastrowid
        # links
        links = {}
        for x in data["links"]:
            url = normalize_url(x.get("url")) if isinstance(x, dict) and isinstance(x.get("url"), str) and _num(x.get("id")) > 0 else None
            if url:
                links[x["id"]] = {**x, "url": url}
        mine = {r["remote_id"]: r for r in c.execute("SELECT id, remote_id, url, thumb, remote_thumb FROM links WHERE user_id=? AND remote_id != 0", (uid,))}
        for r in c.execute("SELECT id, remote_id, thumb FROM links WHERE user_id=?", (uid,)).fetchall():
            if r["remote_id"] not in links:  # deleted there (or a link of one's own from before, which was put aside)
                c.execute("DELETE FROM links WHERE id=?", (r["id"],))
                gone.append(r["thumb"])
        for rid, r in mine.items():  # addresses may have changed places: make room first
            if rid in links and links[rid]["url"] != r["url"]:
                c.execute("UPDATE links SET url=? WHERE id=?", (f"moving:{r['id']}", r["id"]))
        for rid, x in links.items():
            vals = {"url": x["url"], "title": _text_of(x.get("title"), 300), "description": _text_of(x.get("description"), 1000),
                    "group_id": gmap.get(x.get("group_id")), "custom_title": int(bool(x.get("custom_title"))), "created_at": _num(x.get("created_at")),
                    "position": _num(x.get("position")), "pinned": int(bool(x.get("pinned"))), "note": _text_of(x.get("note"), 2000),
                    "broken": int(bool(x.get("broken"))), "ukey": url_key(x["url"]), "final_key": _text_of(x.get("final_key"), 2000), "status": "ok"}
            try:
                if rid in mine:
                    lid = mine[rid]["id"]
                    c.execute(f"UPDATE links SET {', '.join(k + '=?' for k in vals)}, opened_at=MAX(opened_at, ?) WHERE id=?",
                              (*vals.values(), _num(x.get("opened_at")), lid))
                else:
                    lid = c.execute(f"INSERT INTO links (user_id, remote_id, opened_at, {', '.join(vals)}) VALUES (?,?,?,{','.join('?' * len(vals))})",
                                    (uid, rid, _num(x.get("opened_at")), *vals.values())).lastrowid
            except sqlite3.IntegrityError:  # the same address twice: one of them is enough
                if rid in mine:
                    c.execute("DELETE FROM links WHERE id=?", (mine[rid]["id"],))
                    gone.append(mine[rid]["thumb"])
                continue
            pic = _text_of(x.get("thumb"), 200)
            pic = pic if re.fullmatch(r"[\w.-]+\.(webp|png)", pic) else ""
            if pic != (mine[rid]["remote_thumb"] if rid in mine else ""):
                if pic:
                    want[lid] = (pic, "image" if x.get("thumb_kind") == "image" else "icon", int(bool(x.get("custom_thumb"))))
                else:
                    c.execute("UPDATE links SET thumb='', thumb_kind='', remote_thumb='', custom_thumb=0 WHERE id=?", (lid,))
                    gone.append(mine[rid]["thumb"])
    for name in gone:
        if name:
            _remove_thumb(name)
    return want


def _follow_pictures(session, uid, f, key, private, want):
    for lid, (pic, kind, custom) in want.items():
        if (following(uid) or {}).get("cid") != f["cid"]:  # stopped meanwhile
            return
        with _follow_get(session, f["url"], "/api/sync/pictures/" + pic, key, private) as r:
            if r.status_code == 404:  # replaced since: the next round brings the new one
                continue
            if r.status_code != 200:
                raise FollowError("The other TileMark can't be reached.")
            data = _follow_body(r, 20 * MB)
        try:
            with Image.open(io.BytesIO(data), formats=("WEBP", "PNG")) as img:
                ext = "." + img.format.lower()
                img.verify()
        except Exception:
            continue
        name = f"{lid}-{int(time.time() * 1000)}-{secrets.token_hex(3)}{ext}"
        with open(os.path.join(THUMB_DIR, name), "wb") as out:
            out.write(data)
        with db() as c:
            old = c.execute("SELECT thumb FROM links WHERE id=? AND user_id=? AND remote_id != 0", (lid, uid)).fetchone()
            if old:
                c.execute("UPDATE links SET thumb=?, thumb_kind=?, custom_thumb=?, remote_thumb=? WHERE id=?", (name, kind, custom, pic, lid))
        _remove_thumb(old["thumb"] if old else name)


def _follow_update(uid, cid, /, **changes):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT value FROM user_settings WHERE user_id=? AND key='follow'", (uid,)).fetchone()
        f = json.loads(row["value"]) if row else None
        if not f or f["cid"] != cid:
            return False
        c.execute("UPDATE user_settings SET value=? WHERE user_id=? AND key='follow'", (json.dumps({**f, **changes}), uid))
    return True


def _follow_private(uid):
    with db() as c:
        row = c.execute("SELECT is_admin FROM users WHERE id=?", (uid,)).fetchone()
    return bool(row and row["is_admin"]) or fetch_private()


def follow_sync(uid, now=None, force=False):
    """One round for one account. True when it is up to date afterwards."""
    now = now or time.time()
    f = following(uid)
    if not f or (not force and (f["key_bad"] or f["next"] > now)):
        return False
    with _follow_lock:
        _follow_busy.add(uid)
        try:
            key = get_user_setting(uid, "follow_key", "")
            if not key:  # restored from a backup, which never holds the key
                raise FollowError("The sync key is missing. Enter it again.", key=True)
            private = _follow_private(uid)
            with _follow_session() as s:
                data, tag = _follow_fetch(s, f["url"], key, private, f["tag"])
                name = f["name"]
                if data is not None:
                    want = _follow_apply(uid, f["cid"], data)
                    if want is None:
                        return False
                    _follow_pictures(s, uid, f, key, private, want)
                    name = _text_of(data.get("username"), 60)
            return _follow_update(uid, f["cid"], tag=tag, name=name, last=int(time.time()), next=int(now + FOLLOW_EVERY - 5),
                                  fails=0, problem="", key_bad=False)
        except FollowError as e:
            fails = f["fails"] + 1
            _follow_update(uid, f["cid"], fails=fails, problem=str(e), key_bad=e.key, next=int(now + FOLLOW_EVERY * min(fails, 6) - 5))
            return False
        except Exception:  # a fault on this side: say so, instead of "Syncing…" for good
            app.logger.exception("copy of another TileMark")
            fails = f["fails"] + 1
            _follow_update(uid, f["cid"], fails=fails, problem=FOLLOW_NOT_SAVED, next=int(now + FOLLOW_EVERY * min(fails, 6) - 5))
            return False
        finally:
            _follow_busy.discard(uid)
            try:
                mqtt.publish_state()
            except Exception:
                app.logger.exception("MQTT")


def follow_step(now=None):
    for uid, _ in followers():
        try:
            follow_sync(uid, now)
        except Exception:
            app.logger.exception("copy of another TileMark")


def _follow_loop():
    while True:
        _follow_wake.wait(60)
        _follow_wake.clear()
        follow_step()


def _follow_aside(uid):
    return os.path.join(FOLLOW_DIR, f"{int(uid)}.zip")


def _forget_aside(uid):
    try:
        os.remove(_follow_aside(uid))
    except OSError:
        pass


def _asides():
    """{user id: path} of the links that are put aside now."""
    try:
        names = os.listdir(FOLLOW_DIR)
    except OSError:
        return {}
    return {int(n[:-4]): os.path.join(FOLLOW_DIR, n) for n in names if re.fullmatch(r"\d+\.zip", n)}


def _follow_ok(f):
    """A failure or two is fine for a copy that worked before; not for one that never did."""
    return not f["key_bad"] and f["fails"] < (FOLLOW_LOST_AFTER if f["last"] else 1)


def _follow_status(uid):
    f = following(uid)
    if not f:
        return None
    state = "key" if f["key_bad"] else "error" if f["fails"] else "connected" if f["last"] else "starting"
    return {"url": f["url"], "name": f["name"], "last": f["last"], "state": state, "connected": _follow_ok(f), "problem": f["problem"],
            "syncing": uid in _follow_busy or not f["next"],  # or about to start
            "own": f["own"] if os.path.isfile(_follow_aside(uid)) else 0}


@app.get("/api/follow")
def follow_status():
    return jsonify(following=_follow_status(me()))


@app.post("/api/follow")
def follow_action():
    """connect (an address and a sync key), key (a new key for the same address), sync (now),
    stop (keep: "copy" makes the links your own, "own" brings back the ones from before)."""
    d, uid = request.get_json(force=True, silent=True) or {}, me()
    action, f = d.get("action"), following(uid)
    if action in ("connect", "key"):
        if action == "connect" and f:
            return jsonify(error="This account already follows another TileMark. Stop that first."), 409
        if action == "key" and not f:
            return jsonify(error="Nothing to do."), 400
        base, key = f["url"] if action == "key" else _follow_base(d.get("url")), re.sub(r"\s", "", str(d.get("key") or ""))[:200]
        if not base:
            return jsonify(error="Enter the address of the other TileMark, for example https://links.example.com."), 400
        if not re.fullmatch(r"[\x21-\x7e]+", key):
            return jsonify(error="Enter the sync key from the other TileMark."), 400
        try:
            with _follow_session() as s:
                data, _ = _follow_fetch(s, base, key, bool(g.user["is_admin"]) or fetch_private())
        except FollowError as e:
            return jsonify(error=str(e)), 400
        if action == "key":
            set_user_setting(uid, "follow_key", key)
            _follow_update(uid, f["cid"], key_bad=False, fails=0, problem="", next=0)
        else:
            with db() as c:
                own = c.execute("SELECT COUNT(*) FROM links WHERE user_id=?", (uid,)).fetchone()[0]
                own_groups = c.execute("SELECT COUNT(*) FROM groups WHERE user_id=?", (uid,)).fetchone()[0]
            if not d.get("confirm"):
                return jsonify(need_confirm=True, name=_text_of(data.get("username"), 60), links=len(data["links"]), own=own)
            if os.path.isfile(_follow_aside(uid)):  # left by a stop that went wrong (before 2.19.2): maybe the only copy
                os.replace(_follow_aside(uid), os.path.join(FOLLOW_DIR, f"{int(uid)}-{int(time.time())}.zip"))
            if own or own_groups:  # put aside first: without that file nothing is replaced
                os.makedirs(FOLLOW_DIR, mode=0o700, exist_ok=True)
                part = _follow_aside(uid) + ".part"
                with open(part, "wb") as out:
                    out.write(make_backup(uid, personal=False))
                os.replace(part, _follow_aside(uid))
            prefs = _prefs(uid)  # choices that point at links or groups that will be gone
            for k in ("defgroup", "dupok", "sorts"):
                prefs.pop(k, None)
            set_user_setting(uid, "ui", json.dumps(prefs))
            set_user_setting(uid, "follow_key", key)
            set_user_setting(uid, "follow", json.dumps({
                "cid": secrets.token_hex(6), "url": base, "name": _text_of(data.get("username"), 60), "tag": "", "last": 0, "next": 0,
                "fails": 0, "problem": "", "key_bad": False, "own": own}))
            mqtt.reannounce()
        _follow_wake.set()
    elif not f:
        return jsonify(error="Nothing to do."), 400
    elif action == "sync":
        _follow_update(uid, f["cid"], next=0)
        _follow_wake.set()
    elif action == "stop":
        back = d.get("keep") == "own" and os.path.isfile(_follow_aside(uid))
        _follow_update(uid, f["cid"], cid=secrets.token_hex(6))  # a round that is busy notices this, and ends
        with _follow_lock:
            if back:  # first: when this fails, the account still follows, the file is still there, and it can be tried again
                try:
                    with open(_follow_aside(uid), "rb") as fh:
                        restore_backup(uid, fh.read())
                except Exception:
                    app.logger.exception("bringing back the links from before following")
                    return jsonify(error="Your own links could not be brought back. They are still kept: try again. The log of this TileMark says why."), 500
            with db() as c:
                c.execute("DELETE FROM user_settings WHERE user_id=? AND key IN ('follow', 'follow_key')", (uid,))
                c.execute("UPDATE links SET remote_id=0, remote_thumb='' WHERE user_id=?", (uid,))
                c.execute("UPDATE groups SET remote_id=0 WHERE user_id=?", (uid,))
        _forget_aside(uid)
        mqtt.reannounce()
    else:
        return jsonify(error="Nothing to do."), 400
    return jsonify(ok=True, following=_follow_status(uid))


# ------------------------------------------------------------ reset the installation
# Admin: everything back to a brand-new TileMark (every account, link, picture and
# setting), as if just installed: the first-start screen asks for a new setup code (in
# the log), or in the Home Assistant app the first person to open it becomes the admin.
# By default a safety copy of everything is kept in data/backups first (encrypted when
# backups are encrypted), so a mistake can be undone; "delete_backups" removes every
# backup too, for a truly clean start.
RESET_KEEP = ("schema", "wall_titles_fixed", "cookie_key_v2")  # facts about the database itself, not settings


def wipe_installation(delete_backups=False):
    mqtt.forget()  # the device leaves Home Assistant while the connection is still there
    for c in CLOUDS.values():  # the connections go; the backups in the cloud stay
        c.forget()
    with db() as c:
        for table in ("links", "groups", "passkeys", "api_keys", "bk_grants", "sessions", "user_settings", "users"):
            c.execute(f"DELETE FROM {table}")
        c.execute(f"DELETE FROM settings WHERE key NOT IN ({','.join('?' * len(RESET_KEEP))})", RESET_KEEP)
        key = secrets.token_hex(32)  # every cookie, and every "known device", stops working
        c.execute("INSERT INTO settings (key, value) VALUES ('secret_key', ?)", (key,))
    with db() as c:
        c.execute("VACUUM")
    app.secret_key = key
    for name in os.listdir(THUMB_DIR):
        _remove_thumb(name)
    shutil.rmtree(FOLLOW_DIR, ignore_errors=True)
    if delete_backups:
        for b in all_backups():
            try:
                os.remove(os.path.join(BACKUP_DIR, b["name"]))
            except OSError:
                pass
    with _fails_lock:
        for store in (_fails, _peer_fails, _acct_fails):
            store.clear()
    with _check_lock:
        _check.update(problem="", problem_at=0, problem_n=0, problem_uid=None, uid=None)
    mqtt.reload()
    print("TileMark was reset to a new installation" + (" (backups deleted too)." if delete_backups else "."), flush=True)
    print_setup_code()


@app.post("/api/reset")
def reset_installation():
    d = request.get_json(force=True, silent=True) or {}
    if str(d.get("confirm", "")).strip() != "RESET":
        return jsonify(error="To confirm, type RESET in capital letters."), 400
    if not via_ingress():  # the same proof as signing in: password, and the two-factor code when that is on
        ip, account = _client(), _account_key(g.user["username"])
        wait = _wait_seconds(ip, account, known=_known_device(me()))
        if wait:
            return jsonify(error=f"Too many attempts. Try again in {wait} seconds."), 429
        ok = check_password_hash(g.user["pw_hash"], str(d.get("password", "")))
        if ok and g.user["totp_secret"]:
            with db() as c:
                step = totp_check(g.user["totp_secret"], d.get("code"), g.user["totp_last"])
                if step is not None:
                    c.execute("UPDATE users SET totp_last=? WHERE id=?", (step, me()))
                ok = step is not None or _use_recovery_code(c, g.user, d.get("code"))
        _note_login(ip, ok, account)
        if not ok:
            return jsonify(error="The password or the code is not right." if g.user["totp_secret"]
                           else "The current password is not correct."), 403
    delete_backups = bool(d.get("delete_backups"))
    safety = None
    if not delete_backups:
        safety = os.path.basename(_write_full_backup(RESET_PREFIX + time.strftime("%Y-%m-%d-%H%M%S")))
    app.logger.warning("installation reset by %s", g.user["username"])
    wipe_installation(delete_backups)
    session.clear()
    return jsonify(ok=True, safety=safety)


@app.post("/api/backup")
def api_backup():
    d = request.get_json(force=True, silent=True) or {}
    password, plain = str(d.get("password", "")), bool(d.get("plain"))
    if not password and not plain and not g.user["uk_pub"]:
        login = str(d.get("login_password", ""))  # an account from before 2.4: its key is made once, now
        if via_ingress() or not check_password_hash(g.user["pw_hash"], login):
            return jsonify(error="Enter your password once to set up encrypted backups.", need_password=not via_ingress(),
                           no_key=True), 428
        with db() as c:
            personal_key_set(c, me(), login)
    data = make_backup(me(), password, personal=not plain)
    encrypted = data.startswith(MAGIC) or data.startswith(MAGIC2)
    name = "tilemark-backup-" + time.strftime("%Y-%m-%d") + (".tmk" if encrypted else ".zip")
    return Response(data, mimetype="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename={name}", "X-Filename": name})


@app.post("/api/restore")
@one_big_upload
def api_restore():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose a backup file."), 400
    try:
        report = {}
        links, groups, skipped = restore_backup(me(), f.read(), request.form.get("password", ""), report)
    except RestoreError as e:  # whole: the page offers an admin to restore it as what it is
        return jsonify(error=str(e), whole=str(e) == WHOLE_NOT_OWN), 400
    return jsonify(ok=True, links=links, groups=groups, skipped=skipped, **report)


# -------------------------------------------------------------------- start
def reset_login(username=None):
    """docker exec tilemark python app.py reset-login [username]
    Gives that user (default: the first admin) a new random password and prints it."""
    with db() as c:
        if username:
            row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        else:
            row = c.execute("SELECT * FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None, None
        pw = secrets.token_urlsafe(12)  # also turns off two-factor sign-in: a lost phone never locks anyone out
        c.execute("UPDATE users SET pw_hash=?, ver=?, totp_secret='', totp_last=0, recovery='' WHERE id=?",
                  (_hash(pw), secrets.token_hex(16), row["id"]))
        personal_key_set(c, row["id"], pw)
        c.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
    return row["username"], pw


init_db()
if not get_setting("secret_key"):
    set_setting("secret_key", secrets.token_hex(32))
if get_setting("cookie_key_v2") != "1":
    # Once, with 2.6.1: a new cookie key and no old sign-ins. Backups made before held the
    # old key and the devices signed in that day; after this, those copies open nothing.
    # Everyone signs in once more (inside Home Assistant nothing changes).
    with db() as _c:
        _c.execute("DELETE FROM sessions")
        for _k, _v in (("secret_key", secrets.token_hex(32)), ("cookie_key_v2", "1")):
            _c.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (_k, _v))
app.secret_key = get_setting("secret_key")
app.config.update(SESSION_COOKIE_NAME="tilemark", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
_CLI = sys.argv[1:2] in (["reset-login"], ["setup-code"])
if not _CLI and not os.environ.get("TILEMARK_NO_WORKERS"):
    if setup_needed():  # (as an app, opening it from the HA sidebar also creates the first account)
        print_setup_code()
    threading.Thread(target=_check_scheduler, daemon=True).start()
    threading.Thread(target=_cloud_loop, daemon=True).start()
    threading.Thread(target=_follow_loop, daemon=True).start()
    mqtt.start()
    with db() as _c:  # once: fetch again the titles saved from a bot-check page before 1.2.1
        if not _c.execute("SELECT 1 FROM settings WHERE key='wall_titles_fixed'").fetchone():
            for _r in _c.execute("SELECT id, title FROM links WHERE custom_title=0").fetchall():
                if is_wall_title(_r["title"]):
                    _c.execute("UPDATE links SET status='pending' WHERE id=?", (_r["id"],))
            _c.execute("INSERT INTO settings (key, value) VALUES ('wall_titles_fixed', '1')")
    with db() as _c:  # pick up anything interrupted by a restart
        for _r in _c.execute("SELECT id FROM links WHERE status='pending'").fetchall():
            queue(_r["id"])

if __name__ == "__main__":
    if sys.argv[1:2] == ["setup-code"]:
        if not setup_needed():
            print("TileMark already has an account; no setup code is needed. Forgot a password? Use reset-login.")
            sys.exit(1)
        print(f"Setup code: {setup_code()}")
        sys.exit(0)
    if _CLI:
        who, new_pw = reset_login(sys.argv[2] if len(sys.argv) > 2 else None)
        if not who:
            print("No such account. With no accounts at all, open TileMark to create the first one.")
            sys.exit(1)
        print(f"New password for {who}: {new_pw}\nSign in with it, then change it in Settings. "
              "Every device of this account has been signed out.")
        sys.exit(0)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
