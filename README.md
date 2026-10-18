# Vendor Gate v3 — setup and operating guide

Vendor registration, face check-in / check-out at the security desk, card issue with company limits,
and face access at the vendor gate. Two Hikvision DS-K5671 face terminals, one server, any browser.

```
REGISTER   Control room pre-registers (photo upload or camera)  ─┐
           Security registers on the spot (device camera)        ├─► 4-digit ID, face + dates + hours
                                                                  ┘   sent to both terminals
CHECK-IN   Vendor shows face at DESK terminal ─► desk screen: photo, name, company
           Security types card no. ─► company limit checked ─► GATE terminal now opens for this vendor
                                                                and shows "CARD-NO NAME" in green
ENTRY      Vendor shows face at GATE terminal ─► door opens (only within dates + daily hours)
INSIDE     Past daily end time ─► OVERSTAY panel (name, company, phone to call) + notification
CHECK-OUT  Vendor shows face at DESK terminal again (≥10 min after card issue)
           ─► "Collect card C-12" ─► security presses Enter ─► gate locked again for this vendor
```

**Nothing is ever deleted** — vendors, photos, visits and terminal events are kept permanently.

## Who does what

| Role | Where | Can do |
|---|---|---|
| **Admin** | Control room (can be limited to its PC's IP) | Everything: pre-registration (upload or camera), companies & limits, users, reports/Excel, terminals, remove access, force check-out |
| **Security** | Security desk PC | Desk screen, check-in/out, issue/receive cards, on-spot registration and photo retake **with the device camera only**, renew validity |

---

## Part A — Prepare the two terminals

Do this for **both** the desk terminal and the gate terminal.

1. Power + network cable. First boot: **activate** with a strong admin password (write it down).
2. Long-press the screen → admin → **Comm. → Wired Network**: DHCP off, fixed IP, e.g.
   desk `192.168.10.64`, gate `192.168.10.65`, mask `255.255.255.0`, gateway = router.
3. From the server, open `http://<terminal-ip>` in a browser → log in → if there is
   **Network → Advanced → Integration Protocol → ISAPI**, enable it.
4. **ACS → Terminal Auth. Mode → Face.**
5. **Gate terminal only:** it must already be wired to the gate's door lock / turnstile (lock output),
   as your installer normally does. On success the terminal shows the person's name — Vendor Gate
   writes "card number + name" there. If the name is not shown, enable the display of person
   information in the terminal's display / authentication result settings.
6. Desk terminal: it is used only for identification, it does not need to open anything.

## Part B — Install the app (server VM, or a PC for testing)

1. Install **Python 3.12** from python.org — **Customize installation → "Install Python for all users"**
   and tick **"Add python.exe to PATH"**.
2. Copy the folder to **`C:\VendorGate`**.
3. Double-click **`start.bat`**. First time it installs the libraries (needs internet once) and opens
   **config.ini** in Notepad.
4. Fill in at least:
   ```ini
   [terminal.desk]
   ip = 192.168.10.64
   password = <desk terminal admin password>

   [terminal.gate]
   ip = 192.168.10.65
   password = <gate terminal admin password>
   ```
   Optional: `admin_allowed_ips = 10.10.5.20` (control-room PC) so admins can only log in there.
   Save, close Notepad.
5. Double-click **`check_terminal.bat`** → you want `OK` lines for both terminals.
6. Run **`start.bat`** again. The browser opens **http://127.0.0.1:8080**. Other PCs use
   **http://<this-PC-IP>:8080**.

## Part C — First login and setup (control room)

1. Log in as **admin** with the `initial_admin_password` from config.ini (default `Admin@12345`).
   You must choose a new password immediately.
2. **Companies & limits** → add every vendor company, with daily limit (people per day) and monthly
   limit (person-days per month). 0 = no limit.
3. **Users** → add one account per security guard (role *Security*) and per control-room operator
   (role *Admin*). They choose their own password at first login. Names appear in all records.
4. **Terminals** → for each terminal click **Set clock to server time** (validity is checked with the
   terminal's own clock).

## Part D — Optional: HTTPS (only if IT asks for it)

By default the app uses plain HTTP on port 8080 — registration photos come from the face terminal,
so no browser camera is needed. To switch on HTTPS set `https = true` and `port = 8443` in config.ini,
restart, then on each PC:

The app runs on HTTPS so the desk PC's **built-in camera** works in the browser (browsers only allow
cameras on secure pages). The app creates its own certificate. Install it once on each desk PC so the
browser trusts it:

1. On the desk PC open `https://<server-name-or-IP>:8443/cert` (accept the warning this once) — it
   downloads **VendorGate.cer**.
2. Double-click it → **Install Certificate…** → **Local Machine** → **Place all certificates in the
   following store** → **Browse** → **Trusted Root Certification Authorities** → OK → Finish.
3. Close all Chrome/Edge windows and open `https://<server>:8443` again — no warning, camera works.

The certificate covers the server's computer name and IP addresses. If staff use another name
(e.g. `vendorgate.company.local`), add it to `cert_hosts` in config.ini, delete the `data\tls`
folder and restart — a new certificate is made (install it again on the desk PCs).
IT may replace `data\tls\cert.pem` / `key.pem` with a certificate from the company CA instead.

## Part E — First full test (10 min)

1. **Register / renew** → type your mobile number → **Register new vendor** → look at the desk
   terminal and click **Capture from Security desk** → fill in company, GP employee, dates and today's hours → **Register & send to terminals**.
   You get a **4-digit ID** and "Saved on Security desk, Vendor gate".
2. Look at the **desk terminal** → within ~3 s you appear under **Checked in — issue card** (beep,
   card box has the cursor). Type `C-01` + Enter.
3. Look at the **gate terminal** → green, screen shows **C-01 your name**, door opens.
4. After 10 minutes look at the **desk terminal** again → **Checking out — collect card C-01** →
   click **Card received ✓**. The gate now refuses you.
5. **Reports** → Download Excel.

## Daily operation

| When | Who | What |
|---|---|---|
| GP employee e-mails/texts the request | Control room or security | **Register / renew** → type the contact number and/or the vendor name / NID. Names registered on that number drop down under the name field (and numbers under the contact field). Found → *Renew access*. Not found → *Register new vendor* (what you typed is carried over) |
| Vendor arrives | Vendor | Looks at the desk terminal |
| Card box appears | Security | Type card no. + Enter. If the company's limit is reached the box is locked (red message) |
| Face not recognised | Security | **Face not working? Find vendor** → contact number → *Retake photo / edit* (camera) → save → ask the vendor to look again, or *Check in* manually (reason recorded) |
| Vendor leaves | Vendor + security | Vendor looks at the desk terminal → *Collect card C-12* appears → take the card → click **Card received ✓**. Until then the card and the gate stay active |
| Vendor walked past the desk terminal by accident | Security | On the *Checking out* card click **Not leaving** — back to *Inside*, gate stays open |
| Red OVERSTAY panel / 🔔 | Security | Call the vendor (number shown) or the GP employee; click OK on the notification |
| Vendor left without face check-out | Admin | Control room → *Force check-out* with a reason |
| Vendor already left **with the card** (e.g. found out when calling about an overstay) | Security or admin | *Inside the building* or *Overstaying* → **Left with card** → note. The gate locks for them, the card moves to **Cards not returned** (desk + control room, red) and the control room is notified |
| Missing card comes back | Security | Type the card no. in *Card returned?* (or click *Card recovered*). Re-issuing that card number also marks it recovered |
| Vendor who owes a card checks in again | Security | The check-in card shows "Did not return card C-12 — collect it first" |
| Access must end now | Admin | Vendor → *Remove access* (record and photo kept) |

## How the desk terminal tells check-in from check-out

One terminal does both, decided by the vendor's state, not by guessing:

- Not inside → a valid face = **check-in** (once; repeat scans are shown as "ignored").
- Card issued and **≥ 10 minutes** since → next face = **check-out**. Scans before that are ignored.
- Already checking out → ignored.
- Outside the daily hours (check-in opens 30 min before start), expired or removed → **denied**.

If you add a third terminal later, set one desk terminal `role = desk_in` and the other `role = desk_out`.
All times are in `[rules]` in config.ini.

## Vendor details, responsible vendor, location

- **Vendor**: Name, Company, Contact number, NID — fill **any two**. Contact numbers may be shared or handed
  over (company phones), so they are not unique; an NID (10, 13 or 17 digits) is unique.
  A vendor without a name is shown as "NID …" (or "Vendor <ID>") on the desk and the gate terminal.
- **Responsible vendor**: the vendor company person who brought them (name, contact, company). Required when
  the vendor has no company of their own, e.g. a day labourer. Their visits count against the responsible
  company's limits and the desk shows "via <company>". The overstay panel shows the responsible vendor's
  number when the person has none.
- **Location and floors**: chosen on the registration form. Locations and their floor lists are managed by the
  admin on **Locations**. The terminals belong to `site_location` in config.ini (default GP House): vendors
  registered for another location are kept on record, but the terminals here deny them.

## Company limits

List **every** vendor company (Companies → *Add several*, one per line). Leave the limit fields empty
for "No limit" and set limits only for the few that need them; the desk shows only limited companies.

- **Daily** = number of different people of that company issued a card today. The same person
  coming back the same day does not use a second slot.
- **Monthly** = person-days in the calendar month (one person on 3 days = 3).
- When reached, **Issue card** is blocked for that company until the next day / month or until the
  admin raises the limit. The desk and control room show today / month against the limits.

## Install on the VM server (runs in the background)

1. Python 3.12 **for all users**, folder at `C:\VendorGate`, config.ini filled in, `start.bat` tested once.
2. Right-click **`install_service.bat` → Run as administrator**. It creates the *VendorGate* task
   (starts with Windows, no login needed, restarts itself), the *VendorGate Backup* task (23:30) and
   opens port 8443 in the firewall.
3. Desk / control-room PCs open **`http://<VM-IP>:8080`**.

| Task | How |
|---|---|
| After editing config.ini or updating files | `restart_service.bat` as administrator |
| Logs | `C:\VendorGate\logs\app.log` |
| Stop and remove the service | `uninstall_service.bat` as administrator (data kept) |
| Backups | `[backup] dir` in config.ini — use another drive or a network share |

## Upgrading from version 2

Start the app once: the database is upgraded automatically (name/company/contact become optional, NID,
responsible vendor, location and floors are added). Existing vendors are set to GP House with no floors —
choose their floors the next time they are renewed. A copy of the old vendor table is kept inside the database
(`vendors_v2_backup_…`).

## Upgrading from version 1

Version 2 uses a new database. At first start the old database and photos are **archived**
(`data\vendorgate_v1_archive_….db`, `data\photos_v1_archive_…`) and a fresh one is created.
Old test persons (IDs like V00001) are still on the terminal: **Terminals → Remove unknown persons**.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Terminal OFFLINE on the desk | Check power/cable/IP; `check_terminal.bat`; the desk keeps working with manual check-in |
| `login failed (401)` for a terminal | Wrong terminal password; after ~5 wrong tries the terminal locks login for ~30 min |
| Browser: "Your connection is not private" | Install the certificate (Part D) |
| "Refused face capture" / no photo | The desk terminal takes the photo: the vendor must look straight at it within ~25 s. Another capture already running? wait and retry. Set `capture_terminal` in `[rules]` to use a different terminal |
| PC camera does not start ("Use PC camera") | Page must be `https://`; allow camera in the browser (padlock icon → Camera → Allow); another app may be using it |
| "No usable face in the photo" | Retake: face straight, filling the oval, no cap/glasses, even light |
| Gate opens but no card number shown | Enable person-info display on the gate terminal (Part A step 5) |
| Gate warning after card issue | Gate was unreachable; card is recorded, the gate is updated automatically within a minute |
| Recognised at terminal but nothing on desk | Terminals page → recent raw events; set the codes in `[events]` if your firmware uses others; check the clock |
| Admin "can only log in from the control room" | Your PC's IP is not in `admin_allowed_ips` |
| Terminal replaced / factory reset | Terminals → **Re-send all vendors** |

## Try it without terminals

```
python sim\fake_terminal.py --port 8090 --name "Desk SIM"
python sim\fake_terminal.py --port 8091 --name "Gate SIM"
```
Point `[terminal.desk]` to `127.0.0.1` port `8090` and `[terminal.gate]` to `127.0.0.1` port `8091`,
password `Test12345`. Open `http://127.0.0.1:8090/sim` to scan faces; the page shows what the device
screen would show (e.g. green "C-01 Karim Uddin" on the gate).

## Files

```
app.py              web app: logins, pages, API, security headers, HTTPS server
core.py             terminals, sync engine, check-in/out logic, limits, overstay, background poller
hikvision.py        Hikvision ISAPI client (people, faces, validity, time plans, events)
db.py               SQLite database (data\vendorgate.db), business rules, automatic upgrades
tlsutil.py          creates the HTTPS certificate (data\tls)
backup.py           nightly backup
check_terminal.py   connection test for all terminals
config.example.ini  settings template -> config.ini
templates\, static\ screens, styling and scripts
*_service.bat       install / restart / remove the background service
sim\                fake terminals for testing
```

## Hosted demo with simulated terminals (for feedback)

`deploy/run_demo.py` starts the app in demo mode with two simulated terminals, sample data, a **Demo terminals**
page (show a face at the desk or gate terminal, see the terminal screens) and a **Reset demo data** button.
`render.yaml` deploys it on Render's free plan. Step-by-step: see the "Cloud Demo Hosting Guide".
Never run the demo launcher on the real server: it rewrites config.ini and the reset button deletes the register.
