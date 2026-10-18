"""Config, terminals, sync engine, check-in/check-out logic, background poller and alerts."""
import configparser
import io
import logging
import os
import threading
import time
from datetime import datetime, timedelta

from PIL import Image, ImageOps

import db
from hikvision import HikError, HikTerminal

log = logging.getLogger("vendorgate")
Image.MAX_IMAGE_PIXELS = 40_000_000

# ================================================================= config
CFG = configparser.ConfigParser()
DESK_ROLES = ("desk", "desk_in", "desk_out")
ROLE_LABEL = {"desk": "Desk (check-in + check-out)", "desk_in": "Desk (check-in)",
              "desk_out": "Desk (check-out)", "gate": "Vendor gate"}
DISABLED = (datetime(2000, 1, 1), datetime(2000, 1, 1, 23, 59, 59))   # validity in the past = always denied


def load_config():
    path = os.path.join(db.BASE, "config.ini")
    if not os.path.exists(path):
        path = os.path.join(db.BASE, "config.example.ini")
    CFG.read(path, encoding="utf-8")
    return path


def cfg(section, key, fallback=""):
    return CFG.get(section, key, fallback=fallback).strip()


def cfg_int(section, key, fallback):
    try:
        return int(cfg(section, key, str(fallback)) or fallback)
    except ValueError:
        return fallback


def cfg_bool(section, key, fallback=False):
    return cfg(section, key, "true" if fallback else "false").lower() in ("1", "true", "yes", "on")


def cfg_int_list(section, key):
    return [int(x) for x in cfg(section, key).replace(" ", "").split(",") if x]


def tz_offset():
    return cfg("app", "timezone_offset", "+06:00")


def tz_posix():
    """'+06:00' -> 'CST-6:00:00' (Hikvision/POSIX style, sign inverted)."""
    off = tz_offset()
    sign = "-" if off.startswith("+") else "+"
    h, m = off[1:].split(":")
    return f"CST{sign}{int(h)}:{m}:00"


def rule(key, fallback):
    return cfg_int("rules", key, fallback)


# ================================================================= terminals
class Term:
    def __init__(self, key, section):
        self.key = key
        s = CFG[section]
        self.role = s.get("role", "desk").strip()
        if self.role not in ROLE_LABEL:
            raise ValueError(f"[{section}] role must be one of {', '.join(ROLE_LABEL)}")
        self.name = s.get("name", key).strip() or key
        self.ip = s.get("ip", "").strip()
        self.port = int(s.get("port", "80") or 80)
        self.username = s.get("username", "admin").strip()
        self.password = s.get("password", "").strip()
        self.https = s.get("use_https", "false").strip().lower() == "true"
        self.door_no = int(s.get("door_no", "1") or 1)

    def client(self):
        return HikTerminal(self.ip, self.port, self.username, self.password, self.https, door_no=self.door_no)

    @property
    def is_desk(self):
        return self.role in DESK_ROLES


def terminals():
    return [Term(sec.split(".", 1)[1], sec) for sec in CFG.sections() if sec.startswith("terminal.")]


def capture_terminal():
    """Terminal used to take registration photos: [rules] capture_terminal, else the first desk terminal."""
    key = cfg("rules", "capture_terminal")
    terms = terminals()
    return next((t for t in terms if t.key == key), None) or next((t for t in terms if t.is_desk), None)


def terminal(key):
    for t in terminals():
        if t.key == key:
            return t
    return None


# ================================================================= photos
def process_photo(raw_bytes):
    """Normalise any captured/uploaded image to a terminal-friendly JPEG (<200 KB)."""
    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    if min(img.size) < 200:
        raise ValueError("Photo is too small. Move closer to the camera.")
    img.thumbnail((720, 720))
    for q in (88, 80, 72, 64, 55, 45):
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=q)
        if buf.tell() < 190 * 1024:
            break
    return buf.getvalue()


def save_photo(vendor_id, jpeg, user):
    with db.tx() as c:
        v = c.execute("SELECT vid FROM vendors WHERE id=?", (vendor_id,)).fetchone()
        with open(db.photo_path(v["vid"]), "wb") as f:
            f.write(jpeg)
        c.execute("UPDATE vendors SET has_photo=1, photo_ver=photo_ver+1, updated_at=?, updated_by=? WHERE id=?",
                  (db.now_str(), user, vendor_id))


