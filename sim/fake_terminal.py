"""
Fake Hikvision face terminal - try Vendor Gate without the real devices.

  python sim/fake_terminal.py --port 8090 --name "Desk SIM"
  python sim/fake_terminal.py --port 8091 --name "Gate SIM"

Login admin / Test12345. In config.ini point [terminal.desk] to 127.0.0.1:8090 and
[terminal.gate] to 127.0.0.1:8091 with password Test12345.
Open http://127.0.0.1:8090/sim to "scan" a face; the page shows what the device screen would show.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
from datetime import datetime

from flask import Flask, Response, jsonify, request

app = Flask(__name__)
USER, PASSWORD, REALM = "admin", "Test12345", "DS-K5671-SIM"
NONCE = secrets.token_hex(16)
NAME = "SIM"
users, faces, events, templates, weekplans = {}, {}, [], {}, {}
screen = {"msg": "ready", "ok": None}
captured = {}
clock = {"tz": "CST-6:00:00"}


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


@app.before_request
def digest_auth():
    if request.path.startswith("/sim"):
        return None
    h = request.headers.get("Authorization", "")
    if h.startswith("Digest "):
        p = dict(re.findall(r'(\w+)="?([^",]+)"?', h[7:]))
        ha1 = _md5(f"{USER}:{REALM}:{PASSWORD}")
        ha2 = _md5(f"{request.method}:{p.get('uri')}")
        expect = _md5(f"{ha1}:{p.get('nonce')}:{p.get('nc')}:{p.get('cnonce')}:{p.get('qop')}:{ha2}")
        if p.get("username") == USER and p.get("response") == expect:
            return None
    return Response("Unauthorized", 401, {"WWW-Authenticate":
                    f'Digest realm="{REALM}", qop="auth", nonce="{NONCE}", algorithm="MD5"'})


def ok():
    return jsonify(statusCode=1, statusString="OK", subStatusCode="ok")


def err(sub, code=400):
    return jsonify(statusCode=6, statusString="Invalid Content", subStatusCode=sub, errorMsg=sub), code


@app.get("/ISAPI/System/deviceInfo")
def device_info():
    return Response("<?xml version='1.0'?><DeviceInfo xmlns='http://www.isapi.org/ver20/XMLSchema'>"
                    f"<deviceName>{NAME}</deviceName><model>DS-K5671-ZH (simulator)</model>"
                    f"<serialNumber>SIM-{request.host.split(':')[-1]}</serialNumber><macAddress>00:00:00:00:00:01</macAddress>"
                    "<firmwareVersion>V3.x-sim</firmwareVersion><firmwareReleasedDate>build 260101</firmwareReleasedDate>"
                    "</DeviceInfo>", mimetype="application/xml")


@app.route("/ISAPI/System/time", methods=["GET", "PUT"])
def dev_time():
    if request.method == "PUT":
        m = re.search(r"<timeZone>(.*?)</timeZone>", request.data.decode())
        if m:
            clock["tz"] = m.group(1)
        return Response("<ResponseStatus><statusCode>1</statusCode></ResponseStatus>", mimetype="application/xml")
    return Response(f"<Time><timeMode>manual</timeMode><localTime>{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}+06:00"
                    f"</localTime><timeZone>{clock['tz']}</timeZone></Time>", mimetype="application/xml")


@app.post("/ISAPI/AccessControl/UserInfo/Record")
def user_add():
    u = request.get_json(force=True)["UserInfo"]
    if u["employeeNo"] in users:
        return err("employeeNoAlreadyExist")
    if len(u["name"].encode()) > 32:
        return err("nameTooLong")
    tpl = u["RightPlan"][0]["planTemplateNo"]
    if tpl != "1" and tpl not in templates:
        return err("planTemplateNotExist")
    users[u["employeeNo"]] = u
    return ok()


@app.put("/ISAPI/AccessControl/UserInfo/Modify")
def user_modify():
    u = request.get_json(force=True)["UserInfo"]
    if u["employeeNo"] not in users:
        return err("employeeNoNotExist")
    if os.environ.get("SIM_IGNORE_MODIFY_VALID"):    # mimic firmware that ignores date changes on Modify
        u["Valid"] = users[u["employeeNo"]]["Valid"]
    users[u["employeeNo"]] = u
    return ok()


@app.post("/ISAPI/AccessControl/UserInfo/Search")
def user_search():
    c = request.get_json(force=True)["UserInfoSearchCond"]
    if c.get("EmployeeNoList"):
        found = [users[e["employeeNo"]] for e in c["EmployeeNoList"] if e["employeeNo"] in users]
    else:
        found = list(users.values())
    pos, n = c.get("searchResultPosition", 0), c.get("maxResults", 30)
    page = found[pos:pos + n]
    status = "MORE" if pos + n < len(found) else ("OK" if found else "NO MATCH")
    return jsonify(UserInfoSearch={"searchID": c["searchID"], "responseStatusStrg": status,
                                   "numOfMatches": len(page), "totalMatches": len(found), "UserInfo": page})


@app.put("/ISAPI/AccessControl/UserInfo/Delete")
def user_delete():
    for e in request.get_json(force=True)["UserInfoDelCond"]["EmployeeNoList"]:
        users.pop(e["employeeNo"], None)
        faces.pop(e["employeeNo"], None)
    return ok()


@app.put("/ISAPI/AccessControl/UserRightWeekPlanCfg/<int:n>")
def week_plan(n):
    weekplans[str(n)] = request.get_json(force=True)["UserRightWeekPlanCfg"]
    return ok()


@app.put("/ISAPI/AccessControl/UserRightPlanTemplate/<int:n>")
def plan_template(n):
    t = request.get_json(force=True)["UserRightPlanTemplate"]
    if str(t["weekPlanNo"]) not in weekplans:
        return err("weekPlanNotExist")
    templates[str(n)] = t
    return ok()


@app.post("/ISAPI/Intelligent/FDLib/FaceDataRecord")
def face_add():
    meta = json.loads(request.form["FaceDataRecord"])
    img = request.files["img"].read()
    if meta["FPID"] not in users:
        return err("employeeNoNotExist")
    if meta["FPID"] in faces:
        return err("deviceUserAlreadyExistFace")
    if len(img) > 200 * 1024:
        return err("pictureSizeExceedLimit")
    faces[meta["FPID"]] = len(img)
    return ok()


@app.put("/ISAPI/Intelligent/FDLib/FDSearch/Delete")
def face_delete():
    for f in request.get_json(force=True).get("FPID", []):
        faces.pop(f["value"], None)
    return ok()


@app.post("/ISAPI/AccessControl/AcsEvent")
def acs_event():
    c = request.get_json(force=True)["AcsEventCond"]
    start, end = c["startTime"][:19], c["endTime"][:19]
    match = [e for e in events if (c["minor"] in (0, e["minor"])) and start <= e["time"][:19] <= end]
    pos, n = c["searchResultPosition"], c["maxResults"]
    page = match[pos:pos + n]
    status = "MORE" if pos + n < len(match) else ("OK" if match else "NO MATCH")
    return jsonify(AcsEvent={"searchID": c["searchID"], "responseStatusStrg": status,
                             "numOfMatches": len(page), "totalMatches": len(match), "InfoList": page})


@app.get("/ISAPI/AccessControl/CaptureFaceData/capabilities")
def capture_caps():
    return Response("<CaptureFaceDataCond><dataType opt='binary'/></CaptureFaceDataCond>", mimetype="application/xml")


@app.post("/ISAPI/AccessControl/CaptureFaceData")
def capture_face():
    import io, time
    from PIL import Image, ImageDraw
    body = request.data.decode()
    strict = os.environ.get("SIM_CAPTURE_BINARY_ONLY")
    if strict and ("captureInfrared" in body or "binary" not in body):
        return err("badParameters")
    time.sleep(1.5)                                   # person looks at the device
    img = Image.new("RGB", (480, 640), (205, 214, 226)); d = ImageDraw.Draw(img)
    d.ellipse((140, 140, 340, 380), fill=(196, 160, 135)); d.rectangle((90, 420, 390, 640), fill=(60, 80, 110))
    buf = io.BytesIO(); img.save(buf, "JPEG"); captured["jpg"] = buf.getvalue()
    if "binary" in body:
        bnd = "MIME_boundary"
        part = (f"--{bnd}\r\nContent-Type: application/xml\r\n\r\n<CaptureFaceData><captureProgress>100</captureProgress>"
                f"</CaptureFaceData>\r\n--{bnd}\r\nContent-Type: image/jpeg\r\n\r\n").encode() + captured["jpg"] + \
               f"\r\n--{bnd}--\r\n".encode()
        return Response(part, mimetype=f"multipart/form-data; boundary={bnd}")
    return Response("<?xml version='1.0'?><CaptureFaceData xmlns='http://www.isapi.org/ver20/XMLSchema'>"
                    f"<faceDataUrl>http://{request.host}/LOCALS/pic/capture.jpg@WEB0001</faceDataUrl>"
                    "<captureProgress>100</captureProgress><isCurRequestOver>true</isCurRequestOver></CaptureFaceData>",
                    mimetype="application/xml")


@app.get("/LOCALS/pic/<path:name>")
def captured_pic(name):
    return Response(captured.get("jpg", b""), mimetype="image/jpeg")


# ---------------------------------------------------------------- simulator controls
def _in_plan(u, now):
    tpl = u["RightPlan"][0]["planTemplateNo"]
    if tpl == "1":
        return True
    wp = weekplans.get(str(templates.get(tpl, {}).get("weekPlanNo")))
    if not wp:
        return False
    day = now.strftime("%A")
    for seg in wp["WeekPlanCfg"]:
        if seg["week"] == day and seg["enable"]:
            if seg["TimeSegment"]["beginTime"] <= now.strftime("%H:%M:%S") <= seg["TimeSegment"]["endTime"]:
                return True
    return False


def scan(emp):
    now = datetime.now()
    ts = now.strftime("%Y-%m-%dT%H:%M:%S")
    u = users.get(emp)
    known = bool(u and emp in faces)
    valid = known and u["Valid"]["beginTime"] <= ts <= u["Valid"]["endTime"] and _in_plan(u, now)
    in_dates = known and u["Valid"]["beginTime"] <= ts <= u["Valid"]["endTime"]
    minor = 75 if valid else (9 if in_dates and os.environ.get("SIM_SCHEDULE_CODE") else 76)
    ev = {"major": 5, "minor": minor, "time": ts + "+06:00", "serialNo": len(events) + 1,
          "currentVerifyMode": "face"}
    if known:
        ev.update(employeeNoString=emp, name=u["name"])
    events.append(ev)
    screen.update(ok=valid, msg=(u["name"] if valid else ("Authentication failed - " + u["name"] if known
                                                          else "Authentication failed")), at=ts[11:])
    return valid


@app.get("/sim")
def sim_page():
    rows = "".join(f"<li>{e} - <b>{u['name']}</b> (valid {u['Valid']['beginTime'][:10]} to {u['Valid']['endTime'][:10]}, "
                   f"plan {u['RightPlan'][0]['planTemplateNo']}, face {'yes' if e in faces else 'NO'}) "
                   f"<a href='/sim/scan/{e}'>scan face</a></li>" for e, u in users.items())
    color = "#127a46" if screen["ok"] else ("#b42318" if screen["ok"] is False else "#555")
    return (f"<h2>{NAME} (fake DS-K5671)</h2><div style='padding:16px;color:#fff;background:{color};font-size:22px;"
            f"border-radius:10px;max-width:420px'>{screen['msg']} <small>{screen.get('at', '')}</small></div>"
            f"<p>{len(users)} people, {len(faces)} faces, {len(templates)} time plans, {len(events)} events</p>"
            f"<ul>{rows or '<li>No people yet - register a vendor in Vendor Gate</li>'}</ul>"
            f"<p><a href='/sim/scan/unknown'>Scan an unknown face</a></p>")


@app.get("/sim/scan/<emp>")
def sim_scan(emp):
    scan(emp)
    return f"<p style='font-size:20px'>Screen: <b>{screen['msg']}</b></p><p><a href='/sim'>back</a></p>"


@app.post("/sim/reset")
def sim_reset():
    """Forget everyone (used by the demo 'Reset demo data' button)."""
    for d in (users, faces, templates, weekplans, captured):
        d.clear()
    events.clear()
    screen.clear(); screen.update(msg="ready", ok=None)
    return jsonify(ok=True)


@app.get("/sim/state")
def sim_state():
    return jsonify(users=users, faces=faces, events=events, templates=templates, weekplans=weekplans, screen=screen)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--name", default="Terminal SIM")
    a = ap.parse_args()
    NAME = a.name
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)     # no line per request
    print(f"{NAME} on http://127.0.0.1:{a.port}  (admin / Test12345) - controls at /sim")
    app.run(host="127.0.0.1", port=a.port)
