"""
Minimal Hikvision ISAPI client for face recognition terminals (DS-K5671 / DS-K1T series).

Only what Vendor Gate needs:
  - device info / time
  - add / update / delete a person (with validity period)
  - upload / delete a face photo
  - search access-control events (face recognised / not recognised)

The terminal uses HTTP Digest authentication with its admin account.
"""
import json
import re
import time
import uuid
import xml.etree.ElementTree as ET

import requests
import urllib3
from requests.auth import HTTPDigestAuth

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class HikError(Exception):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data or {}
        self.sub = str(self.data.get("subStatusCode", "")) if isinstance(self.data, dict) else ""


def _strip_ns(xml_text):
    """Parse XML and return {tag: text} for the first level, ignoring namespaces."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    out = {}
    for el in root.iter():
        tag = re.sub(r"^\{.*\}", "", el.tag)
        if el.text and el.text.strip() and tag not in out:
            out[tag] = el.text.strip()
    return out


class HikTerminal:
    def __init__(self, ip, port=80, username="admin", password="", https=False,
                 timeout=8, door_no=1):
        scheme = "https" if https else "http"
        self.base = f"{scheme}://{ip}:{port}"
        self.timeout = timeout
        self.door_no = int(door_no)
        self.s = requests.Session()
        self.s.auth = HTTPDigestAuth(username, password)
        self.s.verify = False

    # ------------------------------------------------------------------ low level
    def _req(self, method, path, **kw):
        try:
            r = self.s.request(method, self.base + path, timeout=self.timeout, **kw)
        except requests.RequestException as e:
            raise HikError(f"Cannot reach terminal at {self.base} ({e.__class__.__name__})")
        if r.status_code == 401:
            raise HikError("Terminal login failed (401). Check username/password in config.ini. "
                           "Note: the terminal locks the account for a while after several wrong passwords.")
        return r

    def _json(self, method, path, payload=None, **kw):
        if payload is not None:
            kw["data"] = json.dumps(payload)
            kw.setdefault("headers", {})["Content-Type"] = "application/json"
        r = self._req(method, path, **kw)
        try:
            data = r.json()
        except ValueError:
            if r.status_code >= 400:
                raise HikError(f"Terminal returned HTTP {r.status_code}: {r.text[:200]}")
            return {}
        if r.status_code >= 400 or (isinstance(data, dict) and data.get("statusCode") not in (None, 1)):
            raise HikError(self._errmsg(data, r.status_code), data)
        return data

    @staticmethod
    def _errmsg(data, code):
        if not isinstance(data, dict):
            return f"HTTP {code}"
        parts = [data.get("statusString"), data.get("subStatusCode"), data.get("errorMsg")]
        return "Terminal error: " + " / ".join(str(p) for p in parts if p)

    # ------------------------------------------------------------------ device
    def device_info(self):
        r = self._req("GET", "/ISAPI/System/deviceInfo")
        if r.status_code >= 400:
            raise HikError(f"deviceInfo HTTP {r.status_code}")
        d = _strip_ns(r.text)
        return {
            "name": d.get("deviceName", ""),
            "model": d.get("model", ""),
            "serial": d.get("serialNumber", ""),
            "firmware": f"{d.get('firmwareVersion', '')} {d.get('firmwareReleasedDate', '')}".strip(),
            "mac": d.get("macAddress", ""),
        }

    def get_time(self):
        r = self._req("GET", "/ISAPI/System/time")
        d = _strip_ns(r.text)
        return {"localTime": d.get("localTime", ""), "timeZone": d.get("timeZone", ""),
                "timeMode": d.get("timeMode", "")}

    def set_time(self, local_dt, tz_posix):
        """local_dt: naive datetime in local time. tz_posix e.g. 'CST-6:00:00' for UTC+6."""
        body = ("<?xml version='1.0' encoding='UTF-8'?>"
                "<Time version='2.0' xmlns='http://www.isapi.org/ver20/XMLSchema'>"
                "<timeMode>manual</timeMode>"
                f"<localTime>{local_dt.strftime('%Y-%m-%dT%H:%M:%S')}</localTime>"
                f"<timeZone>{tz_posix}</timeZone></Time>")
        r = self._req("PUT", "/ISAPI/System/time", data=body.encode(),
                      headers={"Content-Type": "application/xml"})
        if r.status_code >= 400:
            raise HikError(f"Set time failed: HTTP {r.status_code} {r.text[:200]}")

    # ------------------------------------------------------------------ people
    def _user_payload(self, employee_no, name, begin, end, template_no=1):
        return {"UserInfo": {
            "employeeNo": employee_no,
            "name": name[:32],
            "userType": "normal",
            "Valid": {"enable": True,
                      "beginTime": begin.strftime("%Y-%m-%dT%H:%M:%S"),
                      "endTime": end.strftime("%Y-%m-%dT%H:%M:%S"),
                      "timeType": "local"},
            "doorRight": str(self.door_no),
            "RightPlan": [{"doorNo": self.door_no, "planTemplateNo": str(template_no)}],
        }}

    def upsert_user(self, employee_no, name, begin, end, template_no=1):
        payload = self._user_payload(employee_no, name, begin, end, template_no)
        try:
            self._json("POST", "/ISAPI/AccessControl/UserInfo/Record?format=json", payload)
            return "created"
        except HikError as e:
            if "exist" in e.sub.lower() or "exist" in str(e).lower():
                self._json("PUT", "/ISAPI/AccessControl/UserInfo/Modify?format=json", payload)
                return "modified"
            raise

    def get_user(self, employee_no):
        """Return the UserInfo dict stored on the terminal, or None."""
        data = self._json("POST", "/ISAPI/AccessControl/UserInfo/Search?format=json", {
            "UserInfoSearchCond": {"searchID": uuid.uuid4().hex, "searchResultPosition": 0, "maxResults": 1,
                                   "EmployeeNoList": [{"employeeNo": employee_no}]}})
        users = data.get("UserInfoSearch", {}).get("UserInfo", []) or []
        return users[0] if users else None

    def list_users(self):
        """Yield every person stored on the terminal."""
        search_id, pos = uuid.uuid4().hex, 0
        while True:
            data = self._json("POST", "/ISAPI/AccessControl/UserInfo/Search?format=json", {
                "UserInfoSearchCond": {"searchID": search_id, "searchResultPosition": pos, "maxResults": 30}})
            res = data.get("UserInfoSearch", {})
            items = res.get("UserInfo", []) or []
            yield from items
            pos += len(items)
            if res.get("responseStatusStrg") != "MORE" or not items:
                break

    def delete_user(self, employee_no):
        self._json("PUT", "/ISAPI/AccessControl/UserInfo/Delete?format=json",
                   {"UserInfoDelCond": {"EmployeeNoList": [{"employeeNo": employee_no}]}})

    # ------------------------------------------------------------------ daily time plans
    WEEK = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

    def set_time_template(self, template_no, begin_hhmm, end_hhmm):
        """Create/overwrite week plan + plan template <template_no>: every day begin..end."""
        days = [{"week": d, "id": 1, "enable": True,
                 "TimeSegment": {"beginTime": f"{begin_hhmm}:00", "endTime": f"{end_hhmm}:00"}} for d in self.WEEK]
        self._json("PUT", f"/ISAPI/AccessControl/UserRightWeekPlanCfg/{template_no}?format=json",
                   {"UserRightWeekPlanCfg": {"enable": True, "WeekPlanCfg": days}})
        self._json("PUT", f"/ISAPI/AccessControl/UserRightPlanTemplate/{template_no}?format=json",
                   {"UserRightPlanTemplate": {"enable": True, "templateName": f"VG {begin_hhmm}-{end_hhmm}",
                                              "weekPlanNo": template_no, "holidayGroupNo": ""}})

    def get_time_template(self, template_no):
        out = {}
        for key, path in (("template", f"/ISAPI/AccessControl/UserRightPlanTemplate/{template_no}?format=json"),
                          ("week_plan", f"/ISAPI/AccessControl/UserRightWeekPlanCfg/{template_no}?format=json")):
            r = self._req("GET", path)
            try:
                out[key] = r.json()
            except ValueError:
                out[key] = r.text[:500]
        return out

    # ------------------------------------------------------------------ faces
    def _post_face(self, employee_no, jpeg_bytes):
        meta = {"faceLibType": "blackFD", "FDID": "1", "FPID": employee_no}
        files = {
            "FaceDataRecord": (None, json.dumps(meta), "application/json"),
            "img": ("face.jpg", jpeg_bytes, "image/jpeg"),
        }
        r = self._req("POST", "/ISAPI/Intelligent/FDLib/FaceDataRecord?format=json", files=files)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or data.get("statusCode") not in (None, 1):
            raise HikError(self._errmsg(data, r.status_code), data)

    def upload_face(self, employee_no, jpeg_bytes):
        try:
            self._post_face(employee_no, jpeg_bytes)
        except HikError as e:
            s = (e.sub + str(e)).lower()
            if "exist" in s or "repeat" in s or "duplicate" in s:
                self.delete_face(employee_no)
                self._post_face(employee_no, jpeg_bytes)
            else:
                raise

    def delete_face(self, employee_no):
        try:
            self._json("PUT",
                       "/ISAPI/Intelligent/FDLib/FDSearch/Delete?format=json&FDID=1&faceLibType=blackFD",
                       {"FPID": [{"value": employee_no}]})
        except HikError:
            pass  # nothing to delete

    # ------------------------------------------------------------------ remote face capture
    @staticmethod
    def _jpeg_in(blob):
        a, b = blob.find(b"\xff\xd8"), blob.rfind(b"\xff\xd9")
        return blob[a:b + 2] if a >= 0 and b > a else None

    XMLNS = "xmlns='http://www.isapi.org/ver20/XMLSchema'"
    # Firmware differs in which request fields it accepts; tried in this order, the first that works is remembered.
    CAPTURE_VARIANTS = [
        ("xml-url", "xml", "<CaptureFaceDataCond version='2.0' {ns}><dataType>url</dataType></CaptureFaceDataCond>"),
        ("xml-ir-url", "xml", "<CaptureFaceDataCond version='2.0' {ns}><captureInfrared>false</captureInfrared>"
                              "<dataType>url</dataType></CaptureFaceDataCond>"),
        ("xml-binary", "xml", "<CaptureFaceDataCond version='2.0' {ns}><dataType>binary</dataType></CaptureFaceDataCond>"),
        ("xml-empty", "xml", "<CaptureFaceDataCond version='2.0' {ns}></CaptureFaceDataCond>"),
        ("json-url", "json", '{{"CaptureFaceDataCond":{{"dataType":"url"}}}}'),
        ("json-binary", "json", '{{"CaptureFaceDataCond":{{"dataType":"binary"}}}}'),
    ]

    def capture_capabilities(self):
        r = self._req("GET", "/ISAPI/AccessControl/CaptureFaceData/capabilities")
        return r.status_code, r.text[:1500]

    def capture_face(self, wait=25, prefer=None):
        """Ask the terminal to take a face photo (the person looks at it). Returns (jpeg bytes, variant used)."""
        variants = sorted(self.CAPTURE_VARIANTS, key=lambda v: v[0] != prefer)
        tried = []
        for name, kind, body in variants:
            body = body.format(ns=self.XMLNS)
            if kind == "xml":
                path, data, ctype = "/ISAPI/AccessControl/CaptureFaceData", \
                    ("<?xml version='1.0' encoding='UTF-8'?>" + body).encode(), "application/xml"
            else:
                path, data, ctype = "/ISAPI/AccessControl/CaptureFaceData?format=json", body.encode(), "application/json"
            old, self.timeout = self.timeout, wait + 5
            try:
                r = self._req("POST", path, data=data, headers={"Content-Type": ctype})
            finally:
                self.timeout = old
            if r.status_code >= 400:
                info = _strip_ns(r.text)
                try:
                    info.update(r.json())
                except ValueError:
                    pass
                sub = str(info.get("subStatusCode") or info.get("statusString") or f"HTTP {r.status_code}")
                tried.append(f"{name}: {sub}")
                if r.status_code in (400, 403) and ("param" in sub.lower() or "invalid" in sub.lower()
                                                    or "notsupport" in sub.lower().replace(" ", "")):
                    continue                     # format not accepted - try the next variant
                raise HikError(f"The terminal refused face capture ({sub}). If another capture is running, "
                               "wait and retry.")
            return self._capture_result(r, wait), name
        raise HikError("The terminal does not accept any known face-capture request (" + "; ".join(tried) + ")")

    def _capture_result(self, r, wait):
        if "multipart" in r.headers.get("Content-Type", "") or r.content[:2] == b"\xff\xd8":
            jpg = self._jpeg_in(r.content)
            if jpg:
                return jpg
        d = _strip_ns(r.text)
        try:
            j = r.json().get("CaptureFaceData", {})
            d.setdefault("faceDataUrl", j.get("faceDataUrl"))
        except ValueError:
            pass
        deadline = time.time() + wait
        while not d.get("faceDataUrl"):
            if time.time() > deadline:
                raise HikError("No face captured - ask the vendor to look straight at the terminal and try again.")
            time.sleep(1)
            p = self._req("GET", "/ISAPI/AccessControl/CaptureFaceData/Progress")
            if p.status_code >= 400:
                raise HikError(f"Face capture progress not available (HTTP {p.status_code}).")
            d = _strip_ns(p.text)
        url = d["faceDataUrl"]
        path = "/" + url.split("/", 3)[3] if "://" in url else (url if url.startswith("/") else "/" + url)
        img = self._req("GET", path)
        jpg = self._jpeg_in(img.content) if img.status_code < 400 else None
        if not jpg:
            raise HikError("The terminal took the photo but it could not be downloaded.")
        return jpg

    # ------------------------------------------------------------------ events
    def search_events(self, start, end, minor, major=5, tz="+06:00"):
        """Yield event dicts between start and end (naive local datetimes)."""
        search_id = uuid.uuid4().hex
        pos = 0
        while True:
            payload = {"AcsEventCond": {
                "searchID": search_id,
                "searchResultPosition": pos,
                "maxResults": 30,
                "major": major,
                "minor": minor,
                "startTime": start.strftime("%Y-%m-%dT%H:%M:%S") + tz,
                "endTime": end.strftime("%Y-%m-%dT%H:%M:%S") + tz,
            }}
            data = self._json("POST", "/ISAPI/AccessControl/AcsEvent?format=json", payload)
            ev = data.get("AcsEvent", {})
            items = ev.get("InfoList", []) or []
            for it in items:
                yield it
            pos += len(items)
            if ev.get("responseStatusStrg") != "MORE" or not items:
                break
