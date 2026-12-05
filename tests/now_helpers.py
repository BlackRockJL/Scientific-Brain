"""Helpers of the tests/test_now_*.py files (present inbox lines, `sb now`): the clock, hook calls with a stdin payload,
direct writes to the inbox and now.tsv, and the exact headers the hooks print."""
import io
import json
import re
import sys
from pathlib import Path

import pytest
from helpers import init_vault, make_vault, sb  # noqa: F401  (re-exported for the test files)

NOW = "2026-12-04T12:00"  # a Friday
START_HEADER = "Scientific Brain, present until the time given (captured with `sb capture --now`; end with `sb now <id> --end`):"
GONE_HEADER = "Scientific Brain, no longer present (expired, ended or settled):"
NEW_HEADER = "Scientific Brain, now present or changed:"
ID = re.compile(r"[0-9a-f]{6,40}")
BULLET = re.compile(r"- (\w+) until (\d{4}-\d{2}-\d{2} \d{2}:\d{2}): (.*)")
ERR_LINE = re.compile(r"Scientific Brain: sb now: \w+: .+")
WATCHED = ("inbox.tsv", "now.tsv", "inbox-done.tsv")


@pytest.fixture(autouse=True)
def at(monkeypatch):
    """The clock: `at("2026-12-05T08:30")` sets SB_TODAY (a date alone means noon); every test starts on NOW."""
    def set_clock(when):
        monkeypatch.setenv("SB_TODAY", when)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)  # no plugin version check unless a test asks for it
    set_clock(NOW)
    return set_clock


def sbp(v, *args):
    """sb in-process; an argparse refusal (SystemExit) comes back as its exit code with empty output."""
    try:
        return sb(v, *args)
    except SystemExit as e:
        return (e.code if isinstance(e.code, int) else 2), "", ""


def put(v, id, day="2026-12-04", project="_unsorted", text="a line", source=""):
    """Append an inbox line directly."""
    (Path(v) / ".sb").mkdir(exist_ok=True)
    with open(Path(v) / ".sb" / "inbox.tsv", "a", encoding="utf-8", newline="") as f:
        f.write(f"{id}\t{day}\t{project}\t{source}\t{text}\n")


def put_now(v, id, until, written="2026-12-04T12:00"):
    """Append a now.tsv row directly (until as YYYY-MM-DDTHH:MM)."""
    (Path(v) / ".sb").mkdir(exist_ok=True)
    with open(Path(v) / ".sb" / "now.tsv", "a", encoding="utf-8", newline="") as f:
        f.write(f"{id}\t{until}\t{written}\n")


def put_done(v, id, outcome, day="2026-12-04"):
    """Append a booking to inbox-done.tsv directly."""
    with open(Path(v) / ".sb" / "inbox-done.tsv", "a", encoding="utf-8", newline="") as f:
        f.write(f"{id}\t{day}\t{outcome}\n")


def rows(v, name):
    """Rows of .sb/<name> as lists of fields; [] without the file."""
    try:
        return [ln.split("\t") for ln in (Path(v) / ".sb" / name).read_text(encoding="utf-8").split("\n") if ln]
    except OSError:
        return []


def now_rows(v):
    return rows(v, "now.tsv")


def read_bytes(v, name):
    try:
        return (Path(v) / ".sb" / name).read_bytes()
    except OSError:
        return None


def watch(v):
    """The bytes of the files a hook or a failed command must leave alone (None for a missing file)."""
    return {n: read_bytes(v, n) for n in WATCHED}


def sb_files(v):
    try:
        return {p.name for p in (Path(v) / ".sb").iterdir()}
    except OSError:
        return set()


def refused(v, *args, prefix=True):
    """Run a command that must fail with exit 2 and write nothing; returns its stderr."""
    before = watch(v)
    code, out, err = sbp(v, *args)
    assert code == 2 and out == "", (args, code, out, err)
    if prefix:
        assert err.startswith("sb: error:"), (args, err)
    assert watch(v) == before, f"{args} wrote something although it failed"
    return err


