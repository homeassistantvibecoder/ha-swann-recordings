"""Read-only client for the Swann recorder's web API (Raysharp type, port 85). Blocking: run it in an executor.
The login is never logged or put in an error."""
import hashlib
import http.client
import json
import os
import re

PORT = 85


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class Refused(Exception):
    """The recorder didn't accept the login. Don't retry by itself: it can lock the account."""


class Swann:
    def __init__(self, host, user, password):
        self._host, self._user, self._password, self._headers = host, user, password, {}

    def _post(self, path, data=None, headers=None):
        c = http.client.HTTPConnection(self._host, PORT, timeout=15)
        try:
            c.request("POST", path, json.dumps({"version": "1.0", "data": data or {}}),
                      {"Content-Type": "application/json", **self._headers, **(headers or {})})
            r = c.getresponse()
            return r.status, r.headers, r.read()
        except http.client.HTTPException as e:
            raise OSError(f"bad answer: {type(e).__name__}") from None
        finally:
            c.close()

    def login(self):
        path = "/API/Web/Login"
        self._headers = {}
        code, h, _ = self._post(path)
        ch = h.get("WWW-Authenticate", "")
        if code != 401 or not ch.startswith("Digest"):
            raise OSError(f"unexpected sign-in answer {code}")
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', ch))
        cn = os.urandom(8).hex()
        ha1 = _md5(f"{self._user}:{p['realm']}:{self._password}")
        resp = _md5(f"{ha1}:{p['nonce']}:00000001:{cn}:auth:{_md5('POST:' + path)}")
        code, h, _ = self._post(path, headers={"Authorization": (
            f'Digest username="{self._user}", realm="{p["realm"]}", nonce="{p["nonce"]}", uri="{path}", '
            f'qop=auth, nc=00000001, cnonce="{cn}", response="{resp}"')})
        if code in (401, 403):
            raise Refused("the recorder refused the login")
        if code != 200:
            raise OSError(f"sign-in answered {code}")
        cookies = [c.split(";")[0] for c in h.get_all("Set-Cookie") or []]
        self._headers = {"Cookie": "; ".join(cookies), "X-csrftoken": h.get("X-csrftoken") or ""}

    def search(self, channel, first, last):
        """Clips from day `first` to day `last` (inclusive), or None when the sign-in has run out."""
        code, _, body = self._post("/API/Playback/SearchRecord/Search", {
            "channel": [f"CH{channel}"], "start_date": first.strftime("%m/%d/%Y"), "start_time": "00:00:00",
            "end_date": last.strftime("%m/%d/%Y"), "end_time": "23:59:59", "record_type": 4294967295,
            "smart_region": [], "enable_smart_search": 0, "stream_mode": "Mainstream"})
        try:
            r = json.loads(body)
        except ValueError:
            return None
        if code != 200 or not isinstance(r, dict) or r.get("result") != "success":
            return None
        return [x for group in r["data"].get("record", []) for x in group]

    def logout(self):
        if self._headers:
            try:
                self._post("/API/Web/Logout")
            except OSError:
                pass
            self._headers = {}
