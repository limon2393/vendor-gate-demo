"""
Nightly backup of the Vendor Gate database and photos (run by the "VendorGate Backup" task).

- Database: safe online copy (works while the app is running) -> <backup dir>/db/vendorgate_YYYY-MM-DD.db
- Photos:   new/changed photos are copied to <backup dir>/photos (photos are never deleted from backup)
- Keeps the last N daily database copies (config: [backup] keep_days)
"""
import glob
import os
import shutil
import sqlite3
import sys
from datetime import datetime

import core
import db

core.load_config()
target = core.cfg("backup", "dir", "backups") or "backups"
if not os.path.isabs(target):
    target = os.path.join(db.BASE, target)
keep = int(core.cfg("backup", "keep_days", "60") or 60)

os.makedirs(os.path.join(target, "db"), exist_ok=True)
os.makedirs(os.path.join(target, "photos"), exist_ok=True)

stamp = datetime.now().strftime("%Y-%m-%d")
dest = os.path.join(target, "db", f"vendorgate_{stamp}.db")
src = sqlite3.connect(db.DB_PATH)
out = sqlite3.connect(dest)
with out:
    src.backup(out)
out.close()
src.close()

copied = 0
for p in glob.glob(os.path.join(db.PHOTO_DIR, "*.jpg")):
    d = os.path.join(target, "photos", os.path.basename(p))
    if not os.path.exists(d) or os.path.getmtime(p) > os.path.getmtime(d):
        shutil.copy2(p, d)
        copied += 1

shutil.copy2(os.path.join(db.BASE, "config.ini"), os.path.join(target, "config.ini.bak")) \
    if os.path.exists(os.path.join(db.BASE, "config.ini")) else None

old = sorted(glob.glob(os.path.join(target, "db", "vendorgate_*.db")))[:-keep] if keep > 0 else []
for f in old:
    os.remove(f)

print(f"Backup OK: {dest}, {copied} photos copied, {len(old)} old copies removed")
sys.exit(0)
