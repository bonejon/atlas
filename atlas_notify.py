"""
Notifications: tell you something happened when you aren't looking at Atlas.

Two routes:
  * the Mac: a normal macOS notification (plus a count on the Dock icon) when the Atlas
    window is minimised, hidden or behind other windows;
  * phones (iPhone and Android): Web Push. When Atlas is in the background on a phone its
    page is asleep, so the Mac sends the alert through Apple's / Google's push service and
    the phone shows it even with the app closed. Phones need the secure Tailscale address
    (https://…ts.net); an iPhone also needs Atlas added to its home screen (iOS 16.4+).

What's notified (each can be switched off in Settings → Notifications):
  replies    – an answer to something you typed, finished while you were away
  agents     – background work finished or failed
  reminders  – reminders and timers
  downloads  – a model download finished or failed

Settings live with the other settings (~/.jarvis/settings.json, key "notify").
Push keys and phone subscriptions: ~/.jarvis/push.json (private, mode 0600).
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import atlas_audio

KINDS = ("replies", "agents", "reminders", "downloads")
DEFAULTS = {"on": True, "sound": True, "phones": True, **{k: True for k in KINDS}}
PUSH_FILE = Path(os.environ.get("JARVIS_HOME", Path.home() / ".jarvis")) / "push.json"
CONTACT = "mailto:atlas-assistant@users.noreply.github.com"   # push services require a contact (Apple
# rejects "localhost" ones); nobody is ever emailed
PHONE_SEEN_SECS = 75                 # a visible phone checks in every 30s; after this it counts as away


def settings() -> dict:
    saved = atlas_audio.load_settings().get("notify") or {}
    return {k: bool(saved.get(k, v)) for k, v in DEFAULTS.items()}


def save_settings(**changes) -> dict:
    s = settings()
    s.update({k: bool(v) for k, v in changes.items() if k in DEFAULTS})
    atlas_audio.save_settings(notify=s)
    return s


def push_available() -> bool:
    try:
        import pywebpush  # noqa: F401
        import py_vapid   # noqa: F401
        return True
    except ImportError:
        return False


def _short(text: str, n: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


# --------------------------------------------------------------------------- #
# The Mac
# --------------------------------------------------------------------------- #
class MacNotifier:
    """Posts macOS notifications. Tries, in order:
    1. UserNotifications (the modern API; needs Atlas.app and pyobjc-framework-UserNotifications),
    2. NSUserNotificationCenter (older API, still works for apps with a bundle id),
    3. AppleScript `display notification` (always works; shown under Script Editor's name).
    Clicking a notification from 1 or 2 brings the Atlas window forward."""

    def __init__(self, on_click=None):
        self.on_click = on_click or (lambda: None)
        self.method = "none"
        self.allowed = None          # None = unknown / not asked yet
        self.error = ""
        self._center = None
        self._delegate = None
        if sys.platform == "darwin":
            try:
                self._setup()
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                self.method = "applescript"

    # -- set-up ----------------------------------------------------------------
    def _setup(self):
        from Foundation import NSBundle
        bundle_id = NSBundle.mainBundle().bundleIdentifier()
        if bundle_id:
            if self._setup_un():
                return
            if self._setup_ns():
                return
        self.method = "applescript"

    def _setup_un(self) -> bool:
        try:
            import objc
            import UserNotifications as UN
        except ImportError:
            return False
        try:
            center = UN.UNUserNotificationCenter.currentNotificationCenter()
        except Exception:  # noqa: BLE001  (raises outside a proper app bundle)
            return False
        if center is None:
            return False
        from Foundation import NSObject
        owner = self
        try:
            protocols = [objc.protocolNamed("UNUserNotificationCenterDelegate")]
        except Exception:  # noqa: BLE001
            protocols = []

        class AtlasUNDelegate(NSObject, protocols=protocols):
            def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, c, n, done):
                done(UN.UNNotificationPresentationOptionBanner | UN.UNNotificationPresentationOptionSound)

            def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, c, r, done):
                owner.on_click()
                done()

        self._delegate = AtlasUNDelegate.alloc().init()
        center.setDelegate_(self._delegate)

        def answered(granted, error):
            self.allowed = bool(granted)
            if error is not None:
                self.error = str(error.localizedDescription())
            if not granted and self.method == "usernotifications":
                # not allowed (or Atlas.app isn't signed in a way macOS accepts): use the older route
                if not self._setup_ns():
                    self.method = "applescript"

        self._center, self._UN, self.method = center, UN, "usernotifications"
        opts = UN.UNAuthorizationOptionAlert | UN.UNAuthorizationOptionSound | UN.UNAuthorizationOptionBadge
        center.requestAuthorizationWithOptions_completionHandler_(opts, answered)
        return True

    def _setup_ns(self) -> bool:
        try:
            import Foundation as F
            center = F.NSUserNotificationCenter.defaultUserNotificationCenter()
        except Exception:  # noqa: BLE001
            return False
        if center is None:
            return False
        owner = self

        class AtlasNSDelegate(F.NSObject):
            def userNotificationCenter_shouldPresentNotification_(self, c, n):
                return True

            def userNotificationCenter_didActivateNotification_(self, c, n):
                owner.on_click()

        self._delegate = AtlasNSDelegate.alloc().init()
        center.setDelegate_(self._delegate)
        self._center, self._F, self.method, self.allowed = center, F, "nsusernotification", True
        return True

    # -- posting -------------------------------------------------------------------
    def post(self, title: str, body: str, subtitle: str = "", sound: bool = True):
        if sys.platform != "darwin":
            print(f"(notification) {title}: {subtitle} {body}")
            return
        try:
            if self.method == "usernotifications":
                UN = self._UN
                c = UN.UNMutableNotificationContent.alloc().init()
                c.setTitle_(title)
                if subtitle:
                    c.setSubtitle_(subtitle)
                c.setBody_(body)
                if sound:
                    c.setSound_(UN.UNNotificationSound.defaultSound())
                req = UN.UNNotificationRequest.requestWithIdentifier_content_trigger_(
                    f"atlas-{time.time_ns()}", c, None)
                self._center.addNotificationRequest_withCompletionHandler_(req, None)
                return
            if self.method == "nsusernotification":
                F = self._F
                n = F.NSUserNotification.alloc().init()
                n.setTitle_(title)
                if subtitle:
                    n.setSubtitle_(subtitle)
                n.setInformativeText_(body)
                if sound:
                    n.setSoundName_("NSUserNotificationDefaultSoundName")
                _main(lambda: self._center.deliverNotification_(n))
                return
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
        self._applescript(title, body, subtitle, sound)

    @staticmethod
    def _applescript(title, body, subtitle, sound):
        q = lambda s: '"' + (s or "").replace("\\", "\\\\").replace('"', '\\"') + '"'  # noqa: E731
        script = f"display notification {q(body)} with title {q(title)}"
        if subtitle:
            script += f" subtitle {q(subtitle)}"
        if sound:
            script += ' sound name "Glass"'
        try:
            subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def status(self) -> dict:
        names = {"usernotifications": "macOS notifications", "nsusernotification": "macOS notifications",
                 "applescript": "macOS notifications (shown as Script Editor)", "none": "not available"}
        return {"method": self.method, "label": names.get(self.method, self.method),
                "allowed": self.allowed, "error": self.error}


def _main(fn):
    """Run on the main (UI) thread when we're inside the app; directly otherwise."""
    try:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(fn)
    except Exception:  # noqa: BLE001
        fn()


def set_dock_badge(count: int):
    if sys.platform != "darwin":
        return
    def go():
        from AppKit import NSApplication
        NSApplication.sharedApplication().dockTile().setBadgeLabel_(str(count) if count else "")
    try:
        _main(go)
    except Exception:  # noqa: BLE001
        pass


def mac_window_in_front():
    """True/False from macOS itself; None if we can't tell (then the page's own report is used)."""
    if sys.platform != "darwin":
        return None
    try:
        from AppKit import NSApplication
        app = NSApplication.sharedApplication()
        if not app.isActive() or app.isHidden():
            return False
        w = app.keyWindow() or app.mainWindow()
        return bool(w is not None and w.isVisible() and not w.isMiniaturized())
    except Exception:  # noqa: BLE001
        return None


def bring_window_forward():
    if sys.platform != "darwin":
        return
    def go():
        from AppKit import NSApplication
        app = NSApplication.sharedApplication()
        app.unhide_(None)
        app.activateIgnoringOtherApps_(True)
        for w in app.windows():
            if w.isMiniaturized():
                w.deminiaturize_(None)
            w.makeKeyAndOrderFront_(None)
    try:
        _main(go)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# Phones: Web Push
# --------------------------------------------------------------------------- #
class Push:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = self._load()

    def _load(self) -> dict:
        try:
            return json.loads(PUSH_FILE.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self):
        PUSH_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = PUSH_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(PUSH_FILE)

    def public_key(self) -> str:
        """The key a phone needs to subscribe (made once, kept in push.json)."""
        if not push_available():
            return ""
        with self.lock:
            if not self.data.get("vapid_private"):
                from cryptography.hazmat.primitives import serialization
                from py_vapid import Vapid01
                v = Vapid01()
                v.generate_keys()
                self.data["vapid_private"] = v.private_pem().decode()
                raw = v.public_key.public_bytes(serialization.Encoding.X962,
                                                serialization.PublicFormat.UncompressedPoint)
                self.data["vapid_public"] = base64.urlsafe_b64encode(raw).decode().rstrip("=")
                self._save()
            return self.data["vapid_public"]

    def subs(self) -> list:
        return list(self.data.get("subs", []))

    def subscribe(self, sub: dict, name: str, client: str) -> dict:
        endpoint = (sub or {}).get("endpoint", "")
        if not endpoint.startswith("https://") or not (sub.get("keys") or {}).get("p256dh"):
            raise ValueError("That isn't a valid push subscription.")
        with self.lock:
            subs = [s for s in self.data.get("subs", []) if s["sub"]["endpoint"] != endpoint]
            entry = {"sub": {"endpoint": endpoint, "keys": sub["keys"]}, "name": name[:40] or "Phone",
                     "added": time.time(), "client": client, "seen": time.time(), "visible": True}
            subs.append(entry)
            self.data["subs"] = subs
            self._save()
        return entry

    def unsubscribe(self, endpoint: str):
        with self.lock:
            self.data["subs"] = [s for s in self.data.get("subs", []) if s["sub"]["endpoint"] != endpoint]
            self._save()

    def forget_all(self):
        with self.lock:
            self.data["subs"] = []
            self._save()

    def seen(self, endpoint: str, visible: bool, client: str):
        """A phone says whether Atlas is on its screen (no file write: this is frequent)."""
        with self.lock:
            for s in self.data.get("subs", []):
                if s["sub"]["endpoint"] == endpoint:
                    s.update(seen=time.time(), visible=bool(visible), client=client or s.get("client", ""))

    @staticmethod
    def looking(s: dict) -> bool:
        return bool(s.get("visible")) and time.time() - s.get("seen", 0) < PHONE_SEEN_SECS

    def send(self, title: str, body: str, tag: str = "", only_client: str = "", force: bool = False) -> int:
        """Push to every subscribed phone that isn't showing Atlas right now (or just the one
        that asked, for replies). Returns how many were sent; runs the network part in the background."""
        if not push_available() or not self.data.get("vapid_private"):
            return 0
        targets = [s for s in self.subs()
                   if (force or not self.looking(s)) and (not only_client or s.get("client") == only_client)]
        if targets:
            payload = json.dumps({"title": title, "body": body, "tag": tag or "atlas"})
            threading.Thread(target=self._deliver, args=(targets, payload), daemon=True).start()
        return len(targets)

    def _deliver(self, targets: list, payload: str):
        from pywebpush import WebPushException, webpush
        from py_vapid import Vapid02   # the current standard ("vapid t=…, k=…"), which Apple requires
        vapid = Vapid02.from_pem(self.data["vapid_private"].encode())
        dead = []
        for s in targets:
            try:
                webpush(s["sub"], payload, vapid_private_key=vapid, ttl=3600,
                        vapid_claims={"sub": CONTACT}, timeout=15)
            except WebPushException as e:
                code = getattr(getattr(e, "response", None), "status_code", 0)
                if code in (404, 410):          # the phone turned notifications off / removed the app
                    dead.append(s["sub"]["endpoint"])
                else:
                    print(f"(push to {s.get('name')} failed: {e})")
            except Exception as e:  # noqa: BLE001
                print(f"(push to {s.get('name')} failed: {e})")
        for ep in dead:
            self.unsubscribe(ep)


# --------------------------------------------------------------------------- #
# The part the app talks to
# --------------------------------------------------------------------------- #
class Notifications:
    def __init__(self):
        self.mac = MacNotifier(on_click=bring_window_forward)
        self.push = Push()
        self.page_in_front = True      # what the Mac window's page last told us
        self.unseen = 0

    # -- where you are ----------------------------------------------------------------
    def mac_in_front(self) -> bool:
        native = mac_window_in_front()
        return self.page_in_front if native is None else native

    def page_focus(self, visible: bool):
        self.page_in_front = bool(visible)
        if visible and self.unseen:
            self.unseen = 0
            set_dock_badge(0)

    # -- telling you -------------------------------------------------------------------
    def notify(self, kind: str, title: str, body: str = "", subtitle: str = "",
               origin: str = "", mac: bool = True, phones: bool = True) -> dict:
        """kind: one of KINDS. origin: the page that asked (replies go back to that one only).
        mac=False: don't show on the Mac (e.g. the question came from a phone)."""
        s = settings()
        out = {"mac": False, "phones": 0}
        if not s["on"] or not s.get(kind, True):
            return out
        body = _short(body)
        away = not self.mac_in_front()
        if mac and away:
            self.mac.post(title, body, subtitle, s["sound"])
            self.unseen += 1
            set_dock_badge(self.unseen)
            out["mac"] = True
        # phones: replies only to the phone that asked; everything else only if you aren't at the Mac
        if s["phones"] and phones and (origin or away):
            # the phone already shows the app's name, so the heading is the more useful title
            out["phones"] = self.push.send(subtitle or title, body, tag=kind,
                                           only_client=origin if kind == "replies" else "")
        return out

    def test(self, where: str = "mac", endpoint: str = "") -> dict:
        s = settings()
        if where == "mac":
            self.mac.post("Atlas", "Notifications are working. You'll see these when the Atlas window "
                          "is minimised, hidden or behind other windows.", "Test", s["sound"])
            return {"ok": True}
        subs = [x for x in self.push.subs() if not endpoint or x["sub"]["endpoint"] == endpoint]
        if not subs:
            return {"ok": False, "error": "No phone has turned notifications on yet."}
        payload = json.dumps({"title": "Atlas", "body": "Notifications are working on this phone.", "tag": "test"})
        threading.Thread(target=self.push._deliver, args=(subs, payload), daemon=True).start()
        return {"ok": True, "sent": len(subs)}

    def status(self, local: bool) -> dict:
        info = {"settings": settings(), "push": push_available(),
                "phones": [{"name": s["name"], "added": s["added"], "endpoint": s["sub"]["endpoint"]}
                           for s in self.push.subs()]}
        if push_available():
            info["public_key"] = self.push.public_key()
        if local:
            info["mac"] = self.mac.status()
        return info


def open_mac_settings():
    """Open System Settings → Notifications."""
    if sys.platform == "darwin":
        subprocess.Popen(["open", "x-apple.systempreferences:com.apple.Notifications-Settings.extension"])
