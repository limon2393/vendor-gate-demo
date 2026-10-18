"""SQLite storage for Vendor Gate (schema v2). One file: data/vendorgate.db"""
import os
import re
import secrets
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
PHOTO_DIR = os.path.join(DATA_DIR, "photos")
DB_PATH = os.path.join(DATA_DIR, "vendorgate.db")
SCHEMA_VERSION = "3"

VENDORS_COLS = """(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vid           TEXT NOT NULL UNIQUE,            -- 4-digit registration ID, also the terminal person ID
    name          TEXT NOT NULL DEFAULT '',        -- vendor name (may be empty)
    label         TEXT NOT NULL DEFAULT '',        -- name shown everywhere: name, else 'NID ...', else 'Vendor <ID>'
    nid           TEXT NOT NULL DEFAULT '',        -- national ID number (digits), unique when given
    company_id    INTEGER REFERENCES companies(id),  -- vendor's own company (may be empty, e.g. day labour)
    phone         TEXT NOT NULL DEFAULT '',        -- normalised mobile number; may be shared or reused
    resp_name     TEXT NOT NULL DEFAULT '',        -- responsible vendor: person who brought them
    resp_phone    TEXT NOT NULL DEFAULT '',
    resp_company_id INTEGER REFERENCES companies(id),
    gp_emp_name   TEXT NOT NULL,
    gp_emp_id     TEXT NOT NULL,
    gp_emp_phone  TEXT NOT NULL,
    location_id   INTEGER REFERENCES locations(id),
    floors        TEXT NOT NULL DEFAULT '',        -- comma separated
    valid_from    TEXT NOT NULL,                   -- YYYY-MM-DD
    valid_to      TEXT NOT NULL,
    time_from     TEXT NOT NULL,                   -- HH:MM daily access window
    time_to       TEXT NOT NULL,
    notes         TEXT,
    has_photo     INTEGER NOT NULL DEFAULT 0,
    photo_ver     INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'active',  -- active | expired | removed
    created_at    TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT
);"""

DEFAULT_LOCATIONS = ["GP House", "Savar Switch", "Gazipur Switch", "Ulukhola Warehouse"]
ALL_FLOORS = "All Floors"                     # stored instead of a list: every floor of the location
DEFAULT_FLOORS = ["Basement 1", "Basement 2", "Basement 3", "Level 1", "Level 2", "Level 3", "Level 4", "Level 5",
                  "Level 6", "Level 7", "Level 8", "Level 9", "Rooftop"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE COLLATE NOCASE,
    daily_limit   INTEGER NOT NULL DEFAULT 0,    -- people per day   (0 = no limit)
    monthly_limit INTEGER NOT NULL DEFAULT 0,    -- person-days per month (0 = no limit)
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT, updated_at TEXT, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name    TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('admin','security')),
    pw_hash      TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1,
    must_change  INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT, last_login TEXT
);
CREATE TABLE IF NOT EXISTS locations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    floors      TEXT NOT NULL DEFAULT '',          -- one floor per line, in display order
    active      INTEGER NOT NULL DEFAULT 1,
    sort_order  INTEGER NOT NULL DEFAULT 100,
    created_at  TEXT, updated_at TEXT, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS vendors {VENDORS_COLS}
