"""Tests for TileMark 1.1: upgrade from 1.0, first start, several users, safe fetching.

Run: pip install -r requirements.txt pytest && pytest -q
"""
import importlib
import json
import io
import os
import re
import sqlite3
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["TILEMARK_NO_WORKERS"] = "1"
for _var in ("NO_PROXY", "no_proxy"):  # the local test servers are reached directly
    os.environ[_var] = ",".join(filter(None, [os.environ.get(_var, ""), "127.0.0.1", "localhost"]))

# The 1.0 schema, exactly as TileMark 1.0 left it after all its column upgrades.
V1_SCHEMA = """
CREATE TABLE groups (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    color TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0);
CREATE TABLE links (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', thumb TEXT NOT NULL DEFAULT '',
    thumb_kind TEXT NOT NULL DEFAULT '', group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'pending', custom_title INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    opened_at INTEGER NOT NULL DEFAULT 0, custom_thumb INTEGER NOT NULL DEFAULT 0,
    broken INTEGER NOT NULL DEFAULT 0, checked_at INTEGER NOT NULL DEFAULT 0);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO groups (id, name, color, position) VALUES (1, 'HomeLab', '#123456', 1), (2, 'News', '#654321', 2);
INSERT INTO links (id, url, title, group_id, status, created_at, position, thumb, note, pinned) VALUES
    (1, 'https://proxmox.com', 'Proxmox', 1, 'ok', 1, -1, '1-1.webp', 'hypervisor', 1),
    (2, 'http://192.168.1.10', 'NAS', NULL, 'ok', 2, -2, '', '', 0),
    (3, 'https://nos.nl', 'NOS', 2, 'ok', 3, -3, '', '', 0);
"""


def load_app(data_dir, ha_app=False):
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ["TILEMARK_HA_APP"] = "1" if ha_app else ""
    sys.modules.pop("app", None)
    mod = importlib.import_module("app")
    mod.queue = lambda link_id: None  # no fetching from the internet during tests
    return mod


def make_v1(data_dir, login=True):
    os.makedirs(os.path.join(data_dir, "thumbs"), exist_ok=True)
    con = sqlite3.connect(os.path.join(data_dir, "tilemark.db"))
    con.executescript(V1_SCHEMA)
    if login:
        from werkzeug.security import generate_password_hash
        import hashlib
        con.executemany("INSERT INTO settings VALUES (?, ?)", [
            ("auth_user", "Sevag"), ("auth_hash", generate_password_hash("secret123")), ("auth_ver", "abc"),
            ("api_key_hash", hashlib.sha256(b"lb_oldkey").hexdigest()), ("secret_key", "s" * 64)])
    con.commit()
    con.close()
    with open(os.path.join(data_dir, "thumbs", "1-1.webp"), "wb") as f:
        f.write(b"old picture")


@pytest.fixture
def fresh(tmp_path):
    return load_app(tmp_path)


def setup_admin(A, name="admin", pw="adminpass1"):
    c = A.app.test_client()
    r = c.post("/api/setup", json={"username": name, "password": pw, "code": A.setup_code()})
    assert r.status_code == 201, r.get_json()
    return c


def add_user(admin, name, pw="userpass11"):
    assert admin.post("/api/users", json={"username": name, "password": pw}).status_code == 201


def sign_in(A, name, pw):
    c = A.app.test_client()
    assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 200
    return c


# ------------------------------------------------------------------ upgrade
def test_upgrade_from_v1_with_login(tmp_path):
    make_v1(tmp_path)
    A = load_app(tmp_path)
    c = A.app.test_client()
    assert c.get("/api/state").status_code == 401  # old sessions end; sign in again
    c = sign_in(A, "sevag", "secret123")  # username stays case-insensitive
    s = c.get("/api/state").get_json()
    assert s["me"] == {"username": "Sevag", "is_admin": True, "share_list": True}
    assert {l["url"] for l in s["links"]} == {"https://proxmox.com", "http://192.168.1.10", "https://nos.nl"}
    assert {g["name"] for g in s["groups"]} == {"HomeLab", "News"}
    p = next(l for l in s["links"] if l["id"] == 1)
    assert (p["note"], p["pinned"], p["group_id"]) == ("hypervisor", 1, 1)
    assert c.get("/thumbs/1-1.webp").status_code == 200
    # the old API key keeps working, now as this user's first key
    r = A.app.test_client().post("/api/links", json={"url": "https://ha.io"}, headers={"Authorization": "Bearer lb_oldkey"})
    assert r.status_code == 201
    assert [k["name"] for k in c.get("/api/apikeys").get_json()["keys"]] == ["Default"]
    con = sqlite3.connect(os.path.join(tmp_path, "tilemark.db"))
    keys = {r[0] for r in con.execute("SELECT key FROM settings")}
    assert not keys & {"auth_user", "auth_hash", "auth_ver", "api_key_hash"}
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_upgrade_is_done_once(tmp_path):
    make_v1(tmp_path)
    load_app(tmp_path)
    A = load_app(tmp_path)  # second start: nothing changes
    c = sign_in(A, "Sevag", "secret123")
    assert len(c.get("/api/state").get_json()["links"]) == 3


def test_upgrade_open_v1_claimed_by_first_account(tmp_path):
    make_v1(tmp_path, login=False)
    A = load_app(tmp_path)
    c = A.app.test_client()
    r = c.get("/api/state")
    assert r.status_code == 401 and r.get_json()["setup"] is True
    assert c.get("/api/auth").get_json()["setup"] is True
    c = setup_admin(A, "Sevag")
    assert len(c.get("/api/state").get_json()["links"]) == 3


# -------------------------------------------------------------- first start
def test_new_install_is_never_open(fresh):
    c = fresh.app.test_client()
    assert c.get("/api/state").status_code == 401
    assert c.post("/api/links", json={"url": "https://example.com"}).status_code == 401
    assert c.get("/").status_code == 302 and c.get("/").headers["Location"].endswith("/login")
    assert c.get("/login").status_code == 200


def test_setup_only_once(fresh):
    setup_admin(fresh)
    other = fresh.app.test_client()
    assert other.post("/api/setup", json={"username": "evil", "password": "evilpass11", "code": "x"}).status_code == 409
    assert other.get("/api/auth").get_json()["setup"] is False


def test_setup_validates(fresh):
    c = fresh.app.test_client()
    assert c.post("/api/setup", json={"username": "a", "password": "short"}).status_code == 400
    assert c.post("/api/setup", json={"username": "", "password": "longenough"}).status_code == 400


# ------------------------------------------------------------- isolation
@pytest.fixture
def two(fresh):
    """Admin with one link + group; user bob with one link + group."""
    A = fresh
    admin = setup_admin(A)
    add_user(admin, "bob")
    bob = sign_in(A, "bob", "userpass11")
    ga = admin.post("/api/groups", json={"name": "Shared name"}).get_json()["id"]
    gb = bob.post("/api/groups", json={"name": "Shared name"}).get_json()["id"]  # same name is fine per user
    la = admin.post("/api/links", json={"url": "https://admin.example", "group_id": ga}).get_json()["id"]
    lb = bob.post("/api/links", json={"url": "https://admin.example", "group_id": gb}).get_json()["id"]  # same URL too
    with A.db() as c:
        c.execute("UPDATE links SET thumb=? WHERE id=?", (f"{la}-a.webp", la))
        c.execute("UPDATE links SET thumb=? WHERE id=?", (f"{lb}-b.webp", lb))
    for name in (f"{la}-a.webp", f"{lb}-b.webp"):
        with open(os.path.join(A.THUMB_DIR, name), "wb") as f:
            f.write(b"pic")
    return A, admin, bob, ga, gb, la, lb


def test_users_see_only_their_own(two):
    A, admin, bob, ga, gb, la, lb = two
    sa, sb = admin.get("/api/state").get_json(), bob.get("/api/state").get_json()
    assert [l["id"] for l in sa["links"]] == [la] and [l["id"] for l in sb["links"]] == [lb]
    assert [g["id"] for g in sa["groups"]] == [ga] and [g["id"] for g in sb["groups"]] == [gb]
    assert [g["id"] for g in bob.get("/api/groups").get_json()["groups"]] == [gb]
    assert "admin.example" in admin.get("/api/export").get_data(as_text=True)
    assert bob.get(f"/thumbs/{la}-a.webp").status_code == 404
    assert bob.get(f"/thumbs/{lb}-b.webp").status_code == 200
    assert "private" in bob.get(f"/thumbs/{lb}-b.webp").headers["Cache-Control"]
    assert "admin" not in sb and sb["me"]["is_admin"] is False


def test_users_cannot_touch_each_other(two):
    A, admin, bob, ga, gb, la, lb = two
    assert bob.patch(f"/api/links/{la}", json={"title": "hacked"}).status_code == 404
    assert bob.patch(f"/api/links/{lb}", json={"group_id": ga}).status_code == 404  # someone else's group
    assert bob.post(f"/api/links/{la}/refresh").status_code == 404
    assert bob.delete(f"/api/links/{la}/thumb").status_code == 404
    assert bob.post(f"/api/links/{la}/thumb", data={"file": (io.BytesIO(b"x"), "a.png")}).status_code == 404
    bob.delete(f"/api/links/{la}")
    bob.post(f"/api/links/{la}/opened")
    assert bob.post("/api/links/bulk", json={"ids": [la], "delete": True}).status_code == 400
    assert bob.post("/api/links/bulk", json={"ids": [lb], "group_id": ga}).status_code == 404
    bob.post("/api/links/order", json={"ids": [la, lb]})
    assert bob.patch(f"/api/groups/{ga}", json={"name": "hacked"}).status_code == 404
    assert bob.delete(f"/api/groups/{ga}?links=1").status_code == 404
    bob.post("/api/groups/order", json={"ids": [ga]})
    r = bob.post("/api/import", data={"text": "https://new.example", "group_id": str(ga)})
    assert r.get_json()["added"] == 1
    assert bob.post("/api/links", json={"url": "https://x.example", "group_id": ga}).status_code == 201
    s = admin.get("/api/state").get_json()
    assert len(s["links"]) == 1 and s["links"][0]["title"] != "hacked" and s["links"][0]["opened_at"] == 0
    assert s["groups"][0]["name"] == "Shared name"
    with A.db() as c:  # bob's new links did not land in admin's group
        assert c.execute("SELECT COUNT(*) FROM links WHERE group_id=?", (ga,)).fetchone()[0] == 1
    assert os.path.exists(os.path.join(A.THUMB_DIR, f"{la}-a.webp"))


def test_api_key_is_per_user(two):
    A, admin, bob, *_ = two
    key = bob.post("/api/apikeys", json={"name": "Shortcut"}).get_json()["key"]
    anon = A.app.test_client()
    h = {"Authorization": "Bearer " + key}
    assert anon.post("/api/links", json={"url": "https://via-key.example"}, headers=h).status_code == 201
    assert anon.get("/api/state", headers=h).status_code == 401  # a key can only add and read group names
    assert len(bob.get("/api/state").get_json()["links"]) == 2
    assert len(admin.get("/api/state").get_json()["links"]) == 1
    assert anon.post("/api/links", json={"url": "https://y.example"}, headers={"Authorization": "Bearer nope"}).status_code == 401


# ------------------------------------------------------------- 2.11: several API keys
def _key(client, name):
    r = client.post("/api/apikeys", json={"name": name})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_several_api_keys_work_side_by_side(two):
    A, admin, bob, ga, gb, *_ = two
    phone, edge = _key(bob, "iPhone Shortcut"), _key(bob, "Edge laptop")
    assert phone["key"] != edge["key"] and phone["key"].startswith("tm_")
    anon = A.app.test_client()
    for i, k in enumerate((phone, edge)):
        r = anon.post("/api/links", json={"url": f"https://k{i}.example"}, headers={"Authorization": "Bearer " + k["key"]})
        assert r.status_code == 201
    keys = bob.get("/api/apikeys").get_json()["keys"]
    assert [k["name"] for k in keys] == ["iPhone Shortcut", "Edge laptop"]
    assert all(k["last_used"] > 0 for k in keys) and keys[0]["prefix"] == phone["key"][:7]
    assert all("hash" not in k and "key" not in k for k in keys)  # a key is never shown again
    a = bob.get("/api/auth").get_json()
    assert a["has_key"] is True and a["api_keys"] == 2
    # removing one key stops only that one
    assert bob.delete(f"/api/apikeys/{phone['id']}").status_code == 200
    assert anon.post("/api/links", json={"url": "https://k2.example"}, headers={"Authorization": "Bearer " + phone["key"]}).status_code == 401
    assert anon.post("/api/links", json={"url": "https://k3.example"}, headers={"Authorization": "Bearer " + edge["key"]}).status_code == 201
    assert len(bob.get("/api/state").get_json()["links"]) == 4
    # only the hash is in the database
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM api_keys WHERE hash=?", (edge["key"],)).fetchone()[0] == 0


def test_api_key_names_and_limits(two):
    A, admin, bob, *_ = two
    assert bob.post("/api/apikeys", json={"name": "  "}).status_code == 400
    assert bob.post("/api/apikeys", json={}).status_code == 400
    k = _key(bob, "iPhone")
    assert bob.post("/api/apikeys", json={"name": "IPHONE"}).status_code == 409
    other = _key(bob, "Edge")
    assert bob.patch(f"/api/apikeys/{other['id']}", json={"name": "iphone"}).status_code == 409
    assert bob.patch(f"/api/apikeys/{other['id']}", json={"name": "Edge   work\n"}).status_code == 200
    assert bob.patch(f"/api/apikeys/{k['id']}", json={"name": "iPhone"}).status_code == 200  # its own name again
    assert [x["name"] for x in bob.get("/api/apikeys").get_json()["keys"]] == ["iPhone", "Edge work"]
    for i in range(A.MAX_API_KEYS - 2):
        _key(bob, f"key {i}")
    assert bob.post("/api/apikeys", json={"name": "one too many"}).status_code == 400
    assert bob.get("/api/apikeys").get_json()["max"] == A.MAX_API_KEYS


def test_api_keys_are_private_per_account(two):
    A, admin, bob, *_ = two
    k = _key(bob, "Bob's phone")
    assert admin.get("/api/apikeys").get_json()["keys"] == []
    assert admin.patch(f"/api/apikeys/{k['id']}", json={"name": "taken"}).status_code == 404
    assert admin.delete(f"/api/apikeys/{k['id']}").status_code == 404
    assert A.app.test_client().get("/api/apikeys").status_code == 401
    assert A.app.test_client().get("/api/apikeys", headers={"Authorization": "Bearer " + k["key"]}).status_code == 401
    _key(admin, "Bob's phone")  # the same name in another account is fine
    assert [x["name"] for x in bob.get("/api/apikeys").get_json()["keys"]] == ["Bob's phone"]


def test_single_key_of_2_10_becomes_the_first_key(two):
    """A 2.10 database (or an older installation backup being restored) has the key in
    users.api_key_hash; starting 2.11 moves it into api_keys and it keeps working."""
    import hashlib
    A, admin, bob, *_ = two
    with A.db() as c:
        c.execute("UPDATE users SET api_key_hash=? WHERE username='bob'", (hashlib.sha256(b"tm_old").hexdigest(),))
    A.init_db()
    A.init_db()  # twice: nothing doubles
    keys = bob.get("/api/apikeys").get_json()["keys"]
    assert [(k["name"], k["prefix"]) for k in keys] == [("Default", "")]
    r = A.app.test_client().post("/api/links", json={"url": "https://old-key.example"}, headers={"Authorization": "Bearer tm_old"})
    assert r.status_code == 201
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM users WHERE api_key_hash != ''").fetchone()[0] == 0


def test_api_keys_go_with_their_account(two):
    A, admin, bob, *_ = two
    k = _key(bob, "phone")
    bob_id = next(u["id"] for u in admin.get("/api/users").get_json()["users"] if u["username"] == "bob")
    assert admin.delete(f"/api/users/{bob_id}").status_code == 200
    assert A.app.test_client().post("/api/links", json={"url": "https://gone.example"},
                                    headers={"Authorization": "Bearer " + k["key"]}).status_code == 401
    _key(admin, "mine")
    A.wipe_installation()
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0] == 0


def test_admin_only_endpoints(two):
    A, admin, bob, *_ = two
    assert bob.get("/api/users").status_code == 403
    assert bob.post("/api/users", json={"username": "x", "password": "longenough"}).status_code == 403
    assert bob.post("/api/settings", json={"fetch_private": True}).status_code == 403
    assert admin.get("/api/users").status_code == 200


def test_backup_restore_per_user(two):
    A, admin, bob, ga, gb, la, lb = two
    data = bob.post("/api/backup", json={"password": "bk-pass"}).get_data()
    with pytest.raises(A.RestoreError):
        A.restore_backup(1, data, "wrong")
    plain = bob.post("/api/backup", json={"plain": True}).get_data()
    z = zipfile.ZipFile(io.BytesIO(plain))
    assert sorted(z.namelist()) == sorted(["tilemark.db", f"thumbs/{lb}-b.webp"])  # nothing of admin's
    bob.post("/api/links", json={"url": "https://after-backup.example"})
    r = bob.post("/api/restore", data={"file": (io.BytesIO(data), "b.tmk"), "password": "bk-pass"})
    assert r.status_code == 200 and r.get_json()["links"] == 1
    sb = bob.get("/api/state").get_json()
    assert [l["url"] for l in sb["links"]] == ["https://admin.example"]
    assert sb["links"][0]["group_id"] == sb["groups"][0]["id"]
    assert bob.get("/thumbs/" + sb["links"][0]["thumb"]).status_code == 200
    sa = admin.get("/api/state").get_json()  # admin untouched
    assert [l["id"] for l in sa["links"]] == [la] and admin.get(f"/thumbs/{la}-a.webp").status_code == 200


def test_restore_v1_backup_into_user(two, tmp_path):
    A, admin, bob, *_ = two
    v1 = tmp_path / "v1"
    make_v1(v1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(v1 / "tilemark.db", "tilemark.db")
        z.write(v1 / "thumbs" / "1-1.webp", "thumbs/1-1.webp")
    r = bob.post("/api/restore", data={"file": (io.BytesIO(buf.getvalue()), "old.zip")})
    assert r.get_json() == {"ok": True, "links": 3, "groups": 2, "skipped": 0}
    sb = bob.get("/api/state").get_json()
    prox = next(l for l in sb["links"] if l["url"] == "https://proxmox.com")
    assert prox["thumb"] and bob.get("/thumbs/" + prox["thumb"]).status_code == 200
    assert {g["name"] for g in sb["groups"]} == {"HomeLab", "News"}
    assert len(admin.get("/api/state").get_json()["links"]) == 1


def test_delete_user_removes_everything(two):
    A, admin, bob, ga, gb, la, lb = two
    bob_id = next(u["id"] for u in admin.get("/api/users").get_json()["users"] if u["username"] == "bob")
    assert admin.delete(f"/api/users/{bob_id}").status_code == 200
    assert bob.get("/api/state").status_code == 401
    assert not os.path.exists(os.path.join(A.THUMB_DIR, f"{lb}-b.webp"))
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM links WHERE user_id=?", (bob_id,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM groups WHERE user_id=?", (bob_id,)).fetchone()[0] == 0
    me = next(u["id"] for u in admin.get("/api/users").get_json()["users"] if u["me"])
    assert admin.delete(f"/api/users/{me}").status_code == 400


def test_last_admin_and_password_reset(two):
    A, admin, bob, *_ = two
    users = admin.get("/api/users").get_json()["users"]
    me = next(u["id"] for u in users if u["me"])
    bob_id = next(u["id"] for u in users if u["username"] == "bob")
    assert admin.patch(f"/api/users/{me}", json={"is_admin": False}).status_code == 400
    assert admin.patch(f"/api/users/{bob_id}", json={"username": "admin"}).status_code == 409
    assert admin.patch(f"/api/users/{bob_id}", json={"username": "robert", "password": "short"}).status_code == 400
    assert admin.get("/api/users").get_json()["users"][1]["username"] == "bob"  # nothing half-changed
    assert admin.patch(f"/api/users/{bob_id}", json={"password": "newpass123"}).status_code == 200
    assert bob.get("/api/state").status_code == 401  # signed out everywhere
    sign_in(A, "bob", "newpass123")


def test_account_change_and_cli_reset(two):
    A, admin, bob, *_ = two
    assert bob.post("/api/account", json={"username": "bob", "password": "x" * 8, "current_password": "bad"}).status_code == 403
    assert bob.post("/api/account", json={"username": "admin", "current_password": "userpass11"}).status_code == 409
    assert bob.post("/api/account", json={"username": "bobby", "password": "bobbypass1",
                                          "current_password": "userpass11"}).status_code == 200
    assert bob.get("/api/state").get_json()["me"]["username"] == "bobby"  # this device stays signed in
    who, pw = A.reset_login()
    assert who == "admin" and admin.get("/api/state").status_code == 401
    sign_in(A, "admin", pw)


def test_prefs_are_per_user_and_validated(two):
    A, admin, bob, *_ = two
    bob.put("/api/prefs", json={"layout": "sections", "theme": "dark", "sorts": {"3": "name", "4": "evil"}})
    admin.put("/api/prefs", json={"layout": "bogus"})
    assert bob.get("/api/state").get_json()["prefs"] == {"layout": "sections", "theme": "dark", "sorts": {"3": "name"}}
    assert admin.get("/api/state").get_json()["prefs"] == {}


def test_prefs_tile_size_and_start_screen(two):
    A, admin, bob, *_ = two
    bob.put("/api/prefs", json={"thumb": "xs", "start": "last"})
    assert bob.get("/api/state").get_json()["prefs"] == {"thumb": "xs", "start": "last"}
    bob.put("/api/prefs", json={"thumb": "xl", "start": "bogus"})  # unknown values are ignored
    assert bob.get("/api/state").get_json()["prefs"] == {"thumb": "xs", "start": "last"}
    for size in ("s", "m", "l", "xs"):
        assert bob.put("/api/prefs", json={"thumb": size}).get_json()["prefs"]["thumb"] == size
    assert bob.put("/api/prefs", json={"start": "empty"}).get_json()["prefs"]["start"] == "empty"


def test_admin_settings_stay_refused_for_normal_users(two):
    # 2.8 hides the ⚙ Settings button from normal users; the server must refuse all of it anyway
    A, admin, bob, *_ = two
    for method, path, body in [("get", "/api/users", None), ("post", "/api/users", {"username": "x", "password": "longenough1"}),
                               ("post", "/api/settings", {"fetch_private": True}), ("get", "/api/backups", None),
                               ("post", "/api/backups", None), ("get", "/api/mqtt", None), ("post", "/api/mqtt", {"enabled": True}),
                               ("post", "/api/reset", {"confirm": "RESET", "password": "userpass11"})]:
        r = getattr(bob, method)(path, json=body) if body is not None else getattr(bob, method)(path)
        assert r.status_code == 403, (method, path, r.status_code)
    assert admin.get("/api/users").status_code == 200


def test_page_has_both_side_panels(two):
    A, admin, *_ = two
    html = admin.get("/").get_data(as_text=True)
    assert 'id="accountDlg" class="drawer"' in html and 'id="settingsDlg" class="drawer"' in html
    assert re.search(r'<button[^>]*id="settingsBtn"[^>]*\bhidden\b', html)  # shown by the script, for admins only
    assert 'name="thumb" value="xs"' in html and 'name="start" value="last"' in html


# ------------------------------------------------------------ safe fetching
@pytest.mark.parametrize("addr,private,ok", [
    ("8.8.8.8", False, True), ("2606:4700:4700::1111", False, True),
    ("127.0.0.1", True, False), ("::1", True, False), ("169.254.169.254", True, False),
    ("0.0.0.0", True, False), ("0.1.2.3", True, False), ("224.0.0.1", True, False), ("fe80::1", True, False),
    ("::ffff:127.0.0.1", True, False), ("::ffff:192.168.1.10", False, False),
    ("192.168.1.10", False, False), ("10.0.0.5", False, False), ("172.16.0.1", False, False), ("fd00::1", False, False),
    ("192.168.1.10", True, True), ("10.0.0.5", True, True), ("100.64.0.1", True, True), ("garbage", True, False),
])
def test_addr_rules(fresh, addr, private, ok):
    assert fresh._addr_allowed(addr, private) is ok


class _Handler(BaseHTTPRequestHandler):
    target = ""
    body = None  # page served for any other path (None: a plain "secret local page")

    def do_GET(self):
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", _Handler.target)
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(_Handler.body or b"<title>secret local page</title>")

    def log_message(self, *a):
        pass


@pytest.fixture
def local_server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.mark.parametrize("url", ["http://127.0.0.1:{port}/", "http://localhost:{port}/", "http://[::1]:{port}/",
                                 "http://2130706433:{port}/", "http://0x7f.1:{port}/", "http://169.254.169.254/latest",
                                 "http://0.0.0.0:{port}/", "ftp://example.com/", "file:///etc/passwd"])
def test_local_addresses_are_refused(fresh, local_server, url):
    port = local_server.rsplit(":", 1)[1]
    with pytest.raises((fresh.Blocked, requests.ConnectionError)):
        fresh.safe_get(url.format(port=port))
    fresh.set_setting("fetch_private", "on")  # loopback stays refused even then
    with pytest.raises((fresh.Blocked, requests.ConnectionError)):
        fresh.safe_get(url.format(port=port))


def test_redirect_to_local_is_refused(fresh, local_server, monkeypatch):
    """The first address is allowed (pretend it is public); its redirect to the
    metadata address must be checked again and refused."""
    real = fresh._addr_allowed
    monkeypatch.setattr(fresh, "_addr_allowed", lambda a, p: a == "127.0.0.1" or real(a, p))
    _Handler.target = "http://169.254.169.254/latest/meta-data/"
    with pytest.raises(fresh.Blocked):
        fresh.safe_get(local_server + "/redirect")
    _Handler.target = "/page"  # a redirect to an allowed address is followed
    r = fresh.safe_get(local_server + "/redirect")
    assert r.status_code == 200 and r.url.endswith("/page")
    r.close()


def test_rebinding_caught_at_connect(fresh, local_server, monkeypatch):
    """Even if the name check is fooled (DNS answers differently the second time),
    the address actually connected to is checked."""
    monkeypatch.setattr(fresh, "_host_allowed", lambda h, p, a: True)
    with pytest.raises(fresh.Blocked):
        fresh.safe_get(local_server + "/")


def test_lan_link_saved_but_not_fetched(fresh, local_server, monkeypatch):
    """A link to a local address can be saved; its preview is skipped without errors,
    and the link check does not call it broken."""
    c = setup_admin(fresh)
    lid = c.post("/api/links", json={"url": local_server + "/"}).get_json()["id"]
    fresh.fetch_meta(lid)
    with fresh.db() as con:
        row = con.execute("SELECT title, thumb FROM links WHERE id=?", (lid,)).fetchone()
    assert "secret" not in row["title"] and row["thumb"] == ""
    assert fresh._probe(local_server + "/") == "unknown"


# --------------------------------------------------------------- setup code
def test_setup_needs_the_code(fresh):
    c = fresh.app.test_client()
    code = fresh.setup_code()
    assert code == fresh.setup_code()  # stays the same until used
    for wrong in ("", "AAAA-BBBB-CCCC"):
        r = c.post("/api/setup", json={"username": "evil", "password": "evilpass11", "code": wrong})
        assert r.status_code == 403 and r.get_json()["code"] is True
    assert fresh.setup_needed()
    # typed in lower case and without dashes still counts
    r = c.post("/api/setup", json={"username": "me", "password": "mypass123", "code": code.lower().replace("-", " ")})
    assert r.status_code == 201
    assert fresh.get_setting("setup_code") is None


def test_setup_code_attempts_are_limited(fresh):
    c = fresh.app.test_client()
    codes = [c.post("/api/setup", json={"username": "e", "password": "evilpass11", "code": "WRONG"}).status_code
             for _ in range(7)]
    assert 429 in codes  # throttled like wrong passwords


def test_setup_code_cli(tmp_path):
    import subprocess
    env = dict(os.environ, DATA_DIR=str(tmp_path), TILEMARK_NO_WORKERS="1")
    out = subprocess.run([sys.executable, "app.py", "setup-code"], cwd=ROOT, env=env, capture_output=True, text=True)
    A = load_app(tmp_path)
    assert out.returncode == 0 and A.setup_code() in out.stdout


# ----------------------------------------------------- Home Assistant app
HA = "172.30.32.2"


def ha_client(A, uid="ha-1", name="sevag", groups="system-users,system-admin", addr=HA, prefix="/api/hassio_ingress/tok_123"):
    c = A.app.test_client()
    c.environ_base.update(REMOTE_ADDR=addr)
    h = {"X-Remote-User-Id": uid, "X-Remote-User-Name": name, "X-Remote-User-Groups": groups, "X-Ingress-Path": prefix}
    return c, h


