"""Upload the guard's day files to Nextcloud over WebDAV (issue #5).

Target: <url>/remote.php/dav/files/<user>/<dir>/YYYY-MM-DD.log. WebDAV has no append, so a day file is
uploaded whole (PUT) whenever its local size changed. Runs in a background thread: after every event
(wake()) and at least every `interval_s`; network problems never block or stop the guard.

The app password comes from the environment variable APP_PASSWORD, else from a file with a line
`APP_PASSWORD=...` (default /etc/powermonitor/cloud.env, root-only). Without it the upload is off.
"""

from __future__ import annotations

import base64
import sys
import threading
import urllib.error
import urllib.request
from datetime import date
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

    def _request(self, method: str, url: str, data: bytes | None = None) -> int:
        req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": self.auth})
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code

    def ensure_folder(self) -> None:
        """MKCOL each level of the folder; 405 = exists already."""
        if self.folder_ok:
            return
        parts = [p for p in self.folder.strip("/").split("/") if p]
        for i in range(1, len(parts) + 1):
            status = self._request("MKCOL", dav_url(self.base, self.user, "/".join(parts[:i])))
            if status not in (201, 405):
                raise OSError(f"MKCOL {'/'.join(parts[:i])}: HTTP {status}")
        self.folder_ok = True

    def put(self, name: str, data: bytes) -> None:
        self.ensure_folder()
        status = self._request("PUT", dav_url(self.base, self.user, self.folder, name), data)
        if status not in (200, 201, 204):
            raise OSError(f"PUT {name}: HTTP {status}")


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
    ):
        self.log_dir = Path(log_dir)
        self.client = client
        self.interval_s = interval_s
        self.keep_days = keep_days
        self.today = today
        self.warn = warn
        self.uploaded: dict[str, int] = {}
        self.failing = False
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
            if not self.failing:
                self.warn(f"cloud upload failing (lines stay local until it works): {e}")
            self.failing = True
            return
        if self.failing:
            self.warn("cloud upload works again")
        self.failing = False
        for name in prune_candidates(day_files(self.log_dir), self.uploaded, self.today(), self.keep_days):
            (self.log_dir / name).unlink(missing_ok=True)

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