# ================================================================= sync to terminals
_template_lock = threading.Lock()


def _template_no(t, tf, tt):
    """Plan-template number on terminal t for the daily window tf-tt (2, 3, ...; 1 = all day)."""
    key = f"tpl:{t.key}:{tf}-{tt}"
    with _template_lock:
        n = db.get_setting(key)
        if not n:
            n = int(db.get_setting(f"tplnext:{t.key}", "2"))
            if n > 255:
                raise HikError("No free time-plan templates left on the terminal")
            db.set_setting(f"tplnext:{t.key}", n + 1)
            db.set_setting(key, n)
        return int(n)


def reset_templates(t):
    with db.tx() as c:
        c.execute("DELETE FROM settings WHERE key LIKE ? OR key=?", (f"tpl:{t.key}:%", f"tplnext:{t.key}"))


def _fit(text, max_bytes=32):
    """Cut text so it fits the terminal's 32-byte name field (UTF-8, e.g. Bangla takes 3 bytes a letter)."""
    while len(text.encode("utf-8")) > max_bytes:
        text = text[:-1]
    return text.rstrip()


def display_name(card, name):
    """Name written on the gate terminal while a card is out, from [rules] gate_display.
    Starts with a word, not a digit: some firmware mangles names that start with a number."""
    if not card:
        return _fit(name)
    fmt = cfg("rules", "gate_display", "Card {card} {name}") or "Card {card} {name}"
    head = fmt.split("{name}")[0].format(card=card)          # card part is never cut
    tail = fmt.split("{name}")[1].format(card=card) if "{name}" in fmt else ""
    room = 32 - len((head + tail).encode("utf-8"))
    return _fit(head + _fit(name, max(room, 0)) + tail)


def desired(t, v, visit):
    """(begin, end, shown name, daily window or None) this terminal should hold for the vendor."""
    card = visit["card_no"] if visit and visit["status"] in ("onsite", "checkout") else None
    begin = datetime.strptime(v["valid_from"], "%Y-%m-%d")
    end = datetime.strptime(v["valid_to"], "%Y-%m-%d").replace(hour=23, minute=59, second=59)
    if v["status"] == "removed" or not at_this_site(v):
        return (*DISABLED, _fit(v["label"]), None)      # removed, or registered for another location
    if t.is_desk:
        return begin, end, _fit(v["label"]), None       # desk: all day, so overstayers can still check out
    if cfg_bool("rules", "gate_requires_checkin", True) and not card:
        return (*DISABLED, _fit(v["label"]), None)       # gate locked until a card is issued
    hours = (v["time_from"], v["time_to"]) if cfg_bool("rules", "gate_daily_hours", True) else None
    return begin, end, display_name(card, v["label"]), hours


def _dates_match(cl, emp, begin, end):
    u = cl.get_user(emp)
    if not u:
        return False
    valid = u.get("Valid", {})
    return (valid.get("beginTime", "")[:10] == begin.strftime("%Y-%m-%d")
            and valid.get("endTime", "")[:10] == end.strftime("%Y-%m-%d"))


