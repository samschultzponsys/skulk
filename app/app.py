#!/usr/bin/env python3
"""
Skulk - a lightweight IP allocation / device tracking tool.

- Pulls clients from a network controller / router (UniFi, TP-Link Omada,
  Alta Labs Route10, OpenWrt, MikroTik, OPNsense, Pi-hole, AdGuard Home,
  Technitium - see platforms.py).
- Optional two-way sync with the GitHub Issues of a repo (issues.py).
- Organizes them into color-coded pools you define in the UI; devices whose IP
  falls inside a pool's subnet can be sorted into it automatically.
- New/unknown devices with no matching pool land in the gray "Unallocated" pool.
- Offline devices grey out; after a grace period unlocked, non-reserved ones
  fall back to Unallocated so the IP stays visible. Locked devices never move.
- Duplicate IPs are flagged (only live claims count - stale history doesn't).
- Everything exportable to CSV so you can leave your DHCP server behind later.

Single-file Flask app (+ platforms.py). SQLite for storage. No frontend build.
"""

import csv
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests
import urllib3
from flask import (Flask, g, has_request_context, jsonify, request, Response,
                   send_from_directory, redirect)

import addresses
import alerts
import auth
import branding
import history
import issues
import prowl
import vendors

from platforms import (
    PlatformError, UniFiError, PLATFORMS, all_fields, make_platform, normalize_mac,
    platform_catalog, platform_fields, to_unix,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

DB_PATH = os.environ.get("IPAM_DB", "/data/ipam.db")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")
DATA_DIR = os.path.dirname(os.path.abspath(DB_PATH))
IMAGE_FONTS_DIR = os.path.join(STATIC_DIR, "fonts")      # baked into the image
DATA_FONTS_DIR = os.path.join(DATA_DIR, "fonts")          # drop-in, no rebuild
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
BRANDING_DIR = os.path.join(DATA_DIR, "branding")         # uploaded icon
BACKUPS_KEPT = 10

app = Flask(__name__, static_folder=None)

DEFAULT_POOL_COLOR = "#6b7280"  # gray
DEFAULT_APP_NAME = "SKULK"
SYNC_UNITS = {"minutes": 1, "hours": 60, "days": 1440}


# ----------------------------------------------------------------------------
# Version + changelog (CHANGELOG.md is the single source of truth)
# ----------------------------------------------------------------------------
#   Versions are always MAJOR.MINOR with a single-digit minor: 1.0 ... 1.9, 2.0.
#   The newest "## x.y" heading in CHANGELOG.md is the running version; the
#   GitHub Action reads the same heading to tag the image.

_VER_HEAD = re.compile(r"^##\s+\[?v?(\d+\.\d+)\]?(.*)$")


def load_changelog():
    for d in (APP_DIR, os.path.dirname(APP_DIR)):
        path = os.path.join(d, "CHANGELOG.md")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return parse_changelog(fh.read())
    return []


def parse_changelog(text):
    entries, cur = [], None
    for line in text.splitlines():
        m = _VER_HEAD.match(line.strip())
        if m:
            cur = {"version": m.group(1),
                   "date": m.group(2).strip(" -–—()[]"),
                   "body": []}
            entries.append(cur)
        elif cur is not None:
            cur["body"].append(line.rstrip())
    for e in entries:
        e["body"] = "\n".join(e["body"]).strip()
    return entries


CHANGELOG = load_changelog()
VERSION = CHANGELOG[0]["version"] if CHANGELOG else "0.0"


def version_key(v):
    try:
        major, minor = str(v).strip().lstrip("v").split(".")
        return (int(major), int(minor))
    except ValueError:
        return (-1, -1)


# ----------------------------------------------------------------------------
# Sessions + auth (see auth.py for the LAN/WAN method rules)
# ----------------------------------------------------------------------------
#   IPAM_SECRET_KEY          session-signing secret (else persisted in DB)
#   Session length / Secure cookie are Security settings (auth.py applies them).
def _env_bool(name, default=""):
    return os.environ.get(name, default).lower() in ("1", "true", "yes", "on")



# Update check: which image to look at, and a hard off-switch
DEFAULT_UPDATE_IMAGE = "ghcr.io/samschultzponsys/skulk-ipam"
DEFAULT_UPDATE_REPO = "samschultzponsys/skulk"
UPDATE_CHECK_ALLOWED = os.environ.get("IPAM_UPDATE_CHECK", "true").lower() not in ("0", "false", "no", "off")
UPDATE_TTL = 6 * 3600

app.config.update(
    SESSION_COOKIE_NAME="skulk_session",
    SESSION_COOKIE_HTTPONLY=True,
    # Lax (not Strict) so the session survives the top-level redirect back
    # from the OIDC provider
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=False,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)
# fallback secret so sessions never crash before configure_secret() runs
app.secret_key = secrets.token_hex(32)
auth.init_app(app)
branding.register(app, lambda: get_db(), lambda db, k, d=None: get_setting(db, k, d),
                  lambda db, k, v: set_setting(db, k, v), BRANDING_DIR)
issues.register(app, lambda: get_db(), lambda db, k, d=None: get_setting(db, k, d),
                lambda db, k, v: set_setting(db, k, v),
                lambda db: (lambda c: (c[1], c[2], "github_token" in c[3]))(update_config(db)),
                lambda db: get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME)


def configure_secret():
    """Stable session secret: env override, else a value persisted in the DB so
    logins survive restarts. Called at startup after init_db()."""
    env = os.environ.get("IPAM_SECRET_KEY", "").strip()
    if env:
        app.secret_key = env
        return
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        val = get_setting(db, "secret_key", "")
        if not val:
            val = secrets.token_hex(32)
            set_setting(db, "secret_key", val)
            db.commit()
        app.secret_key = val


# ----------------------------------------------------------------------------
# DB helpers
# ----------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


SETTING_DEFAULTS = {
    "platform": "unifi",
    "grace_days": "7",
    "auto_sync_minutes": "0",
    "auto_sync_value": "0",
    "auto_sync_unit": "minutes",
    "auto_pool_new": "1",          # new devices go straight into a matching pool
    "auto_pool_every_sync": "0",   # re-sort every unlocked device on every sync
    "lock_reserved": "1",          # lock devices the controller has a reservation for
    "prune_days": "0",             # forget stale offline clients after N days (0 = never)
    "theme": "dark",
    "font_size": "18",
    "app_name": DEFAULT_APP_NAME,
    "font_logo": "",
    "font_head": "",
    "font_body": "",
    "update_check": "1",
    "logo_style": json.dumps(branding.LOGO_DEFAULT),
    "icon_style": json.dumps(branding.ICON_DEFAULT),
    "icon_version": "1",
    "pool_usage": "1",             # usage bars, subnet map and the free-IP finder
    "mac_vendors": "1",            # show the device maker from the MAC address
    "alerts_config": json.dumps(alerts.DEFAULT),   # off until switched on
    "alerts_token": "",            # write-only
    "device_history": "1",         # timeline per device + activity feed
    "history_days": "90",          # prune history older than this (0 = keep)
    "prowl_config": json.dumps(prowl.DEFAULT),     # off until switched on
    "prowl_status": "{}",
}


def backup_db(reason):
    """Consistent copy of the live DB into /data/backups (sqlite backup API, so
    it's safe even mid-write). Keeps the newest BACKUPS_KEPT files."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(BACKUP_DIR, f"ipam-{reason}-{stamp}.db")
    with closing(sqlite3.connect(DB_PATH)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)
    olds = sorted((f for f in os.listdir(BACKUP_DIR) if f.startswith("ipam-") and f.endswith(".db")),
                  key=lambda f: os.path.getmtime(os.path.join(BACKUP_DIR, f)))
    for f in olds[:-BACKUPS_KEPT]:
        try:
            os.remove(os.path.join(BACKUP_DIR, f))
        except OSError:
            pass
    return dest


def init_db():
    """Create / migrate the schema. Migrations are additive only (new tables,
    new columns, new settings with INSERT OR IGNORE) so an existing /data/ipam.db
    always carries forward; before migrating to a new app version the DB is
    backed up to /data/backups."""
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    existed = os.path.isfile(DB_PATH) and os.path.getsize(DB_PATH) > 0
    if existed:
        with closing(sqlite3.connect(DB_PATH)) as db:
            has_settings = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone()
            prev = (db.execute("SELECT value FROM settings WHERE key='app_version'").fetchone()
                    if has_settings else None)
        prev = prev[0] if prev else "pre-1.1"
        if prev != VERSION:
            try:
                path = backup_db(f"v{prev}")
                print(f"[db] upgrading {prev} -> {VERSION}; backup at {path}", flush=True)
            except Exception as e:  # a failed backup must not block startup
                print(f"[db] WARNING: pre-upgrade backup failed: {e}", flush=True)

    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS pools (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                name       TEXT NOT NULL,
                color      TEXT NOT NULL DEFAULT '#6b7280',
                subnets    TEXT NOT NULL DEFAULT '',
                notes      TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_default INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS devices (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                mac        TEXT UNIQUE,
                name       TEXT NOT NULL DEFAULT '',
                hostname   TEXT NOT NULL DEFAULT '',
                ip         TEXT NOT NULL DEFAULT '',
                pool_id    INTEGER NOT NULL,
                source     TEXT NOT NULL DEFAULT 'manual',
                is_online  INTEGER NOT NULL DEFAULT 1,
                is_reserved INTEGER NOT NULL DEFAULT 0,
                locked     INTEGER NOT NULL DEFAULT 0,
                notes      TEXT NOT NULL DEFAULT '',
                first_seen INTEGER,
                last_seen  INTEGER,
                FOREIGN KEY (pool_id) REFERENCES pools(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS excluded (
                mac         TEXT PRIMARY KEY,
                name        TEXT NOT NULL DEFAULT '',
                ip          TEXT NOT NULL DEFAULT '',
                excluded_at INTEGER
            );
            """
        )
        # Ensure a default pool exists
        row = db.execute("SELECT id FROM pools WHERE is_default = 1").fetchone()
        if not row:
            db.execute(
                "INSERT INTO pools (name, color, subnets, notes, sort_order, is_default) "
                "VALUES (?,?,?,?,?,1)",
                ("Unallocated", DEFAULT_POOL_COLOR, "", "New / unsorted devices land here", -1),
            )
        # Lightweight migrations for existing databases
        cols = {r[1] for r in db.execute("PRAGMA table_info(devices)").fetchall()}
        if "locked" not in cols:
            db.execute("ALTER TABLE devices ADD COLUMN locked INTEGER NOT NULL DEFAULT 0")
        # 1.8: locks set by "lock reserved devices" (vs. by hand), so they can be
        # lifted again when the reservation goes away on the controller
        if "auto_locked" not in cols:
            db.execute("ALTER TABLE devices ADD COLUMN auto_locked INTEGER NOT NULL DEFAULT 0")
            if setting_bool(db, "lock_reserved", True):
                lock_reserved_devices(db)
        # 1.2: per-pool header style + hide-when-empty
        pcols = {r[1] for r in db.execute("PRAGMA table_info(pools)").fetchall()}
        if "hide_empty" not in pcols:
            db.execute("ALTER TABLE pools ADD COLUMN hide_empty INTEGER NOT NULL DEFAULT 0")
        if "style" not in pcols:
            db.execute("ALTER TABLE pools ADD COLUMN style TEXT NOT NULL DEFAULT '{}'")
        # 2.0: addresses the free-IP finder must never suggest (gateway, DHCP range)
        if "skip_ips" not in pcols:
            db.execute("ALTER TABLE pools ADD COLUMN skip_ips TEXT NOT NULL DEFAULT ''")
        # 1.2: WAL lets the web server (now multi-threaded) read while a sync writes
        db.execute("PRAGMA journal_mode=WAL")
        # 1.7: local copy of the repo's GitHub issues + the outbox of unsent
        # changes (after the WAL switch, which can't happen inside a transaction)
        issues.init_db(db)
        # 2.1: device history + Prowl mode finds
        history.init_db(db)
        prowl.init_db(db)

        # 1.1: auto-sync became value + unit; derive them from the old minutes
        have = {r[0] for r in db.execute("SELECT key FROM settings").fetchall()}
        if "auto_sync_value" not in have:
            mins = int((get_setting(db, "auto_sync_minutes", "0") or "0").strip() or 0)
            unit = "days" if mins and mins % 1440 == 0 else "hours" if mins and mins % 60 == 0 else "minutes"
            set_setting(db, "auto_sync_value", mins // SYNC_UNITS[unit])
            set_setting(db, "auto_sync_unit", unit)

        # 1.1: MACs are stored in one canonical form (aa:bb:cc:dd:ee:ff) so a
        # controller reporting AA-BB-.. can't create a second row for a device
        for table, key in (("devices", "id"), ("excluded", "mac")):
            for r in db.execute(f"SELECT {key} AS k, mac FROM {table} WHERE mac IS NOT NULL").fetchall():
                norm = normalize_mac(r["mac"])
                if norm and norm != r["mac"] and not db.execute(
                        f"SELECT 1 FROM {table} WHERE mac=?", (norm,)).fetchone():
                    db.execute(f"UPDATE {table} SET mac=? WHERE {key}=?", (norm, r["k"]))

        # 1.9: renamed from Spazcat IPAM to Skulk. Settings that still hold the
        # old defaults move to the new ones; anything customised is left alone.
        for key, old, new in (
                ("app_name", "spazcat ipam", DEFAULT_APP_NAME),
                ("update_image", "ghcr.io/samschultzponsys/spazcat-ipam", DEFAULT_UPDATE_IMAGE),
                ("update_repo", "samschultzponsys/spazcat-ipam", DEFAULT_UPDATE_REPO),
                ("issues_repo", "samschultzponsys/spazcat-ipam", DEFAULT_UPDATE_REPO)):
            cur = get_setting(db, key, None)
            if cur is not None and str(cur).strip().lower() == old:
                set_setting(db, key, new)

        # default settings (never overwrite what's there)
        defaults = dict(SETTING_DEFAULTS)
        for f in all_fields().values():
            defaults.setdefault(f["key"], f["default"])
        for k, v in defaults.items():
            db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?,?)", (k, v))
        set_setting(db, "app_version", VERSION)
        db.commit()
    # security settings live in the same DB; creates the admin user on first run
    auth.bootstrap(DB_PATH)


