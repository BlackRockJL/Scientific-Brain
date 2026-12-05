"""Parallel sessions: each session has its own state and is told each change once; real processes write and listen together.

Goals: S1 and S2 never share state; whichever session prompts first after an expiry says it, and the other says it at its own
next prompt; an extension, an end or a new line made anywhere is said once in every session (also in the one that made it, the
hook cannot tell who did); a session that starts later sees the current picture only; with real processes, captures with
--now racing against prompt hooks lose no line, double no id, tear no row, and no session is told a line twice or told it is
gone.
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import scientific_brain
from now_helpers import (BULLET, GONE_HEADER, NEW_HEADER, at, cap, init_vault, listing, now_rows, parse, present_ids, prompt, rows,  # noqa: F401
                         sb, start, state)

SRC = str(Path(scientific_brain.__file__).resolve().parents[1])


def line(v, text, until):
    return cap(v, text, "--now", "--until", until)[0]


# ---- two sessions, in process ----------------------------------------------------------------------------------------

def test_the_session_that_prompts_first_says_the_expiry_and_the_other_says_it_later(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    a = line(v, "gamma is busy", "2026-12-04 14:00")
    at("2026-12-04T12:05")
    assert a in start(v, monkeypatch, "S1")[1]
    at("2026-12-04T13:00")
    assert a in start(v, monkeypatch, "S2")[1]
    at("2026-12-04T14:10")
    g2, _ = parse(prompt(v, monkeypatch, "S2")[1])
    assert [e[0] for e in g2] == [a]
    assert prompt(v, monkeypatch, "S2") == (0, "", "")
    at("2026-12-04T14:20")
    g1, _ = parse(prompt(v, monkeypatch, "S1")[1])
    assert [e[0] for e in g1] == [a] and g1[0][1] == "2026-12-04 14:00"
    assert prompt(v, monkeypatch, "S1") == (0, "", "")


def test_a_line_ended_in_one_session_is_gone_in_both_at_the_next_prompt(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    a = line(v, "gamma is busy", "2026-12-09")
    start(v, monkeypatch, "S1"), start(v, monkeypatch, "S2")
    assert sb(v, "now", a, "--end")[0] == 0  # S1 did this
    for sid in ("S2", "S1"):
        gone, new = parse(prompt(v, monkeypatch, sid)[1])
        assert [e[0] for e in gone] == [a] and new == [], sid
        assert prompt(v, monkeypatch, sid) == (0, "", "")


def test_an_extension_made_in_one_session_is_changed_in_the_other(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    a = line(v, "gamma is busy", "2026-12-09")
    start(v, monkeypatch, "S1"), start(v, monkeypatch, "S2")
    sb(v, "now", a, "--until", "2026-12-12 08:00")
    for sid in ("S2", "S1"):
        gone, new = parse(prompt(v, monkeypatch, sid)[1])
        assert gone == [] and new == [(a, "2026-12-12 08:00", "gamma is busy")], sid
        assert prompt(v, monkeypatch, sid) == (0, "", "")


def test_a_new_line_is_said_once_in_every_session(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    sids = [f"S{k}" for k in range(8)]
    for sid in sids:
        start(v, monkeypatch, sid)
    b = line(v, "heute nur Paper X", "2026-12-04")
    for sid in sids:
        gone, new = parse(prompt(v, monkeypatch, sid)[1])
        assert gone == [] and [e[0] for e in new] == [b], sid
    for sid in sids:
        assert prompt(v, monkeypatch, sid) == (0, "", "")


def test_a_session_started_later_sees_only_the_current_picture(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    a = line(v, "gamma is busy", "2026-12-04 14:00")
    b = line(v, "alpha is down", "2026-12-06")
    start(v, monkeypatch, "S1")
    at("2026-12-04T15:00")
    sb(v, "now", b, "--until", "2026-12-09 10:00")
    out = start(v, monkeypatch, "S3")[1]
    assert out == (f"Scientific Brain, present until the time given (captured with `sb capture --now`; end with `sb now <id> --end`):\n"
                   f"- {b} until 2026-12-09 10:00: alpha is down\n")
    assert prompt(v, monkeypatch, "S3") == (0, "", "")
    gone, new = parse(prompt(v, monkeypatch, "S1")[1])
    assert [e[0] for e in gone] == [a] and [e[0] for e in new] == [b]


def test_interleaved_prompts_keep_the_states_apart(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    a = line(v, "first", "2026-12-04 13:00")
    start(v, monkeypatch, "S1")
    b = line(v, "second", "2026-12-04 15:00")
    start(v, monkeypatch, "S2")
    at("2026-12-04T13:30")
    assert [e[0] for e in parse(prompt(v, monkeypatch, "S1")[1])[0]] == [a]
    assert [e[0] for e in parse(prompt(v, monkeypatch, "S1")[1])[0]] == []
    assert [e[0] for e in parse(prompt(v, monkeypatch, "S2")[1])[0]] == [a]  # S2 started with a and b; a ran out, b stays
    assert state(v, "S1")["present"] == {b: "2026-12-04T15:00"}
    assert state(v, "S2")["present"] == {b: "2026-12-04T15:00"}


def test_the_state_of_one_session_is_untouched_by_the_prompts_of_another(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    a = line(v, "gamma is busy", "2026-12-09")
    start(v, monkeypatch, "S1")
    before = (v / ".sb" / "now-seen" / "S1.json").read_bytes()
    for _ in range(3):
        prompt(v, monkeypatch, "S2")
    assert (v / ".sb" / "now-seen" / "S1.json").read_bytes() == before


# ---- real processes --------------------------------------------------------------------------------------------------

CAPTURER = """
import contextlib, io, json, os, sys, time
from scientific_brain.cli import main
go, k, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
while not os.path.exists(go):
    time.sleep(0.001)
