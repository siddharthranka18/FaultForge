"""Local HTTP fixture for FaultForge payment and notification smoke tests."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock
from urllib.parse import parse_qs, urlsplit


class GatewayFixture(BaseHTTPRequestHandler):
    provider_status = 200
    provider_path = "/payments"
    failure_status = 503
    delivery_lock = Lock()
    accepted_keys = set()
    delivery_stats = {}
    hold_next_delivery = False
    release_delivery = Event()

    def do_GET(self):
        route = urlsplit(self.path)
        if route.path != "/control/delivery":
            self.send_error(404)
            return
        event_id = parse_qs(route.query).get("event_id", [""])[0]
        with self.delivery_lock:
            body = json.dumps(self.delivery_stats.get(event_id, {"requests": 0, "deliveries": 0})).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path == "/control/fail":
            type(self).provider_status = self.failure_status
            status = 204
        elif self.path == "/control/recover":
            type(self).provider_status = 200
            status = 204
        elif self.path == "/control/hold-next-delivery":
            with self.delivery_lock:
                self.release_delivery.clear()
                type(self).hold_next_delivery = True
            status = 204
        elif self.path == "/control/release-delivery":
            with self.delivery_lock:
                type(self).hold_next_delivery = False
                self.release_delivery.set()
            status = 204
        elif self.path == self.provider_path:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status = self.provider_status
            if self.provider_path == "/notifications" and status == 200:
                event_id = json.loads(body).get("event_id")
                if event_id:
                    self._accept_delivery(event_id)
        else:
            status = 404

        self.send_response(status)
        self.send_header("Content-Length", "0")
        try:
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # The crash test kills the caller before it can read the response.

    def _accept_delivery(self, event_id):
        key = self.headers.get("Idempotency-Key")
        with self.delivery_lock:
            stats = self.delivery_stats.setdefault(event_id, {"requests": 0, "deliveries": 0})
            stats["requests"] += 1
            if key and key in self.accepted_keys:
                return
            if key:
                self.accepted_keys.add(key)
            stats["deliveries"] += 1
            hold = self.hold_next_delivery
            if hold:
                type(self).hold_next_delivery = False
        if hold:
            self.release_delivery.wait(30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18005)
    parser.add_argument("--endpoint", choices=["/payments", "/notifications"], default="/payments")
    parser.add_argument("--failure-status", type=int, choices=[429, 503], default=503)
    args = parser.parse_args()
    GatewayFixture.provider_path = args.endpoint
    GatewayFixture.failure_status = args.failure_status
    with ThreadingHTTPServer(("127.0.0.1", args.port), GatewayFixture) as server:
        server.serve_forever()
