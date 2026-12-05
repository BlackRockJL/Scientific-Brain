"""Present inbox lines: an ordinary line with a deadline; until it passes, the hooks name it in every session and no sleep touches it."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta

from . import inbox, usage
from .vault import SbError, Vault, find_vault, write_atomic

NOW, SEEN = "now.tsv", "now-seen"  # .sb/ files: id, until, written (the last row of an id counts) | one state per session
WHEN = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[T ]([0-9]{2}:[0-9]{2}))?")
STORED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}")  # the only form now.tsv holds; a zone or seconds make junk
SID = re.compile(r"[^A-Za-z0-9_-]")
KEEP_DAYS = 7  # session states older than this are swept at session start


def fmt(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M")


def iso(at: datetime) -> str:
    return at.isoformat(timespec="minutes")


def parse_until(text: str, at: datetime, days: int) -> datetime:
    """WHEN as a moment (a bare day ends at 23:59); it must lie after at and at most days away."""
    m = WHEN.fullmatch(text.strip())
    try:
        if not m:
            raise ValueError
        until = datetime.fromisoformat(f"{m[1]}T{m[2] or '23:59'}")
    except ValueError:
        raise SbError(f"cannot read the time {text!r} (use YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or YYYY-MM-DDTHH:MM)") from None
    if until <= at:
        raise SbError(f"{fmt(until)} is not after now ({fmt(at)})")
    if until > at + timedelta(days=days):
        raise SbError(f"{fmt(until)} is more than {days} days away: what must last longer belongs in a rule "
                      "(CLAUDE.md or memory), not in a longer presence")
    return until


def latest(v: Vault) -> dict:
    """id -> the `until` of its last row in now.tsv."""
    out = {}
    for id, until, _ in v.rows(NOW, 3):
        try:
            if not STORED.fullmatch(until):
                raise ValueError
            out[id] = datetime.fromisoformat(until)
        except ValueError:
            continue  # a row without a readable time is no row
    return out


def present(v: Vault, at: datetime | None = None) -> list:
    """(until, inbox row) of the present lines, by until, then id: the last until lies after at, the line is open."""
    at = at or usage.now()
    cand = {i: u for i, u in latest(v).items() if u > at}
    if not cand:
        return []  # the usual case reads no inbox
    fin, rows = inbox.done(v), {r[0]: r for r in inbox.lines(v)}
    return sorted(((u, rows[i]) for i, u in cand.items() if i in rows and fin.get(i, ("", "wait"))[1] == "wait"),
                  key=lambda x: (x[0], x[1][0]))


def present_ids(v: Vault, at: datetime | None = None) -> dict:
    return {r[0]: u for u, r in present(v, at)}


def require_open(v: Vault, id: str):
    if not any(r[0] == id for r in inbox.lines(v)):
        raise SbError(f"no inbox line '{id}'")
    if not any(r[0] == id for r in inbox.open_lines(v)):
        raise SbError(f"inbox line {id} is not open ({inbox.done(v)[id][1]})")


def capture(v: Vault, text: str, project: str, source: str, day, when: str | None) -> tuple:
    """Capture a line and make it present (default 24 h); (id, until). Nothing is written if WHEN is refused."""
    at = usage.now()
    until = parse_until(when, at, v.cfg["lifecycle"]["inbox_wait_days"]) if when is not None else at + timedelta(hours=24)
    with v.locked():  # a parallel hook sees both rows or neither
        id = inbox.capture(v, text, project, source, day)
        v.append(NOW, id, iso(until), usage.stamp(day))
    return id, until


def extend(v: Vault, id: str, when: str) -> datetime:
    """New deadline of an open line, longer or shorter; an expired one becomes present again."""
    until = parse_until(when, usage.now(), v.cfg["lifecycle"]["inbox_wait_days"])
    with v.locked():
        require_open(v, id)
        v.append(NOW, id, iso(until), usage.stamp(usage.today()))
    return until


def end(v: Vault, id: str):
    """End the presence of a present line now."""
    at = usage.now()
    with v.locked():
        if id not in present_ids(v, at):
            raise SbError(f"inbox line {id} is not present")
        v.append(NOW, id, iso(at), usage.stamp(usage.today()))


# ---- hooks: the sessions' view of the present lines ------------------------------------------------------------------

def payload() -> dict:
    """The hook JSON on stdin; {} for a terminal, nothing or garbage."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        d = json.load(sys.stdin)
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def session_id(data: dict) -> str:
    s = data.get("session_id")
    return (SID.sub("", s)[:100] if isinstance(s, str) else "") or "none"


def read_state(v: Vault, sid: str):
    """id -> until (text) the session was told about; None if there is no readable state."""
    try:
        d = json.loads((v.sb_dir / SEEN / f"{sid}.json").read_text(encoding="utf-8"))["present"]
        return {str(i): str(u) for i, u in d.items()}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return None


def write_state(v: Vault, sid: str, state: dict):
    d = v.sb_dir / SEEN
    d.mkdir(parents=True, exist_ok=True)
    if not (d / ".gitignore").exists():
        (d / ".gitignore").write_text("*\n", encoding="utf-8")
    write_atomic(d / f"{sid}.json", json.dumps({"present": state}))


def sweep(v: Vault):
    cut = time.time() - KEEP_DAYS * 86400
    for f in (v.sb_dir / SEEN).glob("*.json"):
        try:
            if f.stat().st_mtime < cut:
                f.unlink()
        except OSError:
            pass


def shown(until) -> str:
    try:
        return fmt(until if isinstance(until, datetime) else datetime.fromisoformat(until))
    except ValueError:
        return str(until)


def item(id: str, until, text: str) -> str:
    return f"- {id} until {shown(until)}: {text}"


def failure(e: Exception):
    print(f"Scientific Brain: sb now: {type(e).__name__}: {e}")


def session_start(v: Vault):
    """Print the present lines and note them as this session's state; never raises."""
    try:
        sid, cur = session_id(payload()), present(v)
        if cur:
            print("Scientific Brain, present until the time given (captured with `sb capture --now`; end with `sb now <id> --end`):")
            print("\n".join(item(r[0], u, r[4]) for u, r in cur))
        write_state(v, sid, {r[0]: iso(u) for u, r in cur})
        sweep(v)
    except Exception as e:
        failure(e)


def prompt() -> int:
    """UserPromptSubmit: say what became present, changed or ended since the session's last state; silent without a vault."""
    try:
        try:
            v = find_vault()
        except SbError as e:
            if str(e).startswith(("no vault found", "SB_VAULT=")):
                return 0
            raise
        sid, cur = session_id(payload()), present(v)
        seen, state = read_state(v, sid), {r[0]: iso(u) for u, r in cur}
        old = seen or {}
        gone = sorted((x for x in old.items() if x[0] not in state), key=lambda x: (x[1], x[0]))
        new = [(u, r) for u, r in cur if old.get(r[0]) != iso(u)]
        if gone:
            text = {r[0]: r[4] for r in inbox.lines(v)}
            print("Scientific Brain, no longer present (expired, ended or settled):")
            print("\n".join(item(i, u, text.get(i, "(gone)")) for i, u in gone))
        if new:
            print("Scientific Brain, now present or changed:")
            print("\n".join(item(r[0], u, r[4]) for u, r in new))
        if seen is None or seen != state:
            write_state(v, sid, state)
        else:
            os.utime(v.sb_dir / SEEN / f"{sid}.json")  # a long session is not swept as old
    except Exception as e:
        failure(e)
    return 0
