"""
Vendor Gate - vendor registration, face check-in/check-out, card issue and gate access.

Run:  python app.py      (or double-click start.bat on Windows)
Open: https://localhost:8443
"""
import base64
import io
import json
import ipaddress
import logging
import os
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, session,
                   url_for)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

import core
import db
import demo
from hikvision import HikError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("vendorgate")

CONFIG_PATH = core.load_config()
_archived = db.init()
if _archived:
    log.warning("Old version-1 database archived to %s - starting with a fresh database", _archived)

HTTPS = core.cfg_bool("app", "https", False)
PW_METHOD = "pbkdf2:sha256:600000"

app = Flask(__name__)
_secret_file = os.path.join(db.DATA_DIR, "secret.key")
if not os.path.exists(_secret_file):
    with open(_secret_file, "w") as f:
        f.write(secrets.token_hex(32))
app.secret_key = open(_secret_file).read().strip()
app.permanent_session_lifetime = timedelta(hours=14)
BEHIND_PROXY = core.cfg_bool("app", "behind_proxy", False)   # hosted behind an HTTPS proxy (Render, Caddy, ...)
if BEHIND_PROXY:
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(SESSION_COOKIE_NAME="vg_session", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  SESSION_COOKIE_SECURE=core.cfg_bool("app", "secure_cookie", HTTPS or BEHIND_PROXY),
                  MAX_CONTENT_LENGTH=12 * 1024 * 1024)
DEMO = demo.enabled()

poller = core.Poller()


def _bootstrap_admin():
    with db.tx() as c:
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            pw = core.cfg("app", "initial_admin_password", "Admin@12345") or "Admin@12345"
            c.execute("INSERT INTO users(username,full_name,role,pw_hash,must_change,created_at) VALUES(?,?,?,?,1,?)",
                      ("admin", "Administrator", "admin", generate_password_hash(pw, PW_METHOD), db.now_str()))
            log.warning("Created first admin account: user name 'admin' (password from config.ini, "
                        "must be changed at first login)")


_bootstrap_admin()


# ================================================================= security
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.template_global()
def csrf_field():
    return Markup(f'<input type="hidden" name="csrf_token" value="{csrf_token()}">')


app.jinja_env.globals["csrf_token"] = csrf_token


def admin_ip_allowed(ip):
    allowed = [x.strip() for x in core.cfg("app", "admin_allowed_ips").split(",") if x.strip()]
    if not allowed:
        return True
    try:
        addr = ipaddress.ip_address(ip)
        return any(addr in ipaddress.ip_network(a, strict=False) for a in allowed)
    except ValueError:
        return False


@app.before_request
def load_user_and_csrf():
    g.user = None
    uid = session.get("uid")
    if uid:
        with db.tx() as c:
            u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if u and session.get("pwv") == u["pw_hash"][-12:] and \
                (u["role"] != "admin" or admin_ip_allowed(request.remote_addr)):
            g.user = u
        else:
            session.clear()
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        if not session.get("csrf") or not secrets.compare_digest(sent, session["csrf"]):
            log.warning("CSRF check failed from %s on %s", request.remote_addr, request.path)
            if request.path.startswith("/api/"):
                return jsonify(error="Security token expired - reload the page"), 400
            flash("Your session expired - please try again.", "error")
            return redirect(request.path if request.path != "/login" else url_for("login"))