def get_setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(db, key, value):
    db.execute(
        "INSERT INTO settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def setting_int(db, key, default=0):
    try:
        return int(float(get_setting(db, key, str(default)) or default))
    except (TypeError, ValueError):
        return default


def setting_bool(db, key, default=False):
    v = get_setting(db, key, None)
    if v is None:
        return default
    return str(v).lower() in ("1", "true", "yes", "on")


def default_pool_id(db):
    row = db.execute("SELECT id FROM pools WHERE is_default=1").fetchone()
    return row[0] if row else None


def now_ts():
    return int(time.time())


# ----------------------------------------------------------------------------
# IP / subnet helpers
# ----------------------------------------------------------------------------

def validate_subnets(raw):
    """Parse a comma/whitespace separated list of CIDRs. Returns
    (normalized_str, error_or_None). Empty input is allowed (no error).
    Every token must be strict CIDR notation, e.g. 10.0.1.0/24."""
    raw = (raw or "").strip()
    if not raw:
        return "", None
    tokens = [t for t in raw.replace(",", " ").split() if t]
    norm = []
    for t in tokens:
        if "/" not in t:
            return None, f"'{t}' needs a CIDR prefix, e.g. {t}/24"
        try:
            net = ipaddress.ip_network(t, strict=False)
        except ValueError:
            return None, f"'{t}' is not valid CIDR notation"
        norm.append(str(net))
    return ", ".join(norm), None


def subnet_sort_key(subnets):
    """Sortable key from the first CIDR's network address. Pools with no valid
    subnet sort last."""
    raw = (subnets or "").strip()
    if raw:
        first = raw.replace(",", " ").split()[0]
        try:
            net = ipaddress.ip_network(first, strict=False)
            return (0, int(net.network_address))
        except ValueError:
            pass
    return (1, 0)


def ip_sort_key(ip):
    try:
        return (0, int(ipaddress.ip_address((ip or "").strip())))
    except ValueError:
        return (1, 0)


def pool_networks(db):
    """[(network, pool_id, sort_order)] for every CIDR on every pool."""
    nets = []
    for p in db.execute("SELECT id, subnets, sort_order FROM pools").fetchall():
        for tok in (p["subnets"] or "").replace(",", " ").split():
            try:
                nets.append((ipaddress.ip_network(tok, strict=False), p["id"], p["sort_order"]))
            except ValueError:
                continue
    return nets


def match_pool(nets, ip):
    """Pool whose subnet contains ip. The most specific prefix wins, so a /28
    carved out of a /24 claims its devices; ties go to pool order."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return None
    best = None
    for net, pid, so in nets:
        if addr.version == net.version and addr in net:
            key = (-net.prefixlen, so, pid)
            if best is None or key < best[0]:
                best = (key, pid)
    return best[1] if best else None


def is_stale(d, grace_cutoff):
    """Offline past the grace window with nothing pinning it: these belong in
    Unallocated, so auto-sort must not pull them back into a pool."""
    return (not d["is_online"] and not d["is_reserved"] and not d["locked"]
            and d["source"] != "manual" and (d["last_seen"] or 0) < grace_cutoff)


def sort_devices(db, only_pool=None, who=None):
    """Move every unlocked, non-stale device into the pool its IP matches.
    Devices with no matching pool stay where they are. Returns the count moved."""
    nets = pool_networks(db)
    if not nets:
        return 0
    names = pool_names(db)
    on = history.enabled(db)
    who = who or actor()
    cutoff = now_ts() - setting_int(db, "grace_days", 7) * 86400
    moved = 0
    for d in db.execute("SELECT * FROM devices WHERE locked=0").fetchall():
        if is_stale(d, cutoff):
            continue
        target = match_pool(nets, d["ip"])
        if target is None or target == d["pool_id"]:
            continue
        if only_pool is not None and target != only_pool:
            continue
        db.execute("UPDATE devices SET pool_id=? WHERE id=?", (target, d["id"]))
        history.record(db, d, "pool", f"{names.get(d['pool_id'], '?')} → {names.get(target, '?')} "
                       "(matches its subnet)", who, on)
        moved += 1
    return moved


# ----------------------------------------------------------------------------
# Pool header style
# ----------------------------------------------------------------------------
# Stored as JSON on the pool row; anything unknown or out of range is dropped
# and the default used, so a hand-edited DB or old client can't break the UI.

POOL_STYLE_DEFAULTS = {
    "font": "",            # font id from Settings -> Appearance; "" = the global header font
    "size": 100,           # % of the base text size
    "bold": True,
    "italic": False,
    "uppercase": False,
    "spacing": 1,          # letter spacing, px
    "name_color": "",      # "" = normal text color
    "tint": 12,            # header background strength, % of the pool color
    "show_dot": True,
    "show_subnets": True,
    "show_notes": True,
    "show_count": True,
}
_POOL_STYLE_RANGES = {"size": (60, 250), "spacing": (0, 12), "tint": (0, 60)}


def clean_pool_style(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for k, dflt in POOL_STYLE_DEFAULTS.items():
        v = raw.get(k, dflt)
        if isinstance(dflt, bool):
            v = bool(v)
        elif isinstance(dflt, int):
            try:
                lo, hi = _POOL_STYLE_RANGES[k]
                v = min(hi, max(lo, int(float(v))))
            except (TypeError, ValueError):
                v = dflt
        elif k == "name_color":
            v = v if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else ""
        else:
            v = str(v or "")[:80]
        out[k] = v
    return out


def load_pool_style(text):
    try:
        return clean_pool_style(json.loads(text or "{}"))
    except ValueError:
        return dict(POOL_STYLE_DEFAULTS)


# ----------------------------------------------------------------------------
# Platform config
# ----------------------------------------------------------------------------

def platform_config(db, pid, overrides=None):
    """Stored settings for a platform's fields, with non-empty overrides (from
    an unsaved settings form) layered on top. Blank secrets keep the stored one."""
    cls = PLATFORMS.get(pid)
    if not cls:
        raise PlatformError(f"Unknown platform '{pid}'")
    cfg = {}
    for f in platform_fields(cls):
        cfg[f["key"]] = get_setting(db, f["key"], f["default"])
        if overrides and f["key"] in overrides:
            v = overrides[f["key"]]
            if f["kind"] == "checkbox":
                cfg[f["key"]] = "1" if v in (True, 1, "1", "true", "on") else "0"
            elif v not in (None, ""):
                cfg[f["key"]] = str(v)
    return cfg


def build_platform_from_settings(db):
    pid = get_setting(db, "platform", "unifi")
    return make_platform(pid, platform_config(db, pid))


# ----------------------------------------------------------------------------
# Fonts
# ----------------------------------------------------------------------------
# Font files dropped into app/static/fonts/ (committed to GitHub -> baked into
# the image) or /data/fonts/ (runtime drop-in, no rebuild) become selectable
# for the logo, headers and body text in Settings -> Appearance.

FONT_FORMATS = {".otf": "opentype", ".ttf": "truetype", ".woff": "woff", ".woff2": "woff2"}
MONO_STACK = '"JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, monospace'
BUILTIN_FONTS = [
    {"id": "mono", "label": "Monospace", "css": MONO_STACK, "kind": "builtin"},
    {"id": "sans", "label": "System sans-serif", "kind": "builtin",
     "css": 'system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif'},
    {"id": "serif", "label": "System serif", "kind": "builtin",
     "css": 'Georgia, Cambria, "Times New Roman", serif'},
]


def _font_slug(stem):
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "font"


def font_files():
    """Selectable font files. A /data/fonts file overrides a baked-in one with
    the same name."""
    found = {}
    for origin, folder, url_base in (("image", IMAGE_FONTS_DIR, "/static/fonts/"),
                                     ("data", DATA_FONTS_DIR, "/fonts/")):
        if not os.path.isdir(folder):
            continue
        for fname in sorted(os.listdir(folder)):
            stem, ext = os.path.splitext(fname)
            if ext.lower() not in FONT_FORMATS:
                continue
            slug = _font_slug(stem)
            label = re.sub(r"[_\-]+", " ", stem).strip()
            found[slug] = {
                "id": f"file:{slug}",
                "label": label[:1].upper() + label[1:],
                "family": f"ipamf-{slug}",
                "css": f'"ipamf-{slug}", {MONO_STACK}',
                "url": url_base + quote(fname),
                "format": FONT_FORMATS[ext.lower()],
                "origin": origin,
                "kind": "file",
            }
    return sorted(found.values(), key=lambda f: f["label"].lower())


def default_font_id(slot, files):
    if slot == "logo":
        # keep the original look: the Ethnocentric wordmark when it's present
        for f in files:
            s = f["id"]
            if "ethnocentric" in s and not re.search(r"(-it|italic)(-|$)", s):
                return s
    return "mono"


def resolve_fonts(db):
    files = font_files()
    options = BUILTIN_FONTS + files
    by_id = {o["id"]: o for o in options}
    resolved, defaults = {}, {}
    for slot in ("logo", "head", "body"):
        defaults[slot] = default_font_id(slot, files)
        chosen = get_setting(db, f"font_{slot}", "") or ""
        if chosen not in by_id:
            chosen = defaults[slot]
        resolved[slot] = by_id.get(chosen, BUILTIN_FONTS[0])["css"]
    return options, resolved, defaults


@app.route("/api/fonts.css")
def fonts_css():
    rules = []
    for f in font_files():
        rules.append(
            "@font-face {\n"
            f'  font-family: "{f["family"]}";\n'
            f'  src: url("{f["url"]}") format("{f["format"]}");\n'
            "  font-display: swap;\n}\n")
    return Response("".join(rules) or "/* no font files installed */\n",
                    mimetype="text/css", headers={"Cache-Control": "no-cache"})


@app.route("/fonts/<path:fname>")
def data_fonts(fname):
    return send_from_directory(DATA_FONTS_DIR, fname)


# ----------------------------------------------------------------------------
# Update check
# ----------------------------------------------------------------------------
# Two sources, both optional and both work for private projects with a GitHub
# token (Settings -> Maintenance, or IPAM_GITHUB_TOKEN):
#   1. the image's x.y tags on GHCR      (classic token with read:packages)
#   2. CHANGELOG.md in the GitHub repo   (fine-grained "Contents: read", or classic repo)
# The repo changelog also tells the user *what's in* the newer version, and is
# the fallback when the registry can't be read. GHCR doesn't accept
# fine-grained tokens (github_pat_...), so with one of those a private image is
# tracked through the repo changelog alone - it's the same version source the
# build tags the image from. The token is only ever sent to ghcr.io and
# api.github.com - never to another registry.

_update = {"latest": None, "checked_at": 0, "error": None, "source": None,
           "registry_error": None, "repo_error": None, "remote_changelog": []}
_update_lock = threading.Lock()
GITHUB_API = "https://api.github.com"
IMAGE_RE = re.compile(r"^[a-z0-9.-]+(?::\d+)?/[a-z0-9._/-]+$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def update_config(db):
    """(image, repo, token, locked-fields) with env overrides on top of the UI."""
    locked = set()

    def pick(env, key, default):
        v = os.environ.get(env, "").strip()
        if v:
            locked.add(key)
            return v
        return (get_setting(db, key, "") or "").strip() or default

    image = pick("IPAM_UPDATE_IMAGE", "update_image", DEFAULT_UPDATE_IMAGE).lower()
    repo = pick("IPAM_UPDATE_REPO", "update_repo", DEFAULT_UPDATE_REPO)
    token = pick("IPAM_GITHUB_TOKEN", "github_token", "")
    return image, repo, token, locked


def _http_error(what, r):
    if r.status_code in (401, 403):
        return (f"{what}: access denied (HTTP {r.status_code}) - private? add a GitHub token, "
                "or check its scopes")
    if r.status_code == 404:
        return f"{what}: not found (HTTP 404) - check the name, or the token can't see it"
    return f"{what}: HTTP {r.status_code}"


def fetch_registry_versions(image, token):
    """x.y tags of the image. Anonymous for public packages; with a GitHub
    token (ghcr.io only) for private ones."""
    registry, _, repo = image.partition("/")
    auth = None
    if token and registry == "ghcr.io":
        auth = (repo.split("/")[0], token)   # GHCR: any username + PAT
    r = requests.get(f"https://{registry}/token",
                     params={"scope": f"repository:{repo}:pull", "service": registry},
                     auth=auth, timeout=8)
    if r.status_code != 200:
        raise RuntimeError(_http_error("Registry", r))
    bearer = r.json().get("token") or r.json().get("access_token")
    headers = {"Authorization": f"Bearer {bearer}"}
    url = f"https://{registry}/v2/{repo}/tags/list?n=1000"
    tags = []
    for _ in range(20):  # follow pagination, bounded
        r = requests.get(url, headers=headers, timeout=8)
        if r.status_code != 200:
            raise RuntimeError(_http_error("Registry", r))
        tags += r.json().get("tags") or []
        m = re.search(r"<([^>]+)>", r.headers.get("Link", ""))
        if not m:
            break
        nxt = m.group(1)
        url = nxt if nxt.startswith("http") else f"https://{registry}{nxt}"
    return [t.lstrip("v") for t in tags if re.fullmatch(r"v?\d+\.\d+", t)]


def fetch_repo_changelog(repo, token):
    """CHANGELOG.md from the repo's default branch, parsed."""
    headers = {"Accept": "application/vnd.github.raw+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = requests.get(f"{GITHUB_API}/repos/{repo}/contents/CHANGELOG.md", headers=headers, timeout=8)
    if r.status_code != 200:
        raise RuntimeError(_http_error("Repo", r))
    return parse_changelog(r.text)


def update_check_enabled(db):
    return UPDATE_CHECK_ALLOWED and setting_bool(db, "update_check", True)


def run_update_check(db):
    image, repo, token, _ = update_config(db)
    versions, reg_err, repo_err, remote = [], None, None, []
    fine_grained = token.startswith("github_pat_")
    if fine_grained and image.startswith("ghcr.io/") and repo:
        reg_err = None   # GHCR rejects fine-grained tokens; the repo changelog covers it
    else:
        try:
            versions = fetch_registry_versions(image, token)
        except Exception as e:
            reg_err = str(e)
    if repo:
        try:
            remote = fetch_repo_changelog(repo, token)
        except Exception as e:
            repo_err = str(e)
    source = "registry" if versions else None
    if not versions and remote:
        # no readable image tags - fall back to the repo's newest changelog entry
        versions, source = [e["version"] for e in remote], "repo"
    latest = max(versions, key=version_key) if versions else None
    newer = [e for e in remote if version_key(e["version"]) > version_key(VERSION)]
    if fine_grained and not versions and not remote and not repo_err:
        repo_err = "fine-grained tokens can't read ghcr.io - set the GitHub repo so versions come from its changelog"
    err = None if latest else (reg_err or repo_err or "no x.y versions found")
    with _update_lock:
        _update.update(latest=latest, checked_at=now_ts(), error=err, source=source,
                       registry_error=reg_err, repo_error=repo_err, remote_changelog=newer)
    for e in (reg_err, repo_err):
        if e:
            print(f"[update-check] {e}", flush=True)
    return _update


def update_status(db):
    enabled = update_check_enabled(db)
    image, repo, token, locked = update_config(db)
    latest = _update["latest"] if enabled else None
    return {
        "enabled": enabled,
        "allowed": UPDATE_CHECK_ALLOWED,
        "image": image,
        "repo": repo,
        "token_set": bool(token),
        "token_kind": ("fine-grained" if token.startswith("github_pat_") else "classic") if token else None,
        "locked": sorted(locked),
        "latest": latest,
        "source": _update["source"] if enabled else None,
        "update_available": bool(latest and version_key(latest) > version_key(VERSION)),
        "checked_at": _update["checked_at"] if enabled else 0,
        "error": _update["error"] if enabled else None,
        "registry_error": _update["registry_error"] if enabled else None,
        "repo_error": _update["repo_error"] if enabled else None,
        "changelog": _update["remote_changelog"] if enabled else [],
    }


# ----------------------------------------------------------------------------
# Serialization
# ----------------------------------------------------------------------------

def _active_claim(d):
    """Does this row actually hold its IP right now? Online, reserved, manual
    and locked rows do; an offline dynamic client only *used* to."""
    return bool(d["is_online"] or d["is_reserved"] or d["locked"] or d["source"] == "manual")


def actor():
    """Who made a change: the signed-in user, "web" without sign-in, or "sync"
    from the background thread."""
    if not has_request_context():
        return "sync"
    try:
        st = auth.request_status()
    except Exception:
        return "web"
    return st.get("user") or (st.get("authed_via") or "web")


def pool_names(db):
    return {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM pools").fetchall()}


def prowl_on(db):
    return prowl.load(get_setting(db, "prowl_config"))["enabled"]


def prowl_rows(db):
    return db.execute("SELECT * FROM prowl_hosts").fetchall() if prowl_on(db) else []


def prowl_unknown(db, devices, pools):
    """Prowl finds within the grace period that no known device explains:
    no active claim on the IP and no device with that MAC."""
    if not prowl_on(db):
        return []
    cutoff = now_ts() - setting_int(db, "grace_days", 7) * 86400
    claimed = {(d["ip"] or "").strip() for d in devices if _active_claim(d)}
    macs = {d["mac"] for d in devices if d["mac"]}
    nets = [(n, p) for p in pools for n in addresses.pool_nets(p["subnets"])]
    show_vendor = setting_bool(db, "mac_vendors", True)
    out = []
    for h in db.execute("SELECT * FROM prowl_hosts WHERE ignored=0 AND last_seen>=? ",
                        (cutoff,)).fetchall():
        if h["ip"] in claimed or (h["mac"] and h["mac"] in macs):
            continue
        addr = ipaddress.ip_address(h["ip"])
        pool = next((p for n, p in sorted(nets, key=lambda x: -x[0].prefixlen) if addr in n), None)
        out.append({"ip": h["ip"], "mac": h["mac"], "port": h["port"],
                    "vendor": vendors.lookup(h["mac"]) if show_vendor and h["mac"] else "",
                    "first_seen": h["first_seen"], "last_seen": h["last_seen"],
                    "pool_id": pool["id"] if pool else None,
                    "pool": pool["name"] if pool else ""})
    return sorted(out, key=lambda x: ip_sort_key(x["ip"]))


def device_label(d):
    return d["name"] or d["hostname"] or d["mac"] or d["ip"] or "?"


def device_vendor(db, d, on=None):
    if on is None:
        on = setting_bool(db, "mac_vendors", True)
    return vendors.lookup(d["mac"]) if on and d["mac"] else ""


def address_states(db, devices):
    cutoff = now_ts() - setting_int(db, "grace_days", 7) * 86400
    return addresses.address_states(devices, _active_claim, cutoff, prowl_rows(db))


def pool_usage(db, pools, devices, states=None):
    """{pool_id: usage} for pools with IPv4 subnets of a /16 or smaller."""
    states = address_states(db, devices) if states is None else states
    out = {}
    for p in pools:
        nets = addresses.pool_nets(p["subnets"])
        if nets:
            u = addresses.usage(nets, states, addresses.skip_ranges(nets, p["skip_ips"]))
            if u:
                out[p["id"]] = u
    return out


def duplicate_claims(devices):
    """{ip: [rows]} for IPs actively claimed by more than one device."""
    claims = {}
    for d in devices:
        ip = (d["ip"] or "").strip()
        if ip and _active_claim(d):
            claims.setdefault(ip, []).append(d)
    return {ip: rows for ip, rows in claims.items() if len(rows) > 1}


def serialize_state(db):
    pools = db.execute("SELECT * FROM pools").fetchall()
    devices = db.execute("SELECT * FROM devices").fetchall()
    show_vendor = setting_bool(db, "mac_vendors", True)
    show_usage = setting_bool(db, "pool_usage", True)
    usage = pool_usage(db, pools, devices) if show_usage else {}

    # Duplicate-IP detection. Only live claims count: controllers remember
    # every client they've ever seen with its *last* IP, so an old phone MAC and
    # today's laptop can both "have" 10.0.1.50 without any real conflict. Those
    # historic rows get stale_ip instead of tripping the duplicate banner.
    claims, newest_hist = {}, {}
    for d in devices:
        ip = (d["ip"] or "").strip()
        if not ip:
            continue
        if _active_claim(d):
            claims.setdefault(ip, []).append(d)
        else:
            newest_hist[ip] = max(newest_hist.get(ip, 0), d["last_seen"] or 0)
    dup_ips = {ip for ip, rows in claims.items() if len(rows) > 1}

    def stale_ip(d):
        ip = (d["ip"] or "").strip()
        if not ip or _active_claim(d):
            return False
        return ip in claims or (d["last_seen"] or 0) < newest_hist.get(ip, 0)

    dev_by_pool = {}
    stale_count = 0
    for d in sorted(devices, key=lambda r: (ip_sort_key(r["ip"]), r["name"] or "")):
        st = stale_ip(d)
        stale_count += st
        dev_by_pool.setdefault(d["pool_id"], []).append({
            "id": d["id"],
            "mac": d["mac"],
            "name": d["name"],
            "hostname": d["hostname"],
            "ip": d["ip"],
            "pool_id": d["pool_id"],
            "source": d["source"],
            "is_online": bool(d["is_online"]),
            "is_reserved": bool(d["is_reserved"]),
            "locked": bool(d["locked"]),
            "dup_ip": (d["ip"] or "").strip() in dup_ips,
            "stale_ip": st,
            "notes": d["notes"],
            "last_seen": d["last_seen"],
            "vendor": device_vendor(db, d, show_vendor),
        })

    # order: default pool first, then by first subnet CIDR, then name
    ordered = sorted(
        pools,
        key=lambda p: (0 if p["is_default"] else 1,
                       subnet_sort_key(p["subnets"]),
                       (p["name"] or "").lower()),
    )
    out_pools = []
    for p in ordered:
        out_pools.append({
            "id": p["id"],
            "name": p["name"],
            "color": p["color"],
            "subnets": p["subnets"],
            "notes": p["notes"],
            "sort_order": p["sort_order"],
            "is_default": bool(p["is_default"]),
            "hide_empty": bool(p["hide_empty"]),
            "style": load_pool_style(p["style"]),
            "skip_ips": p["skip_ips"],
            "usage": usage.get(p["id"]),
            "devices": dev_by_pool.get(p["id"], []),
        })

    # build a readable duplicate summary for the top-of-page banner
    dup_summary = []
    for ip in sorted(dup_ips, key=ip_sort_key):
        names = [(d["name"] or d["hostname"] or d["mac"] or "?") for d in claims[ip]]
        dup_summary.append({"ip": ip, "devices": names})

    pid = get_setting(db, "platform", "unifi")
    fields = all_fields()
    platform_values, secrets_set = {}, {}
    for k, f in fields.items():
        if f["secret"]:
            secrets_set[k] = bool(get_setting(db, k, ""))   # never sent to the browser
        elif f["kind"] == "checkbox":
            platform_values[k] = setting_bool(db, k, f["default"] == "1")
        else:
            platform_values[k] = get_setting(db, k, f["default"]) or ""

    font_options, font_css, font_defaults = resolve_fonts(db)
    unit = get_setting(db, "auto_sync_unit", "minutes")
    settings = {
        "platform": pid,
        "platform_label": PLATFORMS[pid].label if pid in PLATFORMS else pid,
        "platforms": platform_catalog(),
        "platform_values": platform_values,
        "secrets_set": secrets_set,
        # legacy keys, kept for anything scripting against /api/state
        "unifi_host": get_setting(db, "unifi_host", ""),
        "unifi_key_set": bool(get_setting(db, "unifi_api_key", "")),
        "unifi_site": get_setting(db, "unifi_site", "default"),
        "unifi_verify_ssl": setting_bool(db, "unifi_verify_ssl"),
        "grace_days": setting_int(db, "grace_days", 7),
        "auto_sync_minutes": setting_int(db, "auto_sync_minutes", 0),
        "auto_sync_value": setting_int(db, "auto_sync_value", 0),
        "auto_sync_unit": unit if unit in SYNC_UNITS else "minutes",
        "auto_pool_new": setting_bool(db, "auto_pool_new", True),
        "auto_pool_every_sync": setting_bool(db, "auto_pool_every_sync", False),
        "lock_reserved": setting_bool(db, "lock_reserved", True),
        "prune_days": setting_int(db, "prune_days", 0),
        "last_sync": setting_int(db, "last_sync", 0),
        "theme": get_setting(db, "theme", "dark"),
        "font_size": setting_int(db, "font_size", 18),
        "app_name": get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME,
        "font_logo": get_setting(db, "font_logo", ""),
        "font_head": get_setting(db, "font_head", ""),
        "font_body": get_setting(db, "font_body", ""),
        "logo_style": branding.load_json(get_setting(db, "logo_style"), branding.clean_logo),
        "icon_style": branding.load_json(get_setting(db, "icon_style"), branding.clean_icon),
        "icon_custom": branding.custom_kind(BRANDING_DIR),
        "icon_version": get_setting(db, "icon_version", "1"),
        "font_options": font_options,
        "font_css": font_css,
        "font_defaults": font_defaults,
        "update_check": setting_bool(db, "update_check", True),
        "pool_usage": show_usage,
        "mac_vendors": show_vendor,
        "alerts": alerts.load(get_setting(db, "alerts_config")),
        "alerts_token_set": bool(get_setting(db, "alerts_token", "")),
        "device_history": setting_bool(db, "device_history", True),
        "history_days": setting_int(db, "history_days", 90),
        "prowl": prowl.load(get_setting(db, "prowl_config")),
        "prowl_status": dict(_prowl_status(db), running=prowl.busy()),
        "update_check_allowed": UPDATE_CHECK_ALLOWED,
        "auth": auth.request_status(),
        "auth_enabled": auth.request_status()["required"],
        "issues": issues.summary(db),
        "version": VERSION,
    }
    excluded = [dict(r) for r in db.execute(
        "SELECT mac, name, ip, excluded_at FROM excluded ORDER BY excluded_at DESC"
    ).fetchall()]
    return {
        "pools": out_pools,
        "settings": settings,
        "total": len(devices),
        "duplicates": dup_summary,
        "stale_count": stale_count,
        "excluded": excluded,
        "prowl_unknown": prowl_unknown(db, devices, pools),
    }


# ----------------------------------------------------------------------------
# Routes - frontend
# ----------------------------------------------------------------------------

@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/login")
def login_page():
    go = auth.login_redirect()
    if go:
        return redirect(go)
    return send_from_directory(STATIC_DIR, "login.html")


@app.route("/manifest.webmanifest")
def manifest():
    """Lets phones "Add to Home Screen" as a standalone app with your app name."""
    db = get_db()
    name = get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME
    v = get_setting(db, "icon_version", "1")
    body = {
        "name": name, "short_name": name[:12], "start_url": "/", "scope": "/",
        "display": "standalone", "background_color": "#0a0a0c", "theme_color": "#0a0a0c",
        "icons": [
            {"src": f"/icon/icon-192.png?v={v}", "sizes": "192x192", "type": "image/png"},
            {"src": f"/icon/icon-512.png?v={v}", "sizes": "512x512", "type": "image/png"},
            {"src": f"/icon/icon-maskable-512.png?v={v}", "sizes": "512x512", "type": "image/png",
             "purpose": "maskable"},
        ],
    }
    return Response(json.dumps(body), mimetype="application/manifest+json")


@app.after_request
def _no_stale_pages(resp):
    """Pages and API responses must never be served from a stale browser or
    proxy cache - otherwise an updated image keeps showing the old UI.
    Static assets (fonts, icons) may still be cached and revalidated."""
    p = request.path
    if p in ("/", "/login", "/api/fonts.css", "/manifest.webmanifest") or p.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
    return resp


@app.route("/healthz")
def healthz():
    """For Docker HEALTHCHECK / proxy health checks. Public, no data."""
    return jsonify({"ok": True, "version": VERSION})



@app.route("/api/branding")
def api_branding():
    db = get_db()
    _, css, _ = resolve_fonts(db)
    return jsonify({
        "app_name": get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME,
        "font_logo": css["logo"],
        "logo_style": branding.load_json(get_setting(db, "logo_style"), branding.clean_logo),
        "icon_version": get_setting(db, "icon_version", "1"),
        "theme": get_setting(db, "theme", "dark"),
    })


@app.route("/static/<path:fname>")
def static_files(fname):
    return send_from_directory(STATIC_DIR, fname)


# ----------------------------------------------------------------------------
# Routes - state + version
# ----------------------------------------------------------------------------

@app.route("/api/state")
def api_state():
    db = get_db()
    return jsonify(serialize_state(db))


@app.route("/api/version")
def api_version():
    db = get_db()
    return jsonify({"version": VERSION, "changelog": CHANGELOG, "update": update_status(db)})


@app.route("/api/version/check", methods=["POST"])
def api_version_check():
    db = get_db()
    if update_check_enabled(db):
        run_update_check(db)
    return jsonify({"version": VERSION, "update": update_status(db)})


@app.route("/api/update/settings", methods=["PUT"])
def api_update_settings():
    """Update source + GitHub token. The token is write-only: never returned."""
    db = get_db()
    data = request.get_json(force=True, silent=True) or {}
    _, _, _, locked = update_config(db)
    if "update_image" in data and "update_image" not in locked:
        img = str(data["update_image"] or "").strip().lower()
        if img and not IMAGE_RE.match(img):
            return jsonify({"error": "Image must look like ghcr.io/owner/name"}), 400
        set_setting(db, "update_image", img)
    if "update_repo" in data and "update_repo" not in locked:
        repo = str(data["update_repo"] or "").strip()
        repo = re.sub(r"^(https?://)?github\.com/", "", repo).strip("/")
        if repo.endswith(".git"):
            repo = repo[:-4]
        if repo and not REPO_RE.match(repo):
            return jsonify({"error": "Repo must look like owner/name"}), 400
        set_setting(db, "update_repo", repo)
    if "github_token" not in locked:
        if data.get("clear_github_token"):
            set_setting(db, "github_token", "")
        elif data.get("github_token"):
            set_setting(db, "github_token", str(data["github_token"]).strip())
    db.commit()
    if update_check_enabled(db):
        run_update_check(db)
    return jsonify({"ok": True, "update": update_status(db)})


# ----------------------------------------------------------------------------
# Routes - pools
# ----------------------------------------------------------------------------

@app.route("/api/pools", methods=["POST"])
def create_pool():
    db = get_db()
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip() or "New Pool"
    color = (data.get("color") or "#8b5cf6").strip()
    subnets, err = validate_subnets(data.get("subnets"))
    if err:
        return jsonify({"error": err}), 400
    notes = (data.get("notes") or "").strip()
    skip, _, err = addresses.parse_skip(data.get("skip_ips"))
    if err:
        return jsonify({"error": err}), 400
    row = db.execute("SELECT MAX(sort_order) AS m FROM pools").fetchone()
    nxt = (row["m"] or 0) + 1
    cur = db.execute(
        "INSERT INTO pools (name,color,subnets,notes,sort_order,is_default,hide_empty,style,skip_ips) "
        "VALUES (?,?,?,?,?,0,?,?,?)",
        (name, color, subnets, notes, nxt, 1 if data.get("hide_empty") else 0,
         json.dumps(clean_pool_style(data.get("style"))), skip),
    )
    moved = sort_devices(db, only_pool=cur.lastrowid) if data.get("claim_matching") else 0
    db.commit()
    return jsonify({"id": cur.lastrowid, "moved": moved})


@app.route("/api/pools/<int:pid>", methods=["PUT"])
def update_pool(pid):
    db = get_db()
    data = request.get_json(force=True)
    fields = []
    values = []
    for key in ("name", "color", "subnets", "notes"):
        if key in data:
            val = (data[key] or "").strip()
            if key == "subnets":
                val, err = validate_subnets(val)
                if err:
                    return jsonify({"error": err}), 400
            fields.append(f"{key}=?")
            values.append(val)
    if "skip_ips" in data:
        skip, _, err = addresses.parse_skip(data["skip_ips"])
        if err:
            return jsonify({"error": err}), 400
        fields.append("skip_ips=?")
        values.append(skip)
    if "hide_empty" in data:
        fields.append("hide_empty=?")
        values.append(1 if data["hide_empty"] else 0)
    if "style" in data:
        fields.append("style=?")
        values.append(json.dumps(clean_pool_style(data["style"])))
    if fields:
        values.append(pid)
        db.execute(f"UPDATE pools SET {','.join(fields)} WHERE id=?", values)
    moved = sort_devices(db, only_pool=pid) if data.get("claim_matching") else 0
    db.commit()
    return jsonify({"ok": True, "moved": moved})


@app.route("/api/pools/auto-sort", methods=["POST"])
def auto_sort_pools():
    db = get_db()
    moved = sort_devices(db)
    db.commit()
    return jsonify({"ok": True, "moved": moved})


def _pool_addresses(db, pid):
    """(pool, nets, states, skips) or an error response."""
    if not setting_bool(db, "pool_usage", True):
        return None, (jsonify({"error": "Pool usage is turned off in Settings"}), 400)
    pool = db.execute("SELECT * FROM pools WHERE id=?", (pid,)).fetchone()
    if not pool:
        return None, (jsonify({"error": "pool not found"}), 404)
    nets = addresses.pool_nets(pool["subnets"])
    if not nets:
        return None, (jsonify({"error": "This pool has no IPv4 subnet of a /16 or smaller"}), 400)
    devices = db.execute("SELECT * FROM devices").fetchall()
    states = address_states(db, devices)
    return (pool, nets, states, addresses.skip_ranges(nets, pool["skip_ips"])), None


@app.route("/api/pools/<int:pid>/free")
def pool_free(pid):
    """The next free addresses in a pool's subnets."""
    db = get_db()
    got, err = _pool_addresses(db, pid)
    if err:
        return err
    pool, nets, states, skips = got
    try:
        count = max(1, min(50, int(request.args.get("count", 5))))
    except ValueError:
        count = 5
    return jsonify({"pool": pool["name"], "free": addresses.free_ips(nets, states, skips, count)})


@app.route("/api/pools/<int:pid>/map")
def pool_map(pid):
    """One /24 (or smaller) block of a pool as cells, plus usage and the next
    free addresses."""
    db = get_db()
    got, err = _pool_addresses(db, pid)
    if err:
        return err
    pool, nets, states, skips = got
    blocks = addresses.blocks(nets)
    want = request.args.get("block") or blocks[0]
    if want not in blocks:
        return jsonify({"error": "unknown block"}), 400
    block = ipaddress.ip_network(want)
    return jsonify({
        "pool": {"id": pool["id"], "name": pool["name"], "color": pool["color"],
                 "subnets": pool["subnets"], "skip_ips": pool["skip_ips"]},
        "usage": addresses.usage(nets, states, skips),
        "blocks": blocks,
        "block": want,
        "cells": addresses.block_map(block, nets, states, skips, device_label),
        "free": addresses.free_ips(nets, states, skips, 5),
        "assumed_gateway": not (pool["skip_ips"] or "").strip(),
    })


@app.route("/api/pools/<int:pid>", methods=["DELETE"])
def delete_pool(pid):
    db = get_db()
    pool = db.execute("SELECT * FROM pools WHERE id=?", (pid,)).fetchone()
    if not pool:
        return jsonify({"error": "not found"}), 404
    if pool["is_default"]:
        return jsonify({"error": "cannot delete default pool"}), 400
    # move devices back to default
    dflt = default_pool_id(db)
    db.execute("UPDATE devices SET pool_id=? WHERE pool_id=?", (dflt, pid))
    db.execute("DELETE FROM pools WHERE id=?", (pid,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/pools/reorder", methods=["POST"])
def reorder_pools():
    db = get_db()
    data = request.get_json(force=True)
    order = data.get("order", [])
    for idx, pid in enumerate(order):
        db.execute(
            "UPDATE pools SET sort_order=? WHERE id=? AND is_default=0", (idx, pid)
        )
    db.commit()
    return jsonify({"ok": True})


# ----------------------------------------------------------------------------
# Routes - devices
# ----------------------------------------------------------------------------

@app.route("/api/devices", methods=["POST"])
def create_device():
    db = get_db()
    data = request.get_json(force=True)
    ip = (data.get("ip") or "").strip()
    pool_id = data.get("pool_id")
    if not pool_id and setting_bool(db, "auto_pool_new", True):
        pool_id = match_pool(pool_networks(db), ip)
    pool_id = pool_id or default_pool_id(db)
    ts = now_ts()
    mac = normalize_mac(data.get("mac")) or None
    # manually adding a previously-excluded MAC clears its exclusion
    if mac:
        db.execute("DELETE FROM excluded WHERE mac=?", (mac,))
    try:
        cur = db.execute(
            "INSERT INTO devices (mac,name,hostname,ip,pool_id,source,is_online,is_reserved,locked,notes,first_seen,last_seen) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mac,
                (data.get("name") or "").strip(),
                (data.get("hostname") or "").strip(),
                ip,
                pool_id,
                "manual",
                1,
                1 if data.get("is_reserved") else 0,
                1 if data.get("locked") else 0,
                (data.get("notes") or "").strip(),
                ts, ts,
            ),
        )
    except sqlite3.IntegrityError:
        return jsonify({"error": f"A device with MAC {mac} already exists"}), 400
    row = db.execute("SELECT * FROM devices WHERE id=?", (cur.lastrowid,)).fetchone()
    history.record(db, row, "added", f"{ip or 'no IP'} in {pool_names(db).get(pool_id, '?')}", actor())
    db.commit()
    return jsonify({"id": cur.lastrowid})


@app.route("/api/devices/<int:did>", methods=["PUT"])
def update_device(did):
    db = get_db()
    data = request.get_json(force=True)
    fields = []
    values = []
    if "locked" in data:
        fields.append("auto_locked=0")    # set by hand now: sync leaves it alone
    for key in ("name", "hostname", "ip", "notes", "pool_id", "is_reserved", "locked", "mac"):
        if key in data:
            fields.append(f"{key}=?")
            val = data[key]
            if key in ("is_reserved", "locked"):
                val = 1 if val else 0
            elif key == "mac":
                val = normalize_mac(val) or None
            elif isinstance(val, str):
                val = val.strip()
            values.append(val)
    if fields:
        old = db.execute("SELECT * FROM devices WHERE id=?", (did,)).fetchone()
        values.append(did)
        try:
            db.execute(f"UPDATE devices SET {','.join(fields)} WHERE id=?", values)
        except sqlite3.IntegrityError:
            return jsonify({"error": "Another device already has that MAC"}), 400
        new = db.execute("SELECT * FROM devices WHERE id=?", (did,)).fetchone()
        if old and new:
            record_edit(db, old, new)
        db.commit()
    return jsonify({"ok": True})


def record_edit(db, old, new):
    """History for a change made in the UI: one event per kind of change."""
    if not history.enabled(db):
        return
    who = actor()
    ev = lambda kind, detail="": history.record(db, new, kind, detail, who, True)
    if (old["name"] or "") != (new["name"] or ""):
        ev("renamed", f"{old['name'] or '(no name)'} → {new['name'] or '(no name)'}")
    if (old["ip"] or "") != (new["ip"] or ""):
        ev("ip", f"{old['ip'] or 'no IP'} → {new['ip'] or 'no IP'}")
    if old["pool_id"] != new["pool_id"]:
        names = pool_names(db)
        ev("pool", f"{names.get(old['pool_id'], '?')} → {names.get(new['pool_id'], '?')}")
    if bool(old["locked"]) != bool(new["locked"]):
        ev("locked" if new["locked"] else "unlocked")
    if bool(old["is_reserved"]) != bool(new["is_reserved"]):
        ev("reserved" if new["is_reserved"] else "unreserved")
    bits = []
    if (old["mac"] or "") != (new["mac"] or ""):
        bits.append(f"MAC {old['mac'] or 'none'} → {new['mac'] or 'none'}")
    if (old["hostname"] or "") != (new["hostname"] or ""):
        bits.append(f"hostname {old['hostname'] or 'none'} → {new['hostname'] or 'none'}")
    if (old["notes"] or "") != (new["notes"] or ""):
        bits.append("notes")
    if bits:
        ev("edited", ", ".join(bits))


@app.route("/api/devices/<int:did>", methods=["DELETE"])
def delete_device(did):
    db = get_db()
    row = db.execute("SELECT mac, name, ip FROM devices WHERE id=?", (did,)).fetchone()
    # a device with a MAC is excluded on delete so the controller's long
    # connection history can't resurrect it on the next sync (restorable in Settings)
    if row and row["mac"]:
        db.execute(
            "INSERT OR REPLACE INTO excluded (mac, name, ip, excluded_at) VALUES (?,?,?,?)",
            (row["mac"], row["name"] or "", row["ip"] or "", now_ts()),
        )
    full = db.execute("SELECT * FROM devices WHERE id=?", (did,)).fetchone()
    if full:
        history.record(db, full, "deleted", full["ip"] or "", actor())
    db.execute("DELETE FROM devices WHERE id=?", (did,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/devices/<int:did>/history")
def device_history(did):
    db = get_db()
    if not history.enabled(db):
        return jsonify({"error": "Device history is turned off in Settings"}), 400
    d = db.execute("SELECT id, mac FROM devices WHERE id=?", (did,)).fetchone()
    if not d:
        return jsonify({"error": "device not found"}), 404
    return jsonify({"events": history.for_device(db, d["id"], d["mac"])})


@app.route("/api/activity")
def activity():
    """Recent changes across all devices, newest first. ?before=<id> pages,
    ?quiet=1 leaves out online / offline changes."""
    db = get_db()
    if not history.enabled(db):
        return jsonify({"error": "Device history is turned off in Settings"}), 400
    before = request.args.get("before")
    events = history.recent(db, 100, before if (before or "").isdigit() else None,
                            request.args.get("quiet") == "1")
    ids = {r[0] for r in db.execute("SELECT id FROM devices").fetchall()}
    for e in events:   # link only to devices that still exist
        if e["device_id"] not in ids:
            e["device_id"] = None
    return jsonify({"events": events})


def _prowl_status(db):
    try:
        st = json.loads(get_setting(db, "prowl_status", "{}") or "{}")
        return st if isinstance(st, dict) else {}
    except ValueError:
        return {}


def start_prowl():
    """Sweep in a background thread with its own connection. False if one is
    already running."""
    if prowl.busy():
        return False

    def run():
        try:
            with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
                db.row_factory = sqlite3.Row

                def status(s):
                    cur = _prowl_status(db)
                    cur.update(s)
                    set_setting(db, "prowl_status", json.dumps(cur))
                    db.commit()
                try:
                    cfg = prowl.load(get_setting(db, "prowl_config"))
                    subs = [r["subnets"] for r in db.execute("SELECT subnets FROM pools").fetchall()]
                    res = prowl.run(db, subs, cfg, status)
                    if res is not None:
                        print(f"[prowl] {res}", flush=True)
                        run_alerts(db, [])   # unknown devices, if that alert is on
                        db.commit()
                except Exception as e:
                    status({"running": False, "error": str(e)[:200], "last_run": now_ts()})
                    print(f"[prowl] error: {e}", flush=True)
        except Exception as e:
            print(f"[prowl] error: {e}", flush=True)

    threading.Thread(target=run, daemon=True).start()
    return True


@app.route("/api/prowl/run", methods=["POST"])
def prowl_run():
    db = get_db()
    if not prowl_on(db):
        return jsonify({"error": "Prowl mode is off. Switch it on in Settings → Prowl first."}), 400
    subs = [r["subnets"] for r in db.execute("SELECT subnets FROM pools").fetchall()]
    ips, skipped = prowl.targets(subs)
    if not ips:
        return jsonify({"error": "No pool has an IPv4 subnet of a /22 or smaller to scan"
                        + (f" (too big: {', '.join(skipped)})" if skipped else "")}), 400
    if not start_prowl():
        return jsonify({"error": "A sweep is already running"}), 409
    return jsonify({"ok": True, "targets": len(ips)})


@app.route("/api/prowl/ignore", methods=["POST"])
def prowl_ignore():
    db = get_db()
    data = request.get_json(force=True) or {}
    ip = str(data.get("ip") or "").strip()
    db.execute("UPDATE prowl_hosts SET ignored=? WHERE ip=?", (1 if data.get("ignored", True) else 0, ip))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/excluded", methods=["GET"])
def list_excluded():
    db = get_db()
    rows = db.execute(
        "SELECT mac, name, ip, excluded_at FROM excluded ORDER BY excluded_at DESC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/excluded/<mac>", methods=["DELETE"])
def restore_excluded(mac):
    db = get_db()
    row = db.execute("SELECT * FROM excluded WHERE mac=?", (normalize_mac(mac),)).fetchone()
    if row:
        history.record(db, {"mac": row["mac"], "name": row["name"], "hostname": "",
                            "ip": row["ip"]}, "restored", "comes back on the next sync", actor())
    db.execute("DELETE FROM excluded WHERE mac=?", (normalize_mac(mac),))
    db.commit()
    return jsonify({"ok": True})


# ----------------------------------------------------------------------------
# Routes - settings + platforms
# ----------------------------------------------------------------------------

_PLAIN_SETTINGS = ("grace_days", "prune_days", "theme", "font_size", "app_name",
                   "font_logo", "font_head", "font_body", "history_days")
_BOOL_SETTINGS = ("auto_pool_new", "auto_pool_every_sync", "lock_reserved", "update_check",
                  "pool_usage", "mac_vendors", "device_history")


def lock_reserved_devices(db):
    """Lock every reserved, unlocked device (marked as an automatic lock).
    Run when "lock reserved devices" is switched on, so existing reservations
    are covered too, not only ones that appear later."""
    return db.execute(
        "UPDATE devices SET locked=1, auto_locked=1 WHERE is_reserved=1 AND locked=0").rowcount


@app.route("/api/settings", methods=["PUT"])
def update_settings():
    db = get_db()
    data = request.get_json(force=True) or {}
    for key in _PLAIN_SETTINGS:
        if key in data:
            val = data[key]
            if key in ("grace_days", "prune_days", "font_size", "history_days"):
                try:
                    val = max(0, int(float(val or 0)))
                except (TypeError, ValueError):
                    return jsonify({"error": f"{key} must be a number"}), 400
            elif key == "app_name":
                val = (str(val or "").strip() or DEFAULT_APP_NAME)[:60]
            set_setting(db, key, val)
    was_lock_res = setting_bool(db, "lock_reserved", True)
    for key in _BOOL_SETTINGS:
        if key in data:
            set_setting(db, key, "1" if data[key] else "0")
    if data.get("lock_reserved") and not was_lock_res:
        lock_reserved_devices(db)
    if "alerts" in data:
        was = alerts.load(get_setting(db, "alerts_config"))
        new = alerts.clean(data["alerts"])
        set_setting(db, "alerts_config", json.dumps(new))
        if new["enabled"] and not was["enabled"]:
            set_setting(db, "alerts_state", "")   # take a fresh baseline on the next sync
    if "prowl" in data:
        set_setting(db, "prowl_config", json.dumps(prowl.clean(data["prowl"])))
    if data.get("alerts_token"):
        set_setting(db, "alerts_token", str(data["alerts_token"]).strip()[:500])
    elif data.get("alerts_token_clear"):
        set_setting(db, "alerts_token", "")
    if "logo_style" in data:
        set_setting(db, "logo_style", json.dumps(branding.clean_logo(data["logo_style"])))
    if "icon_style" in data:
        new = json.dumps(branding.clean_icon(data["icon_style"]))
        if new != get_setting(db, "icon_style"):
            set_setting(db, "icon_style", new)
            v = setting_int(db, "icon_version", 1) + 1
            set_setting(db, "icon_version", v)   # new icon URLs -> caches refresh

    if "platform" in data:
        if data["platform"] not in PLATFORMS:
            return jsonify({"error": "unknown platform"}), 400
        set_setting(db, "platform", data["platform"])

    # auto-sync: value + unit (minutes / hours / days); the loop reads minutes
    if "auto_sync_value" in data or "auto_sync_unit" in data:
        unit = data.get("auto_sync_unit", get_setting(db, "auto_sync_unit", "minutes"))
        if unit not in SYNC_UNITS:
            return jsonify({"error": "auto_sync_unit must be minutes, hours or days"}), 400
        try:
            value = max(0, int(float(data.get("auto_sync_value",
                                              get_setting(db, "auto_sync_value", "0")) or 0)))
        except (TypeError, ValueError):
            return jsonify({"error": "auto-sync interval must be a number"}), 400
        set_setting(db, "auto_sync_value", value)
        set_setting(db, "auto_sync_unit", unit)
        set_setting(db, "auto_sync_minutes", value * SYNC_UNITS[unit])
    elif "auto_sync_minutes" in data:  # legacy callers
        mins = max(0, int(float(data["auto_sync_minutes"] or 0)))
        set_setting(db, "auto_sync_minutes", mins)
        set_setting(db, "auto_sync_value", mins)
        set_setting(db, "auto_sync_unit", "minutes")

    # platform connection fields; secrets only update when a value is given
    for key, f in all_fields().items():
        if key not in data:
            continue
        if f["kind"] == "checkbox":
            set_setting(db, key, "1" if data[key] else "0")
        elif f["secret"]:
            if data[key]:
                set_setting(db, key, str(data[key]).strip())
        else:
            set_setting(db, key, str(data[key] or "").strip())
    for key in data.get("clear_secrets") or []:
        f = all_fields().get(key)
        if f and f["secret"]:
            set_setting(db, key, "")
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/alerts/test", methods=["POST"])
def alerts_test():
    """Send a test message with the settings in the form (saved token if the
    form has none)."""
    db = get_db()
    data = request.get_json(force=True) or {}
    cfg = alerts.clean(data.get("alerts") or {})
    token = str(data.get("alerts_token") or "").strip() or (
        "" if data.get("alerts_token_clear") else get_setting(db, "alerts_token", ""))
    name = get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME
    try:
        alerts.send(cfg, token, "test", "Test alert",
                    ["Alerts are working. You'll hear from this app when something changes."], name)
    except (requests.RequestException, ValueError) as e:
        return jsonify({"ok": False, "error": str(e)}), 200
    return jsonify({"ok": True})


def _load_alert_state(db):
    try:
        st = json.loads(get_setting(db, "alerts_state", "") or "null")
        return st if isinstance(st, dict) else None
    except ValueError:
        return None


def run_alerts(db, new_macs):
    """After a sync: work out what changed and send it (in the background).
    Call before the sync's commit so the alert state is saved with it."""
    cfg = alerts.load(get_setting(db, "alerts_config"))
    if not cfg["enabled"] or not cfg["url"]:
        return 0
    devices = db.execute("SELECT * FROM devices").fetchall()
    show_vendor = setting_bool(db, "mac_vendors", True)

    def line(d):
        bits = [device_label(d), d["ip"] or "no IP"]
        v = device_vendor(db, d, show_vendor)
        if v:
            bits.append(v)
        if d["mac"]:
            bits.append(d["mac"])
        return " · ".join(bits)

    by_mac = {d["mac"]: d for d in devices if d["mac"]}
    snap = {"new": [line(by_mac[m]) for m in new_macs if m in by_mac],
            "dups": {ip: f"{ip}: " + ", ".join(device_label(d) for d in rows)
                     for ip, rows in duplicate_claims(devices).items()},
            "watched": {d["mac"]: (line(d), d["last_seen"], bool(d["is_online"]))
                        for d in devices
                        if d["mac"] and d["source"] != "manual" and (d["locked"] or d["is_reserved"])},
            "pools": {},
            "prowl": {}}
    pools_all = db.execute("SELECT * FROM pools").fetchall()
    for h in prowl_unknown(db, devices, pools_all):
        bits = [h["ip"]] + [x for x in (h["vendor"], h["mac"], h["pool"]) if x]
        snap["prowl"][h["ip"]] = " · ".join(bits)
    if setting_bool(db, "pool_usage", True):
        pools = db.execute("SELECT * FROM pools").fetchall()
        names = {p["id"]: p["name"] for p in pools}
        for pid, u in pool_usage(db, pools, devices).items():
            snap["pools"][pid] = (f"{names[pid]}: {u['pct']}% used ({u['used']} of {u['size']})", u["pct"])
    msgs, state = alerts.evaluate(_load_alert_state(db), cfg, snap, now_ts())
    set_setting(db, "alerts_state", json.dumps(state))
    alerts.send_background(cfg, get_setting(db, "alerts_token", ""), msgs,
                           get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME)
    return len(msgs)


def alert_sync_result(db, ok, error=""):
    """Auto-sync outcome: alert once when it starts failing and when it recovers."""
    cfg = alerts.load(get_setting(db, "alerts_config"))
    if not cfg["enabled"] or not cfg["url"]:
        return
    msgs, state = alerts.sync_result(_load_alert_state(db), cfg, ok, error)
    set_setting(db, "alerts_state", json.dumps(state))
    db.commit()
    alerts.send_background(cfg, get_setting(db, "alerts_token", ""), msgs,
                           get_setting(db, "app_name", DEFAULT_APP_NAME) or DEFAULT_APP_NAME)


@app.route("/api/platform/test", methods=["POST"])
def platform_test():
    db = get_db()
    data = request.get_json(force=True) or {}
    pid = data.get("platform") or get_setting(db, "platform", "unifi")
    try:
        plat = make_platform(pid, platform_config(db, pid, data))
        clients = plat.get_clients()
    except PlatformError as e:
        return jsonify({"ok": False, "error": str(e)}), 200
    online = sum(1 for c in clients.values() if c["online"])
    return jsonify({"ok": True, "count": len(clients), "online": online, "mode": plat.label})


@app.route("/api/unifi/test", methods=["POST"])
def unifi_test():
    """Legacy alias for /api/platform/test with UniFi."""
    data = dict(request.get_json(force=True) or {})
    data["platform"] = "unifi"
    db = get_db()
    try:
        plat = make_platform("unifi", platform_config(db, "unifi", data))
        return jsonify({"ok": True, "count": len(plat.get_clients()), "mode": plat.label})
    except PlatformError as e:
        return jsonify({"ok": False, "error": str(e)}), 200


def perform_sync(db):
    """Run one sync against the configured platform. Returns a result dict.
    Raises PlatformError if the controller can't be reached/authed."""
    pid = get_setting(db, "platform", "unifi")
    plat = build_platform_from_settings(db)
    clients = plat.get_clients()

    dflt = default_pool_id(db)
    ts = now_ts()
    grace_cutoff = ts - setting_int(db, "grace_days", 7) * 86400
    prune_days = setting_int(db, "prune_days", 0)
    prune_cutoff = ts - prune_days * 86400 if prune_days > 0 else None
    auto_new = setting_bool(db, "auto_pool_new", True)
    nets = pool_networks(db) if auto_new else []
    excluded = {normalize_mac(r[0]) for r in db.execute("SELECT mac FROM excluded").fetchall()}
    lock_res = setting_bool(db, "lock_reserved", True)
    hist = history.enabled(db)
    names = pool_names(db)

    def ev(d, kind, detail="", who="sync"):
        history.record(db, d, kind, detail, who, hist, ts)

    seen = {}          # mac -> is_reserved per the controller right now
    new_online = []    # for the "new device" alert
    added = updated = skipped = ignored = pooled = locked_n = 0

    for raw_mac, info in clients.items():
        mac = normalize_mac(raw_mac)
        if not mac:
            continue
        if mac in excluded:
            skipped += 1
            continue
        online = bool(info["online"])
        reserved = bool(info["is_reserved"])
        existing = db.execute("SELECT * FROM devices WHERE mac=?", (mac,)).fetchone()
        # online -> seen now. Offline -> the controller's own last-seen time,
        # NOT the sync time (stamping every remembered client with "now" is what
        # kept years-old history looking fresh and never let it age out).
        if online:
            last_seen = ts
        else:
            last_seen = to_unix(info.get("last_seen")) or (
                existing["last_seen"] if existing else 0) or ts

        # forget-after-N-days: don't import ancient history at all
        if (existing is None and prune_cutoff and not online and not reserved
                and last_seen < prune_cutoff):
            ignored += 1
            continue

        seen[mac] = reserved
        if existing:
            # keep user-set name/notes/pool; refresh network facts. For synced
            # rows the controller is the truth on reservations (a reservation
            # removed there must stop claiming its IP here).
            is_res = reserved if existing["source"] != "manual" else (reserved or bool(existing["is_reserved"]))
            db.execute(
                "UPDATE devices SET ip=?, hostname=?, is_online=?, is_reserved=?, "
                "last_seen=?, name=CASE WHEN name='' THEN ? ELSE name END WHERE mac=?",
                (
                    info["ip"] or existing["ip"],
                    info["hostname"] or existing["hostname"],
                    1 if online else 0,
                    1 if is_res else 0,
                    last_seen,
                    info["name"],
                    mac,
                ),
            )
            updated += 1
            new_ip = info["ip"] or existing["ip"]
            if hist:
                if existing["ip"] and new_ip != existing["ip"]:
                    ev(existing, "ip", f"{existing['ip']} → {new_ip}")
                if online != bool(existing["is_online"]):
                    ev(existing, "online" if online else "offline", new_ip or "")
                if is_res != bool(existing["is_reserved"]):
                    ev(existing, "reserved" if is_res else "unreserved", new_ip or "")
            # Lock on the switch to reserved (so unlocking by hand sticks while
            # the reservation stays); lift our own lock when it's dropped.
            if lock_res and is_res and not existing["is_reserved"] and not existing["locked"]:
                db.execute("UPDATE devices SET locked=1, auto_locked=1 WHERE mac=?", (mac,))
                locked_n += 1
                ev(existing, "locked", "it has a reservation")
            elif not is_res and existing["auto_locked"]:
                db.execute("UPDATE devices SET locked=0, auto_locked=0 WHERE mac=?", (mac,))
                ev(existing, "unlocked", "its reservation was removed")
        else:
            pool = dflt
            auto_lock = lock_res and reserved
            fresh = online or reserved or last_seen >= grace_cutoff
            if auto_new and fresh:
                match = match_pool(nets, info["ip"])
                if match:
                    pool = match
                    pooled += 1
            db.execute(
                "INSERT INTO devices (mac,name,hostname,ip,pool_id,source,is_online,is_reserved,"
                "locked,auto_locked,notes,first_seen,last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mac, info["name"], info["hostname"], info["ip"], pool, pid,
                 1 if online else 0, 1 if reserved else 0,
                 1 if auto_lock else 0, 1 if auto_lock else 0, "", ts, last_seen),
            )
            added += 1
            if hist:
                row = db.execute("SELECT * FROM devices WHERE mac=?", (mac,)).fetchone()
                ev(row, "first_seen", f"{info['ip'] or 'no IP'} in {names.get(pool, '?')}"
                   + ("" if online else " (offline)"))
                if auto_lock:
                    ev(row, "locked", "it has a reservation")
            locked_n += 1 if auto_lock else 0
            if online:
                new_online.append(mac)

    # Aging pass over every synced (non-manual) device:
    #  - locked                      -> left completely alone
    #  - gone from the controller    -> offline; its reservation went with it
    #  - offline past grace window   -> falls back to Unallocated so the IP stays
    #    (and not reserved)             visible (never silently deleted)
    #  - offline past prune window   -> forgotten (only if nothing user-entered
    #    (prune_days > 0)               hangs off it: no lock, notes, reservation)
    moved = pruned = 0
    for d in db.execute("SELECT * FROM devices WHERE source != 'manual'").fetchall():
        in_fetch = d["mac"] in seen
        online = bool(d["is_online"]) if in_fetch else False
        reserved = bool(d["is_reserved"]) if in_fetch else False
        if not in_fetch and (d["is_online"] or d["is_reserved"] or d["auto_locked"]):
            db.execute("UPDATE devices SET is_online=0, is_reserved=0 WHERE id=?", (d["id"],))
            if d["is_online"]:
                ev(d, "offline", "gone from the controller")
            if d["is_reserved"]:
                ev(d, "unreserved", "gone from the controller")
            if d["auto_locked"]:   # its reservation went, so does the auto lock
                db.execute("UPDATE devices SET locked=0, auto_locked=0 WHERE id=?", (d["id"],))
                ev(d, "unlocked", "its reservation went with it")
                d = dict(d, locked=0)
        if d["locked"] or online or reserved:
            continue
        last = d["last_seen"] or 0
        if prune_cutoff and last < prune_cutoff and not (d["notes"] or "").strip():
            db.execute("DELETE FROM devices WHERE id=?", (d["id"],))
            ev(d, "forgotten", f"not seen for {prune_days}+ days")
            pruned += 1
        elif last < grace_cutoff and d["pool_id"] != dflt:
            db.execute("UPDATE devices SET pool_id=? WHERE id=?", (dflt, d["id"]))
            ev(d, "pool", f"{names.get(d['pool_id'], '?')} → {names.get(dflt, 'Unallocated')} "
               f"(offline more than {setting_int(db, 'grace_days', 7)} days)", "grace period")
            moved += 1

    sorted_n = sort_devices(db, who="auto-sort") if setting_bool(db, "auto_pool_every_sync", False) else 0
    offline = db.execute(
        "SELECT COUNT(*) FROM devices WHERE source != 'manual' AND is_online=0").fetchone()[0]

    first_sync = setting_int(db, "last_sync", 0) == 0
    set_setting(db, "last_sync", str(ts))
    try:   # alerts must never break a sync
        alerts_sent = run_alerts(db, [] if first_sync else new_online)
    except Exception as e:
        alerts_sent = 0
        print(f"[alerts] error: {e}", flush=True)
    db.commit()
    return {
        "ok": True, "added": added, "updated": updated, "greyed": offline,
        "moved": moved, "skipped": skipped, "ignored": ignored, "pruned": pruned,
        "pooled": pooled + sorted_n, "locked": locked_n, "mode": plat.label,
        "alerts": alerts_sent,
    }


@app.route("/api/sync", methods=["POST"])
def sync():
    db = get_db()
    try:
        return jsonify(perform_sync(db))
    except PlatformError as e:
        return jsonify({"ok": False, "error": str(e)}), 200





@app.route("/api/export.csv")
def export_csv():
    db = get_db()
    rows = db.execute(
        """
        SELECT d.ip, d.mac, d.name, d.hostname, p.name AS pool, p.subnets,
               p.is_default, d.is_reserved, d.locked, d.is_online, d.source,
               d.notes, d.last_seen
        FROM devices d JOIN pools p ON d.pool_id = p.id
        """
    ).fetchall()
    rows = sorted(rows, key=lambda r: (
        0 if r["is_default"] else 1,
        subnet_sort_key(r["subnets"]),
        ip_sort_key(r["ip"]),
    ))

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ip", "mac", "name", "hostname", "pool", "pool_subnets",
                "reserved", "locked", "online", "source", "notes", "last_seen", "vendor"])
    show_vendor = setting_bool(db, "mac_vendors", True)
    for r in rows:
        last = ""
        if r["last_seen"]:
            last = datetime.fromtimestamp(r["last_seen"], tz=timezone.utc).isoformat()
        w.writerow([
            r["ip"], r["mac"], r["name"], r["hostname"], r["pool"], r["subnets"],
            "yes" if r["is_reserved"] else "no",
            "yes" if r["locked"] else "no",
            "yes" if r["is_online"] else "no",
            r["source"], r["notes"], last,
            vendors.lookup(r["mac"]) if show_vendor and r["mac"] else "",
        ])
    out = buf.getvalue()
    fname = f"ipam-export-{datetime.now().strftime('%Y%m%d')}.csv"
    return Response(
        out, mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )


_last_prune = [0]


def _housekeeping(db):
    """Scheduled Prowl sweeps and hourly history pruning."""
    cfg = prowl.load(get_setting(db, "prowl_config"))
    if cfg["enabled"] and cfg["interval_minutes"] > 0 and not prowl.busy():
        st = _prowl_status(db)
        last = max(st.get("last_run") or 0, st.get("started") or 0)
        if now_ts() - last >= cfg["interval_minutes"] * 60:
            start_prowl()
    if now_ts() - _last_prune[0] >= 3600:
        _last_prune[0] = now_ts()
        n = history.prune(db, setting_int(db, "history_days", 90))
        if n:
            db.commit()


def _auto_sync_loop():
    """Background timer: every 30s, check the auto-sync interval and run a sync
    if enough time has elapsed since the last one; refresh the update check
    every UPDATE_TTL and the GitHub issues on their own interval. Its own
    connection."""
    while True:
        time.sleep(30)
        try:
            with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
                db.row_factory = sqlite3.Row
                if update_check_enabled(db) and now_ts() - _update["checked_at"] >= UPDATE_TTL:
                    run_update_check(db)
                issues.maybe_sync(db)
                _housekeeping(db)
                interval = setting_int(db, "auto_sync_minutes", 0)
                if interval <= 0 or get_setting(db, "platform", "unifi") == "none":
                    continue
                last = max(setting_int(db, "last_sync", 0), setting_int(db, "last_sync_attempt", 0))
                if now_ts() - last < interval * 60:
                    continue
                try:
                    res = perform_sync(db)
                    print(f"[auto-sync] {res}", flush=True)
                    alert_sync_result(db, True)
                except PlatformError as e:
                    # stamp the attempt so an unreachable controller isn't hammered every 30s
                    set_setting(db, "last_sync_attempt", str(now_ts()))
                    db.commit()
                    print(f"[auto-sync] skipped: {e}", flush=True)
                    alert_sync_result(db, False, e)
        except Exception as e:  # never let the loop die
            print(f"[auto-sync] error: {e}", flush=True)


def start_auto_sync():
    t = threading.Thread(target=_auto_sync_loop, daemon=True)
    t.start()


if __name__ == "__main__":
    print(f"[skulk-ipam] v{VERSION}", flush=True)
    init_db()
    configure_secret()
    start_auto_sync()
    port = int(os.environ.get("PORT", "20080"))
    try:
        from waitress import serve
    except ImportError:  # dev fallback
        app.run(host="0.0.0.0", port=port)
    else:
        # single process (the auto-sync thread must run exactly once), many threads
        serve(app, host="0.0.0.0", port=port, threads=int(os.environ.get("IPAM_THREADS", "8")),
              ident="skulk-ipam")
