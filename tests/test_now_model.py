"""Model test: random days of captures, extensions, ends, settlings, clock moves and hook calls against a reference model.

Goals: whatever order a user and three sessions do things in (also with wrong times, ends of lines that are not present,
settled lines, a clock that runs back), `sb now` lists exactly the lines the rule makes present, every prompt says exactly the
difference to the session's last picture, every session start says the whole picture in the documented words, and a refused
command changes nothing. The model below is the written rule (present: last row ends after now, line exists and is open),
nothing of the implementation.
"""
import random
import re
from datetime import datetime, timedelta

import pytest
from now_helpers import GONE_HEADER, NEW_HEADER, START_HEADER, at, hook, init_vault, now_rows, parse, rows, sb, sbp, watch  # noqa: F401

CLOCK0 = datetime(2026, 12, 4, 12, 0)
DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


def fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M")


class Model:
    """The rule of the specification, written down once more."""

    def __init__(self):
        self.clock = CLOCK0
        self.lines = {}  # id -> [text, booking]
        self.until = {}  # id -> last until
        self.sessions = {}

    def parse_when(self, s):
        if DATE_ONLY.fullmatch(s):
            try:
                return datetime.strptime(s, "%Y-%m-%d").replace(hour=23, minute=59)
            except ValueError:
                return None
        for f in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
            try:
                return datetime.strptime(s, f)
            except ValueError:
                pass
        return None

    def valid(self, s):
        dt = self.parse_when(s)
        return dt if dt and self.clock < dt <= self.clock + timedelta(days=30) else None

    def open(self, i):
        return i in self.lines and self.lines[i][1] in (None, "wait")

    def present(self):
        return {i: u for i, u in self.until.items() if u > self.clock and self.open(i)}

    def listing(self):
        return [f"{i}  until {fmt(u)}  _unsorted  {self.lines[i][0]}" for u, i in sorted((u, i) for i, u in self.present().items())]

    def start(self, sid):
        cur = self.present()
        self.sessions[sid] = dict(cur)
        if not cur:
            return ""
        return "\n".join([START_HEADER] + [f"- {i} until {fmt(u)}: {self.lines[i][0]}" for u, i in sorted((u, i) for i, u in cur.items())]) + "\n"

    def prompt(self, sid):
        cur, old = self.present(), self.sessions.get(sid)
        gone = {} if old is None else {i: u for i, u in old.items() if i not in cur}
        new = {i: u for i, u in cur.items() if old is None or old.get(i) != u}
        self.sessions[sid] = dict(cur)
        return ({(i, fmt(u), self.lines[i][0] if i in self.lines else "(gone)") for i, u in gone.items()},
                {(i, fmt(u), self.lines[i][0]) for i, u in new.items()})


def candidate(rng, m):
    """A deadline argument: mostly well-formed and near the limits, sometimes garbage."""
    r = rng.random()
    if r < 0.05:
        return rng.choice(["Freitag", "2026-13-01", "2026-12-05 25:00", "tomorrow", ""])
    if r < 0.40:
        return (m.clock.date() + timedelta(days=rng.choice([-1, 0, 0, 1, 1, 2, 3, 5, 9, 29, 30, 31]))).isoformat()
    minutes = rng.choice([-30, 0, 1, 2, 59, 60, 600, 1439, 1440, 2880, 7000, 30 * 1440 - 1, 30 * 1440, 30 * 1440 + 1, 31 * 1440])
    dt = m.clock + timedelta(minutes=minutes)
    return fmt(dt) if rng.random() < 0.5 else fmt(dt).replace(" ", "T")


