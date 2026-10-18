"""
Demo mode ([demo] enabled = true): Vendor Gate with simulated terminals, for a hosted feedback demo.

- seed()      fills an empty database with sample companies, vendors (with photos) and users
- reset()     wipes vendors, visits, events and photos, clears the simulated terminals and seeds again
- scan()      "shows a face" to a simulated terminal (the simulator's /sim/scan)
- screens()   what each simulated terminal screen displays right now
Never enable this on the real system: reset() deletes the register.
"""
import io
import logging
import os
import random
import threading
from datetime import datetime, timedelta

import requests
from PIL import Image, ImageDraw
from werkzeug.security import check_password_hash, generate_password_hash

import core
import db

log = logging.getLogger("vendorgate")
PW_METHOD = "pbkdf2:sha256:600000"
_lock = threading.Lock()

COMPANIES = [  # name, daily limit, monthly limit (0 = no limit)
    ("ABC Electric", 0, 0), ("Delta Builders", 3, 0), ("CoolAir HVAC", 0, 0),
    ("Prime Cleaning Services", 5, 80), ("SecureNet IT", 0, 0)]

# name, nid, company, phone, responsible (name, phone, company), location, floors, days valid (neg = expired)
VENDORS = [
    ("Karim Uddin", "", "ABC Electric", "01711234567", None, "GP House", "Level 3, Level 4", 30),
    ("Nasir Ahmed", "", "CoolAir HVAC", "01755555555", None, "GP House", "Rooftop", 30),
    ("Shila Akter", "1987654321", "Prime Cleaning Services", "01700000002", None, "GP House",
     "All Floors", 60),
    ("Jamal Hossain", "", "Delta Builders", "01811223344", None, "GP House", "Basement 1", 14),
    ("Rubel Mia", "", "", "01811223344", ("Jamal Hossain", "01811223344", "Delta Builders"), "GP House",
     "Basement 1", 7),
    ("", "19901234567890123", "SecureNet IT", "", None, "GP House", "Level 6", 30),
    ("Farid Khan", "", "SecureNet IT", "01922000111", None, "GP House", "Level 6, Level 7", -3),
    ("Sumon Das", "", "CoolAir HVAC", "01633000222", None, "Savar Switch", "Level 1", 30),
]
SKIN = [(198, 156, 120), (176, 128, 94), (224, 184, 150), (150, 105, 75)]
SHIRT = [(40, 70, 110), (120, 40, 50), (30, 100, 80), (90, 90, 100), (150, 110, 40)]


def enabled():
    return core.cfg_bool("demo", "enabled", False)


def _sim_url(t):
    return f"{'https' if t.https else 'http'}://{t.ip}:{t.port}"


