"""A tiny receiver (stdlib only) that verifies Falcore webhooks.   SECRET=whsec_... python examples/webhook_receiver.py"""

import os
from http.server import BaseHTTPRequestHandler, HTTPServer

from falcore import WebhookVerificationError, verify_webhook

SECRET = os.environ["SECRET"]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        try:
            event = verify_webhook(body, self.headers.get("Falcore-Signature", ""), SECRET)
        except WebhookVerificationError as exc:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(str(exc).encode())
            return
        print("event", event.get("type"))
        self.send_response(200)
        self.end_headers()


HTTPServer(("", 8080), Handler).serve_forever()