def _push_one(t, v, visit, sync_row):
    emp = v["vid"]
    begin, end, shown, win = desired(t, v, visit)
    warn = None
    try:
        p = db.photo_path(emp)
        if not v["has_photo"] or not os.path.exists(p):
            raise HikError("No photo stored for this vendor - take a photo first.")
        with open(p, "rb") as f:
            photo = f.read()
        cl = t.client()
        tpl = 1
        if win:
            try:
                tpl = _template_no(t, *win)
                cl.set_time_template(tpl, *win)
            except HikError as e:
                tpl, warn = 1, f"Daily hours not set on this terminal ({e}); app still checks hours at the desk"
        action = cl.upsert_user(emp, shown, begin, end, tpl)
        if action == "created" or not sync_row or sync_row["photo_ver"] != v["photo_ver"]:
            cl.upload_face(emp, photo)
        if not _dates_match(cl, emp, begin, end):
            log.info("Validity not applied for %s on %s - re-creating person", emp, t.key)
            cl.delete_user(emp)
            cl.upsert_user(emp, shown, begin, end, tpl)
            cl.upload_face(emp, photo)
            if not _dates_match(cl, emp, begin, end):
                raise HikError("Terminal did not accept the validity dates")
        state, err = "ok", warn
        if t.role == "gate":
            log.info("Gate %s: vendor %s %s (%s)", t.name, emp,
                     "LOCKED" if begin.year == 2000 else f"OPEN as '{shown}' {begin:%Y-%m-%d}..{end:%Y-%m-%d}"
                     + (f" {win[0]}-{win[1]}" if win else ""), visit["status"] if visit else "no open visit")
    except HikError as e:
        state, err = "failed", str(e)
        if any(k in e.sub.lower() for k in ("face", "picture", "model")):
            err += " - the terminal found no usable face in the photo. Retake it facing the camera."
    with db.tx() as c:
        c.execute("INSERT INTO vendor_sync(vendor_id,terminal,state,error,photo_ver,shown_as,updated_at) "
                  "VALUES(?,?,?,?,?,?,?) ON CONFLICT(vendor_id,terminal) DO UPDATE SET state=excluded.state, "
                  "error=excluded.error, photo_ver=CASE WHEN excluded.state='ok' THEN excluded.photo_ver "
                  "ELSE vendor_sync.photo_ver END, shown_as=excluded.shown_as, updated_at=excluded.updated_at",
                  (v["id"], t.key, state, err, v["photo_ver"] if state == "ok" else -1,
                   shown if state == "ok" else None, db.now_str()))
    return t, state == "ok", err


_push_locks, _push_locks_guard = {}, threading.Lock()


def push_vendor(vendor_id, roles=None):
    """Write the vendor to every terminal (or only those with a role in `roles`).
    One push per vendor at a time, always from the current state. Returns [(Term, ok, message-or-None)]."""
    with _push_locks_guard:
        lock = _push_locks.setdefault(vendor_id, threading.Lock())
    with lock:
        return _push_vendor(vendor_id, roles)


def _push_vendor(vendor_id, roles):
    with db.tx() as c:
        v = db.vendor_full(c, "v.id=?", (vendor_id,))
        if not v:
            return []
        visit = db.open_visit(c, vendor_id)
        syncs = {r["terminal"]: r for r in c.execute("SELECT * FROM vendor_sync WHERE vendor_id=?", (vendor_id,))}
    out = []
    for t in terminals():
        if roles and t.role not in roles:
            continue
        out.append(_push_one(t, v, visit, syncs.get(t.key)))
    return out


def push_summary(results):
    """Human summary of push_vendor() results -> (all_ok, message)."""
    if not results:
        return True, "No terminals configured"
    bad = [f"{t.name}: {m}" for t, ok, m in results if not ok]
    warns = [f"{t.name}: {m}" for t, ok, m in results if ok and m]
    if bad:
        return False, "Terminal sync failed - " + " | ".join(bad)
    msg = "Saved on " + ", ".join(t.name for t, _, _ in results)
    if warns:
        msg += ". Note - " + " | ".join(warns)
    return True, msg


# ================================================================= notifications
def notify(c, kind, message, visit_id=None, vendor_id=None):
    c.execute("INSERT OR IGNORE INTO notifications(kind,visit_id,vendor_id,message,created_at) VALUES(?,?,?,?,?)",
              (kind, visit_id, vendor_id, message, db.now_str()))


# ================================================================= desk actions
_issue_lock = threading.Lock()


class ActionError(Exception):
    pass


def site_location():
    """The location this installation's terminals are at ([app] site_location, default GP House)."""
    return cfg("app", "site_location", db.DEFAULT_LOCATIONS[0]) or db.DEFAULT_LOCATIONS[0]


def at_this_site(v):
    loc = v["location"] if "location" in v.keys() else ""
    return not loc or loc.lower() == site_location().lower()


def checkin_problem(v, at=None):
    if not at_this_site(v):
        return f"Registered for {v['location']}, not {site_location()}"
    return db.validity_problem(v, at=at, check_time=True, early_minutes=rule("checkin_early_minutes", 30))


