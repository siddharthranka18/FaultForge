"""Local HTTP fixture for FaultForge payment and notification smoke tests."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class GatewayFixture(BaseHTTPRequestHandler):
    provider_status = 200
    provider_path = "/payments"
    failure_status = 503

    def do_POST(self):
        if self.path == "/control/fail":
            type(self).provider_status = self.failure_status
            status = 204
        elif self.path == "/control/recover":
            type(self).provider_status = 200
            status = 204
        elif self.path == self.provider_path:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status = self.provider_status
        else:
            status = 404

        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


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
