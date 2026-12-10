#!/usr/bin/env python3
"""Deploy powermonitor to a host over ssh/rsync, with rollback.

Remote layout under the host's `base` (deploy/hosts.toml):

    releases/<id>/     one directory per release; <id> is a hash of the release's content
    releases/<id>/MANIFEST   "sha256  path" per file
    current -> releases/<id>
    previous -> releases/<id>

Planning (which commands to run) is pure and tested in tests/test_deploy.py. Only `main` and
`execute` touch the network. The tool never reboots, powers off or touches network/firewall config;
`check_forbidden` refuses any such command before anything runs.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOSTS_FILE = REPO / "deploy" / "hosts.toml"
UNIT_DIR = "/etc/systemd/system"
FORBIDDEN = ("reboot", "poweroff", "shutdown", "nmcli", "nft", "iptables")
_FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN) + r")\b")
_ALIAS_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_ID_RE = re.compile(r"^[0-9a-f]{12}$")


class DeployError(Exception):
    pass


# --- configuration -------------------------------------------------------------------------


@dataclass(frozen=True)
class Unit:
    name: str
    depends: tuple[str, ...] = ()


@dataclass(frozen=True)
class Host:
    name: str
    base: str
    include: tuple[str, ...]
    units: tuple[Unit, ...] = ()

    def unit_path(self, unit_name: str) -> str:
        return f"deploy/{self.name}/{unit_name}"


def load_hosts(text: str) -> dict[str, Host]:
    """Parse deploy/hosts.toml. Host names must be bare ssh aliases (no addresses)."""
    data = tomllib.loads(text)
    hosts = {}
    for name, cfg in data.get("hosts", {}).items():
        if not _ALIAS_RE.match(name):
            raise DeployError(f"host {name!r} is not a bare ssh alias")
        base = cfg.get("base", "")
        if not base.startswith("/") or base.rstrip("/") in ("", "/home", "/root"):
            raise DeployError(f"host {name}: base must be an absolute project directory, got {base!r}")
        units = tuple(Unit(u["name"], tuple(u.get("depends", ()))) for u in cfg.get("units", ()))
        for u in units:
            if not u.name.endswith(".service") or "/" in u.name:
                raise DeployError(f"host {name}: bad unit name {u.name!r}")
        hosts[name] = Host(name, base.rstrip("/"), tuple(cfg.get("include", ())), units)
    return hosts


# --- release content -------------------------------------------------------------------------


def collect_files(repo: Path, host: Host) -> dict[str, bytes]:
    """Files the host needs: the include globs plus its unit files. Paths are repo-relative."""
    files = {}
    for pattern in host.include:
        matches = sorted(p for p in repo.glob(pattern) if p.is_file())
        if not matches:
            raise DeployError(f"host {host.name}: include {pattern!r} matches no file")
        for p in matches:
            files[p.relative_to(repo).as_posix()] = p.read_bytes()
    for u in host.units:
        p = repo / host.unit_path(u.name)
        if not p.is_file():
            raise DeployError(f"host {host.name}: unit file {p} missing")
        files[host.unit_path(u.name)] = p.read_bytes()
    return files


def make_manifest(files: dict[str, bytes]) -> dict[str, str]:
    return {path: hashlib.sha256(data).hexdigest() for path, data in sorted(files.items())}


def manifest_text(manifest: dict[str, str]) -> str:
    return "".join(f"{sha}  {path}\n" for path, sha in sorted(manifest.items()))


def parse_manifest(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if line.strip():
            sha, path = line.split(None, 1)
            out[path.strip()] = sha
    return out


def release_id(manifest: dict[str, str]) -> str:
    return hashlib.sha256(manifest_text(manifest).encode()).hexdigest()[:12]


# --- remote state ----------------------------------------------------------------------------


@dataclass
class RemoteState:
    current: str | None = None
    previous: str | None = None
    releases: list[str] = field(default_factory=list)
    current_manifest: dict[str, str] = field(default_factory=dict)
    previous_manifest: dict[str, str] = field(default_factory=dict)


def state_query(host: Host) -> str:
    """Read-only shell snippet that prints the remote state in the format parse_state reads."""
    b = shlex.quote(host.base)
    return (
        f"cd {b} 2>/dev/null || exit 0; "
        'echo "current=$(basename "$(readlink current)" 2>/dev/null)"; '
        'echo "previous=$(basename "$(readlink previous)" 2>/dev/null)"; '
        "ls releases 2>/dev/null | sed 's/^/release=/'; "
        "echo '--- current'; cat current/MANIFEST 2>/dev/null; "
        "echo '--- previous'; cat previous/MANIFEST 2>/dev/null; true"
    )


def parse_state(text: str) -> RemoteState:
    st = RemoteState()
    section = None
    for line in text.splitlines():
        if line == "--- current":
            section = "current"
        elif line == "--- previous":
            section = "previous"
        elif section is not None:
            target = st.current_manifest if section == "current" else st.previous_manifest
            target.update(parse_manifest(line))
        elif line.startswith("current="):
            st.current = _valid_id(line[8:])
        elif line.startswith("previous="):
            st.previous = _valid_id(line[9:])
        elif line.startswith("release="):
            rid = _valid_id(line[8:])
            if rid:
                st.releases.append(rid)
    return st


def _valid_id(value: str) -> str | None:
    value = value.strip()
    return value if _ID_RE.match(value) else None


# --- planning --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    where: str  # "local" or "remote"
    cmd: tuple[str, ...] | str  # argv for local, shell string for remote
    why: str

    def text(self) -> str:
        return shlex.join(self.cmd) if self.where == "local" else self.cmd


def _units_in(host: Host, manifest: dict[str, str]) -> set[str]:
    prefix = f"deploy/{host.name}/"
    return {p[len(prefix) :] for p in manifest if p.startswith(prefix) and p.endswith(".service")}


def _changed(old: dict[str, str], new: dict[str, str], patterns) -> bool:
    paths = set(old) | set(new)
    for path in paths:
        if any(fnmatch.fnmatchcase(path, pat) for pat in patterns) and old.get(path) != new.get(path):
            return True
    return False


def unit_steps(host: Host, old: dict[str, str], new: dict[str, str]) -> list[Step]:
    """systemd steps to go from release `old` to `new` (both manifests). Runs after `current` moved."""
    depends = {u.name: u.depends for u in host.units}
    old_units, new_units = _units_in(host, old), _units_in(host, new)
    steps = []
    for name in sorted(old_units - new_units):
        q = shlex.quote(name)
        steps.append(Step("remote", f"sudo systemctl disable --now {q}", f"remove unit {name}"))
        steps.append(Step("remote", f"sudo rm -f {UNIT_DIR}/{q}", f"remove unit file {name}"))
    installed = []
    for name in sorted(new_units):
        path = host.unit_path(name)
        if old.get(path) != new[path]:
            src = shlex.quote(f"{host.base}/current/{path}")
            steps.append(
                Step(
                    "remote", f"sudo install -m 0644 {src} {UNIT_DIR}/{shlex.quote(name)}", f"install {name}"
                )
            )
            installed.append(name)
    if installed or old_units - new_units:
        steps.append(Step("remote", "sudo systemctl daemon-reload", "reload systemd"))
    for name in sorted(new_units - old_units):
        steps.append(Step("remote", f"sudo systemctl enable {shlex.quote(name)}", f"enable {name}"))
    for name in sorted(new_units):
        if name in installed or _changed(old, new, depends.get(name, ())):
            steps.append(Step("remote", f"sudo systemctl restart {shlex.quote(name)}", f"restart {name}"))
    return steps


def _link(host: Host, link: str, rid: str) -> str:
    b = shlex.quote(host.base)
    return f"cd {b} && ln -sfn releases/{rid} {link}.tmp && mv -Tf {link}.tmp {link}"


def plan_deploy(host: Host, manifest: dict[str, str], state: RemoteState, staging: str) -> list[Step]:
    """Commands to make `manifest` the current release. Empty if it already is (idempotent)."""
    rid = release_id(manifest)
    if state.current == rid:
        return []
    rel = f"{host.base}/releases/{rid}"
    steps = [
        Step("remote", f"mkdir -p {shlex.quote(rel)}", "create release directory"),
        Step(
            "local",
            ("rsync", "-a", "--delete", f"{staging.rstrip('/')}/", f"{host.name}:{rel}/"),
            f"copy release {rid}",
        ),
    ]
    if state.current:
        steps.append(Step("remote", _link(host, "previous", state.current), f"previous -> {state.current}"))
    steps.append(Step("remote", _link(host, "current", rid), f"current -> {rid}"))
    steps += unit_steps(host, state.current_manifest, manifest)
    keep = {rid, state.current}
    for old in sorted(set(state.releases) - keep):
        rm = shlex.quote(f"{host.base}/releases/{old}")
        steps.append(Step("remote", f"rm -rf {rm}", f"prune old release {old}"))
    return steps


def plan_rollback(host: Host, state: RemoteState) -> list[Step]:
    """Swap current and previous, and bring the units back to the previous release."""
    if not state.current or not state.previous:
        raise DeployError(f"{host.name}: no previous release to roll back to")
    if state.current == state.previous:
        return []
    steps = [
        Step("remote", _link(host, "previous", state.current), f"previous -> {state.current}"),
        Step("remote", _link(host, "current", state.previous), f"current -> {state.previous}"),
    ]
    return steps + unit_steps(host, state.current_manifest, state.previous_manifest)


def check_forbidden(steps: list[Step]) -> None:
    for s in steps:
        m = _FORBIDDEN_RE.search(s.text())
        if m:
            raise DeployError(f"refusing command containing {m.group(1)!r}: {s.text()}")


# --- execution (network) ---------------------------------------------------------------------


def ssh_argv(host: Host, remote_cmd: str, tty: bool) -> list[str]:
    return ["ssh", *(["-t"] if tty else []), host.name, remote_cmd]


def execute(steps: list[Step], host: Host, dry_run: bool, run=subprocess.run, out=print, tty=False) -> None:
    check_forbidden(steps)
    if not steps:
        out(f"{host.name}: already up to date, nothing to do")
        return
    for s in steps:
        out(f"{'DRY-RUN ' if dry_run else ''}[{s.where}] {s.text()}    # {s.why}")
        if dry_run:
            continue
        argv = list(s.cmd) if s.where == "local" else ssh_argv(host, s.cmd, tty)
        run(argv, check=True)


def read_state(host: Host, run=subprocess.run) -> RemoteState:
    """Read-only; also runs in dry-run mode."""
    res = run(ssh_argv(host, state_query(host), False), check=True, capture_output=True, text=True)
    return parse_state(res.stdout)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["deploy", "rollback"])
    ap.add_argument("--host", required=True)
    ap.add_argument("--dry-run", action="store_true", help="print every action, change nothing")
    a = ap.parse_args(argv)
    hosts = load_hosts(HOSTS_FILE.read_text())
    if a.host not in hosts:
        ap.error(f"unknown host {a.host!r}; known: {', '.join(sorted(hosts))}")
    host = hosts[a.host]
    tty = sys.stdin.isatty()  # lets sudo ask for a password if it needs one
    try:
        state = read_state(host)
        if a.action == "rollback":
            execute(plan_rollback(host, state), host, a.dry_run, tty=tty)
            return 0
        files = collect_files(REPO, host)
        manifest = make_manifest(files)
        with tempfile.TemporaryDirectory(prefix="powermonitor-") as staging:
            for path, data in files.items():
                p = Path(staging, path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            Path(staging, "MANIFEST").write_text(manifest_text(manifest))
            rid = release_id(manifest)
            print(f"{host.name}: release {rid} ({len(files)} files), remote current={state.current}")
            execute(plan_deploy(host, manifest, state, staging), host, a.dry_run, tty=tty)
    except (DeployError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