CREATE TABLE IF NOT EXISTS vendor_sync (
    vendor_id   INTEGER NOT NULL REFERENCES vendors(id),
    terminal    TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'pending',   -- pending | ok | failed
    error       TEXT,
    photo_ver   INTEGER NOT NULL DEFAULT -1,       -- photo version the terminal holds
    shown_as    TEXT,                              -- name currently written on the terminal
    updated_at  TEXT,
    PRIMARY KEY (vendor_id, terminal)
);
CREATE TABLE IF NOT EXISTS visits (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id        INTEGER NOT NULL REFERENCES vendors(id),
    company_id       INTEGER NOT NULL REFERENCES companies(id),
    visit_date       TEXT NOT NULL,
    status           TEXT NOT NULL,   -- waiting | onsite | checkout | closed | cancelled
    checkin_at       TEXT NOT NULL,
    checkin_method   TEXT NOT NULL,   -- face | manual
    checkin_by       TEXT,
    checkin_terminal TEXT,
    card_no          TEXT,
    card_issued_at   TEXT,
    card_issued_by   TEXT,
    gate_entry_at    TEXT,
    checkout_scan_at TEXT,
    checkout_method  TEXT,            -- face | forced
    returned_at      TEXT,
    returned_by      TEXT,
    overstay         INTEGER NOT NULL DEFAULT 0,
    card_missing     INTEGER NOT NULL DEFAULT 0,   -- vendor left without returning the card
    card_recovered_at TEXT,
    card_recovered_by TEXT,
    note             TEXT
);
CREATE INDEX IF NOT EXISTS ix_visits_status ON visits(status);
CREATE INDEX IF NOT EXISTS ix_visits_date ON visits(visit_date);
CREATE INDEX IF NOT EXISTS ix_visits_company ON visits(company_id, visit_date);
CREATE TABLE IF NOT EXISTS events (
    event_key    TEXT PRIMARY KEY,
    terminal     TEXT,
    event_time   TEXT,
    employee_no  TEXT,
    name         TEXT,
    minor        INTEGER,
    kind         TEXT,                -- pass | fail
    outcome      TEXT,                -- what the app did with it
    received_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_time ON events(event_time);
CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,        -- overstay | gate_no_checkin | gate_sync
    visit_id    INTEGER,
    vendor_id   INTEGER,
    message     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    ack_at      TEXT, ack_by TEXT,
    UNIQUE (kind, visit_id)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""

SCHEMA = SCHEMA.replace("{VENDORS_COLS}", VENDORS_COLS)

VENDOR_INDEXES = """
CREATE INDEX IF NOT EXISTS ix_vendors_phone ON vendors(phone);
CREATE INDEX IF NOT EXISTS ix_vendors_label ON vendors(label);
CREATE UNIQUE INDEX IF NOT EXISTS ux_vendors_nid ON vendors(nid) WHERE nid != '';
"""


def now():
    return datetime.now().replace(microsecond=0)


def now_str():
    return now().strftime("%Y-%m-%d %H:%M:%S")


def today_str():
    return datetime.now().strftime("%Y-%m-%d")


def parse_dt(s):
    return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def tx():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _archive_v1_if_needed():
    """Version 1 used a different vendors table. Keep it as a backup file and start a fresh database."""
    if not os.path.exists(DB_PATH):
        return None
    conn = sqlite3.connect(DB_PATH)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(vendors)")]
    finally:
        conn.close()
    if not cols or "vid" in cols:
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(DATA_DIR, f"vendorgate_v1_archive_{stamp}.db")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(DB_PATH + suffix):
            shutil.move(DB_PATH + suffix, dest + suffix)
    if os.path.isdir(PHOTO_DIR) and os.listdir(PHOTO_DIR):
        shutil.move(PHOTO_DIR, os.path.join(DATA_DIR, f"photos_v1_archive_{stamp}"))
    return dest


def _upgrade_vendors_v3():
    """Schema 2 -> 3: name / phone / company become optional, phone no longer unique; NID, responsible
    vendor, location and floors added. SQLite cannot drop constraints, so the table is rebuilt (data kept)."""
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(vendors)")]
        if not cols or "label" in cols:
            return False
        gp = conn.execute("SELECT id FROM locations WHERE name=?", (DEFAULT_LOCATIONS[0],)).fetchone()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        conn.execute("CREATE TABLE vendors_v3 " + VENDORS_COLS)
        keep = ["id", "vid", "name", "company_id", "phone", "gp_emp_name", "gp_emp_id", "gp_emp_phone", "valid_from",
                "valid_to", "time_from", "time_to", "notes", "has_photo", "photo_ver", "status", "created_at",
                "created_by", "updated_at", "updated_by"]
        conn.execute(f"INSERT INTO vendors_v3({','.join(keep)}, label, location_id) "
                     f"SELECT {','.join(keep)}, name, ? FROM vendors", (gp[0] if gp else None,))
        conn.execute(f"CREATE TABLE vendors_v2_backup_{stamp} AS SELECT * FROM vendors")   # plain copy, kept
        conn.execute("DROP TABLE vendors")
        conn.execute("ALTER TABLE vendors_v3 RENAME TO vendors")
        conn.execute("COMMIT")
        conn.execute("PRAGMA foreign_keys=ON")
        return True
    finally:
        conn.close()


def init():
    os.makedirs(DATA_DIR, exist_ok=True)
    archived = _archive_v1_if_needed()
    os.makedirs(PHOTO_DIR, exist_ok=True)
    with tx() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(visits)")}
        for col, ddl in (("card_missing", "INTEGER NOT NULL DEFAULT 0"), ("card_recovered_at", "TEXT"),
                         ("card_recovered_by", "TEXT"), ("location", "TEXT"), ("floors", "TEXT")):
            if col not in cols:
                c.execute(f"ALTER TABLE visits ADD COLUMN {col} {ddl}")
        if not c.execute("SELECT 1 FROM locations").fetchone():
            for i, n in enumerate(DEFAULT_LOCATIONS, 1):
                c.execute("INSERT INTO locations(name, floors, sort_order, created_at) VALUES(?,?,?,?)",
                          (n, "\n".join(DEFAULT_FLOORS), i * 10, now_str()))
    _upgrade_vendors_v3()
    with tx() as c:
        c.executescript(VENDOR_INDEXES)
        c.execute("INSERT INTO settings(key,value) VALUES('schema_version',?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (SCHEMA_VERSION,))
    return archived


def get_setting(key, default=None):
    with tx() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def set_setting(key, value):
    with tx() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def photo_path(vid):
    return os.path.join(PHOTO_DIR, f"{vid}.jpg")


# ---------------------------------------------------------------- helpers
def normalize_phone(raw):
    """'+880 1711-234567' / '8801711234567' / '01711234567' -> '01711234567'. None if not a phone number."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("880") and len(d) == 13:
        d = "0" + d[3:]
    elif d.startswith("1") and len(d) == 10:      # 1711234567 without leading 0
        d = "0" + d
    return d if 10 <= len(d) <= 14 else None


def new_vid(c):
    """Unused random 4-digit registration ID (1000-9999)."""
    used = {r[0] for r in c.execute("SELECT vid FROM vendors")}
    free = [str(n) for n in range(1000, 10000) if str(n) not in used]
    if not free:
        raise RuntimeError("All 9,000 four-digit IDs are in use.")
    return secrets.choice(free)


VENDOR_SELECT = (
    "SELECT v.*, COALESCE(co.name, CASE WHEN rc.name IS NOT NULL THEN 'via ' || rc.name END, '') AS company, "
    "co.name AS own_company, COALESCE(co.active, rc.active, 1) AS company_active, rc.name AS resp_company, "
    "COALESCE(v.company_id, v.resp_company_id) AS eff_company_id, COALESCE(lo.name, '') AS location "
    "FROM vendors v LEFT JOIN companies co ON co.id = v.company_id "
    "LEFT JOIN companies rc ON rc.id = v.resp_company_id LEFT JOIN locations lo ON lo.id = v.location_id ")


def vendor_full(c, where, args):
    return c.execute(VENDOR_SELECT + "WHERE " + where, args).fetchone()


def make_label(name, nid, vid):
    """What terminals, the desk and messages call the vendor."""
    return name or (f"NID {nid}" if nid else f"Vendor {vid}")


def normalize_nid(raw):
    """Bangladesh NID: 10 (smart card), 13 or 17 digits. Returns digits, '' if empty, None if invalid."""
    d = re.sub(r"[\s-]", "", raw or "")
    if not d:
        return ""
    return d if d.isdigit() and len(d) in (10, 13, 17) else None


def phone_digits(raw):
    """Partial phone typed in a search box -> digits comparable with stored numbers (leading 880 -> 0)."""
    if not re.fullmatch(r"[\d\s+\-().]*", raw or ""):
        return ""                                   # not a phone number at all (letters, quotes, ...)
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("880"):
        d = "0" + d[3:]
    return d


def locations(c, include_inactive=False):
    rows = c.execute("SELECT * FROM locations " + ("" if include_inactive else "WHERE active=1 ")
                     + "ORDER BY sort_order, name").fetchall()
    return [dict(r, floor_list=[f for f in r["floors"].splitlines() if f.strip()]) for r in rows]


def window(v, day=None):
    """(start, end) datetimes of the vendor's access window on `day` (YYYY-MM-DD)."""
    d = day or today_str()
    return (datetime.strptime(f"{d} {v['time_from']}", "%Y-%m-%d %H:%M"),
            datetime.strptime(f"{d} {v['time_to']}", "%Y-%m-%d %H:%M"))


def validity_problem(v, at=None, check_time=True, early_minutes=0):
    """None if the vendor may enter at `at` (datetime), otherwise a short human reason."""
    at = at or now()
    d = at.strftime("%Y-%m-%d")
    if v["status"] == "removed":
        return "Access removed"
    if d < v["valid_from"]:
        return f"Access starts {v['valid_from']}"
    if d > v["valid_to"]:
        return f"Access expired {v['valid_to']}"
    if check_time:
        start, end = window(v, d)
        if at < start - timedelta(minutes=early_minutes):
            return f"Too early - access hours {v['time_from']}-{v['time_to']}"
        if at > end:
            return f"Outside access hours {v['time_from']}-{v['time_to']}"
    return None


def open_visit(c, vendor_id):
    """The vendor's current visit (any day) that is not finished, or None."""
    return c.execute("SELECT * FROM visits WHERE vendor_id=? AND status IN ('waiting','onsite','checkout') "
                     "ORDER BY id DESC LIMIT 1", (vendor_id,)).fetchone()


def owed_cards(c, vendor_id):
    """Cards this vendor took away and never returned."""
    return c.execute("SELECT card_no, visit_date FROM visits WHERE vendor_id=? AND card_missing=1 "
                     "AND card_recovered_at IS NULL ORDER BY id", (vendor_id,)).fetchall()


def company_usage(c, company_id, day=None):
    """(people today, person-days this month) that were issued a card."""
    d = day or today_str()
    today = c.execute("SELECT COUNT(DISTINCT vendor_id) FROM visits WHERE company_id=? AND visit_date=? "
                      "AND card_issued_at IS NOT NULL", (company_id, d)).fetchone()[0]
    month = c.execute("SELECT COUNT(*) FROM (SELECT DISTINCT vendor_id, visit_date FROM visits "
                      "WHERE company_id=? AND substr(visit_date,1,7)=? AND card_issued_at IS NOT NULL)",
                      (company_id, d[:7])).fetchone()[0]
    return today, month


def limit_problem(c, vendor_id, company_id, day=None):
    """None if a card may be issued to this vendor today, else the reason (company limit reached)."""
    d = day or today_str()
    co = c.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    already = c.execute("SELECT 1 FROM visits WHERE vendor_id=? AND visit_date=? AND card_issued_at IS NOT NULL",
                        (vendor_id, d)).fetchone()
    if already:
        return None          # same person, same day: does not use another slot
    today, month = company_usage(c, company_id, d)
    if co["daily_limit"] and today >= co["daily_limit"]:
        return f"{co['name']} daily limit reached ({today}/{co['daily_limit']} people today)"
    if co["monthly_limit"] and month >= co["monthly_limit"]:
        return f"{co['name']} monthly limit reached ({month}/{co['monthly_limit']} this month)"
    return None