def manual_checkin(vendor_id, user, reason):
    with db.tx() as c:
        v = db.vendor_full(c, "v.id=?", (vendor_id,))
        if not v:
            raise ActionError("Vendor not found")
        problem = checkin_problem(v)
        if problem:
            raise ActionError(f"Cannot check in: {problem}")
        if not v["company_active"]:
            raise ActionError(f"Company {v['company']} is inactive")
        cur = db.open_visit(c, vendor_id)
        if cur:
            return f"{v['label']} already has an open visit ({cur['status']})"
        if not v["eff_company_id"]:
            raise ActionError("No company or responsible vendor company on the registration - edit it first")
        c.execute("INSERT INTO visits(vendor_id,company_id,visit_date,status,checkin_at,checkin_method,checkin_by,note,"
                  "location,floors) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (vendor_id, v["eff_company_id"], db.today_str(), "waiting", db.now_str(), "manual", user,
                   f"Manual check-in: {reason}" if reason else None, v["location"], v["floors"]))
    return f"{v['label']} checked in manually"


def issue_card(visit_id, card, user):
    """Record the card, enable the gate. Returns (message, warning-or-None)."""
    card = card.strip()
    if not card or len(card) > 20:
        raise ActionError("Type the card number (max 20 characters)")
    with _issue_lock, db.tx() as c:
        vi = c.execute("SELECT * FROM visits WHERE id=?", (visit_id,)).fetchone()
        if not vi or vi["status"] != "waiting":
            raise ActionError("This check-in is no longer waiting for a card")
        v = db.vendor_full(c, "v.id=?", (vi["vendor_id"],))
        clash = c.execute("SELECT ve.label AS name FROM visits vi JOIN vendors ve ON ve.id=vi.vendor_id "
                          "WHERE vi.status IN ('onsite','checkout') AND vi.card_no=?", (card,)).fetchone()
        if clash:
            raise ActionError(f"Card {card} is already out with {clash['name']}. It must be returned first.")
        for m in c.execute("SELECT id FROM visits WHERE card_no=? AND card_missing=1 AND card_recovered_at IS NULL",
                           (card,)).fetchall():
            c.execute("UPDATE visits SET card_recovered_at=?, card_recovered_by=?, "
                      "note=TRIM(COALESCE(note,'') || ' Card recovered: re-issued') WHERE id=?",
                      (db.now_str(), user, m["id"]))
        problem = db.validity_problem(v, check_time=True, early_minutes=rule("checkin_early_minutes", 30))
        if problem:
            raise ActionError(f"Cannot issue: {problem}")
        if not v["company_active"]:
            raise ActionError(f"Company {v['company']} is inactive - ask the admin")
        problem = db.limit_problem(c, v["id"], vi["company_id"])
        if problem:
            raise ActionError(f"Card cannot be issued: {problem}")
        c.execute("UPDATE visits SET status='onsite', card_no=?, card_issued_at=?, card_issued_by=? WHERE id=?",
                  (card, db.now_str(), user, visit_id))
    log.info("Card %s issued to %s (%s) by %s", card, v["vid"], v["label"], user)
    ok, msg = push_summary(push_vendor(v["id"], roles=("gate",)))
    if not ok:
        with db.tx() as c:
            notify(c, "gate_sync", f"Gate not updated for {v['label']} (card {card}): {msg}. Retrying automatically.",
                   visit_id, v["id"])
        return f"Card {card} issued to {v['label']}", msg
    return f"Card {card} issued to {v['label']} - gate open for them", None


