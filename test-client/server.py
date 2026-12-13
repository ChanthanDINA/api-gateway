"""Serve the browser test client. Development only.

The page calls the gateway directly, like any frontend. This server adds two
things a static page cannot do:

    GET /config.json       demo credentials from .env, to prefill the forms
    GET /partner-catalog   forwards to the partner API; API keys are meant for
                           server-to-server calls, so Kong has no CORS for them
"""

import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 5173
# Requiring this exact host stops other websites from reading the credentials
# by pointing their own domain name at this machine (DNS rebinding).
HOST = f"localhost:{PORT}"
PARTNER_URL = "http://kong:8000/partner/v1/catalog"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src data:; base-uri 'none'; "
    "connect-src 'self' http://localhost:8000 https://localhost:8443; frame-ancestors 'none'"
)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.headers.get("Host") != HOST:
            self.reply(302, b"", "text/plain", {"Location": f"http://{HOST}/"})
        elif self.path in PAGES:
            name, content_type = PAGES[self.path]
            self.reply(200, (Path(__file__).parent / name).read_bytes(), content_type)
        elif self.path == "/config.json":
            config = {
                "username": os.getenv("DEMO_USERNAME", ""),
                "password": os.getenv("DEMO_PASSWORD", ""),
                "apiKey": os.getenv("PARTNER_API_KEY", ""),
            }
            self.reply(200, json.dumps(config).encode(), "application/json")
        elif self.path == "/partner-catalog":
            self.forward_partner_call()
        else:
            self.reply(404, b"Not found", "text/plain")

    def forward_partner_call(self) -> None:
        request = urllib.request.Request(PARTNER_URL)
        for name in ("apikey", "X-Request-ID"):
            if self.headers.get(name):
                request.add_header(name, self.headers[name])
        try:
            response = urllib.request.urlopen(request, timeout=20)  # noqa: S310 - fixed URL
        except urllib.error.HTTPError as error:
            response = error
        except OSError:
            self.reply(502, b'{"message":"Cannot reach the gateway"}', "application/json")
            return
        with response:
            passed_on = ("X-Request-ID", "RateLimit-Limit", "RateLimit-Remaining", "Retry-After")
            headers = {name: response.headers[name] for name in passed_on if response.headers[name]}
            content_type = response.headers.get("Content-Type", "application/json")
            self.reply(response.status, response.read(), content_type, headers)

    def reply(
        self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        fixed = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "Content-Security-Policy": CSP,
            "X-Content-Type-Options": "nosniff",
        }
        for name, value in (fixed | (headers or {})).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        pass


if __name__ == "__main__":
    # Reachable from the container network; Compose publishes it on localhost only.
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()  # noqa: S104