def run_model(tmp_path, monkeypatch, at, seed, steps):
    rng, m, v, n = random.Random(seed), Model(), init_vault(tmp_path), 0
    at(CLOCK0.strftime("%Y-%m-%dT%H:%M"))
    sids = ["S1", "S2", "S3"]
    log = []

    def check(where):
        assert sb(v, "now")[1].splitlines() == (m.listing() or ["(nothing present)"]), (seed, where, log[-6:])

    for step in range(steps):
        op = rng.choices(["cap", "extend", "end", "drop", "wait", "tick", "prompt", "start"], [20, 15, 10, 8, 5, 20, 17, 5])[0]
        log.append(op)
        if op == "cap":
            n += 1
            text = f"line number {n} about gamma and alpha"
            arg = candidate(rng, m) if rng.random() < 0.6 else None
            args = ["capture", text, "--now"] + (["--until", arg] if arg is not None else [])
            before = watch(v)
            code, out, err = sbp(v, *args)
            dt = m.clock + timedelta(hours=24) if arg is None else m.valid(arg)
            if dt is None:
                assert code == 2 and watch(v) == before, (seed, args, code, err)
            else:
                assert code == 0, (seed, args, err)
                i, line2 = out.splitlines()
                assert line2 == f"present until {fmt(dt)}", (seed, args, out)
                m.lines[i] = [text, None]
                m.until[i] = dt
                m.lines[i].append(m.clock.date())
        elif op in ("extend", "end", "drop", "wait") and not m.lines:
            continue
        elif op == "extend":
            i = rng.choice(sorted(m.lines))
            arg = candidate(rng, m)
            before = watch(v)
            code, out, err = sbp(v, "now", i, "--until", arg)
            dt = m.valid(arg) if m.open(i) else None
            if dt is None:
                assert code == 2 and watch(v) == before, (seed, i, arg, code, err, m.lines[i])
            else:
                assert (code, out) == (0, f"{i}: present until {fmt(dt)}\n"), (seed, i, arg, out, err)
                m.until[i] = dt
        elif op == "end":
            i = rng.choice(sorted(m.lines))
            before = watch(v)
            code, out, err = sbp(v, "now", i, "--end")
            if i in m.present():
                assert (code, out) == (0, f"{i}: no longer present\n"), (seed, i, out, err)
                m.until[i] = m.clock
            else:
                assert code == 2 and watch(v) == before, (seed, i, code, m.lines[i], m.until.get(i), m.clock)
        elif op in ("drop", "wait"):
            opens = [i for i in sorted(m.lines) if m.open(i)]
            if not opens:
                continue
            i = rng.choice(opens)
            if op == "wait" and (m.clock.date() - m.lines[i][2]).days > 30:
                continue  # a due line cannot wait
            assert sb(v, "inbox", "resolve", i, "--drop" if op == "drop" else "--wait")[0] == 0, (seed, i, op)
            m.lines[i][1] = "dropped" if op == "drop" else "wait"
        elif op == "tick":
            m.clock += timedelta(minutes=rng.choice([-700, -5, 1, 1, 5, 59, 60, 119, 300, 700, 1440, 2900]))
            at(m.clock.strftime("%Y-%m-%dT%H:%M"))
        elif op == "prompt":
            sid = rng.choice(sids)
            code, out, err = hook(v, monkeypatch, "prompt", sid)
            gone, new = parse(out)
            want_gone, want_new = m.prompt(sid)
            assert (code, err) == (0, ""), (seed, step, sid, err)
            assert (set(gone), set(new)) == (want_gone, want_new), (seed, step, sid, out, want_gone, want_new, log[-8:])
            assert len(gone) == len(set(gone)) and len(new) == len(set(new))
        elif op == "start":
            sid = rng.choice(sids)
            code, out, err = hook(v, monkeypatch, "session-start", sid)
            assert (code, out, err) == (0, m.start(sid), ""), (seed, step, sid, out)
        check(f"after step {step} {op}")
    # at the end every session is told what it still misses, once
    for sid in sids:
        gone, new = parse(hook(v, monkeypatch, "prompt", sid)[1])
        assert (set(gone), set(new)) == m.prompt(sid), (seed, sid)
        assert hook(v, monkeypatch, "prompt", sid) == (0, "", "")
    rows_now = now_rows(v)
    assert all(len(r) == 3 for r in rows_now)


@pytest.mark.parametrize("seed", range(40))
def test_random_days_agree_with_the_rule(tmp_path, monkeypatch, at, seed):
    run_model(tmp_path, monkeypatch, at, seed, 70)


@pytest.mark.parametrize("seed", range(100, 106))
def test_long_random_lives_agree_with_the_rule(tmp_path, monkeypatch, at, seed):
    run_model(tmp_path, monkeypatch, at, seed, 250)