def cap(v, *args):
    """`sb capture <args>` that must succeed; returns (id, 'YYYY-MM-DD HH:MM' or None)."""
    code, out, err = sb(v, "capture", *args)
    assert code == 0, (args, err)
    lines = out.splitlines()
    assert ID.fullmatch(lines[0]), out
    if len(lines) == 1:
        return lines[0], None
    assert len(lines) == 2 and lines[1].startswith("present until "), out
    return lines[0], lines[1][len("present until "):]


def iso(text):
    """'2026-12-05 12:00' as stored in now.tsv."""
    return text.replace(" ", "T")


def listing(v):
    """Lines of `sb now` (empty list for '(nothing present)')."""
    code, out, err = sb(v, "now")
    assert code == 0 and err == "", (out, err)
    return [] if out.strip() == "(nothing present)" else out.splitlines()


def present_ids(v):
    return [ln.split("  ")[0] for ln in listing(v)]


class Unreadable:
    """A stdin that is no terminal and cannot be read."""

    def isatty(self):
        return False

    def read(self, *a):
        raise OSError("stdin is unreadable")

    readline = readlines = read

    def __iter__(self):
        raise OSError("stdin is unreadable")


def hook(v, mp, event, sid="S1", extra=None, raw=None):
    """`sb hook <event>` in-process with a Claude Code payload on stdin ({"session_id": sid} plus extra; raw replaces the
    whole text; raw=Unreadable() an unreadable stdin). Asserts that the hook never writes the inbox, the bookings or now.tsv."""
    if raw is None:
        payload = {} if sid is None else {"session_id": sid}
        payload.update(extra or {})
        raw = json.dumps(payload)
    mp.setattr(sys, "stdin", raw if isinstance(raw, Unreadable) else io.StringIO(raw))
    before = watch(v)
    code, out, err = sb(v, "hook", event)
    assert watch(v) == before, "a hook wrote inbox.tsv, inbox-done.tsv or now.tsv"
    assert "Traceback" not in out + err
    return code, out, err


def start(v, mp, sid="S1", **kw):
    return hook(v, mp, "session-start", sid, **kw)


def prompt(v, mp, sid="S1", **kw):
    return hook(v, mp, "prompt", sid, **kw)


def parse(out):
    """The two blocks of a prompt output as (gone, new): lists of (id, 'YYYY-MM-DD HH:MM', text). Fails on any other line,
    on a header without entry, and on the wrong order of the blocks."""
    gone, new, cur, seen = [], [], None, []
    for ln in out.splitlines():
        if ln in (GONE_HEADER, NEW_HEADER):
            seen.append(ln)
            cur = gone if ln == GONE_HEADER else new
        else:
            m = BULLET.fullmatch(ln)
            assert m and cur is not None, f"unexpected line {ln!r} in {out!r}"
            cur.append(m.groups())
    assert seen in ([], [GONE_HEADER], [NEW_HEADER], [GONE_HEADER, NEW_HEADER]), seen
    assert bool(gone) == (GONE_HEADER in seen) and bool(new) == (NEW_HEADER in seen), out
    return gone, new


def state(v, sid):
    """The parsed state file of a session, None without it."""
    try:
        return json.loads((Path(v) / ".sb" / "now-seen" / f"{sid}.json").read_text(encoding="utf-8"))
    except OSError:
        return None


def sleep_once(v, resolve=(), summary="s"):
    """begin, plan, `resolve` (list of argument tuples for `sb inbox resolve`), done; returns (plan text, done output)."""
    assert sb(v, "sleep", "begin")[0] == 0
    code, plan, err = sb(v, "sleep", "plan")
    assert code == 0, err
    for r in resolve:
        assert sb(v, "inbox", "resolve", *r)[0] == 0
    code, out, err = sb(v, "sleep", "done", summary)
    assert code == 0, err
    return plan, out