def return_card(visit_id, user, card=None):
    """Card handed back after the face check-out. With [rules] checkout_confirm = card (default) the operator
    must type the card number, so an accidental Enter can never lock the gate."""
    with db.tx() as c:
        vi = c.execute("SELECT vi.*, ve.label AS name FROM visits vi JOIN vendors ve ON ve.id=vi.vendor_id WHERE vi.id=?",
                       (visit_id,)).fetchone()
        if not vi:
            raise ActionError("Visit not found")
        if vi["status"] == "onsite":
            raise ActionError(f"{vi['name']} must look at the desk terminal to check out before the card is returned")
        if vi["status"] != "checkout":
            raise ActionError("This visit is not checking out")
        if cfg("rules", "checkout_confirm", "button") == "card" or card is not None:
            if (card or "").strip().upper() != (vi["card_no"] or "").strip().upper():
                raise ActionError(f"Type the number written on the card {vi['name']} hands back" if not card
                                  else f"{card} is not the card issued to {vi['name']}")
        c.execute("UPDATE visits SET status='closed', returned_at=?, returned_by=? WHERE id=?",
                  (db.now_str(), user, visit_id))
    log.info("Card %s returned by %s, received by %s", vi["card_no"], vi["name"], user)
    push_vendor(vi["vendor_id"], roles=("gate",))
    return f"Card {vi['card_no']} returned - {vi['name']} checked out"


def return_by_card(card, user):
    with db.tx() as c:
        vi = c.execute("SELECT id FROM visits WHERE status IN ('onsite','checkout') AND card_no=?",
                       (card.strip(),)).fetchone()
    if vi:
        return return_card(vi["id"], user, card.strip())
    if not vi:
        with db.tx() as c:
            m = c.execute("SELECT id FROM visits WHERE card_no=? AND card_missing=1 AND card_recovered_at IS NULL "
                          "ORDER BY id DESC LIMIT 1", (card.strip(),)).fetchone()
        if m:
            return card_recovered(m["id"], user, "handed back at desk")
        raise ActionError(f"Card {card} is not issued to anyone")


def force_checkout(visit_id, user, reason):
    if not reason:
        raise ActionError("A reason is required")
    with db.tx() as c:
        vi = c.execute("SELECT vi.*, ve.label AS name FROM visits vi JOIN vendors ve ON ve.id=vi.vendor_id WHERE vi.id=?",
                       (visit_id,)).fetchone()
        if not vi or vi["status"] not in ("onsite", "checkout"):
            raise ActionError("Visit is not open")
        c.execute("UPDATE visits SET status='closed', checkout_method='forced', returned_at=?, returned_by=?, "
                  "note=TRIM(COALESCE(note,'') || ' Forced checkout: ' || ?) WHERE id=?",
                  (db.now_str(), user, reason, visit_id))
    log.warning("Forced checkout of %s (card %s) by %s: %s", vi["name"], vi["card_no"], user, reason)
    push_vendor(vi["vendor_id"], roles=("gate",))
    return f"{vi['name']} checked out (forced)"


def not_leaving(visit_id, user):
    """Face check-out scan was accidental: back to 'inside', gate stays open."""
    with db.tx() as c:
        vi = c.execute("SELECT vi.*, ve.label AS name FROM visits vi JOIN vendors ve ON ve.id=vi.vendor_id WHERE vi.id=?",
                       (visit_id,)).fetchone()
        if not vi or vi["status"] != "checkout":
            raise ActionError("This visit is not checking out")
        c.execute("UPDATE visits SET status='onsite', checkout_scan_at=NULL, checkout_method=NULL, "
                  "note=TRIM(COALESCE(note,'') || ' Check-out scan cancelled by ' || ?) WHERE id=?", (user, visit_id))
    log.info("Check-out scan of %s (card %s) cancelled by %s - still inside", vi["name"], vi["card_no"], user)
    return f"{vi['name']} is still inside - card {vi['card_no']} and gate stay active"


def mark_card_missing(visit_id, user, note):
    """Vendor has left the building without returning the card: close the visit, lock the gate, flag the card."""
    if not note:
        raise ActionError("Write what happened (e.g. 'called vendor, already left, will return tomorrow')")
    with db.tx() as c:
        vi = c.execute("SELECT vi.*, ve.label AS name FROM visits vi JOIN vendors ve ON ve.id=vi.vendor_id WHERE vi.id=?",
                       (visit_id,)).fetchone()
        if not vi or vi["status"] not in ("onsite", "checkout"):
            raise ActionError("Visit is not open")
        c.execute("UPDATE visits SET status='closed', checkout_method='card_not_returned', card_missing=1, "
                  "returned_by=?, note=TRIM(COALESCE(note,'') || ' Card not returned: ' || ?) WHERE id=?",
                  (user, note, visit_id))
        notify(c, "card_missing", f"Card {vi['card_no']} not returned by {vi['name']} - recorded by {user}: {note}",
               visit_id, vi["vendor_id"])
    log.warning("Card %s NOT returned by %s - recorded by %s: %s", vi["card_no"], vi["name"], user, note)
    push_vendor(vi["vendor_id"], roles=("gate",))
    return f"Card {vi['card_no']} recorded as not returned by {vi['name']}. Gate locked for them."


