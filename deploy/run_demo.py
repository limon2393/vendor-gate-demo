"""
Start Vendor Gate in DEMO mode with two simulated terminals - for a hosted feedback demo (e.g. Render free tier).

  python deploy/run_demo.py

Settings come from environment variables (set them in the hosting dashboard):
  DEMO_ADMIN_PASSWORD   password for user 'admin'  (control room, you)
  DEMO_BOSS_PASSWORD    password for user 'boss'   (control room)
  DEMO_DESK_PASSWORD    password for user 'desk'   (security desk)
  DEMO_BOSS_NAME        name shown for 'boss' (optional)
  VG_SECRET_KEY         keeps people logged in across restarts (optional)
  PORT                  web port (set by the host; default 8080)
Never point this at the real terminals: the demo 'Reset' button deletes the register.
"""
import configparser
import os
import secrets
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIMS = (("desk", 8090, "Security desk"), ("gate", 8091, "Vendor gate"))


def env_password(key, who):
    pw = os.environ.get(key, "").strip()
    if not pw:
        pw = secrets.token_urlsafe(9)
        print(f"WARNING: {key} not set - generated password for {who}: {pw}", flush=True)
    return pw


def write_config():
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(os.path.join(ROOT, "config.example.ini"), encoding="utf-8")
    cfg["app"].update({"site_name": "Vendor Gate (Demo)", "host": "0.0.0.0",
                       "port": os.environ.get("PORT", "8080"), "https": "false", "behind_proxy": "true",
                       "admin_allowed_ips": "", "site_location": "GP House",
                       "initial_admin_password": secrets.token_urlsafe(16),
                       # https-only login cookie; DEMO_LOCAL_HTTP=1 only to try the demo on http://127.0.0.1
                       "secure_cookie": "false" if os.environ.get("DEMO_LOCAL_HTTP") == "1" else "true"})
    for key, port, name in SIMS:
        cfg[f"terminal.{key}"].update({"name": name, "ip": "127.0.0.1", "port": str(port), "username": "admin",
                                       "password": "Test12345", "use_https": "false"})
    cfg["demo"] = {"enabled": "true",
                   "admin_password": env_password("DEMO_ADMIN_PASSWORD", "admin"),
                   "boss_password": env_password("DEMO_BOSS_PASSWORD", "boss"),
                   "desk_password": env_password("DEMO_DESK_PASSWORD", "desk"),
                   "boss_name": os.environ.get("DEMO_BOSS_NAME", "Control room (demo)")}
    with open(os.path.join(ROOT, "config.ini"), "w", encoding="utf-8") as f:
        cfg.write(f)
    key = os.environ.get("VG_SECRET_KEY", "").strip()
    if key:
        os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
        with open(os.path.join(ROOT, "data", "secret.key"), "w") as f:
            f.write(key)


def start_sims():
    procs = []
    for key, port, name in SIMS:
        procs.append(subprocess.Popen([sys.executable, os.path.join(ROOT, "sim", "fake_terminal.py"),
                                       "--port", str(port), "--name", f"{name} (simulated)"], cwd=ROOT))
    for _, port, _ in SIMS:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.2)
    return procs


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    write_config()
    procs = start_sims()
    try:
        import app                      # reads config.ini written above
        sys.exit(app.main())
    finally:
        for p in procs:
            p.terminate()
