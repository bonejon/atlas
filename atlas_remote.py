"""
Using the assistant from your phone.

Two ways in:
  * Tailscale (recommended): a private network between your own devices. Works from
    anywhere, gives a proper https address (needed for the phone's microphone), and
    nothing is exposed to the internet. One-off setup:  tailscale serve --bg 8765
  * Same Wi-Fi: optional, off by default. http only, so typing works but the
    phone's microphone doesn't (browsers only allow it on https).

Security: anything that isn't the Mac itself must present a secret pairing key.
You pair a phone once by scanning a QR code on the Mac (it's then remembered in a
cookie). Resetting the key signs out every paired phone.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
import socket
import subprocess
from pathlib import Path

DATA_DIR = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis"))
KEY_FILE = DATA_DIR / "remote_key"
COOKIE = "atlas_key"
FORWARD_HEADERS = ("X-Forwarded-For", "X-Forwarded-Proto", "X-Forwarded-Host", "Forwarded",
                   "Tailscale-User-Login", "Tailscale-Headers-Info")
TAILSCALE_PATHS = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale",
                   "/opt/homebrew/bin/tailscale"]


# --------------------------------------------------------------------------- #
# Pairing key
# --------------------------------------------------------------------------- #
def get_key() -> str:
    try:
        key = KEY_FILE.read_text().strip()
        if len(key) >= 20:
            return key
    except FileNotFoundError:
        pass
    return reset_key()


def reset_key() -> str:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(24)
    KEY_FILE.write_text(key)
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass
    return key


def key_ok(candidate: str | None) -> bool:
    return bool(candidate) and hmac.compare_digest(str(candidate), get_key())


# --------------------------------------------------------------------------- #
# Who's asking?
# --------------------------------------------------------------------------- #
def is_local(client_ip: str, headers) -> bool:
    """True only for the Mac itself talking to itself directly (not via a proxy such as
    `tailscale serve`, which also connects from 127.0.0.1)."""
    loopback = client_ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
    host = (headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
    proxied = any(headers.get(h) for h in FORWARD_HEADERS)
    return loopback and host in ("127.0.0.1", "localhost", "::1") and not proxied


def cookie_key(headers) -> str | None:
    for part in (headers.get("Cookie") or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value
    return None


def is_https(headers) -> bool:
    host = (headers.get("Host") or "").lower()
    return headers.get("X-Forwarded-Proto", "").lower() == "https" or host.split(":")[0].endswith(".ts.net")


# --------------------------------------------------------------------------- #
# Addresses
# --------------------------------------------------------------------------- #
def lan_ip() -> str | None:
    """This Mac's address on the local network (no traffic is actually sent)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 9))
        ip = s.getsockname()[0]
        s.close()
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


def _tailscale_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return next((p for p in TAILSCALE_PATHS if Path(p).exists()), None)


def tailscale_status(port: int) -> dict:
    """Is Tailscale installed and running, and is it already sharing our port?"""
    cli = _tailscale_cli()
    if not cli:
        return {"installed": False}
    out = {"installed": True, "running": False, "url": None, "serving": False}
    try:
        st = json.loads(subprocess.run([cli, "status", "--json"], capture_output=True, text=True,
                                       timeout=8).stdout or "{}")
        out["running"] = st.get("BackendState") == "Running"
        dns = (st.get("Self") or {}).get("DNSName", "").rstrip(".")
        if dns:
            out["url"] = f"https://{dns}"
        serve = subprocess.run([cli, "serve", "status", "--json"], capture_output=True, text=True,
                               timeout=8).stdout or ""
        out["serving"] = f"127.0.0.1:{port}" in serve or f"localhost:{port}" in serve
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        pass
    return out


def tailscale_serve(port: int) -> str:
    """Share our port privately over Tailscale with https (runs until turned off)."""
    cli = _tailscale_cli()
    if not cli:
        return "Tailscale isn't installed. Get it from tailscale.com/download (Mac and phone)."
    try:
        r = subprocess.run([cli, "serve", "--bg", str(port)], capture_output=True, text=True, timeout=25)
        return (r.stdout + "\n" + r.stderr).strip() or "Done."
    except subprocess.TimeoutExpired as e:
        partial = ((e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""))
        return (partial + "\nTailscale is waiting for you to finish a step in your browser. "
                "Open the link above, then try again.").strip()
    except OSError as e:
        return f"Couldn't run Tailscale: {e}"


def qr_svg(text: str) -> str | None:
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    return img.to_string(encoding="unicode")
