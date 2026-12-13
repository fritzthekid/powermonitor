"""Upload the guard's day files to Nextcloud over WebDAV (issue #5).

Target: <url>/remote.php/dav/files/<user>/<dir>/YYYY-MM-DD.log. WebDAV has no append, so a day file is
uploaded whole (PUT) whenever its local size changed. Runs in a background thread: after every event
(wake()) and at least every `interval_s`; network problems never block or stop the guard.

The app password comes from the environment variable APP_PASSWORD, else from a file with a line
`APP_PASSWORD=...` (default /etc/powermonitor/cloud.env, root-only). Without it the upload is off.
"""

from __future__ import annotations

import base64
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from powermonitor.logstore import day_files, prune_candidates


def read_password(env: dict, path: Path) -> str | None:
    if env.get("APP_PASSWORD"):
        return env["APP_PASSWORD"]
    try:
        text = Path(path).read_text()
    except OSError:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "APP_PASSWORD" and value.strip():
            return value.strip().strip("'\"")
    # also accepted: what Nextcloud shows for a new app password, login name and password on two lines
    if lines and "=" not in lines[-1]:
        return lines[-1]
    return None


def dav_url(base: str, user: str, folder: str, name: str = "") -> str:
    path = "/".join(quote(p) for p in (user, *folder.strip("/").split("/"), name) if p)
    return f"{base.rstrip('/')}/remote.php/dav/files/{path}"


class UploadError(OSError):
    """An HTTP answer other than success, with Nextcloud's message (Sabre XML <s:message>) if there is one."""

    def __init__(self, what: str, status: int, message: str = ""):
        self.status = status
        self.message = message
        text = f"{what}: HTTP {status}"
        if status == 423:
            text += " locked by Nextcloud"
        if message:
            text += f": {message}"
        super().__init__(text)


def dav_message(body: bytes) -> str:
    """The <s:message> of a Sabre/Nextcloud error answer, else ''."""
    m = re.search(rb"<s:message>(.*?)</s:message>", body or b"", re.S)
    return m.group(1).decode("utf-8", errors="replace").strip()[:200] if m else ""


def classify(e: BaseException) -> str:
    """Short error code for STATUS and for telling a changed error from the same one."""
    if isinstance(e, UploadError):
        return f"http_{e.status}"
    reason = e.reason if isinstance(e, urllib.error.URLError) else e
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, TimeoutError):
        return "timeout"
    if isinstance(reason, ConnectionRefusedError):
        return "refused"
    if isinstance(reason, OSError) and isinstance(e, urllib.error.URLError):
        return "network"
    return "error"


class DavClient:
    def __init__(
        self,
        base: str,
        user: str,
        folder: str,
        password: str,
        timeout: float = 20.0,
        opener=urllib.request.urlopen,
    ):
        self.base, self.user, self.folder = base, user, folder
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.timeout = timeout
        self.opener = opener
        self.folder_ok = False

    def _request(self, method: str, url: str, data: bytes | None = None) -> tuple[int, str]:
        """(status, Nextcloud's message for errors)."""
        req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": self.auth})
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                return resp.status, ""
        except urllib.error.HTTPError as e:
            try:
                body = e.read(4096)
            except Exception:  # no body
                body = b""
            return e.code, dav_message(body)

    def ensure_folder(self) -> None:
        """MKCOL each level of the folder; 405 = exists already."""
        if self.folder_ok:
            return
        parts = [p for p in self.folder.strip("/").split("/") if p]
        for i in range(1, len(parts) + 1):
            status, msg = self._request("MKCOL", dav_url(self.base, self.user, "/".join(parts[:i])))
            if status not in (201, 405):
                raise UploadError(f"MKCOL {'/'.join(parts[:i])}", status, msg)
        self.folder_ok = True

    def put(self, name: str, data: bytes) -> None:
        self.ensure_folder()
        status, msg = self._request("PUT", dav_url(self.base, self.user, self.folder, name), data)
        if status not in (200, 201, 204):
            raise UploadError(f"PUT {name}", status, msg)


