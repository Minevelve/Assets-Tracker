#!/usr/bin/env python3
"""
Rare Silicon: PO mail relay (sends the PO request through YOUR OWN mail server).

A web page cannot talk to a mail server directly, so this small program sits in between:
the Assets page calls it over HTTPS, and it sends the mail through your SMTP server.
It uses only Python's standard library (Python 3.8+). No packages to install.

SETUP
1. Edit the settings below (or set them as environment variables).
2. Test your SMTP settings:     python po_mail_server.py --test
   (sends a test mail to PO_TO; fix the settings until it arrives)
3. Start the relay:             python po_mail_server.py
4. In rare-silicon-sheets-v3.html set:
       MAIL_MODE    = "smtp"
       MAIL_API_URL = "https://your-server:8787/send-po"
       MAIL_API_KEY = the same API_KEY you set here

IMPORTANT
- The Assets page is served over HTTPS (GitHub Pages), so the relay URL must also be HTTPS
  or the browser will block it. Either put it behind your web server / reverse proxy that
  already has a certificate, or set CERT_FILE and KEY_FILE below to let this program serve HTTPS.
- The relay always sends to PO_TO only. A caller cannot choose another recipient.
"""
import hmac
import json
import os
import re
import smtplib
import ssl
import sys
import time
from collections import deque
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ------------------------------ SETTINGS ------------------------------
SMTP_HOST = os.getenv("SMTP_HOST", "mail.yourserver.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_SECURITY = os.getenv("SMTP_SECURITY", "starttls")    # "starttls" (587) | "ssl" (465) | "none" (25)
SMTP_USER = os.getenv("SMTP_USER", "")                    # leave empty if your server needs no login
SMTP_PASS = os.getenv("SMTP_PASS", "")
VERIFY_TLS = os.getenv("SMTP_VERIFY_TLS", "1") == "1"     # set to 0 only for a self-signed certificate
FROM_ADDR = os.getenv("FROM_ADDR", "assets@thehouseofrare.com")
PO_TO = os.getenv("PO_TO", "nakul@thehouseofrare.com")    # who receives the PO request
PO_CC = os.getenv("PO_CC", "")                            # optional
API_KEY = os.getenv("API_KEY", "CHANGE-ME")               # long random secret, same as MAIL_API_KEY in the page
ALLOWED_ORIGIN = os.getenv("ALLOWED_ORIGIN", "*")         # e.g. "https://yourname.github.io"
PORT = int(os.getenv("PORT", "8787"))
CERT_FILE = os.getenv("CERT_FILE", "")                    # optional: serve HTTPS directly
KEY_FILE = os.getenv("KEY_FILE", "")
MAX_PER_HOUR = 60
# ----------------------------------------------------------------------

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
sent_times = deque()


def send_mail(subject, text, reply_to=""):
    msg = EmailMessage()
    msg["From"] = FROM_ADDR
    msg["To"] = PO_TO
    if PO_CC:
        msg["Cc"] = PO_CC
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=FROM_ADDR.split("@")[-1])
    if reply_to and EMAIL_RE.match(reply_to):
        msg["Reply-To"] = reply_to
    msg.set_content(text)

    ctx = ssl.create_default_context()
    if not VERIFY_TLS:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    if SMTP_SECURITY == "ssl":
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20, context=ctx)
    else:
        server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)
    with server:
        server.ehlo()
        if SMTP_SECURITY == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
        if SMTP_USER:
            server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


class Handler(BaseHTTPRequestHandler):
    server_version = "POMail/1.0"

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Api-Key")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Vary", "Origin")

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path.rstrip("/") == "/health":
            return self._json(200, {"ok": True})
        self._json(404, {"ok": False, "error": "Not found"})

    def do_POST(self):
        if self.path.rstrip("/") != "/send-po":
            return self._json(404, {"ok": False, "error": "Not found"})
        if not hmac.compare_digest(self.headers.get("X-Api-Key", ""), API_KEY):
            return self._json(401, {"ok": False, "error": "Bad API key"})

        now = time.time()
        while sent_times and now - sent_times[0] > 3600:
            sent_times.popleft()
        if len(sent_times) >= MAX_PER_HOUR:
            return self._json(429, {"ok": False, "error": "Too many mails, try again later"})

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 20000:
                raise ValueError("Bad request size")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            subject = re.sub(r"[\r\n]+", " ", str(data.get("subject", "")))[:200].strip()
            text = str(data.get("text", ""))[:5000]
            if not subject or not text:
                raise ValueError("subject and text are required")
        except Exception as e:
            return self._json(400, {"ok": False, "error": str(e)})

        try:
            send_mail(subject, text, str(data.get("raisedBy", "")))
        except Exception as e:
            print("SMTP error:", e, file=sys.stderr)
            return self._json(502, {"ok": False, "error": "Mail server error: " + str(e)})

        sent_times.append(now)
        print(time.strftime("%Y-%m-%d %H:%M:%S"), "sent:", subject)
        self._json(200, {"ok": True})

    def log_message(self, *args):
        pass


def main():
    if "--test" in sys.argv:
        send_mail("Rare Silicon test mail", "This is a test of the PO mail relay.\nIf you can read this, SMTP works.")
        print("Test mail sent to", PO_TO)
        return
    if API_KEY == "CHANGE-ME":
        sys.exit("Set API_KEY to a long random secret before starting.")
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    scheme = "http"
    if CERT_FILE and KEY_FILE:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CERT_FILE, KEY_FILE)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    print(f"PO mail relay running on {scheme}://0.0.0.0:{PORT}/send-po  (mails go to {PO_TO})")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
