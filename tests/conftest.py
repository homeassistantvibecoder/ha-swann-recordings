"""A pretend recorder: the sign-in and the search of its web page, on this computer only."""
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading

import pytest

from custom_components.swann_timeline import api

USER, PASSWORD = "admin", "right-one"
md5 = lambda s: hashlib.md5(s.encode()).hexdigest()


class Recorder:
    def __init__(self):
        self.clips = {}      # channel -> [(start, end)] as datetimes
        self.logins = 0      # sign-ins with a password
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _answer(self, code, body=b"{}", **headers):
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["data"]
                if self.path == "/API/Web/Login":
                    given = dict(re.findall(r'(\w+)="?([^",]*)"?', self.headers.get("Authorization", "")))
                    if not given:
                        return self._answer(401, WWW_Authenticate='Digest realm="r", nonce="n1", qop="auth"')
                    recorder.logins += 1
                    ha1 = md5(f"{USER}:r:{PASSWORD}")
                    good = md5(f"{ha1}:n1:{given['nc']}:{given['cnonce']}:auth:{md5('POST:/API/Web/Login')}")
                    return self._answer(200 if given["username"] == USER and given["response"] == good else 401, Set_Cookie="s=1; path=/", X_csrftoken="t")
                if self.path == "/API/Playback/SearchRecord/Search" and self.headers.get("Cookie") == "s=1":
                    day = lambda s: datetime.strptime(s, "%m/%d/%Y").date()
                    first, last, ch = day(body["start_date"]), day(body["end_date"]), int(body["channel"][0][2:])
                    found = [{"start_date": a.strftime("%m/%d/%Y"), "start_time": a.strftime("%H:%M:%S"), "end_date": b.strftime("%m/%d/%Y"), "end_time": b.strftime("%H:%M:%S")}
                             for a, b in recorder.clips.get(ch, []) if first <= a.date() <= last]
                    return self._answer(200, json.dumps({"result": "success", "data": {"record": [found]}}).encode())
                self._answer(200)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def recorder(monkeypatch, socket_enabled):
    it = Recorder()
    monkeypatch.setattr(api, "PORT", it.server.server_address[1])
    yield it
    it.server.shutdown()
    it.server.server_close()


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    """Let Home Assistant load the add-in from this folder."""