ids = []
for j in range(n):
    text = "shared line %d" % j if j % 2 == 0 else "line %d of capturer %d" % (j, k)  # even rounds: the same text in all processes
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = main(["capture", text, "--now"])
    assert rc == 0
    ids.append(out.getvalue().split()[0])
print(json.dumps(ids))
"""

LISTENER = """
import contextlib, io, json, os, sys, time
from scientific_brain.cli import main
go, k, rounds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
while not os.path.exists(go):
    time.sleep(0.001)
outs = []
for j in range(rounds):
    sys.stdin = io.StringIO(json.dumps({"session_id": "P%d" % k}))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = main(["hook", "session-start" if j == 0 else "prompt"])
    assert rc == 0
    outs.append(out.getvalue())
print(json.dumps(outs))
"""


def launch(root, code, tmp, n, arg, tag):
    env = dict(os.environ, PYTHONPATH=SRC, SB_VAULT=str(root), SB_TODAY="2026-12-04T12:00", SB_NO_UPDATE="1")
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    go = tmp / "go"
    return go, [subprocess.Popen([sys.executable, "-c", code, str(go), str(k), str(arg)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=env) for k in range(n)]


def collect(ps):
    outs = [p.communicate(timeout=120) for p in ps]
    for p, (out, err) in zip(ps, outs):
        assert p.returncode == 0, f"process failed ({p.returncode}): {out}{err}"
    return [json.loads(o) for o, _ in outs]


@pytest.fixture(scope="module")
def race(tmp_path_factory):
    """Three capturers (ten lines each with --now) and two listening sessions run at the same moment."""
    tmp = tmp_path_factory.mktemp("now-race")
    root = init_vault(tmp)
    go, caps = launch(root, CAPTURER, tmp, 3, 10, "c")
    _, listens = launch(root, LISTENER, tmp, 2, 14, "l")
    go.write_text("")
    ids = [i for ids in collect(caps) for i in ids]
    outs = collect(listens)
    return root, ids, outs


def test_every_capture_with_now_gets_its_own_id_and_one_row_in_each_file(race):
    root, ids, _ = race
    assert len(ids) == 30 == len(set(ids)), "an id was handed out twice"
    inbox_ids = [r[0] for r in rows(root, "inbox.tsv")]
    now_ids = [r[0] for r in now_rows(root)]
    assert sorted(inbox_ids) == sorted(ids) == sorted(now_ids)


def test_no_row_is_torn_when_captures_and_hooks_write_together(race):
    root, _, _ = race
    raw_now = (root / ".sb" / "now.tsv").read_text().split("\n")
    assert raw_now[-1] == "" and all(len(r.split("\t")) == 3 and all(r.split("\t")) for r in raw_now[:-1])
    raw_inbox = (root / ".sb" / "inbox.tsv").read_text().split("\n")
    assert raw_inbox[-1] == "" and all(len(r.split("\t")) == 5 and r.split("\t")[4] for r in raw_inbox[:-1])


def test_the_listing_after_the_race_has_every_line_once(race):
    root, ids, _ = race
    assert sorted(present_ids(root)) == sorted(ids)


def test_no_listening_session_is_told_a_line_twice_or_that_one_is_gone(race, monkeypatch):
    root, ids, outs = race
    for k, session in enumerate(outs):
        seen = []
        for text in session:
            for ln in text.splitlines():
                m = BULLET.fullmatch(ln)
                if m:
                    seen.append(m.group(1))
            assert GONE_HEADER not in text, f"session P{k} was told a line is gone"
        assert len(seen) == len(set(seen)), f"session P{k} was told a line twice: {sorted(seen)}"
        assert set(seen) <= set(ids)
        # a last prompt of the same session now says exactly the lines it has not heard yet, each once
        _, new = parse(prompt(root, monkeypatch, f"P{k}")[1])
        rest = [e[0] for e in new]
        assert not set(rest) & set(seen) and sorted(seen + rest) == sorted(ids), f"P{k} heard {len(seen)}, then {len(rest)} of {len(ids)}"
        assert prompt(root, monkeypatch, f"P{k}") == (0, "", "")


def test_a_hook_racing_a_capture_never_sees_a_half_present_line(tmp_path):
    """Capture and prompt interleave a hundred times: whatever a prompt prints is a complete bullet of a captured id."""
    root = init_vault(tmp_path)
    go, caps = launch(root, CAPTURER, tmp_path, 2, 25, "c")
    _, listens = launch(root, LISTENER, tmp_path, 2, 40, "l")
    go.write_text("")
    ids = {i for ids in collect(caps) for i in ids}
    for session in collect(listens):
        for text in session:
            for ln in text.splitlines():
                assert ln in (NEW_HEADER, "Scientific Brain, present until the time given (captured with `sb capture --now`; end with "
                              "`sb now <id> --end`):") or (BULLET.fullmatch(ln) and BULLET.fullmatch(ln).group(1) in ids), ln