def test_ingress_signs_in_and_creates_accounts(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c, h = ha_client(A, groups="system-users")  # first visitor: admin even without HA admin rights
    s = c.get("/api/state", headers=h).get_json()
    assert s["me"] == {"username": "sevag", "is_admin": True, "share_list": True}
    assert c.get("/api/auth", headers=h).get_json()["ha"] is True
    assert not A.setup_needed() and A.get_setting("setup_code") is None
    c.post("/api/links", json={"url": "https://mine.example"}, headers=h)
    # a second HA user, not an HA admin: own empty account, no admin rights
    c2, h2 = ha_client(A, uid="ha-2", name="sevag", groups="system-users")
    s2 = c2.get("/api/state", headers=h2).get_json()
    assert s2["me"] == {"username": "sevag-2", "is_admin": False, "share_list": False} and s2["links"] == []
    assert c2.get("/api/users", headers=h2).status_code == 403
    # an HA admin becomes a TileMark admin
    c3, h3 = ha_client(A, uid="ha-3", name="mama", groups="system-users,system-admin")
    assert c3.get("/api/state", headers=h3).get_json()["me"]["is_admin"] is True
    # the same HA user comes back to the same account
    assert len(c.get("/api/state", headers=h).get_json()["links"]) == 1
    with A.db() as con:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3
    assert "tilemark" not in (c.get("/api/state", headers=h).headers.get("Set-Cookie") or "")


def test_ingress_headers_ignored_from_elsewhere(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    for addr in ("172.30.32.1", "192.168.1.50", "127.0.0.1"):  # the direct port, a LAN client, the container
        c, h = ha_client(A, addr=addr)
        assert c.get("/api/state", headers=h).status_code == 401
    assert A.setup_needed()


def test_ingress_headers_ignored_outside_ha_app(tmp_path):
    A = load_app(tmp_path, ha_app=False)
    c, h = ha_client(A)
    assert c.get("/api/state", headers=h).status_code == 401
    assert c.get("/", headers=h).headers["Location"] == "/login"  # no prefix either


def test_ingress_redirects_keep_the_prefix(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c, h = ha_client(A)
    h.pop("X-Remote-User-Id")  # e.g. an old Home Assistant that sends no user
    assert c.get("/", headers=h).headers["Location"] == "/api/hassio_ingress/tok_123/login"
    h["X-Ingress-Path"] = "/evil.example/x"  # not an ingress path: ignored
    assert c.get("/", headers=h).headers["Location"] == "/login"


def test_ingress_account_password_without_current(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c, h = ha_client(A)
    c.get("/api/state", headers=h)
    r = c.post("/api/account", json={"username": "sevag", "password": "portpass1"}, headers=h)
    assert r.status_code == 200
    sign_in(A, "sevag", "portpass1")  # now usable on the direct port too


def test_app_still_allows_normal_login_on_port(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c = setup_admin(A)  # direct port, no HA headers: the welcome screen and code still apply
    assert c.get("/api/state").get_json()["me"]["username"] == "admin"


def test_pages_use_relative_addresses():
    """Under ingress the pages live at /api/hassio_ingress/<token>/, so nothing may point at the root."""
    import re as _re
    for name in ("index.html", "login.html", "save.html", "manifest.webmanifest"):
        text = open(os.path.join(ROOT, "pages", name)).read()
        bad = _re.findall(r"""["'`](/(?:api|thumbs|login|save|sw\.js|manifest|icon-)[^"'`]*)""", text)
        bad = [b for b in bad if not b.startswith("/save?u=") and not b.startswith("/save\"")]
        assert not [b for b in bad if not b.startswith("/save")], (name, bad)


def test_app_config_matches_image():
    import yaml
    cfg = yaml.safe_load(open(os.path.join(ROOT, "homeassistant-app", "config.yaml")))
    assert cfg["image"] == "ghcr.io/sevagjb/tilemark" and cfg["ingress_port"] == 8080
    assert cfg["environment"]["TILEMARK_HA_APP"] == "1"
    assert set(cfg["arch"]) == {"amd64", "aarch64"}  # the two platforms the image is built for
    import re as _re
    changelog = open(os.path.join(ROOT, "CHANGELOG.md")).read()
    assert f"## {cfg['version']}" in changelog  # the app version is a TileMark release


# ------------------------------------------------------ daily backup, prefs
def test_daily_backup_keeps_seven(fresh, monkeypatch):
    c = setup_admin(fresh)
    lid = c.post("/api/links", json={"url": "https://own-pic.example"}).get_json()["id"]
    c.post("/api/links", json={"url": "https://fetched-pic.example"})
    with fresh.db() as con:
        con.execute("UPDATE links SET thumb='own.webp', custom_thumb=1 WHERE id=?", (lid,))
        con.execute("UPDATE links SET thumb='fetched.webp' WHERE id!=?", (lid,))
    for n in ("own.webp", "fetched.webp"):
        open(os.path.join(fresh.THUMB_DIR, n), "wb").write(b"x")
    os.makedirs(fresh.BACKUP_DIR, exist_ok=True)
    for day in range(1, 10):  # nine older ones
        open(os.path.join(fresh.BACKUP_DIR, f"tilemark-2026-01-0{day}.zip"), "wb").write(b"old")
    path = fresh.daily_backup()
    names = fresh.list_backups()
    assert len(names) == 7 and os.path.basename(path) == names[-1] and "tilemark-2026-01-01.zip" not in names
    z = zipfile.ZipFile(path)
    assert sorted(z.namelist()) == sorted(["tilemark.db", "thumbs/own.webp"])
    snap = os.path.join(fresh.DATA_DIR, "check.db")
    open(snap, "wb").write(z.read("tilemark.db"))
    assert sqlite3.connect(snap).execute("SELECT COUNT(*) FROM links").fetchone()[0] == 2
    s = c.get("/api/state").get_json()["admin"]
    assert s["daily_backup"] is True and s["backups"] == 7 and s["backup_last"] > 0
    c.post("/api/settings", json={"daily_backup": False})
    assert c.get("/api/state").get_json()["admin"]["daily_backup"] is False


def test_daily_backup_default_off_in_ha_app(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    assert A.daily_backup_on() is False


def test_prefs_style(two):
    """The Workshop style (2.12): kept per account next to the mode, unknown styles ignored."""
    A, admin, bob, *_ = two
    assert bob.put("/api/prefs", json={"style": "workshop", "theme": "system"}).get_json()["prefs"] == {"style": "workshop", "theme": "system"}
    bob.put("/api/prefs", json={"style": "neon"})
    assert bob.get("/api/state").get_json()["prefs"]["style"] == "workshop"
    assert bob.put("/api/prefs", json={"style": "classic"}).get_json()["prefs"]["style"] == "classic"


def test_card_prefs(two):
    A, admin, bob, ga, gb, la, lb = two
    bob.put("/api/prefs", json={"thumb": "l", "open": "same", "defgroup": gb})
    assert bob.get("/api/state").get_json()["prefs"] == {"thumb": "l", "open": "same", "defgroup": str(gb)}
    bob.put("/api/prefs", json={"thumb": "huge", "open": "popup", "defgroup": ga})  # bad values, someone else's group
    assert bob.get("/api/state").get_json()["prefs"] == {"thumb": "l", "open": "same", "defgroup": ""}


# ------------------------------------------------------------------- 1.2.1
@pytest.mark.parametrize("title,wall", [
    ("Just a moment...", True), ("One moment, please...", True), ("Security Check", True),
    ("Attention Required! | Cloudflare", True), ("Checking your browser…", True), ("DDoS-Guard", True),
    ("Before you continue", True), ("Access denied", True),
    ("Security Check - Hetzner Docs", False), ("Just a moment in history", False), ("HA Yellow observer", False),
    ("Please wait for the next episode", False), ("", False),
])
def test_wall_titles(fresh, title, wall):
    assert fresh.is_wall_title(title) is wall


def test_wall_page_does_not_replace_title(fresh, local_server, monkeypatch):
    """A link whose site now shows a bot check keeps its real title; a saved wall
    title is replaced by the site name."""
    monkeypatch.setattr(fresh, "_addr_allowed", lambda a, p: True)  # let the local test server count as public
    monkeypatch.setattr(fresh, "_oembed", lambda url: ("", ""))
    _Handler.body = b"<title>Just a moment...</title><meta property='og:image' content='/wall.png'>"
    c = setup_admin(fresh)
    lid = c.post("/api/links", json={"url": local_server + "/page"}).get_json()["id"]
    with fresh.db() as con:
        con.execute("UPDATE links SET title='Real title' WHERE id=?", (lid,))
    fresh.fetch_meta(lid)
    with fresh.db() as con:
        assert con.execute("SELECT title FROM links WHERE id=?", (lid,)).fetchone()[0] == "Real title"
        con.execute("UPDATE links SET title='One moment, please...' WHERE id=?", (lid,))
    fresh.fetch_meta(lid)
    with fresh.db() as con:
        assert con.execute("SELECT title FROM links WHERE id=?", (lid,)).fetchone()[0] == "127.0.0.1:" + local_server.rsplit(":", 1)[1]
    _Handler.body = None


def test_saved_wall_titles_fetched_again_once(tmp_path):
    A = load_app(tmp_path)
    c = setup_admin(A)
    a = c.post("/api/links", json={"url": "https://a.example"}).get_json()["id"]
    b = c.post("/api/links", json={"url": "https://b.example"}).get_json()["id"]
    with A.db() as con:
        con.execute("UPDATE links SET status='ok', title='Just a moment...' WHERE id=?", (a,))
        con.execute("UPDATE links SET status='ok', title='Just a moment...', custom_title=1 WHERE id=?", (b,))  # the user's own: kept
        con.execute("DELETE FROM settings WHERE key='wall_titles_fixed'")
    queued = []
    os.environ.pop("TILEMARK_NO_WORKERS")
    try:
        import concurrent.futures
        orig = concurrent.futures.ThreadPoolExecutor.submit
        concurrent.futures.ThreadPoolExecutor.submit = lambda self, fn, *args: queued.append(args[0])
        A = load_app(tmp_path)
        assert queued == [a]
        with A.db() as con:  # the fetch finished, but the site still shows its bot check
            con.execute("UPDATE links SET status='ok', title='Just a moment...' WHERE id=?", (a,))
        load_app(tmp_path)  # a second start does not do it again
    finally:
        concurrent.futures.ThreadPoolExecutor.submit = orig
        os.environ["TILEMARK_NO_WORKERS"] = "1"
    assert queued == [a]


def test_healthz_is_open_and_says_nothing(fresh):
    r = fresh.app.test_client().get("/healthz")
    assert r.status_code == 200 and r.get_data(as_text=True) == "ok\n"


def test_app_watchdog_and_changelog():
    import re as _re
    import yaml
    cfg = yaml.safe_load(open(os.path.join(ROOT, "homeassistant-app", "config.yaml")))
    # The Supervisor's watchdog uses the image's Docker HEALTHCHECK; Frenck's app linter
    # rejects the old "watchdog" key and keys that only repeat a default.
    assert "watchdog" not in cfg and "stage" not in cfg
    dockerfile = open(os.path.join(ROOT, "Dockerfile")).read()
    assert _re.search(r"^HEALTHCHECK .*\n.*/healthz", dockerfile, _re.M)
    root = open(os.path.join(ROOT, "CHANGELOG.md")).read()
    assert open(os.path.join(ROOT, "homeassistant-app", "CHANGELOG.md")).read() == root, \
        "copy CHANGELOG.md to homeassistant-app/CHANGELOG.md"


def test_image_has_home_assistant_labels():
    """The Supervisor reads io.hass.type, io.hass.version and io.hass.arch from the image.
    The image is built with docker/build-push-action, not Home Assistant's builder, so the
    Dockerfile has to set them, with one io.hass.arch per platform in config.yaml."""
    import re as _re
    import yaml
    d = open(os.path.join(ROOT, "Dockerfile")).read()
    assert 'io.hass.type="app"' in d and 'io.hass.version="${VERSION}"' in d
    arch = {"amd64": "amd64", "arm64": "aarch64"}  # Docker platform -> Home Assistant name
    for docker_arch, ha_arch in arch.items():
        assert _re.search(rf"AS base-{docker_arch}\nLABEL io\.hass\.arch=\"{ha_arch}\"", d), docker_arch
    assert "FROM base-${TARGETARCH}" in d
    cfg = yaml.safe_load(open(os.path.join(ROOT, "homeassistant-app", "config.yaml")))
    assert set(cfg["arch"]) == set(arch.values())
    wf = open(os.path.join(ROOT, ".github", "workflows", "docker.yml")).read()
    assert "platforms: linux/amd64,linux/arm64" in wf


# ------------------------------------------------------------------- 2.0.0
def _old_backup(src_dir, password=""):
    """A backup file exactly as the app wrote it under its previous name."""
    import os as _os
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(src_dir / "tilemark.db", "link" + "board.db")
        z.write(src_dir / "thumbs" / "1-1.webp", "thumbs/1-1.webp")
    data = buf.getvalue()
    if password:
        magic = b"LINK" + b"BOARD-BACKUP-1\n"
        salt, nonce = _os.urandom(16), _os.urandom(12)
        key = Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(password.encode())
        data = magic + salt + nonce + AESGCM(key).encrypt(nonce, data, magic)
    return data


@pytest.mark.parametrize("password", ["", "old-pass"])
def test_restore_backup_from_previous_name(two, tmp_path, password):
    A, admin, bob, *_ = two
    old = tmp_path / "old"
    make_v1(old)
    data = _old_backup(old, password)
    r = bob.post("/api/restore", data={"file": (io.BytesIO(data), "old.lbk" if password else "old.zip"), "password": password})
    assert r.get_json() == {"ok": True, "links": 3, "groups": 2, "skipped": 0}, r.get_json()
    prox = next(l for l in bob.get("/api/state").get_json()["links"] if l["url"] == "https://proxmox.com")
    assert prox["note"] == "hypervisor" and bob.get("/thumbs/" + prox["thumb"]).status_code == 200


def test_new_backups_use_new_format(two):
    A, admin, bob, *_ = two
    enc = bob.post("/api/backup", json={"password": "x"})
    assert enc.get_data().startswith(b"TILEMARK-BACKUP-1\n") and enc.headers["X-Filename"].endswith(".tmk")
    assert enc.headers["X-Filename"].startswith("tilemark-backup-")
    plain = bob.post("/api/backup", json={"plain": True}).get_data()
    assert "tilemark.db" in zipfile.ZipFile(io.BytesIO(plain)).namelist()
    sealed = bob.post("/api/backup", json={})  # the default since 2.4: locked with the login password
    assert sealed.get_data().startswith(b"TILEMARK-BACKUP-2\n") and sealed.headers["X-Filename"].endswith(".tmk")


def test_no_old_name_left():
    """Apart from reading old backups, nothing in the app carries the previous name."""
    import subprocess
    files = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).split()
    old = "link" + "board"
    allowed = {"CHANGELOG.md", "homeassistant-app/CHANGELOG.md", "README.md", "ROADMAP.md"}  # the "formerly" notes

    def text(f):  # pictures and other binary files are skipped, whatever their extension
        try:
            return open(os.path.join(ROOT, f), encoding="utf-8").read().lower()
        except UnicodeDecodeError:
            return ""
    hits = [f for f in files if f not in allowed and not (f.startswith("docs/") and f.endswith(".md"))  # the guide explains the old name
            and old in text(f)]
    assert hits == []


# ------------------------------------------------------------------- 2.1.0
@pytest.mark.parametrize("raw,clean", [
    ("https://example.com/a?utm_source=nl&utm_medium=mail&id=5", "https://example.com/a?id=5"),
    ("https://example.com/a?fbclid=XYZ", "https://example.com/a"),
    ("https://www.youtube.com/watch?v=abc&si=TRACK&t=42", "https://www.youtube.com/watch?v=abc&t=42"),
    ("https://example.com/search?q=a%20b&si=keep", "https://example.com/search?q=a%20b&si=keep"),  # si is real elsewhere
    ("https://example.com/p?gclid=1&x=1&_hsenc=2", "https://example.com/p?x=1"),
    ("https://example.com/p", "https://example.com/p"),
])
def test_clean_url(fresh, raw, clean):
    assert fresh.normalize_url(raw) == clean


@pytest.mark.parametrize("a,b,same", [
    ("http://example.com/page", "https://www.example.com/page/", True),
    ("https://example.com/p?b=2&a=1", "https://example.com/p?a=1&b=2&utm_campaign=x", True),
    ("https://example.com:443/p", "https://example.com/p", True),
    ("https://example.com/p#section-2", "https://example.com/p", True),
    ("https://youtu.be/abc123?si=x", "https://www.youtube.com/watch?v=abc123&t=30", True),
    ("https://youtube.com/shorts/abc123", "https://m.youtube.com/watch?v=abc123", True),
    ("https://example.com/app#/settings", "https://example.com/app#/home", False),  # app routes differ
    ("https://example.com/Page", "https://example.com/page", False),  # paths are case-sensitive
    ("https://example.com/p?id=1", "https://example.com/p?id=2", False),
    ("https://youtu.be/abc123", "https://youtu.be/xyz789", False),
    ("https://example.com:8080/p", "https://example.com/p", False),
])
def test_url_key(fresh, a, b, same):
    assert (fresh.url_key(fresh.normalize_url(a)) == fresh.url_key(fresh.normalize_url(b))) is same


def test_save_catches_near_duplicates(fresh):
    c = setup_admin(fresh)
    gid = c.post("/api/groups", json={"name": "Videos"}).get_json()["id"]
    first = c.post("/api/links", json={"url": "https://www.youtube.com/watch?v=abc123", "group_id": gid}).get_json()["id"]
    r = c.post("/api/links", json={"url": "https://youtu.be/abc123?si=share"})
    assert r.status_code == 409
    body = r.get_json()
    assert body["existing"]["id"] == first and body["existing"]["group"] == "Videos" and "Videos" in body["error"]
    # deliberately kept as a separate link (from the import review): allowed for a different address ...
    assert c.post("/api/links", json={"url": "https://youtu.be/abc123", "allow_duplicate": True}).status_code == 201
    # ... never for the identical address
    assert c.post("/api/links", json={"url": "https://www.youtube.com/watch?v=abc123", "allow_duplicate": True}).status_code == 409
    other = c.post("/api/links", json={"url": "https://example.org"}).get_json()["id"]
    assert c.patch(f"/api/links/{other}", json={"url": "http://www.youtube.com/watch?v=abc123"}).status_code == 409


def test_redirect_target_counts_as_same_page(fresh, local_server, monkeypatch):
    real = fresh._addr_allowed
    monkeypatch.setattr(fresh, "_addr_allowed", lambda a, p: a == "127.0.0.1" or real(a, p))
    monkeypatch.setattr(fresh, "_oembed", lambda url: ("", ""))
    _Handler.target = "/landing"
    c = setup_admin(fresh)
    lid = c.post("/api/links", json={"url": local_server + "/redirect"}).get_json()["id"]
    fresh.fetch_meta(lid)
    r = c.post("/api/links", json={"url": local_server + "/landing"})
    assert r.status_code == 409 and r.get_json()["existing"]["id"] == lid


def test_import_returns_duplicates_for_review(fresh):
    c = setup_admin(fresh)
    c.post("/api/links", json={"url": "https://example.com/a", "group": "Work"})
    text = "\n".join(["https://www.example.com/a/?utm_source=x",  # same page as the saved one
                      "https://example.com/new",
                      "http://example.com/new/",                  # same page as the line above
                      "https://example.com/a",                    # identical to the saved one
                      "not a link at all"])
    r = c.post("/api/import", data={"text": text}).get_json()
    assert r["added"] == 1 and r["skipped"] == 0
    dups = r["duplicates"]
    assert len(dups) == 3
    assert dups[0]["existing"]["group"] == "Work" and dups[0]["same_address"] is False
    assert dups[1]["existing"]["earlier"] is True and dups[1]["existing"]["url"] == "https://example.com/new"
    assert dups[2]["same_address"] is True
    assert len(c.get("/api/state").get_json()["links"]) == 2  # nothing else was added


def test_json_export_import_roundtrip(fresh, tmp_path):
    c = setup_admin(fresh)
    g1 = c.post("/api/groups", json={"name": "Lab", "color": "#112233"}).get_json()["id"]
    c.post("/api/groups", json={"name": "Empty", "color": "#445566"})
    a = c.post("/api/links", json={"url": "https://a.example", "group_id": g1, "note": "first"}).get_json()["id"]
    b = c.post("/api/links", json={"url": "https://b.example", "title": "Bee"}).get_json()["id"]
    c.patch(f"/api/links/{a}", json={"pinned": True, "title": "My own title"})
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (200, 120), (200, 30, 30)).save(buf, "PNG")
    assert c.post(f"/api/links/{b}/thumb", data={"file": (io.BytesIO(buf.getvalue()), "p.png")}).status_code == 200
    exp = c.get("/api/export?format=json")
    assert exp.headers["Content-Disposition"].startswith("attachment; filename=tilemark-export-")
    data = exp.get_json()
    assert data["format"] == "tilemark-export" and [g["name"] for g in data["groups"]] == ["Lab", "Empty"]
    # import into another account
    add_user(c, "bob")
    bob = sign_in(fresh, "bob", "userpass11")
    r = bob.post("/api/import", data={"file": (io.BytesIO(exp.get_data()), "tm.json")}).get_json()
    assert r["added"] == 2 and r["duplicates"] == []
    s = bob.get("/api/state").get_json()
    groups = {g["name"]: g for g in s["groups"]}
    assert groups["Lab"]["color"] == "#112233" and groups["Empty"]["color"] == "#445566"
    la = next(l for l in s["links"] if l["url"] == "https://a.example")
    lb = next(l for l in s["links"] if l["url"] == "https://b.example")
    assert (la["note"], la["pinned"], la["title"], la["custom_title"], la["group_id"]) == ("first", 1, "My own title", 1, groups["Lab"]["id"])
    assert lb["custom_thumb"] == 1 and bob.get("/thumbs/" + lb["thumb"]).status_code == 200
    # importing the same file again: everything comes back as duplicates, nothing is added
    again = bob.post("/api/import", data={"file": (io.BytesIO(exp.get_data()), "tm.json")}).get_json()
    assert again["added"] == 0 and len(again["duplicates"]) == 2 and again["duplicates"][0]["note"] in ("first", "")


def test_merge_duplicates(two):
    A, admin, bob, ga, gb, la, lb = two
    keep = bob.post("/api/links", json={"url": "https://dup.example/x"}).get_json()["id"]
    other = bob.post("/api/links", json={"url": "https://www.dup.example/x/", "allow_duplicate": True, "note": "remember this"}).get_json()["id"]
    with A.db() as con:
        con.execute("UPDATE links SET pinned=1, group_id=?, thumb='o.webp', custom_thumb=1 WHERE id=?", (gb, other))
    open(os.path.join(A.THUMB_DIR, "o.webp"), "wb").write(b"x")
    assert bob.post("/api/duplicates/merge", json={"keep": keep, "remove": [la], "merge": True}).status_code == 404  # admin's link
    r = bob.post("/api/duplicates/merge", json={"keep": keep, "remove": [other], "merge": True})
    assert r.get_json() == {"ok": True, "removed": 1}
    k = next(l for l in bob.get("/api/state").get_json()["links"] if l["id"] == keep)
    assert (k["note"], k["pinned"], k["group_id"], k["thumb"], k["custom_thumb"]) == ("remember this", 1, gb, "o.webp", 1)
    assert os.path.exists(os.path.join(A.THUMB_DIR, "o.webp"))  # the picture moved over, it was not deleted
    assert not any(l["id"] == other for l in bob.get("/api/state").get_json()["links"])


def test_sessions_list_and_sign_out_others(fresh):
    setup_admin(fresh)
    laptop, phone = sign_in(fresh, "admin", "adminpass1"), sign_in(fresh, "admin", "adminpass1")
    rows = laptop.get("/api/sessions").get_json()["sessions"]
    assert len(rows) == 3 and sum(r["current"] for r in rows) == 1
    phone_id = next(r["id"] for r in phone.get("/api/sessions").get_json()["sessions"] if r["current"])
    assert laptop.delete(f"/api/sessions/{phone_id}").status_code == 200
    assert phone.get("/api/state").status_code == 401
    assert laptop.post("/api/sessions/others").status_code == 200
    assert [r["current"] for r in laptop.get("/api/sessions").get_json()["sessions"]] == [True]
    laptop.post("/api/logout")
    with fresh.db() as con:
        assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_password_change_signs_out_other_devices(fresh):
    a = setup_admin(fresh)
    b = sign_in(fresh, "admin", "adminpass1")
    assert a.post("/api/account", json={"username": "admin", "password": "newpass123", "current_password": "adminpass1"}).status_code == 200
    assert a.get("/api/state").status_code == 200 and b.get("/api/state").status_code == 401


def _totp_now(A, secret, offset=0):
    import time as _t
    return A._hotp(secret, int(_t.time() // 30) + offset)


def _enable_totp(A, c):
    s = c.post("/api/totp/setup").get_json()
    assert s["qr"].startswith("<svg") and s["uri"].startswith("otpauth://totp/TileMark")
    assert c.post("/api/totp/enable", json={"code": "000000" if _totp_now(A, s["secret"]) != "000000" else "111111"}).status_code == 400
    r = c.post("/api/totp/enable", json={"code": _totp_now(A, s["secret"])})
    assert r.status_code == 200 and len(r.get_json()["recovery"]) == 10
    return s["secret"], r.get_json()["recovery"]


def test_totp_login_flow(fresh):
    a = setup_admin(fresh)
    secret, recovery = _enable_totp(fresh, a)
    assert a.get("/api/auth").get_json()["totp"] is True
    c = fresh.app.test_client()
    r = c.post("/api/login", json={"username": "admin", "password": "adminpass1"})
    assert r.get_json() == {"totp": True}
    assert c.get("/api/state").status_code == 401  # not signed in yet
    assert c.post("/api/login/totp", json={"code": "123"}).status_code == 401
    # the code used to turn it on cannot be used again (same time step)
    with fresh.db() as con:
        last = con.execute("SELECT totp_last FROM users").fetchone()[0]
    # (the code of that exact step, and checked at that moment: a 30-second boundary passing
    # during the test must not turn it into a newer, valid code)
    assert fresh.totp_check(secret, fresh._hotp(secret, last), last, now=last * 30) is None
    with fresh.db() as con:  # pretend that was a while ago, then sign in with a fresh code
        con.execute("UPDATE users SET totp_last = totp_last - 5")
    code = _totp_now(fresh, secret)
    assert c.post("/api/login/totp", json={"code": code}).status_code == 200
    assert c.get("/api/state").status_code == 200
    # replay: the same code on another device is refused
    d = fresh.app.test_client()
    d.post("/api/login", json={"username": "admin", "password": "adminpass1"})
    assert d.post("/api/login/totp", json={"code": code}).status_code == 401
    # a recovery code works once
    assert d.post("/api/login/totp", json={"code": recovery[0].lower()}).status_code == 200
    e = fresh.app.test_client()
    e.post("/api/login", json={"username": "admin", "password": "adminpass1"})
    assert e.post("/api/login/totp", json={"code": recovery[0]}).status_code == 401
    assert a.get("/api/auth").get_json()["recovery_left"] == 9


def test_totp_pending_expires_and_needs_password(fresh):
    setup_admin(fresh)
    c = fresh.app.test_client()
    assert c.post("/api/login/totp", json={"code": "123456"}).get_json()["restart"] is True
    with c.session_transaction() as s:
        s["pending"] = {"uid": 1, "ver": "x", "exp": 0, "remember": False}
    assert c.post("/api/login/totp", json={"code": "123456"}).get_json()["restart"] is True


def test_totp_turned_off_by_owner_admin_and_reset(two):
    A, admin, bob, *_ = two
    _enable_totp(A, bob)
    assert bob.delete("/api/totp", json={"current_password": "wrong"}).status_code == 403
    assert bob.delete("/api/totp", json={"current_password": "userpass11"}).status_code == 200
    _enable_totp(A, bob)
    bob_id = next(u["id"] for u in admin.get("/api/users").get_json()["users"] if u["username"] == "bob")
    assert next(u for u in admin.get("/api/users").get_json()["users"] if u["id"] == bob_id)["totp"] == 1
    assert admin.patch(f"/api/users/{bob_id}", json={"totp": False}).status_code == 200
    assert bob.get("/api/auth").get_json()["totp"] is False
    _enable_totp(A, bob)
    A.reset_login("bob")
    with A.db() as con:
        assert con.execute("SELECT totp_secret FROM users WHERE username='bob'").fetchone()[0] == ""


def test_totp_not_asked_in_ha_sidebar(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c, h = ha_client(A)
    assert c.get("/api/state", headers=h).status_code == 200
    with A.db() as con:
        con.execute("UPDATE users SET totp_secret='JBSWY3DPEHPK3PXP'")
    assert c.get("/api/state", headers=h).status_code == 200


def test_totp_rfc_vector(fresh):
    # RFC 6238 test secret "12345678901234567890" at T=59 s -> 94287082 (8 digits); 6 digits -> 287082
    secret = __import__("base64").b32encode(b"12345678901234567890").decode()
    assert fresh._hotp(secret, 59 // 30) == "287082"
    assert fresh.totp_check(secret, "287082", 0, now=59) == 1
    assert fresh.totp_check(secret, "287082", 1, now=59) is None


def test_dupok_pref(fresh):
    c = setup_admin(fresh)
    c.put("/api/prefs", json={"dupok": [[3, 1, 1], "junk", [2, "x"]]})
    assert c.get("/api/state").get_json()["prefs"]["dupok"] == [[1, 3], [2]]


# ------------------------------------------------------------------- 2.2.0
def test_restore_daily_backup(fresh):
    c = setup_admin(fresh)
    add_user(c, "bob")
    bob = sign_in(fresh, "bob", "userpass11")
    keep = c.post("/api/links", json={"url": "https://kept.example", "note": "from the backup"}).get_json()["id"]
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (200, 120), (30, 30, 200)).save(buf, "PNG")
    c.post(f"/api/links/{keep}/thumb", data={"file": (io.BytesIO(buf.getvalue()), "p.png")})
    bob.post("/api/links", json={"url": "https://bob.example"})
    assert c.post("/api/backups").status_code == 200
    backups = c.get("/api/backups").get_json()["backups"]
    daily = next(b for b in backups if b["kind"] == "daily")
    # after the backup: a link deleted, a new one added, the own picture file lost
    c.delete(f"/api/links/{keep}")
    c.post("/api/links", json={"url": "https://after.example"})
    for n in os.listdir(fresh.THUMB_DIR):
        os.remove(os.path.join(fresh.THUMB_DIR, n))
    assert bob.get("/api/backups").status_code == 403
    assert c.post("/api/backups/restore", json={"name": daily["name"], "confirm": "wrong"}).status_code == 400
    assert c.post("/api/backups/restore", json={"name": "../../etc/passwd", "confirm": "x"}).status_code == 404
    r = c.post("/api/backups/restore", json={"name": daily["name"], "confirm": daily["date"]})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["links"] == 2 and r.get_json()["users"] == 2
    assert c.get("/api/state").status_code == 401 and bob.get("/api/state").status_code == 401  # everyone signs in again
    c = sign_in(fresh, "admin", "adminpass1")
    s = c.get("/api/state").get_json()
    assert [l["url"] for l in s["links"]] == ["https://kept.example"]
    kept = s["links"][0]
    assert kept["note"] == "from the backup" and kept["custom_thumb"] == 1 and c.get("/thumbs/" + kept["thumb"]).status_code == 200
    assert [l["url"] for l in sign_in(fresh, "bob", "userpass11").get("/api/state").get_json()["links"]] == ["https://bob.example"]
    # a safety copy of the state before the restore exists, and can be restored back
    safety = next(b for b in c.get("/api/backups").get_json()["backups"] if b["kind"] == "safety")
    assert c.get("/api/backups/" + safety["name"]).status_code == 200
    r = c.post("/api/backups/restore", json={"name": safety["name"], "confirm": safety["date"]})
    assert r.status_code == 200
    c = sign_in(fresh, "admin", "adminpass1")
    assert [l["url"] for l in c.get("/api/state").get_json()["links"]] == ["https://after.example"]


def test_restore_refuses_bad_backup(fresh):
    c = setup_admin(fresh)
    os.makedirs(fresh.BACKUP_DIR, exist_ok=True)
    with zipfile.ZipFile(os.path.join(fresh.BACKUP_DIR, "tilemark-2026-01-01.zip"), "w") as z:
        z.writestr("tilemark.db", b"not a database")
    r = c.post("/api/backups/restore", json={"name": "tilemark-2026-01-01.zip", "confirm": "2026-01-01"})
    assert r.status_code == 400 and c.get("/api/state").status_code == 200  # nothing changed, still signed in


def test_app_setup_message_points_to_sidebar(tmp_path, capsys):
    A = load_app(tmp_path, ha_app=True)
    A.print_setup_code()
    out = capsys.readouterr().out
    assert "Home Assistant sidebar" in out and "docker exec" not in out


@pytest.fixture
def broker(monkeypatch):
    import asyncio
    import socket as _s
    import time as _t
    import paho.mqtt.client as pc
    # amqtt (this test broker) confirms a message before it has finished handling it, and can
    # drop what is still pending when the sender disconnects straight away, or when another
    # client connects at that moment ("dictionary changed size during iteration" in its
    # _handle_client_session). Mosquitto, Home Assistant's broker, does not do this. A short
    # pause before each disconnect gives amqtt that time; TileMark itself is unchanged.
    real_disconnect = pc.Client.disconnect
    monkeypatch.setattr(pc.Client, "disconnect", lambda self, *a, **k: (_t.sleep(0.3), real_disconnect(self, *a, **k))[1])
    Broker = pytest.importorskip("amqtt.broker").Broker  # test-only broker; CI installs it
    sock = _s.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    loop = asyncio.new_event_loop()
    cfg = {"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
           "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}}}
    b = Broker(cfg, loop=loop)
    t = threading.Thread(target=loop.run_forever, daemon=True); t.start()
    asyncio.run_coroutine_threadsafe(b.start(), loop).result(10)
    yield port
    try:
        asyncio.run_coroutine_threadsafe(b.shutdown(), loop).result(10)
    except Exception:  # the test broker not stopping cleanly is not what is being tested
        pass
    loop.call_soon_threadsafe(loop.stop)


def _listen(port, topic="#"):
    import paho.mqtt.client as pc
    got = {}
    cl = pc.Client(pc.CallbackAPIVersion.VERSION2)
    cl.on_message = lambda c, u, m: got.__setitem__(m.topic, m.payload.decode())
    cl.connect("127.0.0.1", port); cl.subscribe(topic); cl.loop_start()
    return cl, got


def _wait(pred, timeout=20):
    import time as _t
    end = _t.time() + timeout
    while _t.time() < end:
        if pred():
            return True
        _t.sleep(0.1)
    return False


def test_mqtt_discovery_and_state(fresh, broker):
    c = setup_admin(fresh)
    c.post("/api/links", json={"url": "https://a.example"})
    b = c.post("/api/links", json={"url": "https://b.example"}).get_json()["id"]
    with fresh.db() as con:
        con.execute("UPDATE links SET broken=1 WHERE id=?", (b,))
    listener, got = _listen(broker)
    r = c.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker, "prefix": "homeassistant"})
    assert r.status_code == 200
    bridge = fresh.mqtt
    bridge.cfg = None
    cfg = bridge.config()
    bridge.cfg = cfg
    bridge._connect(cfg)
    node = bridge.node()
    assert _wait(lambda: f"tilemark/{node}/state" in got), got.keys()
    disc = json.loads(got[f"homeassistant/sensor/{node}/links/config"])
    assert disc["unique_id"] == f"tilemark_{node}_links"
    # named after the address the admin uses, with that address as the "Visit" link
    assert disc["device"]["name"] == "TileMark (localhost)" and disc["device"]["configuration_url"] == "http://localhost"
    assert json.loads(got[f"homeassistant/event/{node}/link_check/config"])["event_types"] == ["finished"]
    assert got[f"tilemark/{node}/availability"] == "online"
    state = json.loads(got[f"tilemark/{node}/state"])
    assert state["links"] == 2 and state["broken"] == 1 and state["last_check"] is None
    assert c.get("/api/mqtt").get_json()["status"]["state"] == "connected"
    # the weekly check finishing fires the event
    bridge.check_finished(2, 1)
    assert _wait(lambda: f"tilemark/{node}/event" in got)
    assert json.loads(got[f"tilemark/{node}/event"]) == {"event_type": "finished", "checked": 2, "broken": 1, "new_broken": 1}
    # a change in counts is published; turning MQTT off removes the entities
    c.post("/api/links", json={"url": "https://c.example"})
    bridge.publish_state()
    assert _wait(lambda: json.loads(got[f"tilemark/{node}/state"])["links"] == 3)
    bridge._disconnect(remove=True)
    assert _wait(lambda: got.get(f"homeassistant/sensor/{node}/links/config") == "" and got.get(f"tilemark/{node}/availability") == "offline")
    listener.loop_stop()


def test_mqtt_settings_admin_only_and_validated(two):
    A, admin, bob, *_ = two
    assert bob.get("/api/mqtt").status_code == 403
    assert admin.post("/api/mqtt", json={"port": "abc"}).status_code == 400
    assert admin.post("/api/mqtt", json={"port": 70000}).status_code == 400
    admin.post("/api/mqtt", json={"enabled": True, "host": "broker.lan", "user": "tm", "password": "secret"})
    r = admin.get("/api/mqtt").get_json()
    assert r["host"] == "broker.lan" and r["has_password"] is True and "password" not in r
    admin.post("/api/mqtt", json={"password": ""})  # empty keeps the stored one
    assert admin.get("/api/mqtt").get_json()["has_password"] is True


def test_mqtt_uses_home_assistant_broker_in_ha_app(tmp_path, monkeypatch):
    A = load_app(tmp_path, ha_app=True)
    monkeypatch.setattr(A, "supervisor_mqtt", lambda: {"host": "core-mosquitto", "port": 1883, "username": "addons", "password": "pw", "ssl": False})
    cfg = A.mqtt.config()
    assert A.mqtt.enabled() is True  # on by default in the app
    assert (cfg["host"], cfg["user"], cfg["source"]) == ("core-mosquitto", "addons", "home-assistant")
    monkeypatch.setattr(A, "supervisor_mqtt", lambda: None)
    A.mqtt._sup = (0, None)
    assert A.mqtt.config() == {"missing": True, "node": A.mqtt.node()}


def test_newly_broken_counted(fresh, monkeypatch):
    c = setup_admin(fresh)
    a = c.post("/api/links", json={"url": "https://a.example"}).get_json()["id"]
    monkeypatch.setattr(fresh, "_probe", lambda url: "gone")
    monkeypatch.setattr(fresh.time, "sleep", lambda s: None)
    fresh._check.update(new_broken=0)
    fresh._check_one(a, "https://a.example")
    fresh._check_one(a, "https://a.example")  # already broken: not new again
    assert fresh._check["new_broken"] == 1


def _run_check(A, client):
    assert client.post("/api/linkcheck").status_code == 200
    assert _wait(lambda: not A._check["running"])
    return client.get("/api/state").get_json()


def test_check_stops_when_offline(fresh, monkeypatch):
    """Without internet a check changes nothing, doesn't count as the weekly check and says why."""
    c = setup_admin(fresh)
    c.post("/api/links", json={"url": "https://a.example"})
    probed, finished = [], []
    monkeypatch.setattr(fresh, "_online", lambda: False)
    monkeypatch.setattr(fresh, "_probe", lambda url: probed.append(url) or "unreachable")
    monkeypatch.setattr(fresh.mqtt, "check_finished", lambda n, new: finished.append(n))
    st = _run_check(fresh, c)
    assert probed == [] and finished == [] and fresh.get_setting("linkcheck_last", "0") == "0"
    assert st["check"]["problem"] == "offline" and st["check"]["problem_at"] > 0
    assert not any(l["broken"] for l in st["links"])


def test_check_mostly_unreachable_is_a_connection_problem(fresh, monkeypatch):
    """When most links of a larger check give no answer, they are left as they were; links
    that answered are still updated. In a small check, unreachable links do count as broken."""
    c = setup_admin(fresh)
    ids = [c.post("/api/links", json={"url": f"https://site{i}.example"}).get_json()["id"] for i in range(12)]
    with fresh.db() as con:
        con.execute("UPDATE links SET broken=1 WHERE id=?", (ids[0],))  # answers now: no longer broken
    monkeypatch.setattr(fresh, "_online", lambda: True)
    monkeypatch.setattr(fresh.time, "sleep", lambda s: None)
    monkeypatch.setattr(fresh, "_probe", lambda url: "ok" if url == "https://site0.example" else "gone"
                        if url == "https://site1.example" else "unreachable")
    st = _run_check(fresh, c)
    broken = {l["id"]: l["broken"] for l in st["links"]}
    assert broken[ids[0]] == 0 and broken[ids[1]] == 1 and not any(broken[i] for i in ids[2:])
    assert st["check"]["problem"] == "unreachable" and st["check"]["problem_n"] == 10
    # a small check: two links, one unreachable, is marked broken as before
    with fresh.db() as con:
        con.execute("DELETE FROM links WHERE id NOT IN (?, ?)", (ids[0], ids[2]))
    st = _run_check(fresh, c)
    broken = {l["id"]: l["broken"] for l in st["links"]}
    assert broken == {ids[0]: 0, ids[2]: 1} and st["check"]["problem"] == ""


def test_restore_keeps_installation_settings(fresh):
    c = setup_admin(fresh)
    c.post("/api/backups")
    daily = c.get("/api/backups").get_json()["backups"][0]
    node = fresh.mqtt.node()  # created after the backup
    c.post("/api/mqtt", json={"enabled": True, "host": "broker.lan"})
    r = c.post("/api/backups/restore", json={"name": daily["name"], "confirm": daily["date"]})
    assert r.status_code == 200
    assert fresh.get_setting("node_id") == node and fresh.get_setting("mqtt_host") == "broker.lan"


# ------------------------------------------------------------------- 2.3.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _lang_files():
    """{code: translations} for every language in pages/lang/languages.json except English."""
    d = os.path.join(ROOT, "pages", "lang")
    langs = json.load(open(os.path.join(d, "languages.json"), encoding="utf-8"))
    return {l["code"]: json.load(open(os.path.join(d, l["code"] + ".json"), encoding="utf-8"))
            for l in langs if l["code"] != "en"}


def test_language_pref_is_validated(two):
    A, admin, bob, *_ = two
    bob.put("/api/prefs", json={"lang": "ar"})
    assert bob.get("/api/state").get_json()["prefs"]["lang"] == "ar"
    bob.put("/api/prefs", json={"lang": "xx"})  # unknown language: kept as it was
    assert bob.get("/api/state").get_json()["prefs"]["lang"] == "ar"
    bob.put("/api/prefs", json={"lang": ""})  # back to following the browser
    assert bob.get("/api/state").get_json()["prefs"]["lang"] == ""
    assert "lang" not in admin.get("/api/state").get_json()["prefs"]


def test_i18n_script_is_open(fresh):
    r = fresh.app.test_client().get("/i18n.js")  # the sign-in page needs it before anyone is signed in
    assert r.status_code == 200 and "javascript" in r.mimetype
    assert "العربية" in r.get_data(as_text=True)  # the language list is always there, for the menu


def test_every_message_has_a_translation():
    """Every fixed server error and every t("…") text in the pages is in the dictionary,
    with the same {placeholders} in each language."""
    import ast, re
    files = _lang_files()
    tree = ast.parse(open(os.path.join(ROOT, "app.py"), encoding="utf-8").read())
    msgs = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            name = getattr(n.func, "id", getattr(n.func, "attr", ""))
            if name == "jsonify":
                msgs |= {k.value.value for k in n.keywords if k.arg == "error" and isinstance(k.value, ast.Constant)}
            if name in ("RestoreError", "FullRestoreError") and n.args and isinstance(n.args[0], ast.Constant):
                msgs.add(n.args[0].value)
            if name in ("CloudError", "_sign_in_failed", "FollowError"):  # shown in Connections; may be a choice between texts
                msgs |= {x.value for arg in n.args for x in ast.walk(arg) if isinstance(x, ast.Constant) and str(x.value).endswith(".")}
        if isinstance(n, ast.FunctionDef) and n.name == "_check_new_credentials":
            msgs |= {r.value.value for r in ast.walk(n) if isinstance(r, ast.Return) and isinstance(r.value, ast.Constant) and r.value.value}
    for page in ("index.html", "login.html", "save.html", "passkey.js"):
        text = open(os.path.join(ROOT, "pages", page), encoding="utf-8").read()
        msgs |= {json.loads(m) for m in re.findall(r'\bt\(("(?:[^"\\]|\\.)*")', text)}
        for a, b in re.findall(r'\bt\([\w.!]+ \? ("(?:[^"\\]|\\.)*") : ("(?:[^"\\]|\\.)*")', text):  # t(x ? "a" : "b")
            msgs |= {json.loads(a), json.loads(b)}
    ph = lambda x: sorted(set(re.findall(r"\{\w+\}", x)))
    plural_forms = {"zero", "one", "two", "few", "many", "other"}
    for code, tr in files.items():
        missing = sorted(m for m in msgs if m not in tr)
        assert not missing, (code, missing)
        for k, v in tr.items():
            if isinstance(v, dict):  # plural forms: "other" is required; one/two/zero may leave out {n}
                assert "{n}" in k and "other" in v and set(v) <= plural_forms, (code, k)
                for form, x in v.items():
                    assert set(ph(x)) <= set(ph(k)), (code, k, form)
                    assert form in ("zero", "one", "two") or ph(x) == ph(k), (code, k, form)
            else:
                assert isinstance(v, str), (code, k)
                assert v == "" or ph(v) == ph(k), (code, k)  # "" = not translated yet: shown in English


# ------------------------------------------------------------------- 2.3.1
def test_mqtt_name_and_new_id(fresh, broker):
    c = setup_admin(fresh)
    listener, got = _listen(broker)
    c.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker, "name": "TileMark Dockge"})
    bridge = fresh.mqtt
    bridge.cfg = None
    bridge.step()
    old = bridge.node()
    assert _wait(lambda: f"homeassistant/sensor/{old}/links/config" in got)
    assert json.loads(got[f"homeassistant/sensor/{old}/links/config"])["device"]["name"] == "TileMark Dockge"
    # a new ID: the old entities and values are removed, new ones published
    r = c.post("/api/mqtt", json={"new_id": True}).get_json()
    new = r["node"]
    assert new != old and r["name"] == "TileMark Dockge"
    bridge.step()
    assert _wait(lambda: got.get(f"homeassistant/sensor/{old}/links/config") == "" and got.get(f"tilemark/{old}/state") == ""
                 and got.get(f"tilemark/{old}/availability") == "offline")
    assert _wait(lambda: got.get(f"tilemark/{new}/availability") == "online")
    assert json.loads(got[f"homeassistant/sensor/{new}/links/config"])["unique_id"] == f"tilemark_{new}_links"
    # renaming republishes the device under the same ID
    c.post("/api/mqtt", json={"name": "Links at home"})
    bridge.step()
    assert _wait(lambda: json.loads(got.get(f"homeassistant/sensor/{new}/links/config") or "{}").get("device", {}).get("name") == "Links at home")
    assert bridge.node() == new
    bridge._disconnect()
    listener.loop_stop()


def test_mqtt_client_ids_differ(fresh):
    """Two TileMarks with the same device ID must not push each other off the broker."""
    fresh.set_setting("mqtt_enabled", "on")
    fresh.set_setting("mqtt_host", "127.0.0.1")
    fresh.set_setting("mqtt_port", "1")
    ids = []
    for _ in range(2):
        b = fresh.MqttBridge()
        cfg = b.config()
        b._connect(cfg)
        ids.append(b.client._client_id)
        b._disconnect()
    assert ids[0] != ids[1] and all(i.startswith(f"tilemark-{fresh.mqtt.node()}-".encode()) for i in ids)


def test_mqtt_ha_app_name_and_link(tmp_path, monkeypatch):
    """"Visit" opens the app's sidebar page (/<slug>); without the sidebar page there is no link."""
    A = load_app(tmp_path, ha_app=True)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
    info = {"slug": "abcd1234_tilemark", "ingress_panel": True}

    class R:
        ok = True

        def json(self):
            return {"data": dict(info)}
    monkeypatch.setattr(A.requests, "get", lambda *a, **k: R())
    dev = A.MqttBridge().device()
    assert dev["name"] == "TileMark (Home Assistant)" and dev["configuration_url"] == "homeassistant://abcd1234_tilemark"
    assert dev["model"] == "Home Assistant app"
    info["ingress_panel"] = False  # "Show in sidebar" off
    assert "configuration_url" not in A.MqttBridge().device()


def test_check_now_admin_checks_everyone(two, monkeypatch):
    """An admin's "Check now" is a check of every account: it resets the weekly timer and goes to
    Home Assistant. A normal account's "Check now" checks only its own links."""
    A, admin, bob, *_ = two
    checked, finished = [], []
    monkeypatch.setattr(A, "_online", lambda: True)
    monkeypatch.setattr(A, "_check_one", lambda link_id, url, unreachable=None: checked.append(link_id))
    monkeypatch.setattr(A.mqtt, "check_finished", lambda n, new: finished.append(n))

    def wait_done():
        assert _wait(lambda: not A._check["running"])

    assert bob.post("/api/linkcheck").status_code == 200
    wait_done()
    assert len(checked) == 1 and finished == [] and A.get_setting("linkcheck_last", "0") == "0"
    checked.clear()
    assert admin.post("/api/linkcheck").status_code == 200
    wait_done()
    assert len(checked) == 2 and finished == [2] and int(A.get_setting("linkcheck_last", "0")) > 0
    assert admin.get("/api/state").get_json()["check"]["last"] == int(A.get_setting("linkcheck_last"))


# ------------------------------------------------------------------- docs
def test_website_builds_without_broken_links(tmp_path):
    """The guide in docs/ builds into the website, with every link and #anchor pointing somewhere real."""
    pytest.importorskip("markdown")
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_site.py")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for name in os.listdir(os.path.join(ROOT, "_site")):  # a code block inside a list must not come out as plain text
        if name.endswith(".html"):
            assert "```" not in open(os.path.join(ROOT, "_site", name), encoding="utf-8").read(), name


def test_website_search_knows_every_section():
    """The website's search has every page and section of the guide, and each result opens a real place."""
    pytest.importorskip("markdown")
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_site.py")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    out = os.path.join(ROOT, "_site")
    rows = json.load(open(os.path.join(out, "search.json"), encoding="utf-8"))
    urls = {row["u"] for row in rows}
    assert len(urls) == len(rows)
    pages = {n: open(os.path.join(out, n), encoding="utf-8").read() for n in os.listdir(out) if n.endswith(".html")}
    for row in rows:
        name, _, anchor = row["u"].partition("#")
        assert row["h"] and "<" not in row["h"], row
        assert not anchor or f'id="{anchor}"' in pages[name], row["u"]
    for name in os.listdir(os.path.join(ROOT, "docs")):
        if name.endswith(".md") and name != "README.md":
            page = name[:-3] + ".html"
            assert page in urls, page
            for anchor in re.findall(r'<h[23] id="([^"]+)"', pages[page]):
                assert f"{page}#{anchor}" in urls, (page, anchor)
    for name in ("index.html", "guide.html", "faq.html"):
        assert 'class="find"' in pages[name] and 'src="search.js"' in pages[name], name


def test_website_menu_matches_the_pages():
    """Each title in the website's menu is part of its page's own heading, so renaming a page
    can't leave the old name in the menu."""
    pytest.importorskip("markdown")
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_site", os.path.join(ROOT, "scripts", "build_site.py"))
    site = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(site)
    for name, title in site.PAGES:
        heading = next(l[2:].strip() for l in open(os.path.join(ROOT, "docs", name), encoding="utf-8") if l.startswith("# "))
        assert title in heading, (name, title, heading)


def test_app_pictures_are_pinned_and_exist():
    """The app's Info and Documentation tabs are read from Home Assistant's own copy of the
    repository, which can be older than main. Pictures must point to a release tag (not main),
    and to a picture that still exists, so an older copy never shows a broken image."""
    import re as _re
    for name in ("README.md", "DOCS.md"):
        text = open(os.path.join(ROOT, "homeassistant-app", name), encoding="utf-8").read()
        urls = _re.findall(r"!\[[^\]]*\]\((\S+?)\)|<img[^>]*src=\"([^\"]+)\"", text)
        urls = [a or b for a, b in urls]
        assert urls, f"{name} has no pictures"
        for url in urls:
            m = _re.fullmatch(r"https://raw\.githubusercontent\.com/sevagjb/tilemark/v\d+\.\d+\.\d+/(docs/images/[\w.-]+)", url)
            assert m, f"{name}: picture not pinned to a release tag: {url}"
            assert os.path.exists(os.path.join(ROOT, m.group(1))), f"{name}: missing picture {m.group(1)}"
        assert not _re.search(r"\]\((?!https?://)[^)]+\)", text), f"{name}: relative links don't work in Home Assistant"


# ------------------------------------------------------------------- 2.4.0: encrypted backups
def _turn_on(c, pw="adminpass1"):
    r = c.post("/api/backups/encryption", json={"action": "on", "password": pw})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _restore(c, name, secret):
    date = re.search(r"\d{4}-\d{2}-\d{2}", name).group(0)
    return c.post("/api/backups/restore", json={"name": name, "confirm": date, "secret": secret})


def _newest(A):
    return A.all_backups()[0]["name"]


import re  # noqa: E402  (used by the helpers above)
import shutil  # noqa: E402
import time  # noqa: E402


def test_turning_on_deletes_plain_backups_and_shows_recovery_key(fresh):
    c = setup_admin(fresh)
    c.post("/api/links", json={"url": "https://a.example"})
    c.post("/api/backups")  # an unencrypted one from before
    assert [b["encrypted"] for b in fresh.all_backups()] == [False]
    assert c.post("/api/backups/encryption", json={"action": "on", "password": "wrong"}).status_code == 403
    r = _turn_on(c)
    assert re.fullmatch(r"([A-Z2-9]{5}-){4}[A-Z2-9]{5}", r["recovery"]) and r["removed"] == 1
    assert r["encryption"] == {"on": True, "access": True, "personal_key": True, "admins_without_access": 0}
    files = fresh.all_backups()
    assert [b["encrypted"] for b in files] == [True] and files[0]["name"].endswith(".tmk")
    raw = open(os.path.join(fresh.BACKUP_DIR, files[0]["name"]), "rb").read()
    assert raw.startswith(b"TILEMARK-FULL-1\n")
    for secret in (b"SQLite format 3", b"a.example", b"admin", r["recovery"].encode()):  # nothing readable inside
        assert secret not in raw
    assert c.post("/api/backups/encryption", json={"action": "on", "password": "adminpass1"}).status_code == 409


def test_encrypted_backup_restores_with_password_or_recovery_key(fresh):
    c = setup_admin(fresh)
    c.post("/api/links", json={"url": "https://a.example"})
    key = _turn_on(c)["recovery"]
    name = _newest(fresh)
    c.post("/api/links", json={"url": "https://after.example"})
    r = _restore(c, name, "")
    assert r.status_code == 400 and r.get_json()["need_secret"] is True
    assert _restore(c, name, "not-it").status_code == 400
    assert _restore(c, name, "adminpass1").status_code == 200  # today's password
    c = sign_in(fresh, "admin", "adminpass1")
    assert [l["url"] for l in c.get("/api/state").get_json()["links"]] == ["https://a.example"]
    c.post("/api/links", json={"url": "https://again.example"})
    assert _restore(c, name, key.lower().replace("-", " ")).status_code == 200  # recovery key, typed loosely
    c = sign_in(fresh, "admin", "adminpass1")
    assert len(c.get("/api/state").get_json()["links"]) == 1
    # the safety copy made before the restore is encrypted too
    assert all(b["encrypted"] for b in fresh.all_backups())


def test_encrypted_backup_opens_on_a_new_installation(fresh, tmp_path):
    c = setup_admin(fresh)
    c.post("/api/links", json={"url": "https://a.example"})
    key = _turn_on(c)["recovery"]
    src = os.path.join(fresh.BACKUP_DIR, _newest(fresh))
    other = tmp_path / "other"
    B = load_app(other)
    c2 = setup_admin(B, "someone", "otherpass1")  # a different installation, another admin and password
    os.makedirs(B.BACKUP_DIR, exist_ok=True)
    shutil.copy(src, B.BACKUP_DIR)
    name = os.path.basename(src)
    assert _restore(c2, name, "otherpass1").status_code == 400  # this admin's password is no use here
    assert _restore(c2, name, "adminpass1").status_code == 200  # the password the old admin had that day
    c3 = sign_in(B, "admin", "adminpass1")
    assert [l["url"] for l in c3.get("/api/state").get_json()["links"]] == ["https://a.example"]
    # and with the recovery key alone
    C = load_app(tmp_path / "third")
    c4 = setup_admin(C, "x", "thirdpass1")
    os.makedirs(C.BACKUP_DIR, exist_ok=True)
    shutil.copy(src, C.BACKUP_DIR)
    assert _restore(c4, name, key).status_code == 200


def test_tampered_encrypted_backup_is_refused(fresh):
    c = setup_admin(fresh)
    _turn_on(c)
    path = os.path.join(fresh.BACKUP_DIR, _newest(fresh))
    data = bytearray(open(path, "rb").read())
    data[-20] ^= 1
    open(path, "wb").write(bytes(data))
    r = _restore(c, os.path.basename(path), "adminpass1")
    assert r.status_code == 400 and "damaged" in r.get_json()["error"]


def test_own_password_change_keeps_access(fresh):
    c = setup_admin(fresh)
    _turn_on(c)
    old = "tilemark-2000-01-01.tmk"  # kept apart from today's, which "Make a backup now" replaces
    os.rename(os.path.join(fresh.BACKUP_DIR, _newest(fresh)), os.path.join(fresh.BACKUP_DIR, old))
    assert c.post("/api/account", json={"username": "admin", "password": "newpass123", "current_password": "adminpass1"}).status_code == 200
    assert c.get("/api/backups").get_json()["encryption"]["access"] is True
    c.post("/api/backups")
    assert _restore(c, old, "newpass123").status_code == 200  # the new password opens the old backup
    c = sign_in(fresh, "admin", "adminpass1")  # the restored accounts have the password of that day
    assert _restore(c, old, "adminpass1").status_code == 200


def test_reset_password_loses_access_until_another_admin_signs_in(fresh):
    c = setup_admin(fresh)
    add_user(c, "bea")
    bea_id = next(u["id"] for u in c.get("/api/users").get_json()["users"] if u["username"] == "bea")
    c.patch(f"/api/users/{bea_id}", json={"is_admin": True})
    _turn_on(c)
    bea = sign_in(fresh, "bea", "userpass11")
    assert bea.get("/api/backups").get_json()["encryption"]["access"] is True  # granted when it was turned on
    # an admin resets bea's password: her personal key is new, her access is gone ...
    c.patch(f"/api/users/{bea_id}", json={"password": "beanewpass1"})
    bea = sign_in(fresh, "bea", "beanewpass1")
    st = bea.get("/api/backups").get_json()["encryption"]
    assert st["access"] is False and st["admins_without_access"] == 1
    assert _restore(bea, _newest(fresh), "beanewpass1").status_code == 400
    # ... until an admin with access signs in
    sign_in(fresh, "admin", "adminpass1")
    assert bea.get("/api/backups").get_json()["encryption"]["access"] is True
    assert _restore(bea, _newest(fresh), "beanewpass1").status_code == 200


def test_new_admin_gets_access_and_former_admin_loses_it(fresh):
    c = setup_admin(fresh)
    _turn_on(c)
    add_user(c, "cas")
    cas_id = next(u["id"] for u in c.get("/api/users").get_json()["users"] if u["username"] == "cas")
    c.patch(f"/api/users/{cas_id}", json={"is_admin": True})
    cas = sign_in(fresh, "cas", "userpass11")
    assert cas.get("/api/backups").get_json()["encryption"]["access"] is False
    sign_in(fresh, "admin", "adminpass1")
    assert cas.get("/api/backups").get_json()["encryption"]["access"] is True
    c.patch(f"/api/users/{cas_id}", json={"is_admin": False})
    with fresh.db() as con:
        assert con.execute("SELECT COUNT(*) FROM bk_grants WHERE user_id=?", (cas_id,)).fetchone()[0] == 0


def test_reset_login_then_recovery_key_gives_access_again(fresh):
    c = setup_admin(fresh)
    key = _turn_on(c)["recovery"]
    _, pw = fresh.reset_login()
    c = sign_in(fresh, "admin", pw)
    assert c.get("/api/backups").get_json()["encryption"]["access"] is False
    assert c.post("/api/backups/encryption", json={"action": "unlock", "password": "WRONG-KEY"}).status_code == 403
    r = c.post("/api/backups/encryption", json={"action": "unlock", "password": key}).get_json()
    assert r["encryption"]["access"] is True
    assert _restore(c, _newest(fresh), pw).status_code == 200


def test_new_recovery_key_replaces_the_old_one(fresh):
    c = setup_admin(fresh)
    old = _turn_on(c)["recovery"]
    first = _newest(fresh)
    new = c.post("/api/backups/encryption", json={"action": "recovery", "password": "adminpass1"}).get_json()["recovery"]
    assert new != old
    c.post("/api/backups")  # replaces today's backup, now with the new recovery key in it
    name = _newest(fresh)
    assert name == first
    assert _restore(c, name, old).status_code == 400
    c = sign_in(fresh, "admin", "adminpass1")
    assert _restore(c, _newest(fresh), new).status_code == 200


def test_turning_off_keeps_encrypted_backups_readable(fresh):
    c = setup_admin(fresh)
    key = _turn_on(c)["recovery"]
    enc = _newest(fresh)
    os.rename(os.path.join(fresh.BACKUP_DIR, enc), os.path.join(fresh.BACKUP_DIR, "tilemark-2000-01-01.tmk"))
    assert c.post("/api/backups/encryption", json={"action": "off", "password": "x"}).status_code == 403
    assert c.post("/api/backups/encryption", json={"action": "off", "password": "adminpass1"}).get_json()["encryption"]["on"] is False
    c.post("/api/backups")
    assert any(b["name"].endswith(".zip") and not b["encrypted"] for b in fresh.all_backups())  # new ones plain again
    assert _restore(c, "tilemark-2000-01-01.tmk", key).status_code == 200


def test_encryption_is_off_by_default_also_in_the_ha_app(fresh, tmp_path):
    assert fresh.backup_encryption_on() is False
    A = load_app(tmp_path / "ha_app", ha_app=True)
    assert A.backup_encryption_on() is False


def test_personal_backup_sealed_with_login_password(two):
    A, admin, bob, *_ = two
    data = bob.post("/api/backup", json={}).get_data()
    assert data.startswith(b"TILEMARK-BACKUP-2\n") and b"SQLite format 3" not in data
    bob.post("/api/links", json={"url": "https://later.example"})
    assert bob.post("/api/restore", data={"file": (io.BytesIO(data), "b.tmk"), "password": "nope"}).status_code == 400
    r = bob.post("/api/restore", data={"file": (io.BytesIO(data), "b.tmk"), "password": "userpass11"})
    assert r.status_code == 200 and r.get_json()["links"] == 1
    # after changing the password, both the old one and the new one open it
    bob.post("/api/account", json={"username": "bob", "password": "bobnewpass1", "current_password": "userpass11"})
    for pw in ("bobnewpass1", "userpass11"):
        assert bob.post("/api/restore", data={"file": (io.BytesIO(data), "b.tmk"), "password": pw}).status_code == 200
    # another account can't open it with its own password
    assert admin.post("/api/restore", data={"file": (io.BytesIO(data), "b.tmk"), "password": "adminpass1"}).status_code == 400


def test_personal_key_made_once_for_older_accounts(two):
    A, admin, bob, *_ = two
    with A.db() as con:  # as if made before 2.4
        con.execute("UPDATE users SET uk_pub='', uk_priv='' WHERE username='bob'")
    r = bob.post("/api/backup", json={})
    assert r.status_code == 428 and r.get_json()["need_password"] is True
    assert bob.post("/api/backup", json={"login_password": "wrong"}).status_code == 428
    r = bob.post("/api/backup", json={"login_password": "userpass11"})
    assert r.status_code == 200 and r.get_data().startswith(b"TILEMARK-BACKUP-2\n")
    assert bob.get("/api/auth").get_json()["personal_key"] is True
    # signing in also makes it
    with A.db() as con:
        con.execute("UPDATE users SET uk_pub='', uk_priv='' WHERE username='bob'")
    sign_in(A, "bob", "userpass11")
    assert bob.get("/api/auth").get_json()["personal_key"] is True


def test_personal_backup_other_password_and_plain_still_possible(two):
    A, admin, bob, *_ = two
    other = bob.post("/api/backup", json={"password": "for-a-friend"}).get_data()
    assert other.startswith(b"TILEMARK-BACKUP-1\n")
    assert admin.post("/api/restore", data={"file": (io.BytesIO(other), "b.tmk"), "password": "for-a-friend"}).status_code == 200
    plain = bob.post("/api/backup", json={"plain": True}).get_data()
    assert plain.startswith(b"PK")


def test_app_account_without_password_gets_plain_backup_only_when_asked(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c = A.app.test_client()
    h = {"X-Remote-User-Id": "ha1", "X-Remote-User-Name": "sevag", "X-Remote-User-Display-Name": "Sevag"}
    c.environ_base["REMOTE_ADDR"] = "172.30.32.2"
    r = c.post("/api/backup", json={}, headers=h)
    assert r.status_code == 428 and r.get_json()["need_password"] is False
    assert c.post("/api/backup", json={"plain": True}, headers=h).get_data().startswith(b"PK")


# ------------------------------------------------------------------- 2.4.2
def test_version_comes_with_the_page_data(fresh):
    """The main page shows the version under the name, from /api/state (no Settings needed)."""
    c = setup_admin(fresh)
    assert c.get("/api/state").get_json()["version"] == fresh.APP_VERSION
    page = c.get("/").get_data(as_text=True)
    assert 'id="brandVer"' in page and 'id="helpBtn"' in page


# ------------------------------------------------------------------- 2.4.3
def test_phone_top_bar_has_a_search_toggle_and_one_import_export_menu(fresh):
    """On phones the top bar is two rows: icon buttons beside the name, search behind a
    magnifier, and Import and Export together in one menu that names both."""
    c = setup_admin(fresh)
    page = c.get("/").get_data(as_text=True)
    assert 'id="searchBtn"' in page and "showSearch" in page
    menu = page[page.index('id="ioMenu"'):]
    menu = menu[:menu.index("</span>")]
    assert 'data-go="importBtn">Import<' in menu and 'data-go="exportBtn">Export<' in menu
    assert 'id="importBtn">Import<' in page and 'id="exportBtn">Export<' in page  # computers keep both words
    assert all("Import and export" in tr for tr in _lang_files().values())


# ------------------------------------------------------------------- 2.4.5
def test_mqtt_backup_entities(fresh, broker):
    """Home Assistant also gets "Last backup" (a time) and "Backup encryption" (on/off)."""
    import time
    c = setup_admin(fresh)
    listener, got = _listen(broker)
    assert c.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker, "prefix": "homeassistant"}).status_code == 200
    bridge = fresh.mqtt
    bridge.cfg = None
    cfg = bridge.config()
    bridge.cfg = cfg
    bridge._connect(cfg)
    node = bridge.node()
    state = lambda: json.loads(got[f"tilemark/{node}/state"])
    assert _wait(lambda: f"tilemark/{node}/state" in got), got.keys()
    last = json.loads(got[f"homeassistant/sensor/{node}/last_backup/config"])
    assert last["unique_id"] == f"tilemark_{node}_last_backup" and last["device_class"] == "timestamp"
    enc = json.loads(got[f"homeassistant/binary_sensor/{node}/backup_encryption/config"])
    assert enc["unique_id"] == f"tilemark_{node}_backup_encryption" and (enc["payload_on"], enc["payload_off"]) == ("ON", "OFF")
    # no backup yet, encryption off
    assert state()["last_backup"] is None and state()["backup_encryption"] == "OFF"
    # a daily backup is announced right away, as a time Home Assistant understands
    assert c.post("/api/backups").status_code == 200
    assert _wait(lambda: state()["last_backup"] is not None)
    stamp = state()["last_backup"]
    assert len(stamp) == 20 and stamp.endswith("Z") and stamp[:4] == time.strftime("%Y", time.gmtime())
    # a safety copy made before a restore is not "the last backup"
    newest = max(b["made_at"] for b in fresh.all_backups() if b["kind"] == "daily")
    assert stamp == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(newest))
    # turning encryption on shows up with the next state
    assert c.post("/api/backups/encryption", json={"action": "on", "password": "adminpass1", "confirm": True}).status_code in (200, 201)
    bridge.publish_state()
    assert _wait(lambda: state()["backup_encryption"] == "ON")
    # turning MQTT off takes the new entities away too
    bridge._disconnect(remove=True)
    assert _wait(lambda: got.get(f"homeassistant/sensor/{node}/last_backup/config") == ""
                 and got.get(f"homeassistant/binary_sensor/{node}/backup_encryption/config") == "")
    listener.loop_stop()


# ------------------------------------------------------------------- 2.6.0
def _i18n_data(r):
    body = r.get_data(as_text=True)
    assert body.startswith("self.TM_I18N_DATA = ")
    return json.loads(body[len("self.TM_I18N_DATA = "):body.index(";\n")])


def test_one_file_per_language():
    """Every language in languages.json has its own file, and every file is listed."""
    d = os.path.join(ROOT, "pages", "lang")
    codes = [l["code"] for l in json.load(open(os.path.join(d, "languages.json"), encoding="utf-8"))]
    assert codes[0] == "en" and len(set(codes)) == len(codes)
    assert sorted(f[:-5] for f in os.listdir(d) if f.endswith(".json") and f != "languages.json") == sorted(codes[1:])


def test_i18n_sends_only_the_chosen_language(fresh):
    c = fresh.app.test_client()
    d = _i18n_data(c.get("/i18n.js", headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.5"}))
    assert d["lang"] == "de" and d["pref"] == "" and d["dict"]["Settings"] == "Einstellungen"
    assert [l["code"] for l in d["languages"]] == ["en", "nl", "de", "fr", "es", "ar"]
    d = _i18n_data(c.get("/i18n.js", headers={"Accept-Language": "it-IT,it;q=0.9"}))
    assert d["lang"] == "en" and d["dict"] == {}  # a language TileMark doesn't have: English
    c.set_cookie("tm_lang", "ar")  # chosen on the sign-in page
    d = _i18n_data(c.get("/i18n.js", headers={"Accept-Language": "de"}))
    assert d["lang"] == "ar" and d["pref"] == "ar" and d["from"] == "cookie"
    c.set_cookie("tm_lang", "xx")  # unknown: follow the browser
    assert _i18n_data(c.get("/i18n.js", headers={"Accept-Language": "nl"}))["lang"] == "nl"


def test_i18n_follows_the_account(fresh):
    admin = setup_admin(fresh)
    admin.set_cookie("tm_lang", "de")
    assert _i18n_data(admin.get("/i18n.js"))["lang"] == "de"  # account has no choice yet: the cookie
    admin.put("/api/prefs", json={"lang": "nl"})
    d = _i18n_data(admin.get("/i18n.js", headers={"Accept-Language": "ar"}))
    assert d["lang"] == "nl" and d["pref"] == "nl" and d["from"] == "account"
    admin.put("/api/prefs", json={"lang": ""})  # follow the browser, whatever the cookie says
    d = _i18n_data(admin.get("/i18n.js", headers={"Accept-Language": "ar"}))
    assert d["lang"] == "ar" and d["pref"] == "" and d["from"] == "account"


def test_arabic_has_all_plural_forms():
    ar = _lang_files()["ar"]
    for k in ("{n} link", "{n} links", "{n} minutes ago", "Too many attempts. Try again in {n} seconds."):
        assert set(ar[k]) == {"zero", "one", "two", "few", "many", "other"}, k
    assert ar["{n} link"] == ar["{n} links"]  # the code picks either key; Arabic chooses by the number


# ------------------------------------------------------------ 2.6.1 security
def _backup_zip(tmp_path, urls):
    """A plain personal backup file, as anyone could make it by hand."""
    snap = os.path.join(tmp_path, "made-by-hand.db")
    con = sqlite3.connect(snap)
    con.execute("CREATE TABLE groups (id INTEGER, name TEXT, color TEXT, position INTEGER)")
    con.execute("CREATE TABLE links (id INTEGER, url TEXT, title TEXT, created_at INTEGER, status TEXT)")
    con.executemany("INSERT INTO links VALUES (?, ?, 'Nice article', 1, 'ok')", list(enumerate(urls, 1)))
    con.commit()
    con.close()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(snap, "tilemark.db")
    return buf.getvalue()


def test_restore_refuses_non_web_addresses(two, tmp_path):
    A, admin, bob, *_ = two
    data = _backup_zip(tmp_path, ["javascript:alert(document.domain)", "JavaScript://%0aalert(1)",
                                  "data:text/html,<script>alert(1)</script>", "http://192.168.1.10:8080",
                                  "nas.local:5000", "https://example.org/page"])
    r = bob.post("/api/restore", data={"file": (io.BytesIO(data), "links.zip")})
    assert r.status_code == 200 and r.get_json()["links"] == 3 and r.get_json()["skipped"] == 3
    urls = {l["url"] for l in bob.get("/api/state").get_json()["links"]}
    assert urls == {"http://192.168.1.10:8080", "http://nas.local:5000", "https://example.org/page"}  # home-lab links stay
    with A.db() as c:
        assert {r[0] for r in c.execute("SELECT ukey FROM links WHERE user_id=2")} == \
            {"192.168.1.10:8080", "nas.local:5000", "example.org/page"}


def test_pages_open_only_web_addresses():
    page = open(os.path.join(ROOT, "pages", "index.html"), encoding="utf-8").read()
    assert 'href: isWeb(l.url) ? l.url : "#"' in page
    assert "if (!isWeb(url)) return true;" in page
    assert "if (!isWeb(l.url)) { e.preventDefault(); return; }" in page


def test_backups_hold_no_secrets(fresh, tmp_path):
    A = fresh
    admin = setup_admin(A)
    admin.post("/api/mqtt", json={"password": "broker-secret-pw"})
    admin.post("/api/totp/setup")  # a half-finished two-factor setup
    key = A.get_setting("secret_key")
    path = A.daily_backup()
    raw = open(path, "rb").read()
    with zipfile.ZipFile(path) as z:
        db_bytes = z.read("tilemark.db")
    assert key.encode() not in db_bytes and b"broker-secret-pw" not in db_bytes  # not even in free space
    out = os.path.join(tmp_path, "b.db")
    open(out, "wb").write(db_bytes)
    con = sqlite3.connect(out)
    keys = {r[0] for r in con.execute("SELECT key FROM settings")}
    assert not keys & {"secret_key", "mqtt_pass", "setup_code"}
    assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM user_settings WHERE key='totp_pending'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    con.close()
    assert raw  # and the live installation keeps all of it
    assert A.get_setting("secret_key") == key and A.get_setting("mqtt_pass") == "broker-secret-pw"
    assert admin.get("/api/state").status_code == 200


def test_database_copy_gives_no_usable_cookie(fresh):
    """Even with the cookie key, the rows in "sessions" can't be turned into a cookie."""
    A = fresh
    admin = setup_admin(A)
    with A.db() as c:
        s = c.execute("SELECT s.id, s.user_id, u.ver FROM sessions s JOIN users u ON u.id = s.user_id").fetchone()
    assert len(s["id"]) == 64  # a hash, not the id the browser holds
    forged = A.app.session_interface.get_signing_serializer(A.app).dumps({"uid": s["user_id"], "sid": s["id"], "ver": s["ver"]})
    attacker = A.app.test_client()
    attacker.set_cookie("tilemark", forged)
    assert attacker.get("/api/state").status_code == 401
    assert admin.get("/api/state").status_code == 200
    # the device list still works: this device is marked, and another one can be signed out
    other = sign_in(A, "admin", "adminpass1")
    rows = admin.get("/api/sessions").get_json()["sessions"]
    assert len(rows) == 2 and sum(r["current"] for r in rows) == 1
    gone = next(r["id"] for r in rows if not r["current"])
    assert admin.delete(f"/api/sessions/{gone}").status_code == 200
    assert other.get("/api/state").status_code == 401 and admin.get("/api/state").status_code == 200
    assert admin.post("/api/logout").status_code == 200 and admin.get("/api/state").status_code == 401


def test_upgrade_gives_a_new_cookie_key_once(tmp_path):
    A = load_app(tmp_path)
    setup_admin(A)
    with A.db() as c:  # as an installation before 2.6.1 left it
        c.execute("DELETE FROM settings WHERE key='cookie_key_v2'")
        c.execute("UPDATE settings SET value='old-key' WHERE key='secret_key'")
    A = load_app(tmp_path)
    key = A.get_setting("secret_key")
    assert key != "old-key" and A.get_setting("cookie_key_v2") == "1"
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0  # everyone signs in once more
    A = load_app(tmp_path)
    assert A.get_setting("secret_key") == key  # only once
    sign_in(A, "admin", "adminpass1")


def test_full_restore_keeps_this_installations_key_and_mqtt_password(fresh):
    A = fresh
    admin = setup_admin(A)
    admin.post("/api/mqtt", json={"password": "broker-secret-pw"})
    name = os.path.basename(A.daily_backup())
    key = A.get_setting("secret_key")
    r = admin.post("/api/backups/restore", json={"name": name, "confirm": name[9:19]})
    assert r.status_code == 200, r.get_json()
    assert A.get_setting("secret_key") == key and A.get_setting("mqtt_pass") == "broker-secret-pw"
    assert A.get_setting("cookie_key_v2") == "1"
    sign_in(A, "admin", "adminpass1")


@pytest.mark.parametrize("headers, refused", [
    ({"Sec-Fetch-Site": "cross-site"}, True),
    ({"Sec-Fetch-Site": "same-site"}, True),  # another app on the same machine or domain
    ({"Sec-Fetch-Site": "same-origin"}, False),
    ({"Sec-Fetch-Site": "none"}, False),
    ({"Origin": "http://localhost:9000"}, True),  # an older browser: Origin must match
    ({"Origin": "null"}, True),
    ({"Origin": "http://localhost"}, False),
    ({"Origin": "https://links.example.org", "X-Forwarded-Host": "links.example.org"}, False),  # behind a proxy
    ({}, False),  # no browser (curl, a Shortcut)
])
def test_requests_from_other_sites_are_refused(fresh, headers, refused):
    admin = setup_admin(fresh)
    r = admin.post("/api/groups", json={"name": "test"}, headers=headers)
    assert (r.status_code == 403) == refused, r.get_json()
    r = admin.post("/api/import", data={"text": "https://example.org"}, headers=headers)  # a plain form post
    assert (r.status_code == 403) == refused
    assert admin.get("/api/state", headers=headers).status_code == 200  # reading is always fine


def test_sign_in_from_another_site_is_refused(fresh):
    setup_admin(fresh)
    c = fresh.app.test_client()
    r = c.post("/api/login", json={"username": "admin", "password": "adminpass1"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert c.get("/api/state").status_code == 401


def test_api_key_works_without_browser_headers(two):
    A, admin, bob, *_ = two
    key = bob.post("/api/apikeys", json={"name": "Shortcut"}).get_json()["key"]
    r = A.app.test_client().post("/api/links", data=json.dumps({"url": "https://shortcut.example"}),
                                 headers={"Authorization": "Bearer " + key})  # no content type, no Origin
    assert r.status_code == 201


EXT = {"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop", "Sec-Fetch-Site": "cross-site"}


def test_browser_extension_can_use_the_api_key(two):
    """2.10: the browser extension calls from its own origin; a valid key is enough."""
    A, admin, bob, ga, gb, *_ = two
    key = bob.post("/api/apikeys", json={"name": "Shortcut"}).get_json()["key"]
    ext = A.app.test_client()
    h = dict(EXT, Authorization="Bearer " + key)
    groups = ext.get("/api/groups", headers=h)
    assert groups.status_code == 200 and [g["name"] for g in groups.get_json()["groups"]] == ["Shared name"]
    r = ext.post("/api/links", json={"url": "https://from-extension.example", "group_id": gb, "note": "n"}, headers=h)
    assert r.status_code == 201, r.get_json()
    dup = ext.post("/api/links", json={"url": "https://from-extension.example"}, headers=h)
    assert dup.status_code == 409 and dup.get_json()["existing"]["group"] == "Shared name"
    assert ext.get("/api/state", headers=h).status_code == 401  # still only the two key endpoints


def test_key_request_never_falls_back_to_the_cookie(two):
    """A signed-in browser sending a wrong key from another site gets nothing: the key is
    the only thing that counts, so the cookie can't be ridden along."""
    A, admin, *_ = two
    r = admin.post("/api/links", json={"url": "https://csrf.example"}, headers=dict(EXT, Authorization="Bearer wrong"))
    assert r.status_code == 401
    r = admin.post("/api/links", json={"url": "https://csrf.example"}, headers=EXT)  # no key: cross-site check as before
    assert r.status_code == 403
    r = admin.post("/api/groups", json={"name": "x"}, headers=dict(EXT, Authorization="Bearer wrong"))
    assert r.status_code == 403  # other endpoints ignore a key and stay protected


def _wrong(A, n, peer, name="admin", xff=None):
    for i in range(n):
        h = {"X-Forwarded-For": xff.format(i)} if xff else {}
        A.app.test_client().post("/api/login", json={"username": name, "password": "wrong"}, headers=h,
                                 environ_base={"REMOTE_ADDR": peer.format(i)})


def test_proxy_lockout_spares_your_own_devices(fresh):
    A = fresh
    setup_admin(A)
    owner = sign_in(A, "admin", "adminpass1")  # has signed in on this browser before
    owner.post("/api/logout")
    proxy = {"REMOTE_ADDR": "10.0.0.1"}
    _wrong(A, 20, "10.0.0.1", xff="203.0.113.{}")  # strangers through the reverse proxy
    r = owner.post("/api/login", json={"username": "admin", "password": "adminpass1"},
                   headers={"X-Forwarded-For": "198.51.100.7"}, environ_base=proxy)
    assert r.status_code == 200, r.get_json()
    new_device = A.app.test_client()
    r = new_device.post("/api/login", json={"username": "admin", "password": "adminpass1"},
                        headers={"X-Forwarded-For": "198.51.100.8"}, environ_base=proxy)
    assert r.status_code == 429  # a browser that never signed in still waits


def test_account_limit_across_addresses(fresh):
    A = fresh
    setup_admin(A)
    owner = sign_in(A, "admin", "adminpass1")
    owner.post("/api/logout")
    _wrong(A, 10, "198.51.100.{}")  # ten different addresses, one account
    r = A.app.test_client().post("/api/login", json={"username": "admin", "password": "adminpass1"},
                                 environ_base={"REMOTE_ADDR": "198.51.100.99"})
    assert r.status_code == 429
    assert owner.post("/api/login", json={"username": "admin", "password": "adminpass1"},
                      environ_base={"REMOTE_ADDR": "198.51.100.98"}).status_code == 200
    # another account is not affected, and an unknown name counts like a real one
    assert A.app.test_client().post("/api/login", json={"username": "nobody", "password": "x"},
                                    environ_base={"REMOTE_ADDR": "198.51.100.97"}).status_code == 401


def test_two_factor_guesses_count_per_account(fresh):
    A = fresh
    admin = setup_admin(A)
    secret, _ = _enable_totp(A, admin)
    with A.db() as con:
        con.execute("UPDATE users SET totp_last = totp_last - 5")
    for i in range(10):  # each guess from its own address, after the (known) password
        c = A.app.test_client()
        env = {"REMOTE_ADDR": f"198.51.100.{i}"}
        assert c.post("/api/login", json={"username": "admin", "password": "adminpass1"}, environ_base=env).get_json() == {"totp": True}
        wrong = "000000" if _totp_now(A, secret) != "000000" else "111111"
        assert c.post("/api/login/totp", json={"code": wrong}, environ_base=env).status_code == 401
    c = A.app.test_client()  # the account now waits, already at the password step
    r = c.post("/api/login", json={"username": "admin", "password": "adminpass1"}, environ_base={"REMOTE_ADDR": "198.51.100.50"})
    assert r.status_code == 429
    # with a guess pending when the limit is reached, the code step waits too
    with A._fails_lock:
        A._acct_fails.clear()
    c = A.app.test_client()
    env = {"REMOTE_ADDR": "198.51.100.60"}
    assert c.post("/api/login", json={"username": "admin", "password": "adminpass1"}, environ_base=env).get_json() == {"totp": True}
    _wrong(A, 10, "198.51.100.7{}")
    assert c.post("/api/login/totp", json={"code": _totp_now(A, secret)}, environ_base=env).status_code == 429


# ------------------------------------------------------------------- 2.7.0 passkeys
class SoftAuthenticator:
    """A passkey device in software: real keys, real signatures, like a phone would send."""

    def __init__(self, rp_id="links.example.org"):
        from cryptography.hazmat.primitives.asymmetric import ec
        self.rp_id, self.key, self.cred_id, self.count, self.handle = rp_id, ec.generate_private_key(ec.SECP256R1()), os.urandom(16), 0, None

    @staticmethod
    def b64(b):
        import base64
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    @staticmethod
    def unb64(s):
        import base64
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    def _client_data(self, kind, challenge, origin):
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def _auth_data(self, flags, rp_id=None):
        import hashlib, struct
        return hashlib.sha256((rp_id or self.rp_id).encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)

    def create(self, opts, origin):
        import cbor2, struct
        assert opts["rp"]["id"] == self.rp_id and opts["authenticatorSelection"]["residentKey"] == "required"
        self.handle = opts["user"]["id"]
        nums = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        auth = self._auth_data(0x01 | 0x04 | 0x40) + b"\0" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + cose
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        cid = self.b64(self.cred_id)
        return {"id": cid, "rawId": cid, "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": self.b64(self._client_data("webauthn.create", opts["challenge"], origin)),
                             "attestationObject": self.b64(att), "transports": ["internal"]}}

    def get(self, opts, origin, rp_id=None, flags=0x05, tamper=False):
        import hashlib
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        if not getattr(self, "synced", False):  # synced passkeys (iCloud, Google) always send counter 0
            self.count += 1
        auth, cd = self._auth_data(flags, rp_id), self._client_data("webauthn.get", opts["challenge"], origin)
        sig = self.key.sign(auth + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        if tamper:
            sig = sig[:-1] + bytes([sig[-1] ^ 1])
        cid = self.b64(self.cred_id)
        return {"id": cid, "rawId": cid, "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": self.b64(cd), "authenticatorData": self.b64(auth),
                             "signature": self.b64(sig), "userHandle": self.handle}}


ORIGIN = "https://links.example.org"


def _from(origin=ORIGIN):
    return {"Origin": origin, "Sec-Fetch-Site": "same-origin"}


def add_passkey(c, dev, pw="adminpass1", origin=ORIGIN, name="Phone"):
    r = c.post("/api/passkeys/options", json={"current_password": pw}, headers=_from(origin))
    assert r.status_code == 200, r.get_json()
    r = c.post("/api/passkeys", json={"credential": dev.create(r.get_json(), origin), "name": name}, headers=_from(origin))
    assert r.status_code == 201, r.get_json()


def passkey_sign_in(A, dev, origin=ORIGIN, client=None, peer="127.0.0.1", **kw):
    c = client or A.app.test_client()
    env = {"REMOTE_ADDR": peer}
    opts = c.post("/api/login/passkey/options", headers=_from(origin), environ_base=env)
    assert opts.status_code == 200, opts.get_json()
    assert opts.get_json()["userVerification"] == "required" and not opts.get_json().get("allowCredentials")
    return c, c.post("/api/login/passkey", json={"credential": dev.get(opts.get_json(), origin, **kw), "remember": True},
                     headers=_from(origin), environ_base=env)


def test_passkey_add_and_sign_in(fresh):
    A = fresh
    admin = setup_admin(A)
    dev = SoftAuthenticator()
    assert admin.post("/api/passkeys/options", json={"current_password": "wrong"}, headers=_from()).status_code == 403
    add_passkey(admin, dev)
    keys = admin.get("/api/passkeys").get_json()["passkeys"]
    assert [(k["name"], k["rp_id"], k["last_used"]) for k in keys] == [("Phone", "links.example.org", 0)]
    assert admin.get("/api/auth").get_json()["passkeys"] == 1
    with A.db() as c:
        handle = c.execute("SELECT pk_handle FROM users").fetchone()[0]
    assert handle and dev.handle == handle and "admin" not in handle  # a random id, not the username
    c, r = passkey_sign_in(A, dev)
    assert r.status_code == 200, r.get_json()
    assert c.get("/api/state").get_json()["me"]["username"] == "admin"
    assert A.app.test_client().get("/api/state").status_code == 401
    k = admin.get("/api/passkeys").get_json()["passkeys"][0]
    assert k["last_used"] > 0
    with A.db() as con:
        assert con.execute("SELECT sign_count FROM passkeys").fetchone()[0] == 1
    # the same answer again (a replay) is refused: its challenge was used once
    opts = c.post("/api/login/passkey/options", headers=_from()).get_json()
    answer = dev.get(opts, ORIGIN)
    assert c.post("/api/login/passkey", json={"credential": answer}, headers=_from()).status_code == 200
    assert c.post("/api/login/passkey", json={"credential": answer}, headers=_from()).status_code == 400
    # an old copy of the session cookie can't bring a used challenge back (with a synced
    # passkey, whose counter stays 0, nothing else would catch that)
    dev.synced = True
    with A.db() as con:
        con.execute("UPDATE passkeys SET sign_count=0")
    dev.count = 0
    opts = c.post("/api/login/passkey/options", headers=_from()).get_json()
    cookie = A.app.session_interface.get_cookie_name(A.app)
    old_cookie = c.get_cookie(cookie).value
    answer = dev.get(opts, ORIGIN)
    assert c.post("/api/login/passkey", json={"credential": answer}, headers=_from()).status_code == 200
    c.set_cookie(cookie, old_cookie)
    assert c.post("/api/login/passkey", json={"credential": answer}, headers=_from()).status_code == 400
    # rename, then remove: it can't sign in any more
    assert admin.patch(f"/api/passkeys/{k['id']}", json={"name": "  iPhone  "}).status_code == 200
    assert admin.get("/api/passkeys").get_json()["passkeys"][0]["name"] == "iPhone"
    assert admin.delete(f"/api/passkeys/{k['id']}").status_code == 200
    _, r = passkey_sign_in(A, dev)
    assert r.status_code == 401


def test_passkey_skips_two_factor_code(fresh):
    A = fresh
    admin = setup_admin(A)
    _enable_totp(A, admin)
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    c, r = passkey_sign_in(A, dev)
    assert r.get_json() == {"ok": True}  # no {"totp": true}: the device's own unlock is the second factor
    assert c.get("/api/state").status_code == 200


def test_passkey_needs_user_verification_and_a_good_signature(fresh):
    A = fresh
    admin = setup_admin(A)
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    assert passkey_sign_in(A, dev, flags=0x01)[1].status_code == 401  # touched, but not unlocked (no face/PIN)
    assert passkey_sign_in(A, dev, tamper=True)[1].status_code == 401
    assert passkey_sign_in(A, dev, rp_id="evil.example.org")[1].status_code == 401
    assert passkey_sign_in(A, dev)[1].status_code == 200


def test_passkey_belongs_to_its_address(fresh):
    A = fresh
    admin = setup_admin(A)
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    # a phishing copy elsewhere gets nothing it can use: the signed origin and RP ID don't match
    _, r = passkey_sign_in(A, dev, origin="https://links-example.org.evil.example")
    assert r.status_code == 401


@pytest.mark.parametrize("origin, ok", [
    ("https://links.example.org", True),
    ("https://links.example.org:8443", True),
    ("http://localhost:8080", True),
    ("http://links.example.org", False),  # plain http
    ("http://192.168.1.10:8080", False),  # an IP address
    ("https://192.168.1.10", False),
    ("https://[fd00::1]", False),
    ("", False),
])
def test_passkeys_only_on_https_with_a_name(fresh, origin, ok):
    A = fresh
    admin = setup_admin(A)
    h = {"Origin": origin, "Sec-Fetch-Site": "same-origin"} if origin else {}
    r = admin.post("/api/passkeys/options", json={"current_password": "adminpass1"}, headers=h)
    assert (r.status_code == 200) == ok, r.get_json()
    assert (A.app.test_client().post("/api/login/passkey/options", headers=h).status_code == 200) == ok
    if ok:
        dev = SoftAuthenticator(rp_id=urlsplit_host(origin))
        add_passkey(admin, dev, origin=origin, name="x")
        assert passkey_sign_in(A, dev, origin=origin)[1].status_code == 200


def urlsplit_host(origin):
    from urllib.parse import urlsplit
    return urlsplit(origin).hostname


def test_passkeys_not_in_home_assistant_sidebar(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c = A.app.test_client()
    h = {"X-Remote-User-Id": "abc", "X-Remote-User-Name": "Sevag", **_from()}
    env = {"REMOTE_ADDR": A.HA_PROXY}
    r = c.post("/api/passkeys/options", json={}, headers=h, environ_base=env)
    assert r.status_code == 400


def test_passkeys_are_private(two):
    A, admin, bob, *_ = two
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    kid = admin.get("/api/passkeys").get_json()["passkeys"][0]["id"]
    assert bob.get("/api/passkeys").get_json()["passkeys"] == []
    assert bob.patch(f"/api/passkeys/{kid}", json={"name": "x"}).status_code == 404
    assert bob.delete(f"/api/passkeys/{kid}").status_code == 404
    # bob can't finish adding a passkey that admin's browser started
    opts = admin.post("/api/passkeys/options", json={"current_password": "adminpass1"}, headers=_from()).get_json()
    r = bob.post("/api/passkeys", json={"credential": SoftAuthenticator().create(opts, ORIGIN)}, headers=_from())
    assert r.status_code == 400
    # removing the account removes its passkeys
    uid = next(u["id"] for u in admin.get("/api/users").get_json()["users"] if u["username"] == "bob")
    bdev = SoftAuthenticator()
    add_passkey(bob, bdev, pw="userpass11")
    assert admin.delete(f"/api/users/{uid}").status_code == 200
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM passkeys WHERE user_id=?", (uid,)).fetchone()[0] == 0
    assert passkey_sign_in(A, bdev)[1].status_code == 401


def test_passkey_guesses_count_per_account(fresh):
    A = fresh
    admin = setup_admin(A)
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    own = sign_in(A, "admin", "adminpass1")  # a browser that has signed in before
    own.post("/api/logout")
    for i in range(10):  # each from its own address
        _, r = passkey_sign_in(A, dev, tamper=True, peer=f"198.51.100.{i}")
        assert r.status_code == 401
    _, r = passkey_sign_in(A, dev, peer="198.51.100.99")
    assert r.status_code == 429
    assert passkey_sign_in(A, dev, client=own, peer="198.51.100.98")[1].status_code == 200  # never locked out


def test_passkeys_survive_a_full_backup_restore(fresh):
    A = fresh
    admin = setup_admin(A)
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    name = os.path.basename(A.daily_backup())
    assert admin.post("/api/backups/restore", json={"name": name, "confirm": name[9:19]}).status_code == 200
    assert passkey_sign_in(A, dev)[1].status_code == 200


# ------------------------------------------------------------- 2.7.0 delete all my links
def test_delete_all_my_links(two):
    A, admin, bob, ga, gb, la, lb = two
    dev = SoftAuthenticator()
    add_passkey(bob, dev, pw="userpass11")
    bob.put("/api/prefs", json={"theme": "dark", "defgroup": gb, "sorts": {str(gb): "name"}})
    assert bob.post("/api/account/clear", json={"current_password": "wrong"}).status_code == 403
    r = bob.post("/api/account/clear", json={"current_password": "userpass11"})
    assert r.get_json() == {"ok": True, "links": 1, "groups": 1}
    s = bob.get("/api/state").get_json()
    assert s["links"] == [] and s["groups"] == []
    assert s["prefs"].get("theme") == "dark" and "defgroup" not in s["prefs"] and "sorts" not in s["prefs"]
    assert not os.path.exists(os.path.join(A.THUMB_DIR, f"{lb}-b.webp"))
    assert len(admin.get("/api/state").get_json()["links"]) == 1  # other people's links stay
    assert os.path.exists(os.path.join(A.THUMB_DIR, f"{la}-a.webp"))
    assert passkey_sign_in(A, dev)[1].status_code == 200  # the account and its passkeys stay


def test_delete_all_my_links_in_ha_sidebar(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c = A.app.test_client()
    h = {"X-Remote-User-Id": "abc", "X-Remote-User-Name": "Sevag"}
    env = {"REMOTE_ADDR": A.HA_PROXY}
    assert c.post("/api/links", json={"url": "https://example.org"}, headers=h, environ_base=env).status_code == 201
    assert c.post("/api/account/clear", json={}, headers=h, environ_base=env).get_json()["links"] == 1


# ------------------------------------------------------------- 2.7.0 reset TileMark
def _reset(c, **kw):
    return c.post("/api/reset", json={"confirm": "RESET", "password": "adminpass1", **kw})


def test_reset_needs_admin_confirmation_and_password(two):
    A, admin, bob, *_ = two
    assert _reset(bob, password="userpass11").status_code == 403  # admins only
    assert _reset(admin, confirm="reset").status_code == 400
    assert _reset(admin, password="wrong").status_code == 403
    assert len(admin.get("/api/state").get_json()["links"]) == 1  # nothing happened


def test_reset_needs_the_two_factor_code(fresh):
    A = fresh
    admin = setup_admin(A)
    secret, recovery = _enable_totp(A, admin)
    assert _reset(admin).status_code == 403
    assert _reset(admin, code="000000" if _totp_now(A, secret) != "000000" else "111111").status_code == 403
    assert _reset(admin, code=recovery[0]).status_code == 200


def test_reset_makes_a_new_installation(two):
    A, admin, bob, ga, gb, la, lb = two
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    key = A.get_setting("secret_key")
    A.set_setting("mqtt_host", "broker.lan")
    r = _reset(admin)
    assert r.status_code == 200 and r.get_json()["safety"].startswith("tilemark-before-reset-")
    assert admin.get("/api/state").status_code == 401 and bob.get("/api/state").status_code == 401
    assert A.setup_needed() and A.get_setting("secret_key") != key and A.get_setting("setup_code")
    assert A.get_setting("mqtt_host") is None and A.get_setting("cookie_key_v2") == "1"
    with A.db() as c:
        for table in ("links", "groups", "users", "passkeys", "sessions", "user_settings", "bk_grants"):
            assert c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert os.listdir(A.THUMB_DIR) == []
    assert passkey_sign_in(A, dev)[1].status_code == 401
    # the first-start screen works again, and the copy brings everything back
    new = setup_admin(A, "newadmin", "newadmin123")
    backups = new.get("/api/backups").get_json()["backups"]
    copy = next(b for b in backups if b["kind"] == "reset")
    r = new.post("/api/backups/restore", json={"name": copy["name"], "confirm": copy["date"]})
    assert r.status_code == 200 and r.get_json()["users"] == 2
    old = sign_in(A, "admin", "adminpass1")
    assert len(old.get("/api/state").get_json()["links"]) == 1


def test_reset_can_delete_every_backup(fresh):
    A = fresh
    admin = setup_admin(A)
    A.daily_backup()
    assert A.all_backups()
    r = _reset(admin, delete_backups=True)
    assert r.status_code == 200 and r.get_json()["safety"] is None
    assert A.all_backups() == []


def test_reset_with_encrypted_backups_keeps_an_encrypted_copy(fresh):
    A = fresh
    admin = setup_admin(A)
    admin.post("/api/backups/encryption", json={"action": "on", "password": "adminpass1"})
    r = _reset(admin)
    copy = next(b for b in A.all_backups() if b["kind"] == "reset")
    assert copy["encrypted"] and copy["name"] == r.get_json()["safety"]
    new = setup_admin(A, "newadmin", "newadmin123")
    r = new.post("/api/backups/restore", json={"name": copy["name"], "confirm": copy["date"], "secret": "adminpass1"})
    assert r.status_code == 200, r.get_json()  # the old admin's password still opens it


def test_reset_in_home_assistant_sidebar(tmp_path):
    A = load_app(tmp_path, ha_app=True)
    c = A.app.test_client()
    h = {"X-Remote-User-Id": "abc", "X-Remote-User-Name": "Sevag"}
    env = {"REMOTE_ADDR": A.HA_PROXY}
    assert c.get("/api/auth", headers=h, environ_base=env).get_json()["is_admin"] is True
    assert c.post("/api/reset", json={"confirm": "RESET"}, headers=h, environ_base=env).status_code == 200
    with A.db() as con:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    # the next person who opens it from the sidebar becomes the admin of a new installation
    assert c.get("/api/auth", headers=h, environ_base=env).get_json()["is_admin"] is True


def test_reset_removes_the_home_assistant_device(fresh, broker):
    c = setup_admin(fresh)
    listener, got = _listen(broker)
    c.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    bridge = fresh.mqtt
    bridge.cfg = None
    bridge.step()
    node = bridge.node()
    assert _wait(lambda: f"homeassistant/sensor/{node}/links/config" in got)
    assert _reset(c).status_code == 200
    assert _wait(lambda: got.get(f"homeassistant/sensor/{node}/links/config") == "" and got.get(f"tilemark/{node}/state") == "")
    bridge.step()  # MQTT is off again (a Docker install starts with it off)
    assert bridge.status["state"] == "off"
    listener.loop_stop()


# ------------------------------------------------------------- 2.7.0 French and Spanish
def test_french_and_spanish_are_complete(fresh):
    files = _lang_files()
    assert set(files["fr"]) == set(files["nl"]) == set(files["es"])  # every text, nothing left for later
    for code in ("fr", "es"):
        assert all(v for v in files[code].values()), [k for k, v in files[code].items() if not v]
    c = fresh.app.test_client()
    d = _i18n_data(c.get("/i18n.js", headers={"Accept-Language": "fr-FR,fr;q=0.9"}))
    assert d["lang"] == "fr" and d["dict"]["Settings"] == "Paramètres"
    d = _i18n_data(c.get("/i18n.js", headers={"Accept-Language": "es-ES,es;q=0.9"}))
    assert d["lang"] == "es" and d["dict"]["Settings"] == "Ajustes"
    assert [l["code"] for l in d["languages"]][-1] == "ar"  # Arabic stays last


# ------------------------------------------------------------- 2.7.1 hardening
def test_security_headers_on_every_page(fresh):
    import base64 as _b64
    import hashlib as _h
    import re as _re
    c = fresh.app.test_client()
    for path in ("/login", "/save", "/healthz", "/api/auth"):
        r = c.get(path)
        csp = r.headers["Content-Security-Policy"]
        assert "frame-ancestors 'self'" in csp and "object-src 'none'" in csp and "base-uri 'self'" in csp
        assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]  # no inline scripts by default
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert r.headers["Referrer-Policy"] == "same-origin"
    # every page's own inline script is allowed by its hash, and nothing else inline is
    script_src = csp.split("script-src", 1)[1].split(";", 1)[0]
    for page in ("index.html", "login.html", "save.html"):
        html_ = open(os.path.join(ROOT, "pages", page), encoding="utf-8").read()
        assert not _re.search(r"\son[a-z]+=", html_), f"inline event handler in {page}: the CSP blocks it"
        bodies = _re.findall(r"<script>(.*?)</script>", html_, _re.S)
        assert bodies and len(_re.findall(r"<script\b", html_)) == len(bodies) + len(_re.findall(r'<script src="', html_))
        for body in bodies:
            digest = _b64.b64encode(_h.sha256(body.encode()).digest()).decode()
            assert f"'sha256-{digest}'" in script_src, page


def test_frame_ancestors_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME_ANCESTORS", "https://ha.example.com javascript:alert(1) http://192.168.1.5:8123")
    A = load_app(tmp_path)
    r = A.app.test_client().get("/login")
    assert r.headers["Content-Security-Policy"].endswith("frame-ancestors 'self' https://ha.example.com http://192.168.1.5:8123")
    assert "X-Frame-Options" not in r.headers  # it can't name other addresses, and would overrule the CSP in old browsers


def test_upload_limits(fresh):
    c = setup_admin(fresh)
    lid = c.post("/api/links", json={"url": "https://example.com/a"}).get_json()["id"]
    big = io.BytesIO(b"x" * (26 * 1024 * 1024))
    r = c.post(f"/api/links/{lid}/thumb", data={"file": (big, "big.png")})
    assert r.status_code == 413 and r.get_json()["error"] == "This file is too large (at most 25 MB)."
    assert fresh.UPLOAD_LIMITS == {"import_links": 100 * 1024 * 1024, "api_restore": 500 * 1024 * 1024,
                                   "restore_backup_file": 500 * 1024 * 1024}
    # an import may be larger than the normal limit
    text = ("https://example.com/b\n" + "#" * 1000 + "\n") * 30_000  # about 30 MB, one real link
    r = c.post("/api/import", data={"file": (io.BytesIO(text.encode()), "links.txt")})
    assert r.status_code == 200, r.get_json()
    # but only one large upload at a time
    with fresh._big_upload:
        r = c.post("/api/import", data={"file": (io.BytesIO(text.encode()), "links.txt")})
        assert r.status_code == 429
        small = c.post("/api/import", data={"text": "https://example.com/c"})
        assert small.status_code == 200  # small ones never wait
    nl = json.load(open(os.path.join(ROOT, "pages", "lang", "nl.json"), encoding="utf-8"))
    for key in ("This file is too large (at most {n} MB).", "Another large file is being handled. Try again in a moment."):
        assert nl.get(key), key


@pytest.mark.parametrize("fmt,ok", [("PNG", True), ("JPEG", True), ("WEBP", True), ("GIF", True),
                                    ("BMP", False), ("TIFF", False), ("PCX", False)])
def test_only_web_picture_formats(fresh, fmt, ok):
    from PIL import Image as _Image
    buf = io.BytesIO()
    _Image.new("RGB", (200, 150), "red").save(buf, fmt)
    assert bool(fresh._save_thumb(1, buf.getvalue(), "image")) is ok


@pytest.mark.parametrize("addr,private,ok", [
    ("64:ff9b::7f00:1", True, False),      # NAT64 form of 127.0.0.1
    ("64:ff9b::a9fe:a9fe", True, False),   # NAT64 form of the cloud metadata address
    ("64:ff9b::c0a8:10a", False, False),   # NAT64 form of 192.168.1.10
    ("64:ff9b::c0a8:10a", True, True),
    ("64:ff9b::808:808", False, True),     # an ordinary site on an IPv6-only network with NAT64
    ("2002:7f00:1::1", True, False),       # 6to4 form of 127.0.0.1
    ("2002:a9fe:a9fe::1", True, False),    # 6to4 form of 169.254.169.254
    ("2002:c0a8:10a::1", False, False),
    ("2002:808:808::1", False, True),
])
def test_nat64_and_6to4_judged_by_their_ipv4(fresh, addr, private, ok):
    assert fresh._addr_allowed(addr, private) is ok


def test_image_runs_as_normal_user():
    d = open(os.path.join(ROOT, "Dockerfile")).read()
    assert 'ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]' in d and "useradd --uid 1000" in d
    sh = open(os.path.join(ROOT, "docker-entrypoint.sh")).read()
    assert "exec setpriv" in sh and "--no-new-privs" in sh
    assert os.access(os.path.join(ROOT, "docker-entrypoint.sh"), os.X_OK)


def test_privacy_wording_is_honest():
    """The admin can't browse someone's links, but can set a new password for them, and the
    daily backups hold everyone's links. The texts must not promise more than that."""
    import subprocess
    files = subprocess.check_output(["git", "ls-files", "pages", "docs", "homeassistant-app/DOCS.md", "README.md"],
                                    cwd=ROOT, text=True).split()
    for f in files:
        if f.endswith((".html", ".md", ".json")):
            text = open(os.path.join(ROOT, f), encoding="utf-8").read()
            assert "the admin included" not in text and "can't see anyone else's links" not in text, f


# ------------------------------------------------------------- shared groups (2.9)
@pytest.fixture
def shared(two):
    """The `two` fixture, with admin's group ga shared with bob (view only), plus carol
    who has nothing shared with her."""
    A, admin, bob, ga, gb, la, lb = two
    add_user(admin, "carol")
    carol = sign_in(A, "carol", "userpass11")
    admin.patch(f"/api/links/{la}", json={"note": "admin's note"})
    r = admin.post(f"/api/groups/{ga}/shares", json={"username": "bob"})
    assert r.status_code == 201 and r.get_json()["username"] == "bob"
    return A, admin, bob, carol, ga, gb, la, lb


def _row(A, link_id):
    with A.db() as c:
        r = c.execute("SELECT * FROM links WHERE id=?", (link_id,)).fetchone()
        return dict(r) if r else None


def test_shared_group_is_visible_to_member(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    sb = bob.get("/api/state").get_json()
    assert [g["id"] for g in sb["groups"]] == [gb] and [l["id"] for l in sb["links"]] == [lb]  # own lists unchanged
    assert [(g["id"], g["owner"]) for g in sb["shared_groups"]] == [(ga, "admin")]
    [sl] = sb["shared_links"]
    assert sl["id"] == la and sl["shared"] == 1 and sl["note"] == "admin's note"
    assert "user_id" not in sl and "custom_thumb" not in sl and sl["pinned"] == 0
    assert bob.get(f"/thumbs/{la}-a.webp").status_code == 200  # the picture of a shared link
    sa = admin.get("/api/state").get_json()
    assert sa["groups"][0]["shares"] == 1 and sa["shared_groups"] == [] and sa["shared_links"] == []
    assert admin.get(f"/api/groups/{ga}/shares").get_json()["shares"][0]["username"] == "bob"


def test_stranger_sees_nothing_of_a_shared_group(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    sc = carol.get("/api/state").get_json()
    assert sc["shared_groups"] == [] and sc["shared_links"] == [] and sc["links"] == []
    assert carol.get(f"/thumbs/{la}-a.webp").status_code == 404
    assert carol.post(f"/api/shared/links/{la}/pin", json={"pinned": True}).status_code == 404
    assert carol.post("/api/links/copy", json={"ids": [la]}).status_code == 400
    assert carol.delete(f"/api/shared/{ga}").status_code == 404
    carol.post(f"/api/links/{la}/opened")
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM link_marks").fetchone()[0] == 0


def test_member_cannot_change_a_shared_group(shared):
    """Every way of changing a link or a group refuses someone the group is shared with."""
    A, admin, bob, carol, ga, gb, la, lb = shared
    before, group_before = _row(A, la), admin.get("/api/state").get_json()["groups"][0]
    assert bob.patch(f"/api/links/{la}", json={"title": "hacked", "note": "x", "pinned": True}).status_code == 404
    assert bob.patch(f"/api/links/{lb}", json={"group_id": ga}).status_code == 404  # can't move own links into it
    assert bob.post(f"/api/links/{la}/refresh").status_code == 404
    assert bob.delete(f"/api/links/{la}/thumb").status_code == 404
    assert bob.post(f"/api/links/{la}/thumb", data={"file": (io.BytesIO(b"x"), "a.png")}).status_code == 404
    bob.delete(f"/api/links/{la}")
    for body in ({"ids": [la], "delete": True}, {"ids": [la], "group_id": gb}, {"ids": [la], "refresh": True},
                 {"ids": [lb], "group_id": ga}):
        bob.post("/api/links/bulk", json=body)
    bob.post("/api/links/order", json={"ids": [la, lb]})
    assert bob.post("/api/duplicates/merge", json={"keep": lb, "remove": [la]}).status_code in (400, 404)
    assert bob.post("/api/duplicates/merge", json={"keep": la, "remove": [lb]}).status_code in (400, 404)
    assert bob.patch(f"/api/groups/{ga}", json={"name": "taken", "color": "#000000"}).status_code == 404
    assert bob.delete(f"/api/groups/{ga}?links=1").status_code == 404
    bob.post("/api/groups/order", json={"ids": [ga, gb]})
    r = bob.post("/api/links", json={"url": "https://sneak.example", "group_id": ga})
    assert r.status_code in (200, 201) and _row(A, r.get_json()["id"])["group_id"] is None  # saved ungrouped, as bob's
    bob.post("/api/import", data={"file": (io.BytesIO(b"https://sneak2.example"), "l.txt"), "group_id": str(ga)})
    assert bob.get(f"/api/groups/{ga}/shares").status_code == 404
    assert bob.post(f"/api/groups/{ga}/shares", json={"username": "carol"}).status_code == 404
    assert bob.delete(f"/api/groups/{ga}/shares/2").status_code == 404
    after = _row(A, la)
    assert after == before
    assert admin.get("/api/state").get_json()["groups"][0] == group_before
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM links WHERE group_id=?", (ga,)).fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM group_shares").fetchone()[0] == 1


def test_member_favourites_and_opened_are_personal(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    assert bob.post(f"/api/shared/links/{la}/pin", json={"pinned": True}).status_code == 200
    assert bob.post(f"/api/links/{la}/opened").status_code == 200
    sl = bob.get("/api/state").get_json()["shared_links"][0]
    assert sl["pinned"] == 1 and sl["opened_at"] > 0
    assert _row(A, la)["pinned"] == 0 and _row(A, la)["opened_at"] == 0  # the owner's link is untouched
    al = admin.get("/api/state").get_json()["links"][0]
    assert al["pinned"] == 0 and al["opened_at"] == 0
    assert bob.post(f"/api/shared/links/{lb}/pin", json={"pinned": True}).status_code == 404  # own links: the normal way
    bob.post(f"/api/shared/links/{la}/pin", json={"pinned": False})
    assert bob.get("/api/state").get_json()["shared_links"][0]["pinned"] == 0


def test_share_by_exact_username(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    assert admin.post(f"/api/groups/{ga}/shares", json={"username": "nobody"}).status_code == 404
    assert admin.post(f"/api/groups/{ga}/shares", json={"username": ""}).status_code == 400
    assert admin.post(f"/api/groups/{ga}/shares", json={"username": "admin"}).status_code == 400
    assert admin.post(f"/api/groups/{ga}/shares", json={"username": "BOB"}).status_code == 201  # again: no double
    assert admin.post(f"/api/groups/{ga}/shares", json={"username": "Carol"}).status_code == 201
    assert sorted(s["username"] for s in admin.get(f"/api/groups/{ga}/shares").get_json()["shares"]) == ["bob", "carol"]
    assert admin.post(f"/api/groups/{gb}/shares", json={"username": "carol"}).status_code == 404  # bob's group
    for i in range(10):  # guessing usernames is slowed down
        admin.post(f"/api/groups/{ga}/shares", json={"username": f"guess{i}"})
    assert admin.post(f"/api/groups/{ga}/shares", json={"username": "guess"}).status_code == 429
    assert sign_in(A, "admin", "adminpass1")  # signing in is not affected


def test_stop_sharing_and_leave(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    bob.post(f"/api/shared/links/{la}/pin", json={"pinned": True})
    bob_id = admin.get(f"/api/groups/{ga}/shares").get_json()["shares"][0]["id"]
    assert admin.delete(f"/api/groups/{ga}/shares/{bob_id}").status_code == 200
    sb = bob.get("/api/state").get_json()
    assert sb["shared_groups"] == [] and sb["shared_links"] == [] and [l["id"] for l in sb["links"]] == [lb]
    assert bob.get(f"/thumbs/{la}-a.webp").status_code == 404
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM link_marks").fetchone()[0] == 0  # bob's marks went with it
    admin.post(f"/api/groups/{ga}/shares", json={"username": "bob"})
    assert bob.delete(f"/api/shared/{ga}").status_code == 200
    assert bob.get("/api/state").get_json()["shared_groups"] == []
    assert bob.delete(f"/api/shared/{ga}").status_code == 404
    assert admin.get("/api/state").get_json()["groups"][0]["shares"] == 0


def test_copy_to_my_links(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    r = bob.post("/api/links/copy", json={"ids": [la], "group_id": gb}).get_json()
    assert r["copied"] == 0 and r["already"] == 1  # bob already has that page: said, not dropped silently
    new = admin.post("/api/links", json={"url": "https://only-admin.example", "group_id": ga, "note": "n"}).get_json()["id"]
    with A.db() as c:
        c.execute("UPDATE links SET thumb=?, thumb_kind='image', status='ok', title='Only admin' WHERE id=?", (f"{new}-x.webp", new))
    with open(os.path.join(A.THUMB_DIR, f"{new}-x.webp"), "wb") as f:
        f.write(b"pic2")
    assert bob.post("/api/links/copy", json={"ids": [new], "group_id": ga}).status_code == 404  # only into own groups
    r = bob.post("/api/links/copy", json={"ids": [new, la], "group_id": gb}).get_json()
    assert r["copied"] == 1 and r["already"] == 1
    mine = next(l for l in bob.get("/api/state").get_json()["links"] if l["url"] == "https://only-admin.example")
    assert mine["group_id"] == gb and mine["note"] == "n" and mine["title"] == "Only admin"
    assert mine["thumb"] and mine["thumb"] != f"{new}-x.webp" and bob.get("/thumbs/" + mine["thumb"]).status_code == 200
    admin.delete(f"/api/groups/{ga}?links=1")  # the owner deletes everything: bob's copy stays his
    sb = bob.get("/api/state").get_json()
    assert sb["shared_groups"] == [] and any(l["id"] == mine["id"] for l in sb["links"])
    assert bob.get("/thumbs/" + mine["thumb"]).status_code == 200
    assert carol.post("/api/links/copy", json={"ids": [mine["id"]]}).status_code == 400  # bob's own link: not carol's


def test_deleting_group_or_account_ends_sharing(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    admin.post(f"/api/groups/{ga}/shares", json={"username": "carol"})
    bob.post(f"/api/shared/links/{la}/pin", json={"pinned": True})
    bob_id = admin.get(f"/api/groups/{ga}/shares").get_json()["shares"][0]["id"]
    assert admin.delete(f"/api/users/{bob_id}").status_code == 200
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM group_shares").fetchone()[0] == 1  # only carol's is left
        assert c.execute("SELECT COUNT(*) FROM link_marks").fetchone()[0] == 0
    admin.delete(f"/api/groups/{ga}")  # links stay (ungrouped), the sharing ends
    assert carol.get("/api/state").get_json()["shared_links"] == []
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM group_shares").fetchone()[0] == 0


def test_delete_all_my_links_ends_own_shares_only(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    bob.post("/api/account/clear", json={"current_password": "userpass11"})
    assert bob.get("/api/state").get_json()["shared_groups"][0]["id"] == ga  # someone else's group is not bob's to delete
    admin.post("/api/account/clear", json={"current_password": "adminpass1"})
    assert bob.get("/api/state").get_json()["shared_groups"] == []


def test_personal_backup_holds_no_sharing(shared):
    """A member's backup and export hold only their own links; an owner's backup holds the
    shared group's links but not who it was shared with."""
    A, admin, bob, carol, ga, gb, la, lb = shared
    plain = bob.post("/api/backup", json={"plain": True}).get_data()
    db_bytes = zipfile.ZipFile(io.BytesIO(plain)).read("tilemark.db")
    p = os.path.join(A.DATA_DIR, "check.db")
    open(p, "wb").write(db_bytes)
    con = sqlite3.connect(p)
    assert [r[0] for r in con.execute("SELECT id FROM links")] == [lb]
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "group_shares" not in tables and "link_marks" not in tables
    con.close()
    exp = bob.get("/api/export?format=json").get_data(as_text=True)
    assert "admin's note" not in exp and len(json.loads(exp)["links"]) == 1  # only bob's own link
    assert "admin's note" not in bob.get("/api/export").get_data(as_text=True)
    plain = admin.post("/api/backup", json={"plain": True}).get_data()
    open(p, "wb").write(zipfile.ZipFile(io.BytesIO(plain)).read("tilemark.db"))
    con = sqlite3.connect(p)
    assert [r[0] for r in con.execute("SELECT name FROM groups")] == ["Shared name"]
    assert "group_shares" not in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()


def test_owner_restore_keeps_sharing_by_group_name(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    data = admin.post("/api/backup", json={"plain": True}).get_data()
    tmp = admin.post("/api/groups", json={"name": "Later"}).get_json()["id"]
    admin.post(f"/api/groups/{tmp}/shares", json={"username": "carol"})
    r = admin.post("/api/restore", data={"file": (io.BytesIO(data), "b.zip")})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["shares_kept"] == ["Shared name"] and r.get_json()["shares_ended"] == ["Later"]
    [g] = bob.get("/api/state").get_json()["shared_groups"]
    assert g["name"] == "Shared name" and g["id"] != ga  # the group came back with a new id, still shared
    assert bob.get("/api/state").get_json()["shared_links"][0]["url"] == "https://admin.example"
    assert carol.get("/api/state").get_json()["shared_groups"] == []
    # restored into another account (or another server): nothing is shared by the file
    add_user(admin, "dave")
    dave = sign_in(A, "dave", "userpass11")
    assert "shares_kept" not in dave.post("/api/restore", data={"file": (io.BytesIO(data), "b.zip")}).get_json()
    with A.db() as c:
        dave_id = c.execute("SELECT id FROM users WHERE username='dave'").fetchone()[0]
        assert c.execute("SELECT COUNT(*) FROM group_shares s JOIN groups g ON g.id=s.group_id WHERE g.user_id=?",
                         (dave_id,)).fetchone()[0] == 0


def test_member_restore_does_not_touch_shared_groups(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    data = bob.post("/api/backup", json={"plain": True}).get_data()
    assert bob.post("/api/restore", data={"file": (io.BytesIO(data), "b.zip")}).status_code == 200
    assert [g["id"] for g in bob.get("/api/state").get_json()["shared_groups"]] == [ga]


def test_installation_backup_brings_sharing_back(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    assert admin.post("/api/backups").status_code == 200
    daily = next(b for b in admin.get("/api/backups").get_json()["backups"] if b["kind"] == "daily")
    bob_id = admin.get(f"/api/groups/{ga}/shares").get_json()["shares"][0]["id"]
    admin.delete(f"/api/groups/{ga}/shares/{bob_id}")
    r = admin.post("/api/backups/restore", json={"name": daily["name"], "confirm": daily["date"]})
    assert r.status_code == 200, r.get_json()
    bob = sign_in(A, "bob", "userpass11")
    assert [g["id"] for g in bob.get("/api/state").get_json()["shared_groups"]] == [ga]


def test_account_list_for_sharing(shared):
    """2.9.1: admins pick from the list of accounts; everyone else types the exact name,
    unless an admin turns the list on for everyone."""
    A, admin, bob, carol, ga, gb, la, lb = shared
    assert admin.get("/api/state").get_json()["me"]["share_list"] is True
    assert admin.get("/api/share/accounts").get_json()["accounts"] == ["bob", "carol"]  # not the admin themself
    assert bob.get("/api/state").get_json()["me"]["share_list"] is False
    assert bob.get("/api/share/accounts").status_code == 403
    assert admin.get("/api/state").get_json()["admin"]["share_list"] is False
    assert bob.post("/api/settings", json={"share_list": True}).status_code == 403  # admins only
    assert admin.post("/api/settings", json={"share_list": True}).status_code == 200
    assert admin.get("/api/state").get_json()["admin"]["share_list"] is True
    assert bob.get("/api/state").get_json()["me"]["share_list"] is True
    assert bob.get("/api/share/accounts").get_json()["accounts"] == ["admin", "carol"]
    admin.post("/api/settings", json={"share_list": False})
    assert bob.get("/api/share/accounts").status_code == 403


# ------------------------------------------------------------- sign-in page in the device's style
def test_signin_and_save_pages_use_the_devices_style(fresh):
    c = fresh.app.test_client()
    for path in ("/login", "/save"):
        html_ = c.get(path).get_data(as_text=True)
        head = html_.split("</head>", 1)[0]
        # the style and mode are set in <head>, before the page is drawn, so there is no flash of other colours
        assert 'c.style === "workshop"' in head and "r.dataset.theme = c.theme" in head, path
        assert ':root[data-style="workshop"]' in head and "--on-accent: #2a2622" in head, path
        assert '<meta name="theme-color"' in head, path


# ------------------------------------------------------------- 2.14: subgroups
def _state(c):
    return c.get("/api/state").get_json()


def _grp(c, name, parent=None, **kw):
    r = c.post("/api/groups", json={"name": name, "parent_id": parent, **kw})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["id"]


def _link(c, url, gid=None):
    r = c.post("/api/links", json={"url": url, "group_id": gid})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["id"]


def _tree(c):
    """{"Group" or "Group › Sub": [addresses]} as this user sees their own groups."""
    s = _state(c)
    by = {g["id"]: g for g in s["groups"]}
    path = lambda g: (by[g["parent_id"]]["name"] + " › " if g["parent_id"] else "") + g["name"]
    return {path(g): sorted(l["url"] for l in s["links"] if l["group_id"] == g["id"]) for g in s["groups"]}


def test_upgrade_from_2_13_keeps_groups_links_and_shares(shared):
    """The groups table of 2.13 is rebuilt once: same ids, names, colours, links and shares."""
    A, admin, bob, carol, ga, gb, la, lb = shared
    before = {u: _state(c) for u, c in (("admin", admin), ("bob", bob))}
    con = sqlite3.connect(A.DB_PATH, isolation_level=None)
    con.execute("PRAGMA foreign_keys = OFF")
    con.executescript("""
        CREATE TABLE g_old (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL COLLATE NOCASE, color TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0, UNIQUE (user_id, name));
        INSERT INTO g_old SELECT id, user_id, name, color, position FROM groups;
        DROP TABLE groups; ALTER TABLE g_old RENAME TO groups;
        UPDATE sqlite_sequence SET seq = 40 WHERE name = 'groups';""")
    con.close()
    A.init_db()
    A.init_db()  # twice: the second time there is nothing to do
    for u, c in (("admin", admin), ("bob", bob)):
        now = _state(c)
        for k in ("groups", "links", "shared_groups", "shared_links"):
            assert now[k] == before[u][k], (u, k)
    assert _grp(admin, "Newer") == 41  # the number of a deleted group is not used again
    with A.db() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        c.execute("DELETE FROM groups WHERE id=?", (ga,))
        assert c.execute("SELECT group_id FROM links WHERE id=?", (la,)).fetchone()[0] is None


def test_subgroups_are_one_level_and_names_are_per_group(two):
    A, admin, bob, ga, gb, la, lb = two
    work, home = _grp(bob, "Work"), _grp(bob, "Home")
    d1, d2 = _grp(bob, "Docs", work), _grp(bob, "Docs", home)
    d0 = _grp(bob, "Docs")
    assert len({d0, d1, d2}) == 3 and _grp(bob, "docs", work) == d1  # the same name, once per group
    by = {g["id"]: g for g in _state(bob)["groups"]}
    assert by[d1]["parent_id"] == work and by[d1]["color"] == "" and by[d0]["parent_id"] is None and by[d0]["color"]
    # one level only, and only inside your own main groups
    assert bob.post("/api/groups", json={"name": "Deep", "parent_id": d1}).status_code == 400
    assert bob.post("/api/groups", json={"name": "Deep", "parent_id": ga}).status_code == 400
    assert bob.patch(f"/api/groups/{home}", json={"parent_id": work}).status_code == 409  # it has subgroups
    assert bob.patch(f"/api/groups/{d0}", json={"parent_id": d1}).status_code == 400
    assert bob.patch(f"/api/groups/{d0}", json={"parent_id": ga}).status_code == 400
    assert bob.patch(f"/api/groups/{d0}", json={"parent_id": d0}).status_code == 400
    assert bob.patch(f"/api/groups/{d0}", json={"parent_id": "x"}).status_code in (400, 409)
    assert admin.patch(f"/api/groups/{d1}", json={"parent_id": None}).status_code == 404
    # a clash changes nothing; a new name and a new place together work
    assert bob.patch(f"/api/groups/{d0}", json={"parent_id": work}).status_code == 409
    assert {g["id"]: g for g in _state(bob)["groups"]} == by
    assert bob.patch(f"/api/groups/{d0}", json={"parent_id": work, "name": "Manuals", "color": ""}).status_code == 200
    g = next(g for g in _state(bob)["groups"] if g["id"] == d0)
    assert (g["parent_id"], g["name"], g["color"]) == (work, "Manuals", "")


def test_moving_a_subgroup_out_gives_it_a_colour(two):
    A, admin, bob, *_ = two
    work = _grp(bob, "Work", color="#112233")
    sub = _grp(bob, "Docs", work)
    assert bob.patch(f"/api/groups/{work}", json={"color": ""}).status_code == 200  # a main group always has a colour
    assert bob.patch(f"/api/groups/{sub}", json={"name": "Papers"}).status_code == 200  # no parent_id: it stays where it is
    by = {g["id"]: g for g in _state(bob)["groups"]}
    assert by[work]["color"] == "#112233" and by[sub]["parent_id"] == work
    assert bob.patch(f"/api/groups/{sub}", json={"parent_id": None}).status_code == 200
    g = next(g for g in _state(bob)["groups"] if g["id"] == sub)
    assert g["parent_id"] is None and g["color"] == "#112233"


def test_deleting_groups_keeps_every_link(two):
    A, admin, bob, *_ = two
    work = _grp(bob, "Work", color="#112233")
    docs, old, same = _grp(bob, "Docs", work), _grp(bob, "Old", work), _grp(bob, "Work", work)
    _grp(bob, "Docs")  # a main group that already has the name
    for i, g in enumerate((work, docs, old, same)):
        _link(bob, f"https://w{i}.example", g)
    n = len(_state(bob)["links"])
    assert bob.delete(f"/api/groups/{old}").status_code == 200  # a subgroup: its links move up
    assert _tree(bob)["Work"] == ["https://w0.example", "https://w2.example"]
    assert bob.delete(f"/api/groups/{work}").status_code == 200  # a main group: subgroups become main groups
    t = _tree(bob)
    assert t["Docs"] == [] and t["Docs 2"] == ["https://w1.example"] and t["Work"] == ["https://w3.example"]
    s = _state(bob)
    assert len(s["links"]) == n and all(g["parent_id"] is None and g["color"] for g in s["groups"])
    assert sorted(l["url"] for l in s["links"] if l["group_id"] is None and ".example" in l["url"] and "//w" in l["url"]) == [
        "https://w0.example", "https://w2.example"]


# ------------------------------------------------ "may change" in shared groups (2.21)
@pytest.fixture
def changing(shared):
    """The `shared` fixture, with bob allowed to change admin's group, which has a subgroup."""
    A, admin, bob, carol, ga, gb, la, lb = shared
    sub = _grp(admin, "Sub", ga)
    bob_id = admin.get(f"/api/groups/{ga}/shares").get_json()["shares"][0]["id"]
    assert admin.patch(f"/api/groups/{ga}/shares/{bob_id}", json={"can_edit": True}).status_code == 200
    return A, admin, bob, carol, ga, gb, sub, la, lb, bob_id


def _changes(c, gid):
    return c.get(f"/api/groups/{gid}/changes").get_json()["changes"]


def _undo(c, gid, *ids):
    return c.post(f"/api/groups/{gid}/changes/restore", json={"ids": list(ids)})


def test_choose_view_or_may_change_per_person(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    assert _state(bob)["shared_groups"][0]["can_edit"] == 0  # what was shared before stays view only
    admin.post(f"/api/groups/{ga}/shares", json={"username": "carol", "can_edit": True})
    ids = {s["username"]: (s["id"], s["can_edit"]) for s in admin.get(f"/api/groups/{ga}/shares").get_json()["shares"]}
    assert ids["bob"][1] == 0 and ids["carol"][1] == 1 and _state(carol)["shared_groups"][0]["can_edit"] == 1
    assert bob.patch(f"/api/links/{la}", json={"title": "x"}).status_code == 404
    assert carol.patch(f"/api/links/{la}", json={"title": "x"}).status_code == 200
    # only the owner decides
    for c in (bob, carol):
        assert c.patch(f"/api/groups/{ga}/shares/{ids['bob'][0]}", json={"can_edit": True}).status_code == 404
    assert admin.patch(f"/api/groups/{ga}/shares/{ids['carol'][0]}", json={"can_edit": "yes"}).status_code == 400
    assert admin.patch(f"/api/groups/{ga}/shares/999", json={"can_edit": True}).status_code == 404
    # sharing again without a choice changes nothing, and taking it back works at once
    admin.post(f"/api/groups/{ga}/shares", json={"username": "carol"})
    assert _state(carol)["shared_groups"][0]["can_edit"] == 1
    admin.patch(f"/api/groups/{ga}/shares/{ids['carol'][0]}", json={"can_edit": False})
    assert carol.patch(f"/api/links/{la}", json={"title": "y"}).status_code == 404 and _row(A, la)["title"] == "x"


def test_may_change_the_links_but_not_the_group(changing):
    A, admin, bob, carol, ga, gb, sub, la, lb, bob_id = changing
    r = bob.post("/api/links", json={"url": "https://new.example", "group_id": sub, "note": "hi"})
    assert r.status_code == 201
    new = _row(A, r.get_json()["id"])
    assert new["user_id"] == _row(A, la)["user_id"] and new["group_id"] == sub and new["note"] == "hi"  # the owner's link
    assert bob.patch(f"/api/links/{la}", json={"title": "Better", "note": "n2", "group_id": sub}).status_code == 200
    assert (_row(A, la)["title"], _row(A, la)["note"], _row(A, la)["group_id"]) == ("Better", "n2", sub)
    assert bob.post(f"/api/links/{la}/refresh").status_code == 200
    assert bob.post("/api/links/bulk", json={"ids": [la, new["id"]], "group_id": ga}).get_json()["count"] == 2
    # a favourite stays personal, also from the edit window
    bob.patch(f"/api/links/{la}", json={"pinned": True})
    assert _row(A, la)["pinned"] == 0 and next(l for l in _state(bob)["shared_links"] if l["id"] == la)["pinned"] == 1
    # links stay inside the group, and bob's own don't change owner
    for group in (gb, None):
        assert bob.patch(f"/api/links/{la}", json={"group_id": group}).status_code == 400
        assert bob.post("/api/links/bulk", json={"ids": [la], "group_id": group}).status_code == 400
    assert bob.post("/api/links/bulk", json={"ids": [lb], "group_id": ga}).status_code == 400
    assert bob.post("/api/links/bulk", json={"ids": [la, lb], "group_id": ga}).status_code == 400
    other = _grp(admin, "Private")
    assert bob.patch(f"/api/links/{la}", json={"group_id": other}).status_code == 400
    assert bob.post("/api/links/bulk", json={"ids": [la], "group_id": other}).status_code == 404
    assert _row(A, la)["group_id"] == ga and _row(A, lb)["group_id"] == gb
    # the group itself, its order and its sharing stay with the owner
    before = [(x["id"], x["name"], x["color"], x["parent_id"], x["position"]) for x in _state(admin)["groups"]]
    assert bob.patch(f"/api/groups/{ga}", json={"name": "Mine now"}).status_code == 404
    assert bob.delete(f"/api/groups/{sub}?links=1").status_code == 404
    assert bob.post("/api/groups", json={"name": "S2", "parent_id": ga}).status_code == 400
    assert bob.post(f"/api/groups/{ga}/shares", json={"username": "carol"}).status_code == 404
    assert bob.get(f"/api/groups/{ga}/changes").status_code == 404 and _undo(bob, ga, 1).status_code == 404
    pos = _row(A, la)["position"], _row(A, new["id"])["position"]
    bob.post("/api/links/order", json={"ids": [la, new["id"]]})
    assert (_row(A, la)["position"], _row(A, new["id"])["position"]) == pos
    assert [(x["id"], x["name"], x["color"], x["parent_id"], x["position"]) for x in _state(admin)["groups"]] == before
    # links of the owner outside the group are out of reach
    private = admin.post("/api/links", json={"url": "https://private.example", "title": "Secret"}).get_json()["id"]
    assert bob.patch(f"/api/links/{private}", json={"title": "x"}).status_code == 404
    bob.delete(f"/api/links/{private}")
    bob.post("/api/links/bulk", json={"ids": [private], "delete": True})
    assert _row(A, private)["title"] == "Secret"
    # an address the owner has elsewhere is refused, without saying where or under which name
    for r in (bob.post("/api/links", json={"url": "https://private.example", "group_id": ga}), bob.patch(f"/api/links/{la}", json={"url": "https://private.example"})):
        assert r.status_code == 409 and "Secret" not in r.get_data(as_text=True) and "existing" not in r.get_json()
    r = bob.post("/api/links", json={"url": "http://www.new.example/", "group_id": ga})
    assert r.status_code == 409 and "in this group" in r.get_json()["error"]


def test_owner_restores_what_others_changed(changing):
    A, admin, bob, carol, ga, gb, sub, la, lb, bob_id = changing
    admin.patch(f"/api/links/{la}", json={"pinned": True, "title": "Mine"})
    with A.db() as c:
        c.execute("UPDATE links SET status='ok' WHERE id=?", (la,))
    first = _row(A, la)
    bob.patch(f"/api/links/{la}", json={"title": "Bob's", "note": "", "url": first["url"], "group_id": ga})
    bob.patch(f"/api/links/{la}", json={"title": "Bob's", "note": "", "group_id": ga})  # saved again without a change
    bob.patch(f"/api/links/{la}", json={"group_id": sub})
    bob.patch(f"/api/links/{la}", json={"url": "https://elsewhere.example"})
    admin.patch(f"/api/links/{la}", json={"note": "by the owner"})  # one's own changes are not in the list
    h = _changes(admin, ga)
    assert [(x["kind"], x["by"]) for x in h] == [("edit", "bob"), ("move", "bob"), ("edit", "bob")]
    assert h[2]["was"] == {"title": "Mine", "note": "admin's note"} and h[1]["was"] == {"group": "Shared name"}
    assert next(x for x in _state(admin)["groups"] if x["id"] == ga)["changes"] == 3
    assert _undo(admin, ga, *[x["id"] for x in h]).get_json()["restored"] == 3
    assert _row(A, la) == first and _changes(admin, ga) == []
    # deleted, one by one and several together: back as they were, with the picture and the same number
    two = bob.post("/api/links", json={"url": "https://two.example", "group_id": sub}).get_json()["id"]
    added = _changes(admin, ga)
    assert [x["kind"] for x in added] == ["add"] and _undo(admin, ga, added[0]["id"]).status_code == 409
    kept = _row(A, two)
    bob.delete(f"/api/links/{la}")
    bob.post("/api/links/bulk", json={"ids": [two], "delete": True})
    assert _row(A, la) is None and _row(A, two) is None and os.path.exists(os.path.join(A.THUMB_DIR, first["thumb"]))
    admin.delete(f"/api/groups/{sub}")  # its subgroup is gone meanwhile: back in the main group
    gone = [x["id"] for x in _changes(admin, ga) if x["kind"] == "delete"]
    assert len(gone) == 2 and _undo(admin, ga, *gone).get_json()["restored"] == 2
    assert _row(A, la) == first and _row(A, two)["group_id"] == ga and _row(A, two)["url"] == kept["url"]
    assert admin.get("/thumbs/" + first["thumb"]).status_code == 200
    # the owner has the address again already: nothing is lost, and nothing is doubled
    bob.delete(f"/api/links/{la}")
    again = admin.post("/api/links", json={"url": first["url"]}).get_json()["id"]
    [x] = [x for x in _changes(admin, ga) if x["kind"] == "delete"]
    assert _undo(admin, ga, x["id"]).status_code == 409 and len([1 for y in _changes(admin, ga) if y["kind"] == "delete"]) == 1
    admin.delete(f"/api/links/{again}")
    # still possible after the sharing stopped, and after that account is gone
    admin.delete(f"/api/groups/{ga}/shares/{bob_id}")
    admin.delete(f"/api/users/{bob_id}")
    assert {y["by"] for y in _changes(admin, ga)} == {"bob"}
    assert _undo(admin, ga, x["id"]).status_code == 200 and _row(A, la) == first


def test_restore_brings_a_replaced_picture_back(changing):
    from PIL import Image
    A, admin, bob, carol, ga, gb, sub, la, lb, bob_id = changing
    def png(color):
        buf = io.BytesIO()
        Image.new("RGB", (300, 200), color).save(buf, "PNG")
        buf.seek(0)
        return {"file": (buf, "a.png")}
    file = lambda name: os.path.join(A.THUMB_DIR, name)
    admin.post(f"/api/links/{la}/thumb", data=png("red"))
    old = _row(A, la)["thumb"]
    assert bob.post(f"/api/links/{la}/thumb", data=png("blue")).status_code == 200
    new = _row(A, la)["thumb"]
    assert new != old and os.path.exists(file(old)) and carol.post(f"/api/links/{la}/thumb", data=png("red")).status_code == 404
    [h] = _changes(admin, ga)
    assert h["was"] == {"picture": True}
    path = A._write_full_backup("tilemark-2026-12-29")  # the own picture that can come back is in the daily backup
    assert "thumbs/" + old in zipfile.ZipFile(path).namelist()
    assert _undo(admin, ga, h["id"]).status_code == 200
    assert _row(A, la)["thumb"] == old and _row(A, la)["custom_thumb"] == 1 and not os.path.exists(file(new))
    # back to the site's picture
    bob.delete(f"/api/links/{la}/thumb")
    assert _row(A, la)["custom_thumb"] == 0
    _undo(admin, ga, _changes(admin, ga)[0]["id"])
    assert _row(A, la)["thumb"] == old and _row(A, la)["custom_thumb"] == 1 and _row(A, la)["status"] == "ok"
    # after 90 days a change is forgotten, and its picture with it; one that a link uses stays
    bob.post(f"/api/links/{la}/thumb", data=png("green"))
    bob.patch(f"/api/links/{la}", json={"url": "https://x.example"})
    used = _row(A, la)["thumb"]
    A.forget_old_changes()
    assert len(_changes(admin, ga)) == 2 and os.path.exists(file(old))
    A.forget_old_changes(A.time.time() + A.KEEP_CHANGES + 60)
    assert _changes(admin, ga) == [] and not os.path.exists(file(old)) and os.path.exists(file(used))


@pytest.mark.parametrize("how", ["group", "clear", "user", "restore"])
def test_changes_and_their_pictures_go_with_the_group(changing, how):
    A, admin, bob, carol, ga, gb, sub, la, lb, bob_id = changing
    # carol shares a group with bob, who deletes a link that has a picture
    gid = _grp(carol, "Carol's")
    carol.post(f"/api/groups/{gid}/shares", json={"username": "bob", "can_edit": True})
    link = carol.post("/api/links", json={"url": "https://c.example", "group_id": gid}).get_json()["id"]
    pic = os.path.join(A.THUMB_DIR, f"{link}-c.webp")
    open(pic, "wb").close()
    with A.db() as c:
        c.execute("UPDATE links SET thumb=? WHERE id=?", (os.path.basename(pic), link))
    backup = A.make_backup(3)
    bob.delete(f"/api/links/{link}")
    assert os.path.exists(pic) and len(_changes(carol, gid)) == 1
    if how == "group":
        carol.delete(f"/api/groups/{gid}")
    elif how == "clear":
        carol.post("/api/account/clear", json={"current_password": "userpass11"})
    elif how == "user":
        assert admin.delete("/api/users/3").status_code == 200
    else:
        A.restore_backup(3, backup, "userpass11")
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM share_changes").fetchone()[0] == 0
    assert not os.path.exists(pic)


def test_copy_into_a_group_you_may_change(changing):
    A, admin, bob, carol, ga, gb, sub, la, lb, bob_id = changing
    mine = bob.post("/api/links", json={"url": "https://bobs-find.example", "title": "Find", "note": "look"}).get_json()["id"]
    r = bob.post("/api/links/copy", json={"ids": [mine, lb, la], "group_id": sub}).get_json()
    assert r["copied"] == 1 and r["already"] == 2  # bob's other link has the same address as admin's
    new = next(l for l in _state(admin)["links"] if l["url"] == "https://bobs-find.example")
    assert (new["group_id"], new["note"], new["title"]) == (sub, "look", "Find") and _row(A, mine)["user_id"] == bob_id
    assert [x["kind"] for x in _changes(admin, ga)] == ["add"]
    admin.patch(f"/api/groups/{ga}/shares/{bob_id}", json={"can_edit": False})
    assert bob.post("/api/links/copy", json={"ids": [mine], "group_id": sub}).status_code == 404
    # when the sharing stops, everything in the group stays the owner's, and bob keeps his own
    admin.delete(f"/api/groups/{ga}/shares/{bob_id}")
    s = _state(bob)
    assert s["shared_links"] == [] and s["shared_groups"] == [] and mine in [l["id"] for l in s["links"]]
    assert _row(A, new["id"])["group_id"] == sub


def test_own_order_of_groups_shared_with_me(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    two, three = _grp(admin, "Two"), _grp(carol, "Three")
    _grp(admin, "Inside", ga)
    for owner, gid in ((admin, two), (carol, three)):
        owner.post(f"/api/groups/{gid}/shares", json={"username": "bob"})
    admin.post(f"/api/groups/{two}/shares", json={"username": "carol"})
    order = lambda c: [g["id"] for g in _state(c)["shared_groups"] if not g["parent_id"]]
    assert order(bob) == [ga, two, three]
    before = [(g["id"], g["position"]) for g in _state(admin)["groups"]]
    assert bob.post("/api/shared/order", json={"ids": [three, gb, ga, 999]}).status_code == 200
    assert order(bob) == [three, ga, two]  # one that wasn't named keeps its place behind the others
    assert order(carol) == [two] and [(g["id"], g["position"]) for g in _state(admin)["groups"]] == before


def test_subgroups_are_shared_with_their_group(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    sub = _grp(admin, "Inside", ga)
    ls = _link(admin, "https://sub.example", sub)
    with A.db() as c:
        c.execute("UPDATE links SET thumb='sub-pic.webp' WHERE id=?", (ls,))
    open(os.path.join(A.THUMB_DIR, "sub-pic.webp"), "wb").write(b"x")
    sb = _state(bob)
    assert [(g["id"], g["parent_id"], g["owner"]) for g in sb["shared_groups"]] == [(ga, None, "admin"), (sub, ga, "admin")]
    assert sorted(l["id"] for l in sb["shared_links"]) == sorted([la, ls])
    assert bob.get("/thumbs/sub-pic.webp").status_code == 200 and carol.get("/thumbs/sub-pic.webp").status_code == 404
    assert bob.post(f"/api/shared/links/{ls}/pin", json={"pinned": True}).status_code == 200
    assert carol.post(f"/api/shared/links/{ls}/pin", json={"pinned": True}).status_code == 404
    assert bob.post("/api/links/copy", json={"ids": [ls]}).get_json()["copied"] == 1
    # still view only
    assert bob.patch(f"/api/groups/{sub}", json={"name": "Mine"}).status_code == 404
    assert bob.delete(f"/api/groups/{sub}").status_code == 404
    assert bob.post("/api/groups", json={"name": "Mine", "parent_id": ga}).status_code == 400
    assert bob.patch(f"/api/links/{ls}", json={"title": "Mine"}).status_code == 404
    # a subgroup has no sharing of its own, and can't be left by itself
    assert admin.post(f"/api/groups/{sub}/shares", json={"username": "carol"}).status_code == 400
    assert bob.delete(f"/api/shared/{sub}").status_code == 404
    # stop sharing: everything goes, bob's marks included
    with A.db() as c:
        uid = c.execute("SELECT id FROM users WHERE username='bob'").fetchone()[0]
    assert admin.delete(f"/api/groups/{ga}/shares/{uid}").status_code == 200
    sb = _state(bob)
    assert sb["shared_groups"] == [] and sb["shared_links"] == []
    assert bob.get("/thumbs/sub-pic.webp").status_code == 404
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM link_marks WHERE link_id=?", (ls,)).fetchone()[0] == 0


def test_private_group_goes_into_a_shared_one_only_after_a_yes(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    secret = _grp(admin, "Private")
    ls = _link(admin, "https://private.example", secret)
    r = admin.patch(f"/api/groups/{secret}", json={"name": "Renamed", "parent_id": ga})
    assert r.status_code == 409 and r.get_json()["confirm_shared"] is True
    assert next(g for g in _state(admin)["groups"] if g["id"] == secret)["name"] == "Private"  # nothing changed
    assert ls not in [l["id"] for l in _state(bob)["shared_links"]]
    assert admin.patch(f"/api/groups/{secret}", json={"parent_id": ga, "confirm_shared": True}).status_code == 200
    assert ls in [l["id"] for l in _state(bob)["shared_links"]]
    assert admin.patch(f"/api/groups/{secret}", json={"parent_id": None}).status_code == 200  # out again: private again
    assert ls not in [l["id"] for l in _state(bob)["shared_links"]]
    # a shared group is not put inside another one, and loses nothing when that is refused
    r = admin.patch(f"/api/groups/{ga}", json={"parent_id": secret, "confirm_shared": True})
    assert r.status_code == 409 and [g["id"] for g in _state(bob)["shared_groups"]] == [ga]
    # deleting a shared main group: its subgroups are private afterwards
    admin.patch(f"/api/groups/{secret}", json={"parent_id": ga, "confirm_shared": True})
    admin.delete(f"/api/groups/{ga}")
    assert _state(bob)["shared_groups"] == [] and _state(bob)["shared_links"] == []


def test_api_key_names_groups_by_path(two):
    A, admin, bob, *_ = two
    garden = _grp(bob, "Garden", color="#3fa55a")
    roses, other = _grp(bob, "Roses", garden), _grp(bob, "Zoo")
    docs_in, docs = _grp(bob, "Docs", garden), _grp(bob, "Docs")
    key = {"Authorization": "Bearer " + _key(bob, "ext")["key"]}
    anon = A.app.test_client()
    gs = [g for g in anon.get("/api/groups", headers=key).get_json()["groups"] if g["id"] in (garden, roses, other, docs_in, docs)]
    assert [g["name"] for g in gs] == ["Garden", "Garden › Roses", "Garden › Docs", "Zoo", "Docs"]
    assert gs[1]["color"] == "#3fa55a"
    def add(i, name):
        r = anon.post("/api/links", json={"url": f"https://p{i}.example", "group": name}, headers=key)
        assert r.status_code == 201
        return next(l for l in _state(bob)["links"] if l["id"] == r.get_json()["id"])["group_id"]
    assert add(1, "Roses") == roses  # a Shortcut keeps working when its group moved into another one
    assert add(2, "garden › roses") == roses
    assert add(3, "Docs") == docs and add(4, "Garden › Docs") == docs_in  # a main group comes first
    new = add(5, "Garden › Brand new")
    assert next(g for g in _state(bob)["groups"] if g["id"] == new)["parent_id"] == garden
    r = bob.post("/api/links", json={"url": "https://p1.example"})
    assert r.status_code == 409 and 'in "Garden › Roses"' in r.get_json()["error"]


BOOKMARKS = """<!DOCTYPE NETSCAPE-Bookmark-file-1><H1>Bookmarks</H1><DL><p>
<DT><H3 PERSONAL_TOOLBAR_FOLDER="true">Bookmarks bar</H3><DL><p>
  <DT><A HREF="https://loose.example">Loose</A>
  <DT><H3>Work</H3><DL><p>
    <DT><A HREF="https://work.example">Work</A>
    <DT><H3>Docs</H3><DL><p>
      <DT><A HREF="https://workdocs.example">Docs</A>
      <DT><H3>2024</H3><DL><p><DT><A HREF="https://deep.example">Deep</A></DL><p>
    </DL><p>
  </DL><p>
  <DT><H3>Home</H3><DL><p><DT><H3>Docs</H3><DL><p><DT><A HREF="https://homedocs.example">Docs</A></DL><p></DL><p>
</DL><p></DL><p>"""


def _import(c, text, **form):
    r = c.post("/api/import", data={"file": (io.BytesIO(text.encode()), "f"), **form}, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_folders_in_folders_become_subgroups(two):
    A, admin, bob, *_ = two
    assert _import(bob, BOOKMARKS)["added"] == 5
    t = _tree(bob)
    assert t["Work"] == ["https://work.example"] and t["Home"] == []
    assert t["Work › Docs"] == ["https://deep.example", "https://workdocs.example"]  # deeper: in the nearest subgroup
    assert t["Home › Docs"] == ["https://homedocs.example"] and "Docs" not in t and "Bookmarks bar" not in t
    d = _import(bob, BOOKMARKS)  # again: nothing new, and each duplicate says where it was and is
    assert d["added"] == 0 and len(d["duplicates"]) == 5
    assert {(x["folder"], x["existing"]["group"]) for x in d["duplicates"]} == {
        ("", ""), ("Work", "Work"), ("Work › Docs", "Work › Docs"), ("Home › Docs", "Home › Docs")}


@pytest.mark.parametrize("kind", ["json", "html"])
def test_export_and_import_keep_subgroups(two, kind):
    A, admin, bob, *_ = two
    _import(bob, BOOKMARKS)
    docs = next(g for g in _state(bob)["groups"] if g["name"] == "Docs")
    bob.patch(f"/api/groups/{docs['id']}", json={"color": "#abcdef"})
    _grp(bob, "Empty", _grp(bob, "Hollow"))
    before = _tree(bob)
    text = bob.get("/api/export" + ("?format=json" if kind == "json" else "")).get_data(as_text=True)
    add_user(admin, "dora")
    dora = sign_in(A, "dora", "userpass11")
    _import(dora, text)
    assert _tree(dora) == (before if kind == "json" else {k: v for k, v in before.items() if v or any(
        x.startswith(k + " ›") and before[x] for x in before)})
    if kind == "json":
        subs = {g["name"]: g["color"] for g in _state(dora)["groups"] if g["parent_id"]}
        assert subs["Empty"] == "" and "#abcdef" in [g["color"] for g in _state(dora)["groups"]]


def test_everything_into_one_group_ignores_folders(two):
    A, admin, bob, *_ = two
    g = _grp(bob, "All of it")
    before = len(_state(bob)["groups"])
    _import(bob, BOOKMARKS, group_id=str(g))
    assert len(_state(bob)["groups"]) == before and len(_tree(bob)["All of it"]) == 5


def _uid(A, name):
    with A.db() as c:
        return c.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()[0]


def test_personal_backup_keeps_subgroups_and_never_shares_the_wrong_group(shared):
    A, admin, bob, carol, ga, gb, la, lb = shared
    sub = _grp(admin, "Docs", ga, color="#abcdef")
    _grp(admin, "Follows", ga)
    _link(admin, "https://sub.example", sub)
    other = _grp(admin, "Other")
    # a private subgroup with the same name as the shared main group
    shared_name = next(g for g in _state(admin)["groups"] if g["id"] == ga)["name"]
    private = _grp(admin, shared_name, other)
    _link(admin, "https://private.example", private)
    before = _tree(admin)
    data = admin.post("/api/backup", json={"plain": True}).get_data()
    r = admin.post("/api/restore", data={"file": (io.BytesIO(data), "b.zip")}).get_json()
    assert r["shares_kept"] == [shared_name]
    assert _tree(admin) == before
    cols = {g["name"]: g["color"] for g in _state(admin)["groups"]}
    assert cols["Docs"] == "#abcdef" and cols["Follows"] == ""
    urls = [l["url"] for l in _state(bob)["shared_links"]]
    assert "https://sub.example" in urls and "https://private.example" not in urls


def test_restore_does_not_share_a_subgroup_by_its_name(shared):
    """Only a subgroup in the backup has the shared group's name: the sharing ends."""
    A, admin, bob, carol, ga, gb, la, lb = shared
    _link(bob, "https://private.example", _grp(bob, "Team", _grp(bob, "Box")))
    data = bob.post("/api/backup", json={"plain": True}).get_data()
    assert bob.post(f"/api/groups/{_grp(bob, 'Team')}/shares", json={"username": "carol"}).status_code == 201
    r = bob.post("/api/restore", data={"file": (io.BytesIO(data), "b.zip")}).get_json()
    assert r["shares_ended"] == ["Team"] and r["shares_kept"] == []
    assert _state(carol)["shared_groups"] == [] and _state(carol)["shared_links"] == []


def test_restore_puts_groups_at_most_one_level_deep(two):
    """A backup file can be made by anyone: a chain or a circle of groups becomes main groups."""
    A, admin, bob, *_ = two
    buf, db = io.BytesIO(), sqlite3.connect(":memory:")
    db.execute("CREATE TABLE groups (id, parent_id, name, color, position)")
    db.executemany("INSERT INTO groups VALUES (?,?,?,?,?)", [
        (1, None, "A", "#111111", 1), (2, 1, "B", "", 2), (3, 2, "C", "", 3), (4, 5, "D", "#222222", 4), (5, 4, "E", "", 5), (6, 99, "F", "", 6)])
    db.execute("CREATE TABLE links AS SELECT 1 AS id, 'https://c.example' AS url, 3 AS group_id, 'C' AS title, 1 AS created_at")
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(A.BACKUP_DB, db.serialize())
    A.restore_backup(_uid(A, "bob"), buf.getvalue(), "", {})
    assert _tree(bob) == {"A": [], "A › B": [], "C": ["https://c.example"], "D": [], "E": [], "F": []}
    assert all(g["color"] for g in _state(bob)["groups"] if not g["parent_id"])


def test_deleting_everything_works_with_equal_names(two):
    A, admin, bob, *_ = two
    a, b = _grp(bob, "One"), _grp(bob, "Two")
    _grp(bob, "Docs"), _grp(bob, "Docs", a), _grp(bob, "Docs", b)
    with A.db() as c:  # the way an account, a restore and a reset remove groups
        c.execute("DELETE FROM groups WHERE user_id=?", (_uid(A, "bob"),))
    assert _state(bob)["groups"] == []
    _grp(bob, "Docs"), _grp(bob, "Docs", _grp(bob, "One"))
    assert admin.delete(f"/api/users/{_uid(A, 'bob')}").status_code == 200
    with A.db() as c:
        assert c.execute("SELECT COUNT(*) FROM groups WHERE name='Docs'").fetchone()[0] == 0


# ------------------------------------------------------------- the glossary
def test_glossary_matches_the_app(fresh):
    """docs/glossary.md gives the names in every language and the names in the code: they
    must be the ones the app really uses."""
    text = open(os.path.join(ROOT, "docs", "glossary.md"), encoding="utf-8").read()
    part = lambda title: text.split(f"\n## {title}\n")[1].split("\n## ")[0]
    rows = [[c.strip() for c in line.strip("|").split("|")] for line in part("Names in each language").splitlines() if line.startswith("|")]
    langs = json.load(open(os.path.join(ROOT, "pages", "lang", "languages.json"), encoding="utf-8"))
    assert rows[0] == [l["name"] for l in langs]  # every language, in the order of the menu
    files = [json.load(open(os.path.join(ROOT, "pages", "lang", l["code"] + ".json"), encoding="utf-8")) for l in langs if l["code"] != "en"]
    assert len(rows) > 15
    for row in rows[2:]:
        assert row[1:] == [f[row[0]] for f in files], row[0]
    code = part("Names in the code")
    with fresh.db() as c:
        tables = {r[0]: {x["name"] for x in c.execute(f"PRAGMA table_info({r[0]})")}
                  for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    for name in ("groups", "group_shares", "link_marks", "sessions", "user_settings", "settings"):
        assert f"`{name}`" in code and name in tables, name
    for table, col in re.findall(r"`(links)\.(\w+)`", code) + [("groups", "parent_id"), ("groups", "color")]:
        assert col in tables[table], (table, col)
    for key in ("layout", "style", "theme", "thumb"):
        line = next(l for l in code.splitlines() if f"`{key}`" in l)
        assert re.findall(r"`(\w+)`", line)[1:] == list(fresh.PREF_KEYS[key]), key


# ------------------------------------------------------------------- 2.15.0
def test_search_window(fresh):
    """Computers search in a window behind the magnifier or the / key; phones keep the field.
    The window and the cards must find the same links, so both use matching()."""
    page = setup_admin(fresh).get("/").get_data(as_text=True)
    assert '<dialog id="findDlg" class="find"' in page and 'role="combobox"' in page and 'role="listbox"' in page
    assert "if (q.trim()) return matching(q);" in page and "matching(text) : []" in page
    assert page.count("function matching(") == 1 and page.count("toLowerCase().includes(needle)") == 1
    assert 'e.key === "/") { e.preventDefault(); startSearch(); }' in page
    for files in _lang_files().values():
        for text in ("Search your links", "Show all {n} results on the page", "Type a title, address, note or group name."):
            assert files[text], text


def test_release_is_written_up_everywhere():
    """CONTRIBUTING.md: the newest version is in the roadmap, and every picture is shown somewhere."""
    read = lambda *p: open(os.path.join(ROOT, *p), encoding="utf-8").read()
    newest = re.search(r"^## (\d+\.\d+\.\d+)$", read("CHANGELOG.md"), re.M).group(1)
    assert f"\n### {newest}\n" in read("ROADMAP.md"), f"add {newest} to the roadmap, under Done"
    texts = read("README.md") + read("scripts", "site", "index.html") + "".join(
        read("docs", f) for f in os.listdir(os.path.join(ROOT, "docs")) if f.endswith(".md"))
    script = read("scripts", "screenshots.py")
    for picture in os.listdir(os.path.join(ROOT, "docs", "images")):
        assert f"images/{picture}" in texts, f"{picture} isn't used anywhere"
        assert f'save("{picture[:-5]}"' in script, f"scripts/screenshots.py doesn't make {picture}"


def test_release_notes_come_from_the_changelog():
    """A merge releases the version on top of CHANGELOG.md, unless it is marked unreleased."""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import release_notes as rn
    log = "# Changelog\n\n## 1.10.0\n\nNew.\n\n### Better\n- A\n\n## 1.1.0\n\nOld.\n"
    assert rn.newest(log) == "1.10.0"
    assert rn.notes(log, "1.10.0") == "## 1.10.0\n\nNew.\n\n### Better\n- A\n"
    assert rn.notes(log, "1.1.0") == "## 1.1.0\n\nOld.\n"
    assert rn.newest(log.replace("## 1.10.0", "## 1.10.0 (unreleased)")) == ""
    for bad in ("## 1.10\n", "## Next\n\n## 1.1.0\n", "# Changelog\n"):
        with pytest.raises(ValueError):
            rn.newest(bad)
    with pytest.raises(ValueError):
        rn.notes(log, "1.1")
    real = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    rn.newest(real)  # the real changelog can always be read


def test_only_the_newest_version_is_released_as_the_newest():
    """2.9.2 typed instead of 2.19.2 is no release, and an older image never becomes "latest" again."""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import release_notes as rn
    tags = ["refs/tags/v2.19.1\n", "refs/tags/v2.9.0\n", "ext-v9.0.0\n", "\n"]
    assert [rn.is_newest(v, tags) for v in ("2.19.2", "2.19.1", "2.9.2", "2.19.0", "3.0.0")] == [True, True, False, False, True]
    assert rn.is_newest("1.0.0", [])


def test_pull_request_checklist():
    """Every point of the checklist is explained, and a pull request passes only with all of them ticked."""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import check_list
    points = check_list.points()
    guide = open(os.path.join(ROOT, "CONTRIBUTING.md"), encoding="utf-8").read()
    assert re.findall(r"^\d+\. \*\*([^*]+)\.\*\*", guide, re.M) == points and len(points) == 10
    template = open(os.path.join(ROOT, ".github", "pull_request_template.md"), encoding="utf-8").read()
    assert check_list.open_points(template) == points  # nothing is ticked beforehand
    assert check_list.open_points("") == points and check_list.open_points(None) == points
    done = template.replace("- [ ]", "- [x]")
    assert check_list.open_points(done) == []
    assert check_list.open_points(done.replace("\n", "\r\n")) == []  # as GitHub's web page sends it
    assert check_list.open_points(done.replace("- [x] **Pictures", "- [ ] **Pictures")) == ["Pictures"]


# ------------------------------------------------------------------- 2.15.1
def test_expired_home_assistant_session_is_waited_out(fresh):
    """Home Assistant answers 401 (plain text) while it renews the sidebar page's session. The
    page must wait and ask again, not go to the sign-in page. TileMark's own 401 stays JSON,
    which is how the page tells them apart."""
    page = open(os.path.join(ROOT, "pages", "index.html"), encoding="utf-8").read()
    assert len(re.findall(r"(?<!\w)fetch\(", page)) == 1, "use send() or api(), so an expired session is waited out"
    assert "hassio_ingress" in page and '.includes("json")) return r;' in page
    waits = json.loads(re.search(r"const HA_WAITS = (\[[^\]]+\])", page).group(1))
    assert 60_000 < sum(waits) < 90_000  # Home Assistant tries again every minute
    setup_admin(fresh)
    r = fresh.app.test_client().get("/api/state")
    assert r.status_code == 401 and r.is_json


# ------------------------------------------------------------------- 2.16.0: cloud backup
ADMIN_PW = "adminpass1"


class FakeCloud(BaseHTTPRequestHandler):
    """A small stand-in for Microsoft's and Google's sign-in and storage."""
    def log_message(self, *a):
        pass

    def answer(self, code, data=None, headers=(), raw=None):
        body = raw if raw is not None else json.dumps(data or {}).encode()
        if code == 204:
            body = b""
        self.send_response(code)
        self.send_header("Content-Type", "application/octet-stream" if raw is not None else "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        from urllib.parse import parse_qs, unquote, urlsplit
        w, u = self.server.world, urlsplit(self.path)
        path, q = unquote(u.path), {k: v[0] for k, v in parse_qs(u.query).items()}
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        base = f"http://127.0.0.1:{self.server.server_port}"
        w["log"].append((self.command, path))
        if path.endswith("/device"):
            return self.answer(200, {"device_code": "dev", "user_code": "ABCD-EFGH", "expires_in": 900, "interval": 1,
                                     "verification_uri": "https://example.com/device"})
        if path.endswith("/token"):
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            w["tokens"].append(form)
            if "device_code" in form and w["sign_in"] != "done":
                return self.answer(400, {"error": w["sign_in"]})
            if form.get("refresh_token") and (w["expired"] or form["refresh_token"] != w["refresh"]):
                return self.answer(400, {"error": "invalid_grant"})
            w["n"] += 1
            w["refresh"], w["access"] = f"refresh{w['n']}", f"access{w['n']}"
            import base64
            who = base64.urlsafe_b64encode(json.dumps({"email": w["email"]}).encode()).decode().rstrip("=")
            return self.answer(200, {"access_token": w["access"], "refresh_token": w["refresh"], "expires_in": 3600, "id_token": f"x.{who}.y"})
        if path.startswith("/session/"):  # where the pieces of an upload go: no sign-in is sent along
            assert "Authorization" not in self.headers
            f = w["files"][path.split("/")[2]]
            f["data"] += body
            if w["lose"]:
                f["data"] = f["data"][:-1]
            return self.answer(200 if len(f["data"]) >= f["want"] or w["lose"] else 202, {"id": f["id"], "size": len(f["data"])})
        if w["down"]:
            return self.answer(503)
        if w["full"] and self.command != "GET":
            return self.answer(507, {"error": {"code": "quotaLimitReached"}})
        if self.headers.get("Authorization") != "Bearer " + w["access"]:
            return self.answer(401)
        data = json.loads(body) if body.startswith(b"{") else {}

        def add(name, folder, want=0, kind="file"):
            w["n"] += 1
            f = {"id": f"f{w['n']}", "name": name, "folder": folder, "data": b"", "want": want, "kind": kind}
            w["files"][f["id"]] = f
            return f
        # -- OneDrive
        if path == "/ms/special/approot":
            return self.answer(200, {"id": "root"})
        if path == "/ms/special/approot/children":
            if self.command != "GET":  # Microsoft refuses to make a folder here; a file's path makes it
                return self.answer(400, {"error": {"code": "invalidRequest"}})
            return self.answer(200, {"value": [{"id": n, "name": n, "folder": {}} for n in sorted({f["folder"] for f in w["files"].values()})]})
        m = re.fullmatch(r"/ms/special/approot:/([^/]+):/children", path)
        if m:
            return self.answer(200, {"value": [{"id": f["id"], "name": f["name"], "size": len(f["data"])}
                                               for f in w["files"].values() if f["folder"] == m[1]]})
        m = re.fullmatch(r"/ms/special/approot:/([^/]+)/([^/]+):/(createUploadSession|content)", path)
        if m:
            for k in [k for k, f in w["files"].items() if (f["folder"], f["name"]) == (m[1], m[2])]:
                del w["files"][k]  # "replace"
            if m[3] == "content":
                assert self.command == "PUT"
                f = add(m[2], m[1])
                f["data"] = body[:-1] if w["lose"] else body
                return self.answer(201, {"id": f["id"], "size": len(f["data"])})
            return self.answer(200, {"uploadUrl": f"{base}/session/{add(m[2], m[1], w['want'])['id']}"})
        # -- Google Drive
        if path == "/g/about":
            return self.answer(200, {"user": {"emailAddress": w["email"]}})
        if path == "/g/files" and self.command == "GET":
            kind = re.search(r"key='tilemark' and value='(\w+)'", q["q"])[1]
            folder = re.search(r"key='folder' and value='([^']+)'", q["q"])
            return self.answer(200, {"files": [{"id": f["id"], "name": f["name"], "size": str(len(f["data"])), "appProperties": {"folder": f["folder"]}}
                                               for f in w["files"].values() if f["kind"] == kind and (not folder or f["folder"] == folder[1])]})
        if path in ("/g/files", "/gu/files"):
            f = add(data["name"], data["appProperties"]["folder"], int(self.headers.get("X-Upload-Content-Length") or 0), data["appProperties"]["tilemark"])
            return self.answer(200, {"id": f["id"]}, [("Location", f"{base}/session/{f['id']}")] if path == "/gu/files" else ())
        m = re.fullmatch(r"/(?:ms/items|g/files)/(\w+)(?:/content)?", path)
        if m and self.command == "DELETE":
            return self.answer(204 if w["files"].pop(m[1], None) else 404)
        if m:
            return self.answer(200, raw=w["files"][m[1]]["data"])
        return self.answer(400, {"error": path})

    do_GET = do_POST = do_PUT = do_DELETE = handle_any


@pytest.fixture(params=["onedrive", "google"])
def cloud(request, fresh):
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeCloud)
    w = srv.world = {"log": [], "tokens": [], "files": {}, "n": 0, "refresh": "", "access": "", "email": "alex@example.com", "want": 1,
                     "sign_in": "authorization_pending", "expired": False, "down": False, "full": False, "lose": False}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    c = fresh.CLOUDS[request.param]
    c.client_id, c.client_secret = "id", "secret" if request.param == "google" else ""
    c.device_url, c.token_url, c.api, c.upload_api = base + "/device", base + "/token", base + {"onedrive": "/ms", "google": "/g"}[request.param], base + "/gu"
    admin = setup_admin(fresh)
    yield fresh, admin, c, w
    srv.shutdown()


def _connect(admin, c, w):
    r = admin.post(f"/api/cloud/{c.key}", json={"action": "connect"})
    assert r.status_code == 200, r.get_json()
    w["sign_in"] = "done"
    c.poll_sign_in()
    w["sign_in"] = "authorization_pending"


def _encrypt(A, admin):
    r = admin.post("/api/backups/encryption", json={"action": "on", "password": ADMIN_PW})
    assert r.status_code == 200, r.get_json()


def _card(admin, c):
    return next(x for x in admin.get("/api/cloud").get_json()["clouds"] if x["id"] == c.key)


def _backups(w):
    return sorted(f["name"] for f in w["files"].values() if f["name"].startswith("tilemark-"))


def test_cloud_sign_in(cloud):
    A, admin, c, w = cloud
    r = admin.post(f"/api/cloud/{c.key}", json={"action": "connect"}).get_json()
    card = next(x for x in r["clouds"] if x["id"] == c.key)
    assert card["pending"] == {"code": "ABCD-EFGH", "url": "https://example.com/device"} and card["state"] == "off"
    assert c.poll_sign_in() is True and c.state() is None  # still waiting
    w["sign_in"] = "access_denied"
    assert c.poll_sign_in() is False and _card(admin, c)["sign_in_error"] == "Access was refused."
    admin.post(f"/api/cloud/{c.key}", json={"action": "connect"})
    admin.post(f"/api/cloud/{c.key}", json={"action": "cancel"})
    assert c.poll_sign_in() is False and _card(admin, c)["pending"] is None
    _connect(admin, c, w)
    card = _card(admin, c)
    assert (card["state"], card["account"], card["sign_in_error"]) == ("connected", "alex@example.com", "")
    text = admin.get("/api/cloud").get_data(as_text=True)
    assert "refresh" not in text and "device_code" not in text  # the keys never leave the server
    admin.post(f"/api/cloud/{c.key}", json={"action": "disconnect"})
    assert _card(admin, c)["state"] == "off" and c.state() is None


@pytest.mark.parametrize("large", [False, True])
def test_cloud_uploads_only_encrypted_backups_and_keeps_30(cloud, monkeypatch, large):
    A, admin, c, w = cloud
    admin.post("/api/links", json={"url": "https://a.example"})
    admin.post("/api/backups")
    _connect(admin, c, w)
    A.cloud_step()
    assert _backups(w) == []  # encryption is off: nothing leaves
    assert admin.post(f"/api/cloud/{c.key}", json={"action": "upload"}).status_code == 400
    _encrypt(A, admin)
    path = A.cloud_backup_file()
    w["want"] = os.path.getsize(path)
    if large:
        monkeypatch.setattr(A.OneDrive, "SMALL", 0)
        monkeypatch.setattr(A.OneDrive, "CHUNK", 1000)  # in pieces
    A.cloud_step()
    name = os.path.basename(path)
    assert _backups(w) == [name] and c.state()["problem"] == ""
    stored = next(f for f in w["files"].values() if f["name"] == name)
    assert stored["data"] == open(path, "rb").read() and stored["data"].startswith(A.MAGIC_FULL)
    n = len(w["log"])
    A.cloud_step()
    assert len(w["log"]) == n  # it is there already: not asked again
    # 40 older ones of our own and one of another TileMark: the newest 30 of our own stay
    own = c.state()["folder"]
    for i in range(40):
        w["files"][f"old{i}"] = {"id": f"old{i}", "name": f"tilemark-2020-{1 + i // 28:02d}-{1 + i % 28:02d}.tmk", "folder": own, "data": b"x",
                                 "kind": "backup" if c.key == "google" else "file"}
    w["files"]["other"] = {**w["files"]["old0"], "id": "other", "folder": "other 123456"}
    admin.post("/api/backups")  # made again today
    w["want"] = os.path.getsize(A.cloud_backup_file())
    A.cloud_step()
    mine = sorted(f["name"] for f in w["files"].values() if f["folder"] == own and f["name"].startswith("tilemark-"))
    assert len(mine) == 30 and mine[-1] == name and mine.count(name) == 1 and "old39" in w["files"] and "old0" not in w["files"]
    assert "other" in w["files"]


def test_cloud_trouble(cloud):
    """Nothing old is removed while uploading fails; it counts as lost after three failures, or when
    only signing in again helps."""
    A, admin, c, w = cloud
    _encrypt(A, admin)
    _connect(admin, c, w)
    own, w["want"] = c.state()["folder"], os.path.getsize(A.cloud_backup_file())
    for i in range(35):
        w["files"][f"old{i}"] = {"id": f"old{i}", "name": f"tilemark-2020-{1 + i // 28:02d}-{1 + i % 28:02d}.tmk", "folder": own, "data": b"x",
                                 "kind": "backup" if c.key == "google" else "file"}
    now = A.time.time()
    w["down"] = True
    assert A.cloud_upload(c, now) is False
    assert c.state()["problem"] == "The cloud service can't be reached." and c.connected()
    n = len(w["log"])
    A.cloud_upload(c, now + 60)
    assert len(w["log"]) == n  # waits before trying again
    w.update(down=False, full=True)
    A.cloud_upload(c, now + 1000)
    assert c.state()["problem"] == "The cloud storage is full." and c.connected()
    w.update(full=False, lose=True)
    A.cloud_upload(c, now + 10000)
    assert c.state()["problem"] == "The upload did not arrive complete." and not c.connected()
    assert len([k for k in w["files"] if k.startswith("old")]) == 35
    w["lose"] = False
    assert A.cloud_upload(c, now + 100000) is True and c.connected() and c.state()["fails"] == 0
    # access withdrawn: sign in again, to the same folder
    w["expired"], c._access = True, ("", "", 0)
    admin.post(f"/api/cloud/{c.key}", json={"action": "upload"})
    A.cloud_step()
    assert _card(admin, c)["state"] == "login" and not c.connected()
    w["expired"] = False
    _connect(admin, c, w)
    assert c.connected() and c.state()["folder"] == own and c.state()["last"] > 0
    w["email"] = "someone@example.com"
    _connect(admin, c, w)
    assert c.state()["folder"] != own and c.state()["last"] == 0  # another account: a new start


def test_cloud_connection_never_in_a_backup_and_survives_a_restore(cloud, tmp_path):
    A, admin, c, w = cloud
    admin.post("/api/links", json={"url": "https://a.example"})
    _encrypt(A, admin)
    _connect(admin, c, w)
    admin.post("/api/backups")
    w["want"] = os.path.getsize(A.cloud_backup_file())
    A.cloud_step()
    z = zipfile.ZipFile(io.BytesIO(A.read_full_backup(A.cloud_backup_file(), ADMIN_PW, 1)))
    assert b"refresh" + str(w["n"]).encode() not in z.read("tilemark.db") and b"cloud_" + c.key.encode() not in z.read("tilemark.db")
    admin.post("/api/links", json={"url": "https://b.example"})
    cid = c.state()["cid"]
    # restore it from the cloud
    r = admin.get(f"/api/cloud/{c.key}/backups").get_json()["backups"]
    assert len(r) == 1 and r[0]["own"] is True
    url = f"/api/cloud/{c.key}/restore"
    assert admin.post(url, json={"id": "nope", "confirm": r[0]["date"]}).status_code == 404
    assert admin.post(url, json={"id": r[0]["id"], "confirm": "x"}).status_code == 400
    assert admin.post(url, json={"id": r[0]["id"], "confirm": r[0]["date"], "secret": "wrong"}).status_code == 400
    done = admin.post(url, json={"id": r[0]["id"], "confirm": r[0]["date"], "secret": ADMIN_PW})
    assert done.status_code == 200, done.get_json()
    assert done.get_json()["links"] == 1 and c.state()["cid"] == cid
    A.wipe_installation()  # a reset forgets the connection, and leaves the cloud alone
    assert c.state() is None and len(_backups(w)) == 1


def test_cloud_is_for_admins(two):
    A, admin, bob, *_ = two
    assert bob.get("/api/cloud").status_code == 403
    assert bob.post("/api/cloud/google", json={"action": "connect"}).status_code == 403
    assert bob.get("/api/cloud/google/backups").status_code == 403
    assert bob.post("/api/cloud/google/restore", json={}).status_code == 403
    assert admin.post("/api/cloud/dropbox", json={"action": "connect"}).status_code == 404
    assert admin.post("/api/cloud/google", json={"action": "connect"}).status_code == 400  # an image without IDs
    assert not any(c["available"] for c in admin.get("/api/cloud").get_json()["clouds"])


def test_cloud_sensors(cloud, broker):
    A, admin, c, w = cloud
    listener, got = _listen(broker)
    admin.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    A.mqtt.cfg = None
    A.mqtt.step()
    node = A.mqtt.node()
    topic, last = f"homeassistant/binary_sensor/{node}/{c.key}/config", f"homeassistant/sensor/{node}/{c.key}_last/config"
    assert _wait(lambda: f"tilemark/{node}/state" in got) and not got.get(topic)
    _encrypt(A, admin)
    _connect(admin, c, w)
    assert _wait(lambda: got.get(topic) and got.get(last))
    assert json.loads(got[topic])["device_class"] == "connectivity" and json.loads(got[last])["device_class"] == "timestamp"
    w["want"] = os.path.getsize(A.cloud_backup_file())
    A.cloud_step()
    assert _wait(lambda: json.loads(got[f"tilemark/{node}/state"]).get(c.key + "_last"))
    state = got[f"tilemark/{node}/state"]
    assert json.loads(state)[c.key] == "ON" and "example.com" not in state  # on/off and a time, no account
    admin.post(f"/api/cloud/{c.key}", json={"action": "disconnect"})
    assert _wait(lambda: got.get(topic) == "" and got.get(last) == "")
    A.mqtt._disconnect()
    listener.loop_stop()


# ------------------------------------------------------------------- 2.17.0: a copy of another TileMark
@pytest.fixture
def pair(tmp_path, monkeypatch):
    """Two TileMarks: `server`, reachable over HTTP, and `home`, whose account follows it."""
    from werkzeug.serving import make_server
    server = load_app(tmp_path / "server")
    s = setup_admin(server, "sevag")
    home = load_app(tmp_path / "home")
    h = setup_admin(home, "ha")
    monkeypatch.setattr(home, "_addr_allowed", lambda addr, private: True)  # the test server is on this machine
    srv = make_server("127.0.0.1", 0, server.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield server, s, home, h, f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _sync_key(s, name="Home Assistant"):
    return s.post("/api/apikeys", json={"name": name, "scope": "sync"}).get_json()["key"]


def _follow(home, h, url, key):
    body = {"action": "connect", "url": url + "/login", "key": key}
    ask = h.post("/api/follow", json=body)
    assert ask.status_code == 200 and ask.get_json()["need_confirm"], ask.get_json()
    assert h.get("/api/state").get_json()["following"] is None  # nothing happened yet
    r = h.post("/api/follow", json={**body, "confirm": True})
    assert r.status_code == 200, r.get_json()
    home.follow_step()
    return ask.get_json()


def _library(c):
    st = c.get("/api/state").get_json()
    names = {x["id"]: x["name"] for x in st["groups"]}
    return ({(x["name"], names.get(x["parent_id"]), x["color"]) for x in st["groups"]},
            [(l["url"], l["title"], l["note"], l["pinned"], names.get(l["group_id"])) for l in st["links"]])


def _picture(A, link_id, colour, name="p1"):
    from PIL import Image
    f = f"{link_id}-{name}.webp"
    Image.new("RGB", (90, 70), colour).save(os.path.join(A.THUMB_DIR, f), "WEBP")
    with A.db() as c:
        c.execute("UPDATE links SET thumb=?, thumb_kind='image', status='ok' WHERE id=?", (f, link_id))


def test_follow_takes_over_everything_and_every_change(pair):
    server, s, home, h, url = pair
    lab = s.post("/api/groups", json={"name": "Lab", "color": "#112233"}).get_json()["id"]
    net = s.post("/api/groups", json={"name": "Net", "parent_id": lab}).get_json()["id"]
    a = s.post("/api/links", json={"url": "https://a.example", "title": "A", "note": "n", "group_id": net}).get_json()["id"]
    b = s.post("/api/links", json={"url": "https://b.example", "title": "B"}).get_json()["id"]
    s.patch(f"/api/links/{b}", json={"pinned": True})
    _picture(server, a, "red")
    found = _follow(home, h, url, _sync_key(s))
    assert (found["name"], found["links"], found["own"]) == ("sevag", 2, 0)
    assert _library(h) == _library(s)
    st = h.get("/api/state").get_json()
    assert st["following"]["state"] == "connected" and st["following"]["url"] == url
    mine = {l["url"]: l for l in st["links"]}
    assert all(l["status"] == "ok" for l in st["links"])  # nothing is fetched from the websites themselves
    pic = mine["https://a.example"]["thumb"]
    assert h.get("/thumbs/" + pic).data == open(os.path.join(server.THUMB_DIR, f"{a}-p1.webp"), "rb").read()
    # nothing changed: the answer is empty
    tag = home.following(1)["tag"]
    assert home.follow_sync(1, force=True) is True and home.following(1)["tag"] == tag
    # every kind of change, also two links whose addresses change places
    s.patch(f"/api/links/{a}", json={"url": "https://tmp.example"})
    s.patch(f"/api/links/{b}", json={"url": "https://a.example", "pinned": False, "note": "new"})
    s.patch(f"/api/links/{a}", json={"url": "https://b.example", "group_id": None})
    s.patch(f"/api/groups/{lab}", json={"name": "Home lab", "color": "#445566"})
    s.delete(f"/api/groups/{net}")
    s.post("/api/links", json={"url": "https://c.example", "group_id": lab})
    _picture(server, a, "blue", "p2")
    assert home.follow_sync(1, force=True) is True
    assert _library(h) == _library(s)
    now = {l["id"]: l for l in h.get("/api/state").get_json()["links"]}
    assert mine["https://a.example"]["id"] in now  # the same link keeps its id here
    assert not os.path.exists(os.path.join(home.THUMB_DIR, pic))  # the old picture is cleaned up
    s.delete(f"/api/links/{b}")
    assert home.follow_sync(1, force=True) is True and _library(h) == _library(s)


def test_follow_is_view_only(pair):
    """Every request that changes the library is refused, also with an API key."""
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    key = h.post("/api/apikeys", json={"name": "phone"}).get_json()["key"]
    _follow(home, h, url, _sync_key(s))
    before, lid = _library(h), h.get("/api/state").get_json()["links"][0]["id"]
    for method, path in (("post", "/api/links"), ("patch", f"/api/links/{lid}"), ("delete", f"/api/links/{lid}"), ("post", "/api/groups"),
                         ("post", "/api/links/bulk"), ("post", "/api/import"), ("post", "/api/restore"), ("post", "/api/account/clear")):
        r = getattr(h, method)(path, json={"url": "https://x.example", "name": "x", "ids": [lid], "delete": True})
        assert r.status_code == 409 and "view-only" in r.get_json()["error"], path
    r = home.app.test_client().post("/api/links", json={"url": "https://x.example"}, headers={"Authorization": "Bearer " + key})
    assert r.status_code == 409
    assert _library(h) == before
    assert h.post(f"/api/links/{lid}/opened").status_code == 200  # looking and opening go on
    # a new way to change something has to be put on one of these lists
    fine = {"opened_link", "pin_shared", "order_shared", "leave_share", "start_link_check", "save_prefs", "save_settings", "follow_action", "api_backup"}
    other = {rule.endpoint for rule in home.app.url_map.iter_rules() if rule.methods & {"POST", "PUT", "PATCH", "DELETE"}} - home.LIBRARY_ENDPOINTS - fine
    assert all(re.search(r"login|logout|setup|session|totp|passkey|account|apikey|api_key|user|backup|cloud|mqtt|reset", e) for e in other), other


def test_follow_own_links_come_back(pair):
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    grp = h.post("/api/groups", json={"name": "Mine"}).get_json()["id"]
    h.post("/api/links", json={"url": "https://mine.example", "note": "keep", "group_id": grp})
    old = _library(h)
    assert _follow(home, h, url, _sync_key(s))["own"] == 1
    assert _library(h) == _library(s) and h.get("/api/follow").get_json()["following"]["own"] == 1
    assert h.post("/api/follow", json={"action": "stop", "keep": "own"}).status_code == 200
    assert _library(h) == old and not os.path.exists(home._follow_aside(1))
    # or the copied links stay, as one's own
    _follow(home, h, url, s.post("/api/apikeys", json={"name": "two", "scope": "sync"}).get_json()["key"])
    h.post("/api/follow", json={"action": "stop", "keep": "copy"})
    assert _library(h) == _library(s) and h.post("/api/links", json={"url": "https://now.example"}).status_code == 201
    assert home.follow_sync(1, force=True) is False


def test_sync_key_reads_one_account_and_nothing_else(pair):
    server, s, home, h, url = pair
    add_user(s, "bob")
    sign_in(server, "bob", "userpass11").post("/api/links", json={"url": "https://bobs.example"})
    link = s.post("/api/links", json={"url": "https://a.example"}).get_json()["id"]
    _picture(server, link, "red")
    key, api = _sync_key(s), s.post("/api/apikeys", json={"name": "phone"}).get_json()["key"]
    c = server.app.test_client()
    head = {"Authorization": "Bearer " + key}
    r = c.get("/api/sync", headers=head)
    assert r.status_code == 200 and b"bobs.example" not in r.data and "no-store" in r.headers["Cache-Control"]
    assert c.get("/api/sync", headers={**head, "If-None-Match": r.headers["ETag"]}).status_code == 304
    assert c.get(f"/api/sync/pictures/{link}-p1.webp", headers=head).status_code == 200
    assert c.get("/api/sync/pictures/nope.webp", headers=head).status_code == 404
    for path in ("/api/state", "/api/groups", "/api/export", "/api/apikeys"):
        assert c.get(path, headers=head).status_code == 401, path
    assert c.post("/api/links", json={"url": "https://x.example"}, headers=head).status_code == 401
    assert c.get("/api/sync", headers={"Authorization": "Bearer " + api}).status_code == 401  # an API key can't read
    assert c.get("/api/sync").status_code == 401 and s.get("/api/sync").status_code == 401  # nor a browser's sign-in
    keys = s.get("/api/apikeys?scope=sync").get_json()["keys"]
    assert [k["name"] for k in keys] == ["Home Assistant"] and [k["name"] for k in s.get("/api/apikeys").get_json()["keys"]] == ["phone"]
    s.delete(f"/api/apikeys/{keys[0]['id']}")
    assert c.get("/api/sync", headers=head).status_code == 401


def test_follow_trouble(pair, monkeypatch):
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    say = lambda **d: h.post("/api/follow", json={"action": "connect", **d})
    assert say(url="", key="x").status_code == 400 and say(url=url, key="").status_code == 400
    assert say(url=url, key="wrong").get_json()["error"].startswith("The sync key is not valid")
    assert "no TileMark" in say(url=url + "/somewhere", key="x").get_json()["error"]
    _follow(home, h, url, _sync_key(s))
    assert say(url=url, key="x").status_code == 409
    # following in a circle, or itself
    mine = _sync_key(h)
    assert home.app.test_client().get("/api/sync", headers={"Authorization": "Bearer " + mine}).status_code == 409
    monkeypatch.setattr(server, "_install_mark", home._install_mark)
    with pytest.raises(home.FollowError, match="itself"):
        home._follow_fetch(home._follow_session(), url, home.get_user_setting(1, "follow_key"), True)
    monkeypatch.undo()
    # out of reach: the copy stays, and it counts as lost after three tries
    real = home._follow_get
    monkeypatch.setattr(home, "_addr_allowed", lambda a, p: True)
    monkeypatch.setattr(home, "_follow_get", lambda *a, **k: (_ for _ in ()).throw(home.FollowError("The other TileMark can't be reached.")))
    now = home.time.time() + 1000
    for i in range(3):
        assert home._follow_ok(home.following(1)) is True
        home.follow_sync(1, now + i * 10000)
    f = h.get("/api/follow").get_json()["following"]
    assert f["state"] == "error" and f["connected"] is False and len(_library(h)[1]) == 1
    calls = []
    monkeypatch.setattr(home, "_follow_get", lambda *a, **k: calls.append(1) or real(*a, **k))
    home.follow_sync(1, now + 20001)
    assert calls == []  # waits longer after each failure
    # the key was removed: only a new one helps, and nothing is asked until then
    with server.db() as c:
        c.execute("DELETE FROM api_keys")
    home.follow_sync(1, force=True)
    assert h.get("/api/follow").get_json()["following"]["state"] == "key"
    n = len(calls)
    home.follow_step(now + 10 ** 7)
    assert len(calls) == n
    assert h.post("/api/follow", json={"action": "key", "key": _sync_key(s)}).status_code == 200
    home.follow_step()
    assert h.get("/api/follow").get_json()["following"]["state"] == "connected"


def test_follow_rules_for_addresses(two, monkeypatch):
    """Never this machine itself; a private address only for an admin or when that is allowed;
    and the key never travels on to another address."""
    A, admin, bob, *_ = two
    body = {"action": "connect", "key": "k", "url": "http://127.0.0.1:9"}
    assert "may not open" in admin.post("/api/follow", json=body).get_json()["error"]
    seen = []
    monkeypatch.setattr(A, "_host_allowed", lambda host, port, private: seen.append(private) or False)
    for c in (admin, bob):
        c.post("/api/follow", json={**body, "url": "http://192.168.1.9"})
    A.set_setting("fetch_private", "on")
    bob.post("/api/follow", json={**body, "url": "http://192.168.1.9"})
    assert seen == [True, False, True]
    monkeypatch.undo()
    monkeypatch.setattr(A, "_addr_allowed", lambda a, p: True)
    hits = []

    class Away(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
    srv = HTTPServer(("127.0.0.1", 0), Away)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    r = admin.post("/api/follow", json={**body, "url": f"http://127.0.0.1:{srv.server_port}"})
    srv.shutdown()
    assert r.status_code == 400 and hits == ["/api/sync"]


def test_follow_takes_nothing_strange(pair):
    """What the other side sends is checked like an imported file."""
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    _follow(home, h, url, _sync_key(s))
    cid = home.following(1)["cid"]
    want = home._follow_apply(1, cid, {"groups": [{"id": 1, "name": "G", "color": "red;}", "parent_id": None}, {"id": 2, "name": "S", "parent_id": 99}, "x", {"id": "3", "name": "no"}],
        "links": [{"id": 1, "url": "javascript:alert(1)"}, {"id": 2, "url": "https://ok.example", "title": ["x"], "thumb": "../../etc/passwd", "group_id": 1, "position": 10 ** 30},
                  {"id": 3, "url": "https://ok.example"}, {"id": 4}, None]})
    st = h.get("/api/state").get_json()
    assert want == {} and [l["url"] for l in st["links"]] == ["https://ok.example"] and st["links"][0]["title"] == ""
    assert {x["name"]: x["color"] for x in st["groups"]}["G"].startswith("#") and all(x["parent_id"] is None for x in st["groups"])
    assert home._follow_apply(1, "another", {"groups": [], "links": []}) is None  # stopped meanwhile: nothing is touched
    assert len(h.get("/api/state").get_json()["links"]) == 1


def test_follow_and_backups(pair):
    """The key is never in a backup; after a restore the account still follows."""
    server, s, home, h, url = pair
    link = s.post("/api/links", json={"url": "https://a.example"}).get_json()["id"]
    _picture(server, link, "red")
    key = _sync_key(s)
    _follow(home, h, url, key)
    path = home.daily_backup()
    assert key.encode() not in zipfile.ZipFile(path).read("tilemark.db")
    s.post("/api/links", json={"url": "https://b.example"})
    for f in os.listdir(home.THUMB_DIR):
        os.remove(os.path.join(home.THUMB_DIR, f))
    home.restore_full_backup(os.path.basename(path))
    assert home.get_user_setting(1, "follow_key") == key
    home.follow_step()
    h = sign_in(home, "ha", "adminpass1")
    assert _library(h) == _library(s) and h.get("/thumbs/" + next(l["thumb"] for l in h.get("/api/state").get_json()["links"] if l["thumb"])).status_code == 200
    home.set_user_setting(1, "follow_key", "")
    home.follow_sync(1, force=True)
    assert h.get("/api/follow").get_json()["following"]["state"] == "key"


def test_follow_sensors(pair, broker):
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    listener, got = _listen(broker)
    h.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    home.mqtt.cfg = None
    home.mqtt.step()
    node = home.mqtt.node()
    topic, last = f"homeassistant/binary_sensor/{node}/main_server/config", f"homeassistant/sensor/{node}/last_sync/config"
    assert _wait(lambda: f"tilemark/{node}/state" in got) and not got.get(topic)
    _follow(home, h, url, _sync_key(s))
    assert _wait(lambda: got.get(topic) and got.get(last) and json.loads(got[f"tilemark/{node}/state"]).get("last_sync"))
    state = json.loads(got[f"tilemark/{node}/state"])
    assert state["main_server"] == "ON" and state["last_sync"].endswith(":00:00Z") and state["follows"] == url[7:]
    h.post("/api/follow", json={"action": "stop", "keep": "copy"})
    assert _wait(lambda: got.get(topic) == "" and got.get(last) == "")
    home.mqtt._disconnect()
    listener.loop_stop()


def test_each_kind_of_backup_in_its_own_place(fresh, tmp_path):
    """A daily backup (as in the cloud) is refused as a personal one, with a message that says where
    it goes, and is restored from a file by an admin; and the other way round."""
    A, admin = fresh, setup_admin(fresh)
    add_user(admin, "bob")
    bob = sign_in(A, "bob", "userpass11")
    bob.post("/api/links", json={"url": "https://bobs.example"})
    admin.post("/api/links", json={"url": "https://a.example"})
    plain = open(A.daily_backup(), "rb").read()
    _encrypt(A, admin)
    whole, own = open(A.cloud_backup_file(), "rb").read(), admin.post("/api/backup", json={}).data
    up = lambda c, path, data, **form: c.post(path, data={"file": (io.BytesIO(data), "b.tmk"), **form}, content_type="multipart/form-data")
    for data in (whole, plain):  # the unencrypted one used to put everyone's links into this account
        r = up(admin, "/api/restore", data, password=ADMIN_PW)
        assert r.status_code == 400 and r.get_json()["error"] == A.WHOLE_NOT_OWN and r.get_json()["whole"] is True
    assert [l["url"] for l in admin.get("/api/state").get_json()["links"]] == ["https://a.example"]
    assert json.load(open(os.path.join(ROOT, "pages", "lang", "nl.json"), encoding="utf-8"))[A.WHOLE_NOT_OWN]
    where = "/api/backups/file"
    assert up(bob, where, whole, confirm="RESTORE", secret=ADMIN_PW).status_code == 403
    assert up(admin, where, whole, secret=ADMIN_PW).status_code == 400
    assert up(admin, where, whole, confirm="RESTORE", secret="wrong").status_code == 400
    assert "one account" in up(admin, where, own, confirm="RESTORE", secret=ADMIN_PW).get_json()["error"]
    assert "one account" in up(admin, where, admin.post("/api/backup", json={"plain": True}).data, confirm="RESTORE").get_json()["error"]
    assert up(admin, where, b"nonsense", confirm="RESTORE").status_code == 400
    # on a brand-new server, with the password of that day
    B = load_app(tmp_path / "new")
    new = setup_admin(B, "someone", "otherpass1")
    r = up(new, where, whole, confirm="RESTORE", secret=ADMIN_PW)
    assert r.status_code == 200 and (r.get_json()["links"], r.get_json()["users"]) == (2, 2)
    assert len(sign_in(B, "bob", "userpass11").get("/api/state").get_json()["links"]) == 1


def test_two_tilemarks_on_one_address_stay_signed_in(pair):
    """Browsers ignore the port for cookies: each installation needs a cookie name of its own."""
    server, s, home, h, url = pair
    from werkzeug.serving import make_server
    srv = make_server("127.0.0.1", 0, home.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    other = f"http://127.0.0.1:{srv.server_port}"
    browser = requests.Session()
    for base, name in ((url, "sevag"), (other, "ha")):
        assert browser.post(base + "/api/login", json={"username": name, "password": "adminpass1"}).status_code == 200
    assert [browser.get(b + "/api/state").status_code for b in (url, other, url)] == [200, 200, 200]
    browser.post(other + "/api/logout")
    assert [browser.get(b + "/api/state").status_code for b in (url, other)] == [200, 401]
    srv.shutdown()


def test_sign_in_from_before_the_new_cookie_name_is_kept(fresh):
    c = setup_admin(fresh)
    name = fresh.app.session_interface.get_cookie_name(fresh.app)
    value = c.get_cookie(name).value
    old = fresh.app.test_client()
    old.set_cookie("tilemark", value)
    assert old.get("/api/state").status_code == 200
    assert old.get_cookie(name) is not None  # from now on under the new name
    assert old.post("/api/logout").status_code == 200
    assert old.get("/api/state").status_code == 401  # and the old cookie doesn't bring it back
    bad = fresh.app.test_client()
    bad.set_cookie("tilemark", value[:-3] + "abc")
    assert bad.get("/api/state").status_code == 401


def test_follower_sensors(pair, broker):
    server, s, home, h, url = pair
    listener, got = _listen(broker)
    s.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    server.mqtt.cfg = None
    server.mqtt.step()
    node = server.mqtt.node()
    key = _sync_key(s, "Home Assistant")
    kid = s.get("/api/apikeys?scope=sync").get_json()["keys"][0]["id"]
    topic = f"homeassistant/binary_sensor/{node}/follower_{kid}/config"
    state = lambda: json.loads(got.get(f"tilemark/{node}/state") or "{}").get("followers", {}).get(str(kid))
    assert _wait(lambda: got.get(topic)) and json.loads(got[topic])["name"] == "Follower Home Assistant"
    assert _wait(lambda: state() == {"state": "OFF", "address": ""})  # made, not used yet
    _follow(home, h, url, key)
    server.mqtt.publish_state()
    assert _wait(lambda: state() == {"state": "ON", "address": "127.0.0.1"})
    with server.db() as c:
        c.execute("UPDATE api_keys SET last_used=last_used-1000")
    server.mqtt.publish_state()
    assert _wait(lambda: state()["state"] == "OFF")
    s.delete(f"/api/apikeys/{kid}")
    assert _wait(lambda: got.get(topic) == "" and state() is None)
    server.mqtt._disconnect()
    listener.loop_stop()


def test_upgrade_from_the_first_test_image_of_2_17(tmp_path):
    """Its api_keys had `scope` but not `last_ip` yet: sync keys and every sensor failed on that."""
    A = load_app(tmp_path)
    key = _sync_key(setup_admin(A))
    con = sqlite3.connect(A.DB_PATH)
    con.execute("ALTER TABLE api_keys DROP COLUMN last_ip")
    con.commit()
    con.close()
    B = load_app(tmp_path)
    c = sign_in(B, "admin", "adminpass1")
    assert [k["name"] for k in c.get("/api/apikeys?scope=sync").get_json()["keys"]] == ["Home Assistant"]
    assert B.app.test_client().get("/api/sync", headers={"Authorization": "Bearer " + key}).status_code == 200
    assert any("follower_" in topic for topic in B.mqtt.discovery("homeassistant"))


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="counts open files the Linux way")
def test_database_files_are_closed_after_use(fresh):
    """They stayed open until Python's next clean-up. With over a thousand open, MQTT stopped working."""
    import gc
    c = setup_admin(fresh)
    def is_open():
        names = []
        for f in os.listdir("/proc/self/fd"):
            try:
                names.append(os.readlink("/proc/self/fd/" + f))
            except OSError:
                pass
        return sum(name.startswith(fresh.DB_PATH) for name in names)
    gc.collect()
    before = is_open()
    gc.disable()
    try:
        for i in range(10):
            c.get("/api/state")
            c.post("/api/links", json={"url": f"https://{i}.example"})
        assert is_open() <= before
    finally:
        gc.enable()


def test_mqtt_recovers_from_an_error_while_announcing(fresh, broker, monkeypatch):
    """An error there used to end the connection's thread: every entity stayed unavailable."""
    A, admin = fresh, setup_admin(fresh)
    listener, got = _listen(broker)
    real = A.mqtt.discovery
    monkeypatch.setattr(A.mqtt, "discovery", lambda *a, **k: 1 / 0)
    admin.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    A.mqtt.cfg = None
    A.mqtt.step()
    assert _wait(lambda: A.mqtt.failed) and A.mqtt.status["state"] == "error"
    monkeypatch.setattr(A.mqtt, "discovery", real)
    A.mqtt.step()
    assert _wait(lambda: got.get(f"tilemark/{A.mqtt.node()}/availability") == "online")
    assert _wait(lambda: A.mqtt.status["state"] == "connected")  # set a moment after "online" is sent
    A.mqtt._disconnect()
    listener.loop_stop()


def test_follow_again_with_the_same_groups_still_there(pair):
    """Stop following keeps the copied groups. Following again met their names, and never synced."""
    server, s, home, h, url = pair
    g = s.post("/api/groups", json={"name": "Home lab"}).get_json()["id"]
    s.post("/api/groups", json={"name": "Network", "parent_id": g})
    s.post("/api/links", json={"url": "https://one.example", "group_id": g})
    key = _sync_key(s)
    _follow(home, h, url, key)
    assert h.post("/api/follow", json={"action": "stop", "keep": "copy"}).status_code == 200
    assert _library(h) == _library(s)  # the links and groups stay
    _follow(home, h, url, key)
    assert h.get("/api/follow").get_json()["following"]["state"] == "connected"
    assert _library(h) == _library(s)


def test_sync_now_waits_for_the_result(pair):
    server, s, home, h, url = pair
    _follow(home, h, url, _sync_key(s))
    assert not h.get("/api/follow").get_json()["following"]["syncing"]
    assert h.post("/api/follow", json={"action": "sync"}).get_json()["following"]["syncing"]  # the page keeps looking
    home.follow_step()
    assert not h.get("/api/follow").get_json()["following"]["syncing"]


def test_follow_groups_that_change_names(pair):
    """Two groups swap names, and a subgroup moves out of a group that is deleted, in one round."""
    server, s, home, h, url = pair
    a, b, old = (s.post("/api/groups", json={"name": n}).get_json()["id"] for n in ("A", "B", "Old"))
    sub = s.post("/api/groups", json={"name": "Sub", "parent_id": old}).get_json()["id"]
    s.post("/api/links", json={"url": "https://one.example", "group_id": sub})
    _follow(home, h, url, _sync_key(s))
    with server.db() as c:
        c.execute("UPDATE groups SET name='x' WHERE id=?", (a,))
        c.execute("UPDATE groups SET name='A' WHERE id=?", (b,))
        c.execute("UPDATE groups SET name='B' WHERE id=?", (a,))
        c.execute("UPDATE groups SET parent_id=? WHERE id=?", (a, sub))
        c.execute("DELETE FROM groups WHERE id=?", (old,))
    assert home.follow_sync(1, force=True)
    assert _library(h) == _library(s)


def test_follow_says_so_when_saving_fails(pair, monkeypatch):
    """Any other error used to leave it at "Syncing…" for good, and only the log knew why."""
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://one.example"})
    monkeypatch.setattr(home, "_follow_apply", lambda *a: 1 / 0)
    _follow(home, h, url, _sync_key(s))
    f = h.get("/api/follow").get_json()["following"]
    assert f["state"] == "error" and not f["connected"] and f["problem"].startswith("The links could not be saved here.")


def test_mqtt_clears_entities_left_by_an_earlier_database(fresh, broker):
    """A follower made after the backup that is restored: the old entity stayed, as unknown."""
    A, admin = fresh, setup_admin(fresh)
    node, other = A.mqtt.node(), "aaaaaa"
    listener, got = _listen(broker, "homeassistant/#")
    left, foreign = (f"homeassistant/binary_sensor/{n}/follower_6/config" for n in (node, other))
    for topic in (left, foreign):
        listener.publish(topic, json.dumps({"name": "Follower"}), qos=1, retain=True).wait_for_publish(5)
    admin.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    A.mqtt.step()
    assert _wait(lambda: A.mqtt.connected() and got.get(left) == "")
    assert got[foreign] and _wait(lambda: got.get(f"homeassistant/sensor/{node}/links/config"))
    A.mqtt._disconnect()
    listener.loop_stop()


# ------------------------------------------------------------------- 2.18.0
def test_the_main_server_sees_its_followers(pair):
    server, s, home, h, url = pair
    key = _sync_key(s, "Office Docker")
    row = lambda: s.get("/api/apikeys?scope=sync").get_json()["keys"][0]
    assert (row()["last_used"], row()["connected"], row()["last_app"]) == (0, False, "")
    _follow(home, h, url, key)
    assert row()["connected"] and row()["last_app"] == f"Docker {home.APP_VERSION}"
    with server.db() as c:
        c.execute("UPDATE api_keys SET last_used=last_used-1000")
    assert row()["last_used"] and not row()["connected"]


def test_what_a_follower_says_it_is(fresh):
    app = fresh._follower_app
    assert app("TileMark/2.18.0 (Home Assistant app)") == "Home Assistant app 2.18.0"
    assert app("TileMark/2.17.1") == "2.17.1"
    assert [app(x) for x in (None, "", "curl/8", "TileMark/2.18.0 (<b>)", "TileMark/" + "1" * 99)] == [""] * 5


def test_backup_sensors_only_with_backups(fresh, broker, monkeypatch):
    """In the Home Assistant app TileMark's own backup is off: "Last backup" stayed unknown."""
    A, admin = fresh, setup_admin(fresh)
    admin.post("/api/settings", json={"daily_backup": False})
    listener, got = _listen(broker)
    admin.post("/api/mqtt", json={"enabled": True, "host": "127.0.0.1", "port": broker})
    A.mqtt.step()
    node = A.mqtt.node()
    topic = f"homeassistant/sensor/{node}/last_backup/config"
    assert _wait(lambda: got.get(f"homeassistant/sensor/{node}/links/config") and A.mqtt.status["state"] == "connected") and not got.get(topic)
    assert admin.post("/api/backups").status_code == 200  # made by hand: there is one now
    A.mqtt.step()
    assert _wait(lambda: got.get(topic))
    for b in A.list_backups():
        os.remove(os.path.join(A.BACKUP_DIR, b))
    A.mqtt.step()
    assert _wait(lambda: got.get(topic) == "")
    admin.post("/api/settings", json={"daily_backup": True})
    A.mqtt.step()
    assert _wait(lambda: got.get(topic))
    A.mqtt._disconnect()
    listener.loop_stop()


# ------------------------------------------------------------------- 2.18.1
def test_sync_card_names_the_home_assistant_integration(fresh):
    """The card is called "Sync with another TileMark", and where sync keys are made it
    points to the TileMark integration for Home Assistant, which uses them too."""
    page = setup_admin(fresh).get("/").get_data(as_text=True)
    assert '<span class="st">Sync with another TileMark</span>' in page
    assert "Copy of another TileMark" not in page and "View only · copy of" not in page
    assert '<a href="https://github.com/sevagjb/ha-tilemark" target="_blank" rel="noopener">' in page


# ------------------------------------------------------------------- 2.19.0: the sensors through sync
def _status_key(s, name="HA integration"):
    r = s.post("/api/apikeys", json={"name": name, "scope": "sync", "status": True})
    assert r.status_code == 200, r.get_json()
    return {"Authorization": "Bearer " + r.get_json()["key"], "User-Agent": "HomeAssistant-TileMark/0.5.0"}


def test_status_only_for_a_key_made_for_the_integration(pair):
    server, s, home, h, url = pair
    c, bearer = server.app.test_client(), lambda k: {"Authorization": "Bearer " + k, "User-Agent": "HomeAssistant-TileMark/0.5.0"}
    where = "/api/sync/status"
    head = _status_key(s)
    r = c.get(where, headers=head)
    assert r.status_code == 200 and "no-store" in r.headers["Cache-Control"]
    d = r.get_json()
    assert (d["format"], d["version"], d["install"]) == ("tilemark-status", 1, server._install_mark())
    assert d["app"] == {"version": server.APP_VERSION, "model": "Docker"}
    assert c.get("/api/sync", headers=head).status_code == 200  # and the library, as with any sync key
    # nobody else: a mirror's key (whatever it says it is), an API key, a sign-in, nothing
    assert c.get(where, headers=bearer(_sync_key(s))).status_code == 403
    api = s.post("/api/apikeys", json={"name": "phone"}).get_json()["key"]
    assert c.get(where, headers=bearer(api)).status_code == 401
    assert c.get(where).status_code == 401 and s.get(where).status_code == 401
    # a key never becomes one, and only an admin makes them
    keys = {k["name"]: k for k in s.get("/api/apikeys?scope=sync").get_json()["keys"]}
    assert (keys["HA integration"]["status"], keys["Home Assistant"]["status"]) == (1, 0)
    s.patch(f"/api/apikeys/{keys['Home Assistant']['id']}", json={"name": "x", "status": True})
    assert [k["status"] for k in s.get("/api/apikeys?scope=sync").get_json()["keys"]] == [1, 0]
    s.post("/api/apikeys", json={"name": "add", "status": True})
    assert s.get("/api/apikeys").get_json()["keys"][1]["status"] == 0
    add_user(s, "bob")
    bob = sign_in(server, "bob", "userpass11")
    assert bob.post("/api/apikeys", json={"name": "b", "scope": "sync", "status": True}).status_code == 403
    assert bob.post("/api/apikeys", json={"name": "b", "scope": "sync"}).status_code == 200


def test_status_key_of_someone_who_is_no_longer_admin(fresh):
    A, admin = fresh, setup_admin(fresh)
    add_user(admin, "bob")
    bid = next(u["id"] for u in admin.get("/api/users").get_json()["users"] if u["username"] == "bob")
    admin.patch(f"/api/users/{bid}", json={"is_admin": True})
    head, c = _status_key(sign_in(A, "bob", "userpass11")), A.app.test_client()
    assert c.get("/api/sync/status", headers=head).status_code == 200
    admin.patch(f"/api/users/{bid}", json={"is_admin": False})
    assert c.get("/api/sync/status", headers=head).status_code == 403
    assert c.get("/api/sync", headers=head).status_code == 200


def test_another_tilemark_cannot_follow_with_the_key_of_the_integration(pair):
    server, s, home, h, url = pair
    key = _status_key(s)["Authorization"][7:]
    r = h.post("/api/follow", json={"action": "connect", "url": url, "key": key})
    assert r.status_code == 400 and r.get_json()["error"] == home.FOLLOW_HA_KEY
    # one that is already following and gets that key: told that it needs another one
    _follow(home, h, url, _sync_key(s))
    home.set_user_setting(1, "follow_key", key)
    assert home.follow_sync(1, force=True) is False and home._follow_status(1)["state"] == "key"
    for path in ("/api/sync", "/api/sync/status", "/api/sync/pictures/x.webp"):
        r = server.app.test_client().get(path, headers={"Authorization": "Bearer " + key, "User-Agent": home.FOLLOW_AGENT})
        assert r.status_code == 401 and r.get_json()["integration"] == 1, path
    assert s.get("/api/apikeys?scope=sync").get_json()["keys"][0]["last_used"] == 0  # and it doesn't count as used


def test_every_mqtt_entity_is_in_the_status(pair, monkeypatch):
    """With everything in use: each entity of MQTT has its value in /api/sync/status, and the same one."""
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    s.post("/api/links", json={"url": "https://b.example"})
    head, c = _status_key(s), server.app.test_client()
    get = lambda: c.get("/api/sync/status", headers=head).get_json()
    s.post("/api/settings", json={"daily_backup": False})
    d = get()
    assert (d["links"], d["broken"], d["last_check"], d["link_check"], d["backup"], d["clouds"], d["following"]) == (2, 0, None, None, None, [], None)
    server.daily_backup()
    server.set_setting("cloud_onedrive", json.dumps({"cid": "1", "refresh": "x", "account": "alex@example.com", "folder": "f", "last": 1000000000,
                                                     "mark": "", "fails": 0, "retry": 0, "problem": "", "login": False}))
    server.set_setting("cloud_google", json.dumps({"cid": "2", "refresh": "x", "account": "", "folder": "f", "last": 0,
                                                   "mark": "", "fails": 0, "retry": 0, "problem": "", "login": True}))
    server.set_user_setting(1, "follow", json.dumps({"cid": "1", "url": "https://links.example.com", "name": "x", "tag": "", "last": 1000000000,
                                                     "next": 0, "fails": 0, "problem": "", "key_bad": False, "own": 0}))
    monkeypatch.setattr(server, "_online", lambda: True)
    monkeypatch.setattr(server, "_check_one", lambda link_id, u, unreachable=None: unreachable.append(link_id) if "a." in u else None)
    assert server.run_link_check() and _wait(lambda: not server._check["running"])
    d = get()
    assert d["broken"] == 1 and d["link_check"] == {"finished": d["last_check"], "checked": 2, "broken": 1, "new_broken": 1}
    assert d["backup"]["last"] and d["backup"]["encrypted"] is False
    assert d["clouds"] == [
        {"id": "onedrive", "name": "OneDrive", "connected": True, "last_upload": "2001-09-09T01:46:40Z"},
        {"id": "google", "name": "Google Drive", "connected": False, "last_upload": None}]
    assert d["following"] == {"connected": True, "address": "links.example.com", "last_sync": "2001-09-09T01:00:00Z"}
    kid = d["followers"][0]["id"]
    assert d["followers"] == [{"id": kid, "name": "HA integration", "connected": True, "address": "127.0.0.1", "this_key": True}]
    assert not any(x in json.dumps(d) for x in ("alex@", "a.example", "b.example", "sevag"))  # no account, no links
    # MQTT: a new entity there has to be added to the status, and here
    entities = {t.split("/")[-2] for t in server.mqtt.discovery("homeassistant")}
    assert entities == {"links", "broken", "last_check", "link_check", "last_backup", "backup_encryption", "onedrive", "onedrive_last",
                        "google", "google_last", "main_server", "follows", "last_sync", f"follower_{kid}"}
    on = lambda x: "ON" if x else "OFF"
    assert server.mqtt.stats() == {
        "links": d["links"], "broken": d["broken"], "last_check": d["last_check"], "last_backup": d["backup"]["last"],
        "backup_encryption": "OFF", "onedrive": "ON", "onedrive_last": d["clouds"][0]["last_upload"], "google": "OFF", "google_last": None,
        "main_server": on(d["following"]["connected"]), "follows": d["following"]["address"], "last_sync": d["following"]["last_sync"],
        "followers": {str(kid): {"state": "ON", "address": "127.0.0.1"}}}


def test_status_leaves_the_library_alone(pair):
    """Its values change often: they have a tag of their own, and don't make the library come again."""
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    head, c = _status_key(s), server.app.test_client()
    ask = lambda path, tag="": c.get(path, headers={**head, "If-None-Match": tag})
    c.get("/api/sync/status", headers=head)  # the key itself counts as connected from now on
    lib, st = ask("/api/sync").headers["ETag"], ask("/api/sync/status").headers["ETag"]
    assert ask("/api/sync", lib).status_code == 304 and ask("/api/sync/status", st).status_code == 304
    _sync_key(s, "Office Docker")
    assert ask("/api/sync", lib).status_code == 304 and ask("/api/sync/status", st).status_code == 200


def test_sync_keys_from_before_2_19_have_no_status(tmp_path):
    A = load_app(tmp_path)
    key = _sync_key(setup_admin(A))
    con = sqlite3.connect(A.DB_PATH)
    con.execute("ALTER TABLE api_keys DROP COLUMN status")
    con.commit()
    con.close()
    c, head = load_app(tmp_path).app.test_client(), {"Authorization": "Bearer " + key}
    assert c.get("/api/sync", headers=head).status_code == 200
    assert c.get("/api/sync/status", headers=head).status_code == 403


# ------------------------------------------------------------------- 2.19.2
def test_own_links_survive_a_stop_that_goes_wrong(pair, monkeypatch):
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    h.post("/api/links", json={"url": "https://mine.example", "note": "keep"})
    old = _library(h)
    _follow(home, h, url, _sync_key(s))
    real = home.restore_backup
    monkeypatch.setattr(home, "restore_backup", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    r = h.post("/api/follow", json={"action": "stop", "keep": "own"})
    assert r.status_code == 500 and "still kept" in r.get_json()["error"]
    st = h.get("/api/follow").get_json()["following"]
    assert st["own"] == 1 and _library(h) == _library(s)  # nothing changed, and it still follows
    home.follow_sync(1, force=True)
    assert h.get("/api/follow").get_json()["following"]["state"] == "connected"
    monkeypatch.setattr(home, "restore_backup", real)
    assert h.post("/api/follow", json={"action": "stop", "keep": "own"}).status_code == 200
    assert _library(h) == old and not os.path.exists(home._follow_aside(1))


def test_a_file_left_by_an_earlier_stop_is_never_thrown_away(pair):
    server, s, home, h, url = pair
    os.makedirs(home.FOLLOW_DIR, exist_ok=True)
    with open(home._follow_aside(1), "wb") as f:
        f.write(b"the only copy")
    _follow(home, h, url, _sync_key(s))
    kept = [n for n in os.listdir(home.FOLLOW_DIR) if n != "1.zip"]
    assert len(kept) == 1 and open(os.path.join(home.FOLLOW_DIR, kept[0]), "rb").read() == b"the only copy"


@pytest.mark.parametrize("how", ["disk", "reset"])
def test_links_put_aside_are_in_full_backups(pair, how):
    """After a new disk or a reset, a restore brings them back too."""
    server, s, home, h, url = pair
    s.post("/api/links", json={"url": "https://a.example"})
    h.post("/api/links", json={"url": "https://mine.example"})
    old = _library(h)
    _follow(home, h, url, _sync_key(s))
    if how == "disk":
        name = os.path.basename(home.daily_backup())
        os.remove(home._follow_aside(1))
    else:
        name = h.post("/api/reset", json={"confirm": "RESET", "password": "adminpass1"}).get_json()["safety"]
        assert not home._asides()
        setup_admin(home, "someone")
    home.restore_full_backup(name)
    h = sign_in(home, "ha", "adminpass1")
    assert h.get("/api/follow").get_json()["following"]["own"] == 1
    assert h.post("/api/follow", json={"action": "stop", "keep": "own"}).status_code == 200
    assert _library(h) == old


def test_a_restore_never_gives_put_aside_links_to_someone_else(fresh):
    """A backup from before 2.19.2 has none of these files, and a number can be another person there."""
    A = fresh
    admin = setup_admin(A)
    add_user(admin, "bob")
    name = os.path.basename(A.daily_backup())
    with A.db() as c:
        c.execute("UPDATE users SET username='carol' WHERE username='bob'")
    os.makedirs(A.FOLLOW_DIR, exist_ok=True)
    for uid in (1, 2):
        open(A._follow_aside(uid), "wb").close()
    A.restore_full_backup(name)
    assert list(A._asides()) == [1]


def test_removed_keys_stay_removed_after_a_restore(fresh):
    A = fresh
    admin = setup_admin(A)
    lost, kept = (admin.post("/api/apikeys", json={"name": n}).get_json() for n in ("lost phone", "laptop"))
    sync = admin.post("/api/apikeys", json={"name": "old copy", "scope": "sync"}).get_json()
    dev = SoftAuthenticator()
    add_passkey(admin, dev)
    name = os.path.basename(A.daily_backup())
    for k in (lost, sync):
        assert admin.delete(f"/api/apikeys/{k['id']}").status_code == 200
    cid = admin.get("/api/passkeys").get_json()["passkeys"][0]["id"]
    assert admin.delete(f"/api/passkeys/{cid}").status_code == 200
    later = admin.post("/api/apikeys", json={"name": "made later"}).get_json()
    safety = A.restore_full_backup(name)["safety"]
    c = A.app.test_client()
    use = lambda k, path="/api/groups": c.get(path, headers={"Authorization": "Bearer " + k["key"]}).status_code
    assert (use(lost), use(kept), use(sync, "/api/sync"), use(later)) == (401, 200, 401, 401)
    assert passkey_sign_in(A, dev)[1].status_code != 200
    A.restore_full_backup(safety)  # undoing the restore brings back what nobody removed
    assert (use(lost), use(kept), use(later)) == (401, 200, 200)


def test_restore_leaves_no_pictures_behind(fresh):
    A = fresh
    admin = setup_admin(A)
    name = os.path.basename(A.daily_backup())
    lid = admin.post("/api/links", json={"url": "https://a.example"}).get_json()["id"]
    _picture(A, lid, "red")
    A.restore_full_backup(name)
    assert os.listdir(A.THUMB_DIR) == []


def test_an_address_changed_during_the_fetch_or_the_check(fresh, monkeypatch):
    A = fresh
    c = setup_admin(A)
    lid = c.post("/api/links", json={"url": "https://typo.example/a"}).get_json()["id"]

    def scrape(url, headers):
        if "typo" in url:  # the address is corrected while this page is fetched
            assert c.patch(f"/api/links/{lid}", json={"url": "https://right.example/a"}).status_code == 200
        return {"title": "Wrong" if "typo" in url else "Right", "desc": "", "images": [], "icons": [], "final": url}
    monkeypatch.setattr(A, "_scrape", scrape)
    monkeypatch.setattr(A, "_oembed", lambda url: ("", ""))
    monkeypatch.setattr(A, "_download", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    link = lambda: c.get("/api/state").get_json()["links"][0]
    A.fetch_meta(lid)
    assert link()["title"] != "Wrong" and link()["status"] == "pending"
    A.fetch_meta(lid)
    assert link()["title"] == "Right"
    assert A._mark(lid, "https://typo.example/a", True) is False and link()["broken"] == 0
    assert A._mark(lid, "https://right.example/a", True) is True and link()["broken"] == 1


def test_bookmarks_with_missing_closing_tags(fresh):
    parse = lambda t: list(fresh.parse_bookmarks_html(t))
    assert parse('<DL><p><DT><H3 A="1">Work</H3><DL><p><DT><A HREF="https://a.example" ICON="data:x">A &amp; <b>B</b></A><DT><A HREF="https://b.example">B'
                 '<DT><H3>Sub</H3><DL><DT><A HREF="https://c.example">C</A></DL></DL><DT><A HREF="https://d.example">D</A></DL>') == [
        ("https://a.example", "A & B", ("Work",)), ("https://b.example", "BSub", ("Work",)), ("https://c.example", "C", ("Work",)),
        ("https://d.example", "D", ())]
    assert parse('<a class="x" href="https://e.example"><h3>Title</h3></a><a name="no">x</a>') == [("https://e.example", "Title", ())]
    for piece in ('<a href="http://x.y">', "<a ", "<a href=", "<h3>", "<h3", "<dl>", "<", '<a href="'):
        t = time.time()
        text = piece * (1_000_000 // len(piece))
        parse(text), parse("<a href='http://x.y'>" + text + "</a>")
        assert time.time() - t < 10, piece  # was minutes to hours


def test_a_large_import_is_quick_and_lists_every_duplicate(fresh):
    c = setup_admin(fresh)
    text = "\n".join(f"https://s{i}.example/p" for i in range(6000))
    t = time.time()
    assert c.post("/api/import", data={"text": text}).get_json()["added"] == 6000
    assert len(c.post("/api/import", data={"text": text}).get_json()["duplicates"]) == 6000
    assert time.time() - t < 10


def test_a_follower_that_says_how_often_it_asks(fresh):
    A = fresh
    s = setup_admin(A)
    head = {"Authorization": "Bearer " + _sync_key(s), "User-Agent": "HomeAssistant-TileMark/0.6.0"}
    row = lambda: s.get("/api/apikeys?scope=sync").get_json()["keys"][0]

    def ask(every, ago):
        with A.db() as c:
            c.execute("UPDATE api_keys SET last_used=0")
        assert A.app.test_client().get("/api/sync", headers={**head, **({"X-TileMark-Interval": every} if every else {})}).status_code == 200
        with A.db() as c:
            c.execute("UPDATE api_keys SET last_used=last_used-?", (ago,))
        return row()["connected"]
    assert ask("3600", 3 * 3600) and not ask("3600", 3 * 3600 + 100)
    assert not ask("", 1000) and not ask("60", 1000) and ask("60", 800)
    assert not ask("999999", 4 * 86400) and not ask("x", 1000) and not ask("-5", 1000)


def test_sync_tag_that_a_proxy_marked_as_weak(fresh):
    head = {"Authorization": "Bearer " + _sync_key(setup_admin(fresh))}
    c = fresh.app.test_client()
    tag = c.get("/api/sync", headers=head).headers["ETag"]
    assert c.get("/api/sync", headers={**head, "If-None-Match": "W/" + tag}).status_code == 304


def test_two_links_that_become_the_same_address_in_a_copy(fresh):
    A = fresh
    c = setup_admin(A)
    A.set_user_setting(1, "follow", json.dumps({"cid": "z", "url": "https://m", "name": "", "tag": "", "last": 0, "next": 0, "fails": 0,
                                                "problem": "", "key_bad": False, "own": 0}))
    data = lambda second: {"groups": [], "links": [{"id": 1, "url": "https://e.example/a"}, {"id": 2, "url": second}]}
    urls = lambda: sorted(l["url"] for l in c.get("/api/state").get_json()["links"])
    A._follow_apply(1, "z", data("https://e.example/b"))
    A._follow_apply(1, "z", data("https://e.example/a?utm_source=x"))
    assert urls() == ["https://e.example/a"]
    A._follow_apply(1, "z", data("https://e.example/b"))
    assert urls() == ["https://e.example/a", "https://e.example/b"]


def test_visit_link_behind_an_https_proxy(fresh):
    c = setup_admin(fresh)
    c.post("/api/mqtt", json={"name": "x"}, headers={"X-Forwarded-Proto": "https"})
    assert fresh.get_setting("mqtt_url") == "https://localhost"
