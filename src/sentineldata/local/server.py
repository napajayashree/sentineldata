"""Serve the real API handler on localhost, backed by the local platform.

python -m sentineldata.local.server          # then: SENTINEL_API=http://127.0.0.1:8787 streamlit run dashboard/app.py
"""

from __future__ import annotations

import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

from ..handlers import api
from .platform import LocalPlatform
from .scenarios import Lab

PATTERNS = [(r, re.compile("^" + r.replace("{id}", "(?P<id>[^/]+)") + "$")) for r in api.ROUTES]


def make_handler(platform: LocalPlatform):
    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            url = urlsplit(self.path)
            length = min(int(self.headers.get("content-length") or 0), 10_000)
            body = self.rfile.read(length).decode() or "{}"
            for route, pattern in PATTERNS:
                if match := pattern.match(f"{self.command} {url.path}"):
                    path = {k: unquote(v) for k, v in match.groupdict().items()}
                    identity = {"authorizer": {"iam": {"userArn": "arn:aws:iam::123456789012:user/local-engineer"}}}
                    out = platform._as(
                        "Api",
                        api.handler,
                        {
                            "routeKey": route,
                            "pathParameters": path,
                            "queryStringParameters": dict(parse_qsl(url.query)),
                            "body": body,
                            "requestContext": identity,
                        },
                    )
                    platform.run_executions()
                    break
            else:
                out = {"statusCode": 404, "body": '{"error": "no such route"}'}
            self.send_response(out["statusCode"])
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(out["body"].encode())

        do_GET = do_POST = _serve

        def log_message(self, *_):
            pass

    return Handler


def main(port: int = 8787) -> None:
    with LocalPlatform() as platform:
        lab = Lab(platform)
        for batch, damage in zip(lab.batches, [None, "misjoined_amounts", "currency_error", "zone_drift"], strict=True):
            lab.target = batch
            lab.deliver(batch, lab.broken(damage) if damage else None)
        print(
            f"API on http://127.0.0.1:{port} with {len(lab.incidents(status='OPEN'))} open incidents. Ctrl+C stops it."
        )
        HTTPServer(("127.0.0.1", port), make_handler(platform)).serve_forever()


if __name__ == "__main__":
    main()