def card_recovered(visit_id, user, how="returned at desk"):
    with db.tx() as c:
        vi = c.execute("SELECT * FROM visits WHERE id=? AND card_missing=1 AND card_recovered_at IS NULL",
                       (visit_id,)).fetchone()
        if not vi:
            raise ActionError("This card is not marked as missing")
        c.execute("UPDATE visits SET card_recovered_at=?, card_recovered_by=?, "
                  "note=TRIM(COALESCE(note,'') || ' Card recovered: ' || ?) WHERE id=?",
                  (db.now_str(), user, how, visit_id))
    log.info("Missing card %s recovered (%s) by %s", vi["card_no"], how, user)
    return f"Card {vi['card_no']} marked as recovered"


def cancel_visit(visit_id, user):
    with db.tx() as c:
        c.execute("UPDATE visits SET status='cancelled', returned_by=?, note=TRIM(COALESCE(note,'') || "
                  "' Cancelled at desk') WHERE id=? AND status='waiting'", (user, visit_id))


# ================================================================= events from terminals
def _parse_dev_time(s):
    return s[:19].replace("T", " ") if s else ""


def handle_event(t, ev, minor, kind, ev_time):
    """Store a terminal event once and act on it. Returns True if it was new."""
    emp = ev.get("employeeNoString") or str(ev.get("employeeNo") or "")
    key = f"{t.key}|{ev.get('serialNo', '')}|{ev_time}|{emp}|{minor}"
    with db.tx() as c:
        if c.execute("SELECT 1 FROM events WHERE event_key=?", (key,)).fetchone():
            return False
        v = db.vendor_full(c, "v.vid=?", (emp,)) if emp else None
        outcome = None
        if kind == "other":
            outcome = (f"{'GATE' if not t.is_desk else 'desk'} event code {minor}"
                       + (" - not opened (refused by terminal)" if not t.is_desk else " - not acted on"))
        elif ev_time[:10] == db.today_str():
            at = db.parse_dt(ev_time)
            if t.is_desk:
                outcome = _desk_scan(c, t, v, kind, at)
            else:
                outcome = _gate_scan(c, t, v, kind, at)
        else:
            outcome = "old event (not acted on)"
        c.execute("INSERT INTO events(event_key,terminal,event_time,employee_no,name,minor,kind,outcome,received_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?)", (key, t.key, ev_time, emp, ev.get("name", ""), minor, kind,
                                                outcome, db.now_str()))
    return True


def _desk_scan(c, t, v, kind, at):
    if kind == "other":
        return "terminal event (not acted on)"
    if not v:
        return "unknown face" if kind == "fail" else "person not in system"
    if kind != "pass":
        return "denied by terminal (expired or removed)"
    vi = db.open_visit(c, v["id"])
    if vi:
        if vi["status"] == "onsite":
            if t.role == "desk_in":
                return "ignored: already inside (use the check-out terminal)"
            since = db.parse_dt(vi["card_issued_at"])
            gap = rule("checkout_min_minutes", 10)
            if at - since < timedelta(minutes=gap):
                return f"ignored: repeat scan within {gap} min of card issue"
            c.execute("UPDATE visits SET status='checkout', checkout_scan_at=?, checkout_method='face' WHERE id=?",
                      (at.strftime("%Y-%m-%d %H:%M:%S"), vi["id"]))
            return f"CHECK-OUT: collect card {vi['card_no']}"
        if vi["status"] == "waiting":
            return "ignored: already waiting for a card"
        return "ignored: already checking out"
    if t.role == "desk_out":
        return "ignored: not checked in"
    problem = checkin_problem(v, at)
    if problem:
        return f"DENIED: {problem}"
    if not v["company_active"]:
        return f"DENIED: company {v['company']} inactive"
    if not v["eff_company_id"]:
        return "DENIED: no company on the registration"
    c.execute("INSERT INTO visits(vendor_id,company_id,visit_date,status,checkin_at,checkin_method,checkin_terminal,"
              "location,floors) VALUES(?,?,?,?,?,?,?,?,?)",
              (v["id"], v["eff_company_id"], at.strftime("%Y-%m-%d"), "waiting", at.strftime("%Y-%m-%d %H:%M:%S"),
               "face", t.key, v["location"], v["floors"]))
    return "CHECK-IN: issue a card"