def _face(seed):
    """A plain illustrated face photo (the simulated terminals accept any image)."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (600, 800), (214, 222, 232))
    d = ImageDraw.Draw(img)
    skin, shirt = rnd.choice(SKIN), rnd.choice(SHIRT)
    d.rectangle((110, 560, 490, 800), fill=shirt)
    d.rectangle((260, 470, 340, 580), fill=skin)
    d.ellipse((170, 180, 430, 500), fill=skin)
    d.chord((165, 160, 435, 360), 180, 360, fill=(40, 32, 28))
    for x in (240, 330):
        d.ellipse((x, 320, x + 30, 340), fill=(40, 32, 28))
    d.arc((255, 390, 345, 440), 20, 160, fill=(120, 60, 50), width=5)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _users(c):
    """Demo accounts: admin (you), boss (control room), desk (security). Passwords from [demo]."""
    accounts = [("admin", "Administrator", "admin", core.cfg("demo", "admin_password")),
                ("boss", core.cfg("demo", "boss_name", "Control room (demo)") or "Control room (demo)", "admin",
                 core.cfg("demo", "boss_password")),
                ("desk", "Security desk (demo)", "security", core.cfg("demo", "desk_password"))]
    for username, full, role, pw in accounts:
        if not pw:
            continue
        h = generate_password_hash(pw, PW_METHOD)
        row = c.execute("SELECT pw_hash FROM users WHERE username=?", (username,)).fetchone()
        if row:
            if not check_password_hash(row["pw_hash"], pw):       # re-hash only when the password changed
                c.execute("UPDATE users SET pw_hash=? WHERE username=?", (h, username))
            c.execute("UPDATE users SET role=?, full_name=?, must_change=0, active=1 WHERE username=?",
                      (role, full, username))
        else:
            c.execute("INSERT INTO users(username,full_name,role,pw_hash,must_change,created_at) VALUES(?,?,?,?,0,?)",
                      (username, full, role, h, db.now_str()))


def seed():
    """Sample data, only into an empty register. Returns the number of vendors created."""
    with db.tx() as c:
        _users(c)
        if c.execute("SELECT COUNT(*) FROM vendors").fetchone()[0]:
            return 0
        for name, daily, monthly in COMPANIES:
            c.execute("INSERT OR IGNORE INTO companies(name,daily_limit,monthly_limit,created_at,updated_at,updated_by) "
                      "VALUES(?,?,?,?,?,?)", (name, daily, monthly, db.now_str(), db.now_str(), "demo"))
        cos = {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM companies")}
        locs = {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM locations")}
        today = datetime.now().date()
        made = []
        for i, (name, nid, company, phone, resp, loc, floors, days) in enumerate(VENDORS):
            vid = db.new_vid(c)
            start = today - timedelta(days=10) if days < 0 else today
            end = today + timedelta(days=days)
            c.execute(
                "INSERT INTO vendors(vid,name,label,nid,company_id,phone,resp_name,resp_phone,resp_company_id,"
                "gp_emp_name,gp_emp_id,gp_emp_phone,location_id,floors,valid_from,valid_to,time_from,time_to,notes,"
                "status,created_at,created_by,updated_at,updated_by) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (vid, name, db.make_label(name, nid, vid), nid, cos.get(company), phone,
                 resp[0] if resp else "", resp[1] if resp else "", cos.get(resp[2]) if resp else None,
                 "Farhana Islam", "GP7788", "01922334455", locs.get(loc), floors,
                 start.isoformat(), end.isoformat(), "06:00", "23:30", "Demo data",
                 "active" if days >= 0 else "expired", db.now_str(), "demo", db.now_str(), "demo"))
            made.append((c.execute("SELECT id FROM vendors WHERE vid=?", (vid,)).fetchone()[0], vid))
    for i, (vendor_id, vid) in enumerate(made):
        core.save_photo(vendor_id, _face(vid), "demo")
    log.info("Demo data loaded: %d vendors", len(made))
    return len(made)


def resend_all():
    """The simulated terminals start empty after every restart: send every vendor again."""
    for t in core.terminals():
        core.reset_templates(t)
    with db.tx() as c:
        c.execute("DELETE FROM vendor_sync")
        ids = [r[0] for r in c.execute("SELECT id FROM vendors WHERE has_photo=1")]
    for i in ids:
        core.push_vendor(i)
    return len(ids)


def startup():
    """Run once when the app starts in demo mode (simulators are fresh, the database may be too)."""
    try:
        seed()
        n = resend_all()
        log.info("Demo: %d vendors sent to the simulated terminals", n)
    except Exception:
        log.exception("Demo start-up failed")


def reset(user):
    """Back to the sample data: wipes the register, photos and terminal events. Users are kept."""
    with _lock:
        for t in core.terminals():
            try:
                requests.post(_sim_url(t) + "/sim/reset", timeout=5)
            except requests.RequestException as e:
                log.warning("Demo reset: %s not reachable (%s)", t.name, e)
        with db.tx() as c:
            for table in ("notifications", "events", "vendor_sync", "visits", "vendors"):
                c.execute(f"DELETE FROM {table}")
            c.execute("DELETE FROM companies")
            c.execute("DELETE FROM settings WHERE key LIKE 'last_event:%' OR key LIKE 'tpl:%' OR key LIKE 'tplnext:%'")
            c.execute("UPDATE locations SET active=1")
        for f in os.listdir(db.PHOTO_DIR):
            if f.endswith(".jpg"):
                os.remove(os.path.join(db.PHOTO_DIR, f))
        n = seed()
        resend_all()
    log.warning("Demo data reset by %s (%d sample vendors)", user, n)
    return n


def scan(terminal_key, vid):
    t = core.terminal(terminal_key)
    if not t:
        raise ValueError("Unknown terminal")
    if not (vid == "unknown" or (vid.isdigit() and len(vid) == 4)):
        raise ValueError("Unknown vendor")
    requests.get(f"{_sim_url(t)}/sim/scan/{vid}", timeout=5).raise_for_status()
    return screens().get(terminal_key)


def screens():
    out = {}
    for t in core.terminals():
        try:
            s = requests.get(f"{_sim_url(t)}/sim/state", timeout=4).json()["screen"]
            out[t.key] = {"name": t.name, "role": t.role, "msg": s.get("msg"), "ok": s.get("ok"), "at": s.get("at", "")}
        except (requests.RequestException, ValueError, KeyError):
            out[t.key] = {"name": t.name, "role": t.role, "msg": "offline", "ok": None, "at": ""}
    return out