@app.after_request
def security_headers(resp):
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "media-src 'self' blob:; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; object-src 'none'")
    if HTTPS:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if resp.mimetype in ("text/html", "application/json"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


_fails, _fails_lock = {}, threading.Lock()
MAX_FAILS, LOCK_SECONDS = 5, 600


def _blocked(key):
    with _fails_lock:
        n, since = _fails.get(key, (0, 0))
        if n >= MAX_FAILS and time.time() - since < LOCK_SECONDS:
            return True
        if n and time.time() - since >= LOCK_SECONDS:
            _fails.pop(key, None)
        return False


def _failed(key):
    with _fails_lock:
        n, since = _fails.get(key, (0, 0))
        _fails[key] = (n + 1, since if n else time.time())


def _ip_failed(ip):
    """Per-address counter: 20 wrong passwords from one PC (any user names) also locks that PC for 10 min."""
    with _fails_lock:
        n, since = _ip_fails.get(ip, (0, 0))
        _ip_fails[ip] = (n + 1, since if n else time.time())
        if n + 1 >= 4 * MAX_FAILS:
            _fails[ip] = (MAX_FAILS, time.time())
            _ip_fails.pop(ip, None)


_ip_fails = {}


def _safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


# ================================================================= auth
def user_name():
    return g.user["full_name"] if g.get("user") else "system"


def is_admin():
    return bool(g.get("user") and g.user["role"] == "admin")


def login_required(fn):
    @wraps(fn)
    def wrap(*a, **kw):
        if not g.user:
            if request.path.startswith("/api/"):
                return jsonify(error="Session expired - please log in again"), 401
            return redirect(url_for("login", next=request.path))
        if g.user["must_change"] and request.endpoint not in ("password", "logout"):
            if request.path.startswith("/api/"):
                return jsonify(error="Change your password first"), 403
            return redirect(url_for("password"))
        return fn(*a, **kw)
    return wrap


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrap(*a, **kw):
        if not is_admin():
            if request.path.startswith("/api/"):
                return jsonify(error="Admin only"), 403
            flash("That page is for the control-room admin only.", "error")
            return redirect(url_for("desk"))
        return fn(*a, **kw)
    return wrap


@app.context_processor
def inject():
    return {"user": g.get("user"), "is_admin": is_admin(), "site_name": core.cfg("app", "site_name", "Vendor Gate"),
            "today": db.today_str(), "demo": DEMO}


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()[:40]
        pw = request.form.get("password", "")
        ip = request.remote_addr
        key = f"{ip}|{username.lower()}"
        if _blocked(key) or _blocked(ip):
            flash("Too many wrong passwords. Try again in 10 minutes.", "error")
            return render_template("login.html", https=HTTPS), 429
        with db.tx() as c:
            u = c.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
        if not u or not check_password_hash(u["pw_hash"], pw):
            _failed(key)
            _ip_failed(ip)
            log.warning("Failed login for '%s' from %s", username, ip)
            flash("Wrong user name or password.", "error")
        elif u["role"] == "admin" and not admin_ip_allowed(ip):
            log.warning("Admin login for '%s' refused from %s (not a control-room address)", username, ip)
            flash("Admin accounts can only log in from the control room.", "error")
        else:
            session.clear()
            session.permanent = True
            session.update(uid=u["id"], pwv=u["pw_hash"][-12:])
            csrf_token()
            with db.tx() as c:
                c.execute("UPDATE users SET last_login=? WHERE id=?", (db.now_str(), u["id"]))
            log.info("Login: '%s' (%s) from %s", u["username"], u["role"], ip)
            return redirect(_safe_next(request.args.get("next")) or url_for("home"))
    return render_template("login.html", https=HTTPS)


@app.route("/logout")
def logout():
    if g.user:
        log.info("Logout: '%s'", g.user["username"])
    session.clear()
    return redirect(url_for("login"))


def _pw_problem(new, new2):
    if new != new2:
        return "The two new passwords do not match."
    if len(new) < 8 or new.isalpha() or new.isdigit():
        return "Use at least 8 characters with letters and numbers."
    return None


@app.route("/password", methods=["GET", "POST"])
@login_required
def password():
    if request.method == "POST":
        cur, new, new2 = (request.form.get(k, "") for k in ("current", "new", "new2"))
        err = None if check_password_hash(g.user["pw_hash"], cur) else "Current password is wrong."
        err = err or _pw_problem(new, new2) or ("Choose a password different from the current one."
                                                if new == cur else None)
        if err:
            flash(err, "error")
        else:
            h = generate_password_hash(new, PW_METHOD)
            with db.tx() as c:
                c.execute("UPDATE users SET pw_hash=?, must_change=0 WHERE id=?", (h, g.user["id"]))
            session["pwv"] = h[-12:]
            log.info("Password changed by '%s'", g.user["username"])
            flash("Password changed.", "ok")
            return redirect(url_for("home"))
    return render_template("password.html")


@app.route("/")
@login_required
def home():
    return redirect(url_for("admin_home") if is_admin() else url_for("desk"))


# ================================================================= live data for desk + control room
def _row(r):
    d = dict(r)
    if "has_photo" in d:
        d["photo"] = url_for("photo", vid=r["vid"]) if r["has_photo"] else None
    return d


VISIT_SQL = ("SELECT vi.*, ve.vid, ve.label AS name, ve.name AS vendor_name, ve.nid, ve.phone, ve.gp_emp_name, "
             "ve.gp_emp_id, ve.gp_emp_phone, ve.time_from, ve.time_to, ve.valid_to, ve.has_photo, ve.resp_name, "
             "ve.resp_phone, rc.name AS resp_company, co.name AS limit_company, "
             "CASE WHEN ve.company_id IS NULL THEN 'via ' || co.name ELSE co.name END AS company "
             "FROM visits vi JOIN vendors ve ON ve.id=vi.vendor_id JOIN companies co ON co.id=vi.company_id "
             "LEFT JOIN companies rc ON rc.id=ve.resp_company_id ")


def desk_data():
    today, now = db.today_str(), db.now()
    term_names = {t.key: t.name for t in core.terminals()}
    with db.tx() as c:
        waiting = []
        for r in c.execute(VISIT_SQL + "WHERE vi.status='waiting' ORDER BY vi.checkin_at").fetchall():
            d = _row(r)
            d["blocked"] = db.limit_problem(c, r["vendor_id"], r["company_id"])
            d["owes"] = [f"{o['card_no']} ({o['visit_date']})" for o in db.owed_cards(c, r["vendor_id"])]
            waiting.append(d)
        checkout = [_row(r) for r in c.execute(VISIT_SQL + "WHERE vi.status='checkout' ORDER BY vi.checkout_scan_at")]
        onsite = []
        for r in c.execute(VISIT_SQL + "WHERE vi.status IN ('onsite','checkout') ORDER BY vi.card_issued_at DESC"):
            d = _row(r)
            end = db.window(r, r["visit_date"])[1]
            d["over_min"] = max(0, int((now - end).total_seconds() // 60)) if r["overstay"] else 0
            d["overnight"] = r["visit_date"] < today
            onsite.append(d)
        gate_keys = [t.key for t in core.terminals() if t.role == "gate"]
        for d in onsite:
            rows_ = [c.execute("SELECT state, shown_as FROM vendor_sync WHERE vendor_id=? AND terminal=?",
                               (d["vendor_id"], k)).fetchone() for k in gate_keys]
            if not gate_keys:
                d["gate"] = None
            elif all(r and r["state"] == "ok" and d["card_no"] in (r["shown_as"] or "") for r in rows_):
                d["gate"] = "open"
            elif any(r and r["state"] == "failed" for r in rows_):
                d["gate"] = "failed"
            else:
                d["gate"] = "pending"
        overstay = [d for d in onsite if d["overstay"]]
        unreturned = [_row(r) for r in c.execute(VISIT_SQL + "WHERE vi.card_missing=1 AND vi.card_recovered_at IS NULL "
                                                 "ORDER BY vi.visit_date DESC")]
        notes = [dict(r) for r in c.execute("SELECT * FROM notifications WHERE ack_at IS NULL ORDER BY id DESC LIMIT 30")]
        companies = []
        for co in c.execute("SELECT * FROM companies WHERE active=1 AND (daily_limit>0 OR monthly_limit>0) "
                            "ORDER BY name").fetchall():
            day_n, month_n = db.company_usage(c, co["id"], today)
            companies.append({"name": co["name"], "today": day_n, "daily_limit": co["daily_limit"],
                              "month": month_n, "monthly_limit": co["monthly_limit"],
                              "full": bool((co["daily_limit"] and day_n >= co["daily_limit"]) or
                                           (co["monthly_limit"] and month_n >= co["monthly_limit"]))})
        feed = []
        for r in c.execute("SELECT e.*, v.label AS vname, co.name AS company FROM events e "
                           "LEFT JOIN vendors v ON v.vid=e.employee_no LEFT JOIN companies co ON co.id=v.company_id "
                           "ORDER BY e.event_time DESC, e.received_at DESC LIMIT 15"):
            d = dict(r)
            d["terminal_name"] = term_names.get(r["terminal"], r["terminal"])
            feed.append(d)
        st = c.execute("SELECT COUNT(*) n, SUM(status='closed') ret FROM visits WHERE visit_date=? "
                       "AND status!='cancelled'", (today,)).fetchone()
    return {"waiting": waiting, "checkout": checkout, "onsite": onsite, "overstay": overstay, "unreturned": unreturned,
            "notifications": notes, "companies": companies, "feed": feed, "terminals": poller.status(),
            "stats": {"checkins": st["n"] or 0, "returned": st["ret"] or 0, "inside": len(onsite),
                      "overstay": len(overstay), "waiting": len(waiting), "checkout": len(checkout),
                      "unreturned": len(unreturned)},
            "server_time": now.strftime("%H:%M:%S"), "is_admin": is_admin(),
            "checkout_confirm": core.cfg("rules", "checkout_confirm", "button") or "button"}


@app.route("/admin")
@admin_required
def admin_home():
    soon = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
    with db.tx() as c:
        expiring = c.execute(db.VENDOR_SELECT + "WHERE v.status='active' AND v.valid_to BETWEEN ? AND ? "
                             "ORDER BY v.valid_to LIMIT 15",
                             (db.today_str(), soon)).fetchall()
        failed = c.execute("SELECT COUNT(DISTINCT vendor_id) FROM vendor_sync WHERE state='failed'").fetchone()[0]
        no_company = c.execute("SELECT COUNT(*) FROM companies WHERE active=1").fetchone()[0] == 0
    return render_template("admin_home.html", expiring=expiring, failed=failed, no_company=no_company)


@app.route("/desk")
@login_required
def desk():
    return render_template("desk.html")


@app.route("/api/desk")
@login_required
def api_desk():
    return jsonify(desk_data())


def _api(fn):
    try:
        out = fn()
        if isinstance(out, tuple):
            return jsonify(ok=True, message=out[0], warning=out[1])
        return jsonify(ok=True, message=out)
    except core.ActionError as e:
        return jsonify(error=str(e)), 409


def _body(key, maxlen=200):
    return str((request.get_json(silent=True) or {}).get(key, "")).strip()[:maxlen]


@app.route("/api/visits/<int:vid>/issue", methods=["POST"])
@login_required
def api_issue(vid):
    return _api(lambda: core.issue_card(vid, _body("card_no", 40), user_name()))


@app.route("/api/visits/<int:vid>/cancel", methods=["POST"])
@login_required
def api_cancel(vid):
    return _api(lambda: core.cancel_visit(vid, user_name()) or "Check-in cancelled")


@app.route("/api/visits/<int:vid>/return", methods=["POST"])
@login_required
def api_return(vid):
    card = (request.get_json(silent=True) or {}).get("card_no")
    return _api(lambda: core.return_card(vid, user_name(), None if card is None else str(card)[:40]))


@app.route("/api/visits/<int:vid>/not-leaving", methods=["POST"])
@login_required
def api_not_leaving(vid):
    return _api(lambda: core.not_leaving(vid, user_name()))


@app.route("/api/return-card", methods=["POST"])
@login_required
def api_return_card():
    return _api(lambda: core.return_by_card(_body("card_no", 40), user_name()))


@app.route("/api/visits/<int:vid>/force-checkout", methods=["POST"])
@admin_required
def api_force_checkout(vid):
    return _api(lambda: core.force_checkout(vid, user_name(), _body("reason")))


@app.route("/api/visits/<int:vid>/card-missing", methods=["POST"])
@login_required
def api_card_missing(vid):
    return _api(lambda: core.mark_card_missing(vid, user_name(), _body("note", 300)))


@app.route("/api/visits/<int:vid>/card-recovered", methods=["POST"])
@login_required
def api_card_recovered(vid):
    return _api(lambda: core.card_recovered(vid, user_name(), _body("how", 120) or "returned at desk"))


@app.route("/api/vendors/<int:vendor_id>/checkin", methods=["POST"])
@login_required
def api_manual_checkin(vendor_id):
    return _api(lambda: core.manual_checkin(vendor_id, user_name(), _body("reason")))


@app.route("/api/notifications/<int:nid>/ack", methods=["POST"])
@login_required
def api_ack(nid):
    with db.tx() as c:
        c.execute("UPDATE notifications SET ack_at=?, ack_by=? WHERE id=? AND ack_at IS NULL",
                  (db.now_str(), user_name(), nid))
    return jsonify(ok=True)


def _vendor_json(v):
    return {"id": v["id"], "vid": v["vid"], "name": v["label"], "vendor_name": v["name"], "nid": v["nid"],
            "company": v["company"], "phone": v["phone"], "location": v["location"], "floors": v["floors"],
            "gp_emp_name": v["gp_emp_name"], "valid_from": v["valid_from"], "valid_to": v["valid_to"],
            "time_from": v["time_from"], "time_to": v["time_to"], "status": v["status"],
            "problem": core.checkin_problem(v), "photo": url_for("photo", vid=v["vid"]) if v["has_photo"] else None,
            "edit": url_for("vendor_edit", vendor_id=v["id"])}


_capture_lock = threading.Lock()


@app.route("/api/capture-face", methods=["POST"])
@login_required
def api_capture_face():
    t = core.capture_terminal()
    if not t:
        return jsonify(error="No desk terminal configured"), 409
    if not _capture_lock.acquire(blocking=False):
        return jsonify(error="Another photo is being taken - try again in a moment"), 409
    try:
        raw, variant = t.client().capture_face(prefer=db.get_setting(f"capture_variant:{t.key}"))
        db.set_setting(f"capture_variant:{t.key}", variant)
        jpeg = core.process_photo(raw)
    except HikError as e:
        return jsonify(error=f"{t.name}: {e}"), 409
    except ValueError as e:
        return jsonify(error=str(e)), 409
    finally:
        _capture_lock.release()
    log.info("Face photo captured on %s by %s", t.name, user_name())
    return jsonify(ok=True, terminal=t.name, photo="data:image/jpeg;base64," + base64.b64encode(jpeg).decode())


def _new_url(phone="", who=""):
    who = who.strip()
    nid = db.normalize_nid(who) if who.replace(" ", "").replace("-", "").isdigit() else None
    return url_for("vendor_new", phone=db.normalize_phone(phone) or "", nid=nid or "",
                   name="" if nid is not None or who.replace(" ", "").isdigit() else who)


@app.route("/api/vendors/search")
@login_required
def api_vendor_search():
    """Desk 'Find vendor': one box - contact number, name, NID, 4-digit ID or company."""
    q = request.args.get("q", "").strip()[:60]
    phone = db.normalize_phone(q) if any(ch.isdigit() for ch in q) else None
    out = {"exact": None, "results": [], "phone": phone, "new_url": _new_url(q if phone else "", "" if phone else q)}
    if len(q) < 2:
        return jsonify(out)
    digits = db.phone_digits(q)
    with db.tx() as c:
        exact = None
        if q.isdigit() and len(q) == 4:
            exact = db.vendor_full(c, "v.vid=?", (q,))
        if not exact and db.normalize_nid(q):
            exact = db.vendor_full(c, "v.nid=?", (db.normalize_nid(q),))
        if not exact and phone:
            same = c.execute(db.VENDOR_SELECT + "WHERE v.phone=? AND v.status!='removed'", (phone,)).fetchall()
            exact = same[0] if len(same) == 1 else None
        like = f"%{q}%"
        rows = c.execute(db.VENDOR_SELECT + "WHERE v.status!='removed' AND ((? != '' AND v.phone LIKE ?) "
                         "OR v.label LIKE ? OR v.nid LIKE ? OR co.name LIKE ? OR rc.name LIKE ? OR v.vid LIKE ?) "
                         "ORDER BY v.status='active' DESC, v.label LIMIT 12",
                         (digits, f"%{digits}%", like, like, like, like, like)).fetchall()
    out.update(exact=_vendor_json(exact) if exact else None, results=[_vendor_json(v) for v in rows])
    if exact or (rows and not phone):
        out["phone"] = None
    return jsonify(out)


@app.route("/api/vendors/lookup")
@login_required
def api_vendor_lookup():
    """Register / renew page: contact number and 'Vendor name / NID' searched together.
    name_options = names/NIDs registered on that contact number (dropdown under the name field);
    phone_options = contact numbers registered to that name/NID (dropdown under the contact field)."""
    phone_in = request.args.get("phone", "").strip()[:20]
    who = request.args.get("who", "").strip()[:60]
    digits = db.phone_digits(phone_in)
    who_digits = who.replace(" ", "").replace("-", "")
    by_phone = ("v.phone LIKE ?", [f"%{digits}%"]) if len(digits) >= 3 else None
    if who_digits.isdigit() and len(who_digits) >= 3:
        by_who = ("v.nid LIKE ?", [f"%{who_digits}%"])
    elif len(who) >= 2:
        by_who = ("v.name LIKE ?", [f"%{who}%"])
    else:
        by_who = None
    out = {"name_options": [], "phone_options": [], "results": [], "new_url": _new_url(phone_in, who)}
    with db.tx() as c:
        if by_phone:
            for r in c.execute(db.VENDOR_SELECT + "WHERE " + by_phone[0] + " ORDER BY v.updated_at DESC LIMIT 10",
                               by_phone[1]):
                out["name_options"].append({"value": r["name"] or r["nid"], "name": r["name"], "nid": r["nid"],
                                            "phone": r["phone"], "vid": r["vid"], "company": r["company"]})
        if by_who:
            for r in c.execute(db.VENDOR_SELECT + "WHERE v.phone != '' AND " + by_who[0]
                               + " ORDER BY v.updated_at DESC LIMIT 10", by_who[1]):
                out["phone_options"].append({"value": r["phone"], "label": r["label"], "vid": r["vid"],
                                             "company": r["company"]})
        conds = [x for x in (by_phone, by_who) if x]
        if conds:
            where = " AND ".join(x[0] for x in conds)
            args = [a for x in conds for a in x[1]]
            rows = c.execute(db.VENDOR_SELECT + "WHERE " + where + " ORDER BY v.status='active' DESC, "
                             "v.updated_at DESC LIMIT 15", args).fetchall()
            out["results"] = [_vendor_json(v) for v in rows]
    return jsonify(out)


# ================================================================= vendors
@app.route("/register")
@login_required
def register():
    return render_template("register.html")


@app.route("/vendors")
@login_required
def vendors():
    show = request.args.get("show", "active")
    q = request.args.get("q", "").strip()[:60]
    company = request.args.get("company", type=int)
    sql = db.VENDOR_SELECT + "WHERE 1=1"
    args = []
    if show in ("active", "expired", "removed"):
        sql += " AND v.status=?"
        args.append(show)
    if company:
        sql += " AND (v.company_id=? OR v.resp_company_id=?)"
        args += [company, company]
    if q:
        phone = db.normalize_phone(q)
        sql += (" AND (v.label LIKE ? OR v.nid LIKE ? OR co.name LIKE ? OR rc.name LIKE ? OR v.phone LIKE ? "
                "OR v.vid LIKE ? OR v.gp_emp_name LIKE ? OR v.resp_name LIKE ? OR lo.name LIKE ?)")
        args += [f"%{q}%"] * 4 + [f"%{phone or q}%"] + [f"%{q}%"] * 4
    sql += " ORDER BY v.valid_to, v.label LIMIT 500"
    soon = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
    with db.tx() as c:
        rows = c.execute(sql, args).fetchall()
        counts = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM vendors GROUP BY status")}
        syncs = {}
        for r in c.execute("SELECT vendor_id, state, error FROM vendor_sync"):
            syncs.setdefault(r["vendor_id"], []).append(r)
        companies_ = c.execute("SELECT id, name FROM companies ORDER BY name").fetchall()
    return render_template("vendors.html", rows=rows, show=show, q=q, soon=soon, counts=counts, syncs=syncs,
                           companies=companies_, company=company)


FIELDS = ["name", "nid", "company_id", "phone", "resp_name", "resp_phone", "resp_company_id", "gp_emp_name",
          "gp_emp_id", "gp_emp_phone", "location_id", "valid_from", "valid_to", "time_from", "time_to", "notes"]


def _to_id(val):
    try:
        return int(val) if val else None
    except ValueError:
        return None


def _read_form(existing=None):
    d = {k: request.form.get(k, "").strip() for k in FIELDS}
    d["floors"] = [f.strip() for f in request.form.getlist("floors") if f.strip()]
    errors = []
    for k, val in d.items():
        if k != "floors" and len(val) > (500 if k == "notes" else 80):
            errors.append(f"'{k}' is too long.")
    d["name"] = " ".join(d["name"].split())
    if d["name"] and d["name"].replace(" ", "").isdigit():
        errors.append("Vendor name cannot be only numbers - put an NID number in the NID field.")
    nid = db.normalize_nid(d["nid"])
    if nid is None:
        errors.append("NID must be 10, 13 or 17 digits.")
    d["nid"] = nid if nid is not None else d["nid"]
    if d["phone"]:
        phone = db.normalize_phone(d["phone"])
        if not phone:
            errors.append("Vendor contact number is not valid (e.g. 01711234567).")
        d["phone"] = phone or d["phone"]
    d["company_id"] = _to_id(d["company_id"])
    d["resp_company_id"] = _to_id(d["resp_company_id"])
    d["location_id"] = _to_id(d["location_id"])
    if sum(1 for x in (d["name"], d["company_id"], d["phone"], d["nid"]) if x) < 2:
        errors.append("Vendor details: fill at least two of Name, Company, Contact number and NID.")
    resp = (d["resp_name"], d["resp_phone"], d["resp_company_id"])
    if any(resp) or not d["company_id"]:
        if not all(resp):
            errors.append("Responsible vendor: name, contact number and company are all required"
                          + (" (the vendor has no company of their own)." if not d["company_id"] else "."))
        if d["resp_phone"]:
            rp = db.normalize_phone(d["resp_phone"])
            if not rp:
                errors.append("Responsible vendor contact number is not valid.")
            d["resp_phone"] = rp or d["resp_phone"]
    for k, label in (("gp_emp_name", "GP employee name"), ("gp_emp_id", "GP employee ID"),
                     ("gp_emp_phone", "GP employee contact")):
        if not d[k]:
            errors.append(f"{label} is required.")
    gp_phone = db.normalize_phone(d["gp_emp_phone"])
    if d["gp_emp_phone"] and not gp_phone:
        errors.append("GP employee contact number is not valid.")
    d["gp_emp_phone"] = gp_phone or d["gp_emp_phone"]
    with db.tx() as c:
        locs = {l["id"]: l for l in db.locations(c, include_inactive=True)}
        for cid in (d["company_id"], d["resp_company_id"]):
            if cid and not c.execute("SELECT 1 FROM companies WHERE id=?", (cid,)).fetchone():
                errors.append("Unknown company.")
    loc = locs.get(d["location_id"])
    if not loc or (not loc["active"] and not (existing and existing["location_id"] == loc["id"])):
        errors.append("Choose the location.")
    else:
        if db.ALL_FLOORS in d["floors"]:
            d["floors"] = [db.ALL_FLOORS] if loc["floor_list"] else []
        else:
            bad = [f for f in d["floors"] if f not in loc["floor_list"]]
            if bad:
                errors.append(f"Not a floor of {loc['name']}: {', '.join(bad)}")
            d["floors"] = [f for f in loc["floor_list"] if f in d["floors"]]      # keep the location's order
        if loc["floor_list"] and not d["floors"]:
            errors.append("Choose at least one floor, or All Floors.")
    d["floors"] = ", ".join(d["floors"])
    try:
        vf = datetime.strptime(d["valid_from"], "%Y-%m-%d")
        vt = datetime.strptime(d["valid_to"], "%Y-%m-%d")
        if vt < vf:
            errors.append("'Valid to' must be on or after 'Valid from'.")
        if (vt - vf).days > 366:
            errors.append("Validity can be at most one year.")
        today = db.today_str()
        # dates start from today; on an edit, a date left unchanged may stay in the past (e.g. original start)
        if d["valid_from"] < today and not (existing is not None and d["valid_from"] == existing["valid_from"]):
            errors.append("'Valid from' cannot be before today.")
        if d["valid_to"] < today and not (existing is not None and d["valid_to"] == existing["valid_to"]):
            errors.append("'Valid to' cannot be before today.")
    except ValueError:
        errors.append("Validity dates are required.")
    try:
        tf = datetime.strptime(d["time_from"], "%H:%M")
        tt = datetime.strptime(d["time_to"], "%H:%M")
        if tt <= tf:
            errors.append("Daily 'To' time must be later than 'From' time (same day).")
    except ValueError:
        errors.append("Daily access time (from / to) is required.")
    return d, errors


def _nid_taken(c, nid, vendor_id=None):
    if not nid:
        return None
    r = c.execute("SELECT vid, label FROM vendors WHERE nid=? AND id!=?", (nid, vendor_id or 0)).fetchone()
    return f"NID {nid} is already registered to {r['label']} (ID {r['vid']}). Search it and renew instead." if r else None


def _read_photo(allow_upload):
    data_url = request.form.get("photo_data", "")
    f = request.files.get("photo_file")
    if data_url.startswith("data:image/"):
        raw = base64.b64decode(data_url.split(",", 1)[1])
    elif f and f.filename:
        if not allow_upload:
            raise ValueError("Security desk registrations must use the camera photo.")
        raw = f.read()
    else:
        return None
    return core.process_photo(raw)


def _form_ctx(c, v, mode, **extra):
    get = (lambda k: v.get(k)) if isinstance(v, dict) else (lambda k: v[k])
    comps = c.execute("SELECT id, name, active FROM companies WHERE active=1 OR id IN (?,?) ORDER BY name",
                      (get("company_id") or 0, get("resp_company_id") or 0)).fetchall()
    locs = [l for l in db.locations(c, include_inactive=True) if l["active"] or l["id"] == get("location_id")]
    sel = [f.strip() for f in (get("floors") or "").split(",") if f.strip()]
    ct = core.capture_terminal()
    today = db.today_str()
    base = dict(v=v, mode=mode, companies=comps, locations=locs, sel_floors=sel, today_iso=today, min_from=today, min_to=today,
                locations_json=json.dumps({str(l["id"]): l["floor_list"] for l in locs}), can_upload=is_admin(), capture_name=ct.name if ct else None, visits=[], syncs=[], open_visit=None,
                problem=None, owed=[], term_names={t.key: t.name for t in core.terminals()},
                early=core.rule("checkin_early_minutes", 30))
    base.update(extra)
    return base


@app.route("/vendors/new", methods=["GET", "POST"])
@login_required
def vendor_new():
    if request.method == "POST":
        d, errors = _read_form()
        try:
            photo = _read_photo(allow_upload=is_admin())
        except Exception as e:
            photo, errors = None, errors + [f"Photo: {e}"]
        if not photo and not errors:
            errors.append("A face photo is required - take it with the camera"
                          + (" or upload one." if is_admin() else "."))
        with db.tx() as c:
            dup = _nid_taken(c, d["nid"])
            if dup:
                errors.append(dup)
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("vendor_form.html", **_form_ctx(c, d, "new"))
            vid = db.new_vid(c)
            label = db.make_label(d["name"], d["nid"], vid)
            cur = c.execute(
                "INSERT INTO vendors(vid,name,label,nid,company_id,phone,resp_name,resp_phone,resp_company_id,"
                "gp_emp_name,gp_emp_id,gp_emp_phone,location_id,floors,valid_from,valid_to,time_from,time_to,notes,"
                "created_at,created_by,updated_at,updated_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (vid, d["name"], label, d["nid"], d["company_id"], d["phone"], d["resp_name"], d["resp_phone"],
                 d["resp_company_id"], d["gp_emp_name"], d["gp_emp_id"], d["gp_emp_phone"], d["location_id"],
                 d["floors"], d["valid_from"], d["valid_to"], d["time_from"], d["time_to"], d["notes"], db.now_str(),
                 user_name(), db.now_str(), user_name()))
            vendor_id = cur.lastrowid
        core.save_photo(vendor_id, photo, user_name())
        log.info("Vendor %s '%s' registered by %s (%s to %s, %s-%s)", vid, label, user_name(),
                 d["valid_from"], d["valid_to"], d["time_from"], d["time_to"])
        ok, msg = core.push_summary(core.push_vendor(vendor_id))
        flash(f"Registered {label} - ID {vid}. {msg}", "ok" if ok else "error")
        return redirect(url_for("vendor_edit", vendor_id=vendor_id))
    today = datetime.now()
    raw_phone = request.args.get("phone", "")[:20]
    with db.tx() as c:
        site = c.execute("SELECT id FROM locations WHERE name=? AND active=1", (core.site_location(),)).fetchone()
    d = {"phone": db.normalize_phone(raw_phone) or raw_phone, "name": request.args.get("name", "")[:60],
         "nid": request.args.get("nid", "")[:20], "location_id": site["id"] if site else None,
         "valid_from": today.strftime("%Y-%m-%d"), "valid_to": (today + timedelta(days=30)).strftime("%Y-%m-%d"),
         "time_from": core.cfg("rules", "default_time_from", "09:00"),
         "time_to": core.cfg("rules", "default_time_to", "18:00")}
    with db.tx() as c:
        return render_template("vendor_form.html", **_form_ctx(c, d, "new"))


@app.route("/vendors/<int:vendor_id>", methods=["GET", "POST"])
@login_required
def vendor_edit(vendor_id):
    with db.tx() as c:
        v = db.vendor_full(c, "v.id=?", (vendor_id,))
    if not v:
        abort(404)
    if request.method == "POST":
        d, errors = _read_form(existing=v)
        try:
            photo = _read_photo(allow_upload=is_admin())
        except Exception as e:
            photo, errors = None, errors + [f"Photo: {e}"]
        with db.tx() as c:
            dup = _nid_taken(c, d["nid"], vendor_id)
            if dup:
                errors.append(dup)
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("vendor_form.html", **_form_ctx(c, {**dict(v), **d}, "edit",
                                                                       min_from=min(db.today_str(), v["valid_from"]),
                                                                       min_to=min(db.today_str(), v["valid_to"])))
            status = v["status"]
            if status != "removed":
                status = "active" if d["valid_to"] >= db.today_str() else "expired"
            c.execute("UPDATE vendors SET name=?,label=?,nid=?,company_id=?,phone=?,resp_name=?,resp_phone=?,"
                      "resp_company_id=?,gp_emp_name=?,gp_emp_id=?,gp_emp_phone=?,location_id=?,floors=?,"
                      "valid_from=?,valid_to=?,time_from=?,time_to=?,notes=?,status=?,updated_at=?,updated_by=? "
                      "WHERE id=?", (d["name"], db.make_label(d["name"], d["nid"], v["vid"]), d["nid"],
                                     d["company_id"], d["phone"], d["resp_name"], d["resp_phone"],
                                     d["resp_company_id"], d["gp_emp_name"], d["gp_emp_id"], d["gp_emp_phone"],
                                     d["location_id"], d["floors"], d["valid_from"], d["valid_to"], d["time_from"],
                                     d["time_to"], d["notes"], status, db.now_str(), user_name(), vendor_id))
        if photo:
            core.save_photo(vendor_id, photo, user_name())
        log.info("Vendor %s edited by %s (%s to %s, %s-%s, %s%s)", v["vid"], user_name(), d["valid_from"],
                 d["valid_to"], d["time_from"], d["time_to"], status, ", new photo" if photo else "")
        ok, msg = core.push_summary(core.push_vendor(vendor_id))
        flash(("Saved. " if status == "active" else "Saved - access is not active, terminals deny this vendor. ")
              + msg, "ok" if ok else "error")
        return redirect(url_for("vendor_edit", vendor_id=vendor_id))
    with db.tx() as c:
        visits = c.execute("SELECT * FROM visits WHERE vendor_id=? ORDER BY id DESC LIMIT 25", (vendor_id,)).fetchall()
        syncs = c.execute("SELECT * FROM vendor_sync WHERE vendor_id=?", (vendor_id,)).fetchall()
        shown = v
        if v["valid_to"] < db.today_str() and v["status"] != "removed":
            # expired: offer a renewal starting today (nothing is saved until the form is submitted)
            shown = {**dict(v), "valid_from": db.today_str(),
                     "valid_to": (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")}
        ctx = _form_ctx(c, shown, "edit", visits=visits, syncs=syncs, open_visit=db.open_visit(c, vendor_id),
                        problem=core.checkin_problem(v), owed=db.owed_cards(c, vendor_id),
                        min_from=min(db.today_str(), v["valid_from"]), min_to=min(db.today_str(), shown["valid_to"]))
    return render_template("vendor_form.html", **ctx)


@app.route("/vendors/<int:vendor_id>/sync", methods=["POST"])
@login_required
def vendor_sync(vendor_id):
    ok, msg = core.push_summary(core.push_vendor(vendor_id))
    flash(msg, "ok" if ok else "error")
    return redirect(url_for("vendor_edit", vendor_id=vendor_id))


@app.route("/vendors/<int:vendor_id>/remove", methods=["POST"])
@admin_required
def vendor_remove(vendor_id):
    with db.tx() as c:
        c.execute("UPDATE vendors SET status='removed', updated_at=?, updated_by=? WHERE id=?",
                  (db.now_str(), user_name(), vendor_id))
    log.info("Vendor id %s access removed by %s", vendor_id, user_name())
    ok, msg = core.push_summary(core.push_vendor(vendor_id))
    flash("Access removed - record and photo are kept, terminals deny this person. " + msg, "ok" if ok else "error")
    return redirect(url_for("vendor_edit", vendor_id=vendor_id))


@app.route("/vendors/<int:vendor_id>/restore", methods=["POST"])
@admin_required
def vendor_restore(vendor_id):
    with db.tx() as c:
        v = c.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone()
        status = "active" if v["valid_to"] >= db.today_str() else "expired"
        c.execute("UPDATE vendors SET status=?, updated_at=?, updated_by=? WHERE id=?",
                  (status, db.now_str(), user_name(), vendor_id))
    ok, msg = core.push_summary(core.push_vendor(vendor_id))
    flash(f"Restored ({status}). {msg}", "ok" if ok else "error")
    return redirect(url_for("vendor_edit", vendor_id=vendor_id))


@app.route("/photo/<vid>")
@login_required
def photo(vid):
    if not (vid.isdigit() and len(vid) == 4):
        abort(404)
    p = db.photo_path(vid)
    if not os.path.exists(p):
        abort(404)
    return send_file(p, mimetype="image/jpeg", max_age=30)


# ================================================================= companies
def _int(v, default=0):
    try:
        return max(0, int(v or default))
    except ValueError:
        return default


@app.route("/companies", methods=["GET", "POST"])
@admin_required
def companies():
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:80]
        if not name:
            flash("Company name is required.", "error")
        else:
            with db.tx() as c:
                if c.execute("SELECT 1 FROM companies WHERE name=?", (name,)).fetchone():
                    flash(f"{name} already exists.", "error")
                else:
                    c.execute("INSERT INTO companies(name,daily_limit,monthly_limit,created_at,updated_at,updated_by) "
                              "VALUES(?,?,?,?,?,?)", (name, _int(request.form.get("daily_limit")),
                                                      _int(request.form.get("monthly_limit")), db.now_str(),
                                                      db.now_str(), user_name()))
                    log.info("Company '%s' added by %s", name, user_name())
                    flash(f"Company {name} added.", "ok")
        return redirect(url_for("companies"))
    show = request.args.get("show", "all")
    today = db.today_str()
    with db.tx() as c:
        rows = []
        for co in c.execute("SELECT co.*, (SELECT COUNT(*) FROM vendors v WHERE v.company_id=co.id AND "
                            "v.status='active') AS vendors FROM companies co ORDER BY co.active DESC, co.name").fetchall():
            d = dict(co)
            d["today"], d["month"] = db.company_usage(c, co["id"], today)
            rows.append(d)
    limited = lambda r: r["active"] and (r["daily_limit"] or r["monthly_limit"])
    counts = {"all": sum(1 for r in rows if r["active"]), "limited": sum(1 for r in rows if limited(r)),
              "inactive": sum(1 for r in rows if not r["active"])}
    if show == "limited":
        rows = [r for r in rows if limited(r)]
    elif show == "inactive":
        rows = [r for r in rows if not r["active"]]
    else:
        show, rows = "all", [r for r in rows if r["active"]]
    return render_template("companies.html", rows=rows, show=show, counts=counts)


@app.route("/companies/bulk", methods=["POST"])
@admin_required
def companies_bulk():
    names = []
    for line in request.form.get("names", "").splitlines():
        n = line.strip()[:80]
        if n and n.lower() not in {x.lower() for x in names}:
            names.append(n)
    added = 0
    with db.tx() as c:
        for n in names[:500]:
            if not c.execute("SELECT 1 FROM companies WHERE name=?", (n,)).fetchone():
                c.execute("INSERT INTO companies(name,created_at,updated_at,updated_by) VALUES(?,?,?,?)",
                          (n, db.now_str(), db.now_str(), user_name()))
                added += 1
    log.info("%d companies added in bulk by %s", added, user_name())
    flash(f"{added} companies added" + (f", {len(names) - added} already existed." if len(names) > added else "."), "ok")
    return redirect(url_for("companies"))


@app.route("/companies/<int:cid>", methods=["POST"])
@admin_required
def company_edit(cid):
    name = request.form.get("name", "").strip()[:80]
    with db.tx() as c:
        if not name or c.execute("SELECT 1 FROM companies WHERE name=? AND id!=?", (name, cid)).fetchone():
            flash("Company name is empty or already used.", "error")
            return redirect(url_for("companies"))
        c.execute("UPDATE companies SET name=?, daily_limit=?, monthly_limit=?, active=?, updated_at=?, updated_by=? "
                  "WHERE id=?", (name, _int(request.form.get("daily_limit")), _int(request.form.get("monthly_limit")),
                                 1 if request.form.get("active") else 0, db.now_str(), user_name(), cid))
    log.info("Company %s '%s' updated by %s (daily %s, monthly %s)", cid, name, user_name(),
             request.form.get("daily_limit"), request.form.get("monthly_limit"))
    flash(f"{name} saved.", "ok")
    return redirect(url_for("companies"))


# ================================================================= locations
def _floors_from(text):
    out = []
    for line in (text or "").splitlines():
        f = " ".join(line.split())[:40]
        if f and f.lower() not in {x.lower() for x in out}:
            out.append(f)
    return out[:60]


@app.route("/locations", methods=["GET", "POST"])
@admin_required
def locations():
    if request.method == "POST":
        name = " ".join(request.form.get("name", "").split())[:60]
        floors = _floors_from(request.form.get("floors"))
        with db.tx() as c:
            if not name:
                flash("Location name is required.", "error")
            elif c.execute("SELECT 1 FROM locations WHERE name=?", (name,)).fetchone():
                flash(f"{name} already exists.", "error")
            else:
                n = c.execute("SELECT COALESCE(MAX(sort_order),0)+10 FROM locations").fetchone()[0]
                c.execute("INSERT INTO locations(name,floors,sort_order,created_at,updated_at,updated_by) "
                          "VALUES(?,?,?,?,?,?)", (name, "\n".join(floors), n, db.now_str(), db.now_str(), user_name()))
                log.info("Location '%s' added by %s", name, user_name())
                flash(f"Location {name} added.", "ok")
        return redirect(url_for("locations"))
    with db.tx() as c:
        rows = db.locations(c, include_inactive=True)
        for r in rows:
            r["vendors"] = c.execute("SELECT COUNT(*) FROM vendors WHERE location_id=? AND status='active'",
                                     (r["id"],)).fetchone()[0]
    return render_template("locations.html", rows=rows, site=core.site_location(),
                           default_floors="\n".join(db.DEFAULT_FLOORS))


@app.route("/locations/<int:lid>", methods=["POST"])
@admin_required
def location_edit(lid):
    name = " ".join(request.form.get("name", "").split())[:60]
    floors = _floors_from(request.form.get("floors"))
    with db.tx() as c:
        if not name or c.execute("SELECT 1 FROM locations WHERE name=? AND id!=?", (name, lid)).fetchone():
            flash("Location name is empty or already used.", "error")
            return redirect(url_for("locations"))
        c.execute("UPDATE locations SET name=?, floors=?, active=?, sort_order=?, updated_at=?, updated_by=? WHERE id=?",
                  (name, "\n".join(floors), 1 if request.form.get("active") else 0,
                   _int(request.form.get("sort_order"), 100), db.now_str(), user_name(), lid))
    log.info("Location %s '%s' updated by %s", lid, name, user_name())
    flash(f"{name} saved.", "ok")
    return redirect(url_for("locations"))


# ================================================================= users
@app.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    if request.method == "POST":
        username = request.form.get("username", "").strip()[:40]
        full = request.form.get("full_name", "").strip()[:60]
        role = request.form.get("role")
        pw = request.form.get("password", "")
        err = None
        if not username or not full or role not in ("admin", "security"):
            err = "User name, full name and role are required."
        elif not username.replace(".", "").replace("_", "").replace("-", "").isalnum():
            err = "User name: letters, numbers, dot, dash, underscore only."
        else:
            err = _pw_problem(pw, pw)
        with db.tx() as c:
            if not err and c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                err = f"User name {username} is taken."
            if not err:
                c.execute("INSERT INTO users(username,full_name,role,pw_hash,must_change,created_at) VALUES(?,?,?,?,1,?)",
                          (username, full, role, generate_password_hash(pw, PW_METHOD), db.now_str()))
                log.info("User '%s' (%s) created by %s", username, role, user_name())
        flash(err or f"User {username} created. They must change the password at first login.",
              "error" if err else "ok")
        return redirect(url_for("users"))
    with db.tx() as c:
        rows = c.execute("SELECT * FROM users ORDER BY active DESC, role, username").fetchall()
    return render_template("users.html", rows=rows)


@app.route("/users/<int:uid>", methods=["POST"])
@admin_required
def user_edit(uid):
    full = request.form.get("full_name", "").strip()[:60]
    role = request.form.get("role")
    active = 1 if request.form.get("active") else 0
    pw = request.form.get("password", "")
    with db.tx() as c:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        admins = c.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id!=?", (uid,)).fetchone()[0]
        err = None
        if not u or role not in ("admin", "security") or not full:
            err = "Invalid user details."
        elif (role != "admin" or not active) and u["role"] == "admin" and admins == 0:
            err = "You cannot remove the last active admin."
        elif pw:
            err = _pw_problem(pw, pw)
        if err:
            flash(err, "error")
        else:
            c.execute("UPDATE users SET full_name=?, role=?, active=? WHERE id=?", (full, role, active, uid))
            if pw:
                c.execute("UPDATE users SET pw_hash=?, must_change=1 WHERE id=?",
                          (generate_password_hash(pw, PW_METHOD), uid))
            log.info("User '%s' updated by %s (role %s, active %s%s)", u["username"], user_name(), role, active,
                     ", password reset" if pw else "")
            flash(f"{u['username']} saved.", "ok")
    return redirect(url_for("users"))


# ================================================================= reports
def _report_rows(d_from, d_to, company=None):
    sql = (VISIT_SQL + "WHERE vi.visit_date BETWEEN ? AND ?" + (" AND vi.company_id=?" if company else "")
           + " ORDER BY vi.checkin_at")
    with db.tx() as c:
        return c.execute(sql, (d_from, d_to, company) if company else (d_from, d_to)).fetchall()


def _report_args():
    d_from = request.args.get("from") or db.today_str()
    d_to = request.args.get("to") or d_from
    for d in (d_from, d_to):
        datetime.strptime(d, "%Y-%m-%d")
    return d_from, d_to, request.args.get("company", type=int)


@app.route("/reports")
@admin_required
def reports():
    try:
        d_from, d_to, company = _report_args()
    except ValueError:
        abort(400)
    with db.tx() as c:
        companies_ = c.execute("SELECT id, name FROM companies ORDER BY name").fetchall()
    return render_template("reports.html", rows=_report_rows(d_from, d_to, company), d_from=d_from, d_to=d_to,
                           company=company, companies=companies_)


@app.route("/reports/export.xlsx")
@admin_required
def reports_export():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    try:
        d_from, d_to, company = _report_args()
    except ValueError:
        abort(400)
    wb = Workbook()
    ws = wb.active
    ws.title = "Vendor register"
    ws.append(["Date", "Vendor ID", "Name", "NID", "Company", "Contact", "Responsible vendor",
               "Responsible vendor contact", "Responsible vendor company", "Location", "Floors", "GP employee",
               "GP employee ID", "GP employee contact", "Check-in",
               "Method", "Checked in by", "Card no", "Card issued", "Issued by", "Gate entry", "Face check-out",
               "Check-out method", "Card returned", "Received by", "Overstay", "Card not returned",
               "Card recovered", "Status", "Note"])
    for r in _report_rows(d_from, d_to, company):
        ws.append([r["visit_date"], r["vid"], r["vendor_name"], r["nid"], r["company"], r["phone"], r["resp_name"],
                   r["resp_phone"], r["resp_company"], r["location"], r["floors"], r["gp_emp_name"], r["gp_emp_id"],
                   r["gp_emp_phone"], r["checkin_at"], r["checkin_method"], r["checkin_by"] or r["checkin_terminal"],
                   r["card_no"], r["card_issued_at"], r["card_issued_by"], r["gate_entry_at"], r["checkout_scan_at"],
                   r["checkout_method"], r["returned_at"], r["returned_by"], "YES" if r["overstay"] else "",
                   "YES" if r["card_missing"] else "", r["card_recovered_at"], r["status"], r["note"]])
    ws2 = wb.create_sheet("Company usage")
    ws2.append(["Month", "Company", "Daily limit", "Busiest day (people)", "Person-days", "Monthly limit"])
    with db.tx() as c:
        for r in c.execute("SELECT substr(vi.visit_date,1,7) AS m, co.id, co.name, co.daily_limit, co.monthly_limit, "
                           "COUNT(DISTINCT vi.vendor_id || '|' || vi.visit_date) AS pdays FROM visits vi "
                           "JOIN companies co ON co.id=vi.company_id WHERE vi.card_issued_at IS NOT NULL "
                           "AND vi.visit_date BETWEEN ? AND ? GROUP BY m, co.id ORDER BY m, co.name",
                           (d_from, d_to)).fetchall():
            peak = c.execute("SELECT MAX(n) FROM (SELECT COUNT(DISTINCT vendor_id) n FROM visits WHERE company_id=? "
                             "AND substr(visit_date,1,7)=? AND card_issued_at IS NOT NULL GROUP BY visit_date)",
                             (r["id"], r["m"])).fetchone()[0]
            ws2.append([r["m"], r["name"], r["daily_limit"] or "none", peak, r["pdays"], r["monthly_limit"] or "none"])
    for sheet in (ws, ws2):
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F3A5F")
        for i, cell in enumerate(sheet[1], 1):
            sheet.column_dimensions[get_column_letter(i)].width = max(12, len(str(cell.value)) + 4)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"vendor-register_{d_from}_to_{d_to}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ================================================================= terminals
@app.route("/terminals")
@admin_required
def terminals_page():
    cards = []
    status = {s["key"]: s for s in poller.status()}
    for t in core.terminals():
        info, dev_time, err = None, None, None
        try:
            cl = t.client()
            cl.timeout = 4
            info, dev_time = cl.device_info(), cl.get_time()
        except HikError as e:
            err = str(e)
        cards.append({"t": t, "info": info, "time": dev_time, "err": err, "poll": status.get(t.key, {}),
                      "role_label": core.ROLE_LABEL[t.role]})
    with db.tx() as c:
        events = c.execute("SELECT e.*, v.label AS vname FROM events e LEFT JOIN vendors v ON v.vid=e.employee_no "
                           "ORDER BY event_time DESC LIMIT 40").fetchall()
        sync = {(r["terminal"], r["state"]): r["n"] for r in
                c.execute("SELECT terminal, state, COUNT(*) n FROM vendor_sync GROUP BY terminal, state")}
    names, until = ([], "")
    if HTTPS:
        import tlsutil
        names, until = tlsutil.cert_names()
    rules = {k: core.cfg("rules", k) for k in ("checkin_early_minutes", "overstay_grace_minutes",
                                                 "checkout_min_minutes", "gate_requires_checkin", "gate_daily_hours")}
    return render_template("terminals.html", cards=cards, events=events, sync=sync, config_path=CONFIG_PATH,
                           pc_time=db.now_str(), cert_names=names, cert_until=until, https=HTTPS, rules=rules,
                           term_names={t.key: t.name for t in core.terminals()})


@app.route("/terminals/<key>/sync-time", methods=["POST"])
@admin_required
def terminal_sync_time(key):
    t = core.terminal(key) or abort(404)
    try:
        t.client().set_time(datetime.now(), core.tz_posix())
        flash(f"{t.name}: clock set to the server's time.", "ok")
    except HikError as e:
        flash(f"{t.name}: {e}", "error")
    return redirect(url_for("terminals_page"))


@app.route("/terminals/<key>/check")
@admin_required
def terminal_check(key):
    """Show exactly what the terminal holds for one vendor (person, validity, time plan)."""
    import json as _json
    t = core.terminal(key) or abort(404)
    vid = request.args.get("vid", "").strip()[:4]
    out = {"terminal": t.name, "vendor_id": vid}
    try:
        cl = t.client()
        u = cl.get_user(vid)
        out["person_on_terminal"] = u
        if u:
            tpl = (u.get("RightPlan") or [{}])[0].get("planTemplateNo")
            if tpl and str(tpl) != "1":
                out["time_plan"] = cl.get_time_template(tpl)
    except HikError as e:
        out["error"] = str(e)
    with db.tx() as c:
        out["recent_events"] = [dict(r) for r in c.execute(
            "SELECT event_time, minor, kind, outcome FROM events WHERE terminal=? AND employee_no=? "
            "ORDER BY event_time DESC LIMIT 10", (key, vid))]
    return render_template("terminal_check.html", t=t, vid=vid, text=_json.dumps(out, indent=2, ensure_ascii=False))


@app.route("/terminals/<key>/clean", methods=["POST"])
@admin_required
def terminal_clean(key):
    t = core.terminal(key) or abort(404)
    try:
        gone = core.clean_terminal(t)
        log.info("%s: removed %d unknown persons (%s) by %s", t.name, len(gone), ",".join(gone), user_name())
        flash(f"{t.name}: removed {len(gone)} persons that are not in Vendor Gate.", "ok")
    except HikError as e:
        flash(f"{t.name}: {e}", "error")
    return redirect(url_for("terminals_page"))


@app.route("/terminals/resync-all", methods=["POST"])
@admin_required
def terminals_resync():
    for t in core.terminals():
        core.reset_templates(t)
    with db.tx() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM vendors WHERE has_photo=1")]
    bad = sum(1 for i in ids if not core.push_summary(core.push_vendor(i))[0])
    flash(f"Re-sent {len(ids)} vendors to all terminals: {len(ids) - bad} OK, {bad} with errors.",
          "ok" if not bad else "error")
    return redirect(url_for("terminals_page"))


@app.route("/terminals/housekeeping", methods=["POST"])
@admin_required
def terminals_housekeeping():
    core.housekeeping()
    core.retry_sync()
    flash("Expiry check and sync retry done.", "ok")
    return redirect(url_for("terminals_page"))


# ================================================================= demo mode (simulated terminals)
@app.route("/healthz")
def healthz():
    return jsonify(ok=True)


def _demo_only():
    if not DEMO:
        abort(404)


@app.route("/demo")
@login_required
def demo_page():
    _demo_only()
    with db.tx() as c:
        rows = c.execute(db.VENDOR_SELECT + "WHERE v.status!='removed' ORDER BY v.status='active' DESC, v.label").fetchall()
        open_ = {r["vendor_id"]: r for r in c.execute(
            "SELECT vendor_id, status, card_no FROM visits WHERE status IN ('waiting','onsite','checkout')")}
    terms = [t for t in core.terminals()]
    return render_template("demo.html", rows=rows, open_=open_, terms=terms, checkout_gap=core.rule("checkout_min_minutes", 10))


@app.route("/api/demo/state")
@login_required
def api_demo_state():
    _demo_only()
    with db.tx() as c:
        visits = {str(r["vendor_id"]): {"status": r["status"], "card": r["card_no"]} for r in c.execute(
            "SELECT vendor_id, status, card_no FROM visits WHERE status IN ('waiting','onsite','checkout')")}
    return jsonify(screens=demo.screens(), visits=visits)


@app.route("/api/demo/scan", methods=["POST"])
@login_required
def api_demo_scan():
    _demo_only()
    d = request.get_json(silent=True) or {}
    try:
        screen = demo.scan(str(d.get("terminal", "")), str(d.get("vid", "")))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:
        return jsonify(error=f"Simulated terminal not reachable: {e.__class__.__name__}"), 502
    return jsonify(ok=True, screen=screen)


@app.route("/api/demo/skip-gap/<int:vendor_id>", methods=["POST"])
@login_required
def api_demo_skip_gap(vendor_id):
    """Demo shortcut: pretend the card was issued long enough ago that the next desk scan is a check-out."""
    _demo_only()
    gap = core.rule("checkout_min_minutes", 10) + 1
    with db.tx() as c:
        n = c.execute("UPDATE visits SET card_issued_at=? WHERE vendor_id=? AND status='onsite'",
                      ((datetime.now() - timedelta(minutes=gap)).strftime("%Y-%m-%d %H:%M:%S"), vendor_id)).rowcount
    return jsonify(ok=bool(n))


@app.route("/demo/reset", methods=["POST"])
@admin_required
def demo_reset():
    _demo_only()
    n = demo.reset(user_name())
    flash(f"Demo data reset - {n} sample vendors loaded.", "ok")
    return redirect(url_for("demo_page"))


@app.route("/cert")
def cert_download():
    import tlsutil
    if not os.path.exists(tlsutil.CER):
        abort(404)
    return send_file(tlsutil.CER, as_attachment=True, download_name="VendorGate.cer",
                     mimetype="application/pkix-cert")


@app.errorhandler(413)
def too_large(_e):
    flash("The photo file is too large (max 12 MB).", "error")
    return redirect(request.path)


# ================================================================= main
def main():
    host = core.cfg("app", "host", "0.0.0.0")
    port = int(os.environ.get("PORT") or core.cfg_int("app", "port", 8443 if HTTPS else 8080))
    core.housekeeping()
    poller.start()
    if DEMO:
        log.warning("DEMO MODE: simulated terminals, sample data - never use this setting on the real system")
        threading.Thread(target=demo.startup, daemon=True).start()

    def _refresh_gate():          # apply the current gate display format to vendors already inside
        with db.tx() as c:
            ids = [r[0] for r in c.execute("SELECT DISTINCT vendor_id FROM visits WHERE status IN ('onsite','checkout')")]
        for i in ids:
            core.push_vendor(i, roles=("gate",))
    threading.Thread(target=_refresh_gate, daemon=True).start()
    scheme = "https" if HTTPS else "http"
    url = f"{scheme}://127.0.0.1:{port}"
    log.info("Vendor Gate running - open %s (from other PCs: %s://<this-PC-IP>:%s)", url, scheme, port)
    if "--open" in sys.argv:
        import webbrowser
        threading.Timer(3, webbrowser.open, [url]).start()
    if not HTTPS:
        from waitress import serve          # plain HTTP: proven, simple server
        serve(app, host=host, port=port, threads=16, ident="", channel_timeout=60)
        return
    import tlsutil
    from cheroot import wsgi
    from cheroot.ssl.builtin import BuiltinSSLAdapter
    cert, key, created = tlsutil.ensure_cert(core.cfg("app", "cert_hosts"))
    if created:
        log.info("Created HTTPS certificate %s for %s", cert, ", ".join(tlsutil.cert_names()[0]))
    server = wsgi.Server((host, port), app, numthreads=16, server_name="vendorgate")
    server.ssl_adapter = BuiltinSSLAdapter(cert, key)
    try:
        server.start()
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