def _gate_scan(c, t, v, kind, at):
    if kind == "other":
        return "gate: terminal event (see code)"
    if not v:
        return "unknown face at gate" if kind == "fail" else "person not in system"
    if kind != "pass":
        return "gate DENIED (not checked in, expired or outside hours)"
    vi = db.open_visit(c, v["id"])
    if vi and vi["status"] in ("onsite", "checkout"):
        if not vi["gate_entry_at"]:
            c.execute("UPDATE visits SET gate_entry_at=? WHERE id=?", (at.strftime("%Y-%m-%d %H:%M:%S"), vi["id"]))
        return f"gate entry with card {vi['card_no']}"
    if not c.execute("SELECT 1 FROM notifications WHERE kind='gate_no_checkin' AND vendor_id=? "
                     "AND substr(created_at,1,10)=?", (v["id"], db.today_str())).fetchone():
        notify(c, "gate_no_checkin", f"{v['label']} ({v['company']}, {v['phone'] or 'no phone'}) entered through the gate "
                                     f"without collecting a card at the desk", None, v["id"])
    return "gate entry WITHOUT desk check-in"


# ================================================================= background work
class Poller(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="terminal-poller")
        self.stop_evt = threading.Event()
        self.state = {}       # key -> {online, error, last_ok}
        self._last_slow = 0
        self._last_hourly = 0

    def status(self):
        out = []
        for t in terminals():
            s = self.state.get(t.key, {})
            out.append({"key": t.key, "name": t.name, "role": t.role, "online": s.get("online"),
                        "error": s.get("error", ""), "last_ok": s.get("last_ok")})
        return out

    def run(self):
        log.info("Terminal poller started for %s", ", ".join(f"{t.name} ({t.role})" for t in terminals()))
        while not self.stop_evt.is_set():
            for t in terminals():
                try:
                    poll_terminal(t)
                    self.state[t.key] = {"online": True, "error": "", "last_ok": datetime.now().strftime("%H:%M:%S")}
                except HikError as e:
                    if self.state.get(t.key, {}).get("online") is not False:
                        log.warning("%s poll failed: %s", t.name, e)
                    self.state[t.key] = {"online": False, "error": str(e),
                                         "last_ok": self.state.get(t.key, {}).get("last_ok")}
                except Exception as e:
                    log.exception("Poller error on %s", t.key)
                    self.state[t.key] = {"online": False, "error": f"{e.__class__.__name__}: {e}"}
            for job, every, attr in ((check_overstay, 0, None), (retry_sync, 60, "_last_slow"),
                                     (housekeeping, 3600, "_last_hourly")):
                try:
                    if attr is None:
                        job()
                    elif time.time() - getattr(self, attr) > every:
                        setattr(self, attr, time.time())
                        job()
                except Exception:
                    log.exception("Background job %s failed", job.__name__)
            self.stop_evt.wait(max(1, cfg_int("events", "poll_seconds", 3)))


_all_events_ok = {}


