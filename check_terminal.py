"""
Check that this PC can talk to every face terminal in config.ini.

    python check_terminal.py
"""
from datetime import datetime, timedelta

import core
from hikvision import HikError

path = core.load_config()
print(f"Using {path}")
terms = core.terminals()
if not terms:
    print("No [terminal.xxx] sections in config.ini")
all_ok = True
for t in terms:
    cl = t.client()
    print(f"\n{t.name}  (role {t.role})  {cl.base}  user '{t.username}'")
    try:
        info = cl.device_info()
        print(f"  OK  Model: {info['model']}  Serial: {info['serial']}  Firmware: {info['firmware']}")
        tm = cl.get_time()
        print(f"  OK  Clock: {tm['localTime']}  (this PC: {datetime.now():%Y-%m-%d %H:%M:%S})")
        n = 0
        for minor in core.cfg_int_list("events", "face_pass_minors") + core.cfg_int_list("events", "face_fail_minors"):
            for _ in cl.search_events(datetime.now() - timedelta(days=1), datetime.now() + timedelta(hours=1),
                                      minor, tz=core.tz_offset()):
                n += 1
        print(f"  OK  Event search works ({n} face events in the last 24 h)")
        people = sum(1 for _ in cl.list_users())
        print(f"  OK  Person list works ({people} persons stored)")
        if t.is_desk:
            code, text = cl.capture_capabilities()
            print(f"  ..  Face-capture capabilities (HTTP {code}):")
            print("      " + " ".join(text.split())[:1200])
    except HikError as e:
        all_ok = False
        print(f"  FAILED: {e}")
print("\nAll good - start the app with start.bat" if all_ok and terms else
      "\nFix the failed terminal(s): IP / port, admin password, same network (try http://<terminal-ip> in a browser).")
