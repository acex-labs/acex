"""A stand-in for the three routes of ACEX that the session proxy calls, for trying the proxy on one computer.

    python dev/fake_api.py --device 127.0.0.1:2222 --username admin --password admin --session-id demo

It answers `attach` once for the session id, prints the lines that the proxy writes down and says when the session is
closed. It is not ACEX: it checks nothing and keeps nothing.
"""

import argparse
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROUTE = re.compile(r"^/api/v1/operations/ssh_sessions/(?P<id>[^/]+)/(?P<action>attach|records|close)$")


def make_handler(arguments, state, lock):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send(self, status: int, body: dict | None = None) -> None:
            payload = json.dumps(body or {}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length) or b"{}")

        def do_GET(self):
            if self.path == "/api/v1/auth/config":
                return self._send(200, {"enabled": False})
            self._send(404, {"detail": "not here"})

        do_HEAD = do_GET

        def do_POST(self):
            match = ROUTE.match(self.path)
            if not match:
                return self._send(404, {"detail": "not here"})
            session_id, action = match["id"], match["action"]
            if session_id != arguments.session_id:
                return self._send(404, {"detail": "no such session"})
            with lock:
                if action == "attach":
                    if state["taken"]:
                        print(f"attach: {session_id} was already taken, refused")
                        return self._send(409, {"detail": "already used"})
                    state["taken"] = True
                    print(f"attach: {session_id} taken, the device is {arguments.device}")
                    host, _, port = arguments.device.rpartition(":")
                    return self._send(
                        200,
                        {
                            "session_id": session_id,
                            "actor": "you",
                            "node_id": 1,
                            "hostname": arguments.hostname,
                            "target": arguments.device,
                            "expires_at": (datetime.now(UTC) + timedelta(seconds=arguments.ttl)).isoformat(),
                            "login": {
                                "credential_id": 1,
                                "credential_name": "local",
                                "credential_type": "userpass",
                                "username": arguments.username,
                                "password": arguments.password,
                            },
                        },
                    )
                if action == "records":
                    records = self._body()["records"]
                    for record in records:
                        if record["seq"] == state["stored"] + 1:
                            state["stored"] = record["seq"]
                            print(f"typed #{record['seq']}: {record['line']}")
                    return self._send(200, {"stored_up_to": state["stored"]})
                if action == "close":
                    print(f"close: {session_id} ended ({self._body()['reason']})")
                    return self._send(
                        200,
                        {
                            "session_id": session_id,
                            "actor": "you",
                            "node_id": 1,
                            "hostname": arguments.hostname,
                            "agent_id": "local",
                            "target": arguments.device,
                            "mode": "proxy",
                            "opened_at": datetime.now(UTC).isoformat(),
                            "expires_at": datetime.now(UTC).isoformat(),
                        },
                    )

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--session-id", default="demo")
    parser.add_argument("--device", default="127.0.0.1:2222", help="ip:port of the device")
    parser.add_argument("--hostname", default="mock-router")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="admin")
    parser.add_argument("--ttl", type=int, default=1800, help="seconds until the session's certificate ends")
    arguments = parser.parse_args()
    state = {"taken": False, "stored": 0}
    server = ThreadingHTTPServer(("127.0.0.1", arguments.port), make_handler(arguments, state, threading.Lock()))
    print(f"the stand-in for ACEX listens on http://127.0.0.1:{arguments.port}, session id '{arguments.session_id}'")
    server.serve_forever()


if __name__ == "__main__":
    main()