def poll_terminal(t):
    cl = t.client()
    now = datetime.now()
    bm_key = f"last_event:{t.key}"
    last = db.get_setting(bm_key)
    start = (datetime.strptime(last, "%Y-%m-%d %H:%M:%S") - timedelta(minutes=2)) if last \
        else now - timedelta(minutes=10)
    start = max(start, now - timedelta(days=1))
    end = now + timedelta(hours=12)       # tolerate a terminal clock running ahead
    newest = last
    kinds = [(m, "pass") for m in cfg_int_list("events", "face_pass_minors")] + \
            [(m, "fail") for m in cfg_int_list("events", "face_fail_minors")]
    events = []
    for minor, kind in kinds:
        for ev in cl.search_events(start, end, minor, tz=tz_offset()):
            events.append((_parse_dev_time(ev.get("time", "")), minor, kind, ev))
    # Also every other access event that names a person (e.g. refused by time schedule), so nothing is invisible
    if _all_events_ok.get(t.key, True):
        known = {m for m, _ in kinds}
        try:
            for ev in cl.search_events(start, end, 0, tz=tz_offset()):
                m = int(ev.get("minor") or 0)
                if m not in known and (ev.get("employeeNoString") or ev.get("employeeNo")):
                    events.append((_parse_dev_time(ev.get("time", "")), m, "other", ev))
        except HikError as e:
            log.info("%s does not support searching all events (%s) - only face codes are read", t.name, e)
            _all_events_ok[t.key] = False
    for ev_time, minor, kind, ev in sorted(events, key=lambda e: e[0]):   # oldest first: check-in before check-out
        if handle_event(t, ev, minor, kind, ev_time) and ev_time and (not newest or ev_time > newest):
            newest = ev_time
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    if newest and newest != last:
        db.set_setting(bm_key, min(newest, now_s))
    elif not last:
        db.set_setting(bm_key, now_s)


def check_overstay():
    grace = timedelta(minutes=rule("overstay_grace_minutes", 10))
    now = db.now()
    with db.tx() as c:
        rows = c.execute("SELECT vi.id, vi.visit_date, vi.card_no, ve.id AS vendor_id, ve.label AS name, ve.phone, "
                         "ve.time_from, ve.time_to, co.name AS company FROM visits vi "
                         "JOIN vendors ve ON ve.id=vi.vendor_id JOIN companies co ON co.id=vi.company_id "
                         "WHERE vi.status IN ('onsite','checkout') AND vi.overstay=0").fetchall()
        for r in rows:
            if now > db.window(r, r["visit_date"])[1] + grace:
                c.execute("UPDATE visits SET overstay=1 WHERE id=?", (r["id"],))
                notify(c, "overstay", f"OVERSTAY: {r['name']} ({r['company']}) {r['phone']} - card {r['card_no']}, "
                                      f"access hours ended {r['time_to']}", r["id"], r["vendor_id"])
                log.info("Overstay: %s card %s", r["name"], r["card_no"])


def retry_sync():
    with db.tx() as c:
        rows = c.execute("SELECT DISTINCT vendor_id FROM vendor_sync WHERE state!='ok' LIMIT 20").fetchall()
        missing = []
        for t in terminals():        # vendors never sent to this terminal (e.g. a newly added terminal)
            missing += [r["id"] for r in c.execute(
                "SELECT id FROM vendors v WHERE has_photo=1 AND NOT EXISTS (SELECT 1 FROM vendor_sync s "
                "WHERE s.vendor_id=v.id AND s.terminal=?) LIMIT 20", (t.key,))]
    for vid in {r["vendor_id"] for r in rows} | set(missing):
        push_vendor(vid)


def housekeeping():
    """Hourly: expire vendors (terminals deny them), cancel stale check-ins. Nothing is deleted."""
    today = db.today_str()
    with db.tx() as c:
        c.execute("UPDATE visits SET status='cancelled', note=TRIM(COALESCE(note,'') || ' Auto-closed: no card issued') "
                  "WHERE status='waiting' AND visit_date < ?", (today,))
        expired = [r["id"] for r in c.execute("SELECT id FROM vendors WHERE status='active' AND valid_to < ?", (today,))]
        for vid in expired:
            c.execute("UPDATE vendors SET status='expired', updated_at=?, updated_by='system' WHERE id=?",
                      (db.now_str(), vid))
    for vid in expired:
        push_vendor(vid)


def clean_terminal(t):
    """Delete persons on the terminal that are not vendors in this system (e.g. old test entries)."""
    with db.tx() as c:
        known = {r["vid"] for r in c.execute("SELECT vid FROM vendors")}
    cl = t.client()
    extra = [u["employeeNo"] for u in cl.list_users() if u.get("employeeNo") not in known]
    for emp in extra:
        cl.delete_face(emp)
        cl.delete_user(emp)
    return extra
