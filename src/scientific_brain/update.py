"""Self-update at the start of a sleep, on by default (off: [update] auto = false or SB_NO_UPDATE=1, true or yes): the CLI (git install, newest release tag) and the Claude Code plugin; never raises."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata

from . import __version__
from .vault import Vault

REPO = "scientific-brain"  # distribution, marketplace and plugin name


def _run(args: list[str], timeout: int):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def _direct_url() -> dict | None:
    """direct_url.json of the installed distribution; None if absent (e.g. a plain index install)."""
    try:
        raw = metadata.distribution(REPO).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    return json.loads(raw) if raw else None


TAG = re.compile(r"refs/tags/v(\d+)\.(\d+)\.(\d+)(?:\^\{\})?\Z")  # release tags vX.Y.Z; ^{} marks an annotated tag's target


OWN = re.compile(r"refs/tags/v\d+\.\d+\.\d+\Z")  # how sb pins its own installs; any other pin is the user's and stays


def _installed() -> tuple[int, ...] | None:
    """Installed version as a tuple; None if unknown."""
    try:
        raw = metadata.version(REPO)
    except metadata.PackageNotFoundError:
        raw = __version__
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", raw)
    return tuple(map(int, m.groups())) if m else None


def _latest(ls_remote: str) -> tuple[int, ...] | None:
    """Highest vX.Y.Z tag in `git ls-remote --tags` output; None if there is none."""
    found = [tuple(map(int, m.groups())) for ln in ls_remote.splitlines()
             if len(f := ln.split()) == 2 and (m := TAG.match(f[1]))]
    return max(found, default=None)


def _cli(note: list[str]):
    info = _direct_url()
    if not info or info.get("dir_info", {}).get("editable") or "vcs_info" not in info:
        return  # developer install or not from git: nothing to do
    url, pinned = info["url"], info["vcs_info"].get("requested_revision")
    try:
        r = _run(["git", "ls-remote", "--tags", url], 20)
    except subprocess.TimeoutExpired:
        note.append("sb update check timed out (the sleep goes on)")
        return
    if r.returncode:
        note.append("sb update check failed: remote not reachable (the sleep goes on)")
        return
    latest, have = _latest(r.stdout), _installed()
    if latest is None:
        note.append("sb not updated: no release tag vX.Y.Z found on the remote")
        return
    if have is None or latest <= have:
        return
    tag = "v" + ".".join(map(str, latest))
    spec = f"git+{url}@refs/tags/{tag}"
    if pinned and not OWN.match(pinned):
        note.append(f"sb is pinned to {pinned}; release {tag} is available: pipx install --force {spec} (follows the releases from then on)")
        return
    if not (shutil.which("pipx") and "pipx" in sys.prefix and "venvs" in sys.prefix):
        note.append(f"sb release {tag} is available; update with 'pipx install --force {spec}' "
                    f"or 'pip install --upgrade --force-reinstall {spec}'")
        return
    try:
        r = _run(["pipx", "install", "--force", spec], 180)
    except subprocess.TimeoutExpired:
        note.append("sb update timed out (the sleep goes on)")
        return
    note.append(f"sb updated to {tag}" if r.returncode == 0
                else f"sb update failed: pipx install exited {r.returncode} (the sleep goes on)")


def _changed(out: str) -> bool:
    """Whether the --json result of `claude plugin update` reports a new version; unclear counts as no."""
    lines = out.strip().splitlines()
    d = None
    for text in (out, lines[-1] if lines else ""):  # the whole output (indented JSON), else the last line
        try:
            d = json.loads(text)
            break
        except ValueError:
            continue
    if not isinstance(d, dict):
        return False
    if d.get("success") is False or d.get("error"):
        return False
    old, new = d.get("oldVersion"), d.get("newVersion")
    if old and new:
        return old != new
    return d.get("updated") is True or d.get("status") == "updated"


def _plugin(note: list[str]):
    if not shutil.which("claude"):
        return
    try:
        _run(["claude", "plugin", "marketplace", "update", REPO], 60)
        r = _run(["claude", "plugin", "update", f"{REPO}@{REPO}", "--json"], 60)
    except subprocess.TimeoutExpired:
        note.append("plugin update timed out (the sleep goes on)")
        return
    if r.returncode == 0 and _changed(r.stdout):
        note.append("plugin updated; restart Claude Code to load it")


def _version(raw: object) -> tuple[int, ...] | None:
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", raw) if isinstance(raw, str) else None
    return tuple(map(int, m.groups())) if m else None


def mismatch(root: str | None) -> str | None:
    """One line if the plugin in `root` and this CLI differ in version; None if equal, unreadable or no root. No network."""
    if not root:
        return None
    try:
        with open(os.path.join(root, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            raw = json.load(f).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    plug, cli = _version(raw), _version(__version__)
    if plug is None or cli is None or plug == cli:
        return None
    if plug < cli:
        fix = (f"update the plugin with 'claude plugin marketplace update {REPO}' and 'claude plugin update {REPO}@{REPO}', "
               "then restart Claude Code; the next sleep does it too")
    else:
        info = _direct_url() or {}
        spec = f"git+{info['url']}@refs/tags/v{'.'.join(map(str, plug))}" if info.get("url") and "vcs_info" in info else None
        fix = (f"update the CLI with 'pipx install --force {spec}' or 'pip install --upgrade --force-reinstall {spec}'" if spec
               else "update the CLI (see README, 'Set up with your agent')") + "; the next sleep does it too"
    return f"Scientific Brain: plugin {raw} and CLI {__version__} differ ({'plugin older' if plug < cli else 'CLI older'}); {fix}."


def update(v: Vault) -> list[str]:
    """Message lines; empty means nothing to say."""
    if os.environ.get("SB_NO_UPDATE", "").strip().lower() in ("1", "true", "yes") or not v.cfg["update"]["auto"]:
        return []
    note: list[str] = []  # a developer install keeps its CLI (see _cli); the plugin follows the newest release all the same
    for step in (_cli, _plugin):
        try:
            step(note)
        except Exception as e:  # noqa: BLE001 - an update must never stop a sleep
            note.append(f"update step {step.__name__.strip('_')} failed: {type(e).__name__} (the sleep goes on)")
    return note