def pending(files: dict[str, int], uploaded: dict[str, int]) -> list[str]:
    """Day files whose local size differs from what was last uploaded (oldest first)."""
    return sorted(name for name, size in files.items() if uploaded.get(name) != size)


class Uploader:
    """One pass: upload pending day files, then delete old uploaded ones. `start()` runs it in a thread.

    Passes never overlap (issue #6 AC4): two concurrent PUTs of the same file make Nextcloud answer 423 to the
    second. `close()` stops the thread first and only then makes the last pass.
    """

    def __init__(
        self,
        log_dir: Path,
        client: DavClient,
        interval_s: float = 300.0,
        keep_days: int = 7,
        today=date.today,
        warn=lambda msg: print(msg, file=sys.stderr, flush=True),
        reminder_s: float = 3600.0,
        wall=datetime.now,
        mono=time.monotonic,
    ):
        self.log_dir = Path(log_dir)
        self.client = client
        self.interval_s = interval_s
        self.keep_days = keep_days
        self.today = today
        self.warn = warn
        self.uploaded: dict[str, int] = {}
        self.failing = False
        self.reminder_s = reminder_s
        self.wall = wall
        self.mono = mono
        self.error_code = ""
        self.last_warn = 0.0
        # (upload, since, error) replaced as a whole, so STATUS in the main thread never sees half an update
        self.state: tuple[str, datetime | None, str] = ("pending", None, "")
        self.event = threading.Event()
        self.stop = False
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def wake(self) -> None:
        self.event.set()

    def once(self) -> None:
        with self.lock:
            self._once()

    def _once(self) -> None:
        files = day_files(self.log_dir)
        try:
            for name in pending(files, self.uploaded):
                data = (self.log_dir / name).read_bytes()
                self.client.put(name, data)
                self.uploaded[name] = len(data)
        except (OSError, urllib.error.URLError) as e:
            self._failed(e)
            return
        if self.failing:
            since = self.state[1]
            took = f" after {fmt_duration(self.wall() - since)}" if since else ""
            self.warn(f"cloud upload works again{took}")
        self.failing = False
        self.error_code = ""
        self.state = ("ok", None, "")
        for name in prune_candidates(day_files(self.log_dir), self.uploaded, self.today(), self.keep_days):
            (self.log_dir / name).unlink(missing_ok=True)

    def _failed(self, e: BaseException) -> None:
        """Journal: the first error, every change of error, and a reminder every reminder_s (issue #6 AC2)."""
        code, now = classify(e), self.mono()
        if not self.failing:
            self.warn(f"cloud upload failing (lines stay local until it works): {e}")
            self.state = ("failing", self.wall(), code)
        elif code != self.error_code:
            self.warn(f"cloud upload still failing since {fmt_since(self.state[1])}, now: {e}")
            self.state = ("failing", self.state[1], code)
        elif now - self.last_warn >= self.reminder_s:
            self.warn(f"cloud upload still failing since {fmt_since(self.state[1])}: {e}")
        else:
            return
        self.failing = True
        self.error_code = code
        self.last_warn = now

    def status_kv(self) -> dict:
        """Upload state for the STATUS line: upload=pending|ok|failing (+ upload_since, upload_error)."""
        upload, since, error = self.state
        kv = {"upload": upload}
        if upload == "failing":
            kv["upload_since"] = since
            kv["upload_error"] = error
        return kv

    def run_forever(self) -> None:
        while not self.stop:
            self.once()
            self.event.wait(self.interval_s)
            self.event.clear()

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run_forever, name="cloud-upload", daemon=True)
        self.thread.start()

    def close(self, join_timeout: float = 45.0) -> None:
        """Stop the thread (waits for a pass in progress), then make the last pass alone.
        If the thread is still busy after join_timeout (hung network), skip the last pass."""
        self.stop = True
        self.event.set()
        if self.thread is not None:
            self.thread.join(join_timeout)
            if self.thread.is_alive():
                self.warn("cloud upload: last pass skipped, an upload is still running")
                return
        self.once()


def fmt_since(t: datetime | None) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else "?"


def fmt_duration(d) -> str:
    s = int(d.total_seconds())
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"
