"""Everyday rhythm, clock and parallel sessions: the sleeps keep a sane rhythm however the days look, a broken sleep
heals within a day, a session inside a running sleep or at the same moment as another loses nothing, and a wrong or
shifted clock neither stalls nor spams the sleeps.

Goals are fixed limits from the user's side (Z5, Z6, Z7 of _labor/projekte/sb-alltagstests/katalog.md), never sb's own
numbers: at most 3 sleeps a calendar day, none within an hour of the one before, none without waiting work (a week
without one excepted), one after 7 days at the latest; after an abort, a jump of the clock or a held lock everything runs
on within a day; no inbox line, note, use or sleep row is lost or booked twice. Lives are small and built once per
module (`build`); a red test prints what was measured.
"""
import fcntl
import os
import pickle
import subprocess
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import scientific_brain
import sim
from helpers import add_note, init_vault, via
from sim import Sleeper, run

from scientific_brain import inbox, usage
from scientific_brain.sleep import SLEEPING
from scientific_brain.usage import SLEEP_FIELDS, total_budget
from scientific_brain.vault import Vault

START = date(2026, 11, 2)
GAP = timedelta(hours=usage.GAP_HOURS)
FEW_DAYS = timedelta(days=4)  # longest wait between two sleeps on a normal day (as in test_alltag)
REAL = dict(captures=12, news=3, edits=2, recalls=2)  # everyday load, a little under the measured 16 captures and 4 new notes
HEAVY = dict(captures=20, news=5, edits=2, recalls=2)
SLEEPER = Sleeper("real", cap=20)
LOG_ROW = ("2026-11-01T21:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0)
EARLY_ROW = ("2026-11-01T08:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The simulation sets SB_TODAY itself; this restores the variable after each test."""
    monkeypatch.setenv("SB_TODAY", "2026-11-01T12:00")


def const(**kw):
    return lambda d, day: dict(kw)


# ---- building lives once per module ---------------------------------------------------------------------------------

class World:
    """What a finished life leaves for the tests (picklable): its records and the path of its vault."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def shared(factory, name, make) -> World:
    """Build a world once for all xdist workers (a lock file in the shared temp root) and hand every test a copy."""
    base = factory.getbasetemp().parent / f"rhythmus-{os.environ.get('PYTEST_XDIST_TESTRUNUID') or os.getpid()}"
    base.mkdir(exist_ok=True)
    with open(base / f"{name.replace(' ', '-')}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = base / f"{name.replace(' ', '-')}.pickle"
        if not out.exists():
            out.write_bytes(pickle.dumps(make()))
        return pickle.loads(out.read_bytes())


def build(factory, name, days, load, sleeper=SLEEPER, holiday=(), skip_done=(), patch=None, extra=None, **opts):
    """A World from a `sim.Life` lived for `days` (once for all workers); sim.run is spied (spy counts captures, shows and
    begins). skip_done: begins
    (1-based) whose `sleep done` is left out (the sleeper forgot it). patch(mp): extra monkeypatches while it lives."""
    spy, real = Counter(), sim.run

    def spied(v, *a, **k):
        spy["captures"] += a[:1] == ("capture",)
        spy["shows"] += a[:1] == ("show",)
        spy["begins"] += a[:2] == ("sleep", "begin")
        if a[:2] == ("sleep", "done") and spy["begins"] in skip_done:
            return ""
        return real(v, *a, **k)

    def make():
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("SB_TODAY", "2026-11-01T12:00")
            mp.setenv("SB_NO_UPDATE", "1")
            mp.setattr(sim, "run", spied)
            if patch:
                patch(mp)
            life = sim.make_life(factory.mktemp(name.replace(" ", "-")), **dict(dict(notes=10), **opts))
            life.live(days, load, sleeper, holiday)
        return World(root=life.root, recs=life.recs, days=life.days, sessions=life.sessions, spy=spy, **(extra or {}))

    return shared(factory, name, make)


def chart(life) -> str:
    """The sleeps and sessions of a life, for the failure message."""
    out = ["sleep  begin        done         waiting(i/v/f)  state"]
    for r in life.recs:
        done = r.get("done_at")
        out.append(f"{r['i']:>4}  {r['at']:%m-%d %H:%M}  {done:%m-%d %H:%M}" if done else f"{r['i']:>4}  {r['at']:%m-%d %H:%M}  --          ")
        out[-1] += f"  {tuple(r['before'].values())!s:<14}  {'abandoned' if r['abandoned'] else 'idle' if r['idle'] else ''}"
    out.append("sleeps per day: " + " ".join(f"{d['d']}:{d['sleeps']}" for d in life.days))
    return "\n".join(out)


def fixture(**kw):
    """A module-scoped life under the fixture's name."""
    def make(request, tmp_path_factory):
        return build(tmp_path_factory, request.fixturename, **kw)
    return pytest.fixture(scope="module")(make)


# ---- goals of the rhythm (Z5) ---------------------------------------------------------------------------------------

def at_most_three_a_day(life):
    per = Counter(r["at"].date() for r in life.recs)
    for day, n in per.items():
        assert n <= 3, f"{n} sleeps begin on {day} (limit 3)\n{chart(life)}"


def not_twice_within_an_hour(life):
    rs = sorted(life.recs, key=lambda r: r["at"])
    for a, b in zip(rs, rs[1:]):
        gap = b["at"] - a.get("done_at", a["at"])
        assert gap >= timedelta(hours=1), f"sleeps {a['i']} and {b['i']} begin {gap} after the one before ended (limit 1 h)\n{chart(life)}"


def never_without_work(life):
    for r in life.recs:
        week = r["last"] is None or (r["day"] - r["last"].date()).days > usage.WEEK
        assert week or sum(r["before"].values()) > 0, f"sleep {r['i']} at {r['at']} begins with nothing waiting\n{chart(life)}"


def one_within_a_week(life):
    for s in life.sessions:
        if s["since"] is not None and s["since"] > 24 * usage.WEEK and not s["due"]:
            assert not s["waiting"], f"session {s['at']}: {s['since'] / 24:.1f} days since the last sleep, {s['waiting']} items wait, no sleep is due\n{chart(life)}"


def rhythm(life):
    at_most_three_a_day(life)
    not_twice_within_an_hour(life)
    never_without_work(life)
    one_within_a_week(life)


def sleeps_every_few_days(life, after=None):
    """Between the end of one sleep and the beginning of the next lie no more than FEW_DAYS, and the run is not empty."""
    ds = [r for r in life.recs if not r["abandoned"] and (after is None or r["at"] >= after)]
    assert len(ds) >= 2, f"{len(ds)} sleeps in the run: the rhythm stalled\n{chart(life)}"
    for a, b in zip(ds, ds[1:]):
        assert b["at"] - a["done_at"] <= FEW_DAYS, f"sleeps {a['i']} and {b['i']} are {b['at'] - a['done_at']} apart (limit {FEW_DAYS})\n{chart(life)}"


# ---- session patterns -----------------------------------------------------------------------------------------------

def irregular_times(day):
    """5 to 15 session starts at random minutes between 7 and 23 o'clock, the same for the same date."""
    import random
    r = random.Random(day.toordinal())
    return [f"{m // 60:02d}:{m % 60:02d}" for m in r.sample(range(7 * 60, 23 * 60), r.randint(5, 15))]


irregular = fixture(days=5, load=const(**REAL), sessions=irregular_times, unchecked=25, inbox=5, log=[LOG_ROW])


def test_an_irregular_workday_keeps_the_rhythm(irregular):
    """5 to 15 sessions at random times a day: sleeps stay few, apart, with work, and not further than a week."""
    assert len(irregular.sessions) >= 5 * 5
    rhythm(irregular)


def test_an_irregular_workday_still_sleeps_every_few_days(irregular):
    """However the sessions fall, a sleep follows within a few days of the one before."""
    sleeps_every_few_days(irregular)


salvo = fixture(days=4, load=lambda d, day: {k: x * (3 if d == 2 else 1) for k, x in HEAVY.items()}, sleep_minutes=4,
                sessions=lambda day: [f"10:{m:02d}" for m in (0, 5, 10, 15, 20, 25)] if day == START + timedelta(days=2) else ["09:00", "14:00", "20:00"],
                unchecked=25, log=[LOG_ROW], sleeper=Sleeper("short", cap=8))


def test_a_salvo_of_six_sessions_in_half_an_hour_keeps_the_rhythm(salvo):
    """Six sessions within 30 minutes (once three sleeps ran in nine minutes) do not make a sleep storm."""
    rhythm(salvo)


def test_a_salvo_starts_at_most_one_sleep(salvo):
    day = datetime.combine(START + timedelta(days=2), datetime.min.time())
    n = [r["at"] for r in salvo.recs if day + timedelta(hours=10) <= r["at"] <= day + timedelta(hours=10, minutes=30)]
    assert len(n) <= 1, f"{len(n)} sleeps begin during the salvo: {[f'{t:%H:%M}' for t in n]}\n{chart(salvo)}"


one_a_day = fixture(days=9, load=const(**REAL), sessions=["12:00"], unchecked=25, log=[LOG_ROW])


def test_one_session_a_day_keeps_the_rhythm(one_a_day):
    rhythm(one_a_day)


def test_one_session_a_day_still_sleeps_every_few_days(one_a_day):
    """With a single session a day the work still gets its sleep, at that session."""
    sleeps_every_few_days(one_a_day)


night = fixture(days=4, load=const(**HEAVY), sessions=["10:00", "23:45", "25:30"], sleep_minutes=45, unchecked=30, log=[EARLY_ROW])


def test_a_night_session_over_midnight_keeps_the_rhythm(night):
    """Sessions before and after midnight, sleeps that end on the next date: the day change counts nothing twice."""
    assert any(r["done_at"].date() > r["at"].date() for r in night.recs), "no sleep crossed midnight: the scenario is void"
    rhythm(night)


def test_a_sleep_over_midnight_is_logged_with_its_end(night):
    """The row of a sleep that crosses midnight carries the time it ended (the gap rule counts from there)."""
    rows = Vault(night.root).rows("sleep.tsv", SLEEP_FIELDS)[1:]
    ends = [r["done_at"].isoformat(timespec="minutes") for r in night.recs if not r["abandoned"]]
    assert [x[0] for x in rows] == ends, f"rows {[x[0] for x in rows]} against ends {ends}"


@pytest.fixture(scope="module", params=[7, 14, 21])
def holiday(request, tmp_path_factory):
    n = request.param
    back = START + timedelta(days=2 + n)
    return build(tmp_path_factory, f"holiday-{n}", 2 + n + 2, const(**REAL), holiday=range(2, 2 + n), unchecked=25, log=[LOG_ROW], extra=dict(back=back),
                 sessions=lambda day: [f"{h:02d}:00" for h in range(8, 18)] if day >= back else ["09:00", "11:00", "14:00", "17:00", "21:00"])


def test_the_first_session_after_a_holiday_starts_one_sleep(holiday):
    """After one to three weeks without a session the first session sleeps; the following ones do not pile up sleeps."""
    first = next(s for s in holiday.sessions if s["at"].date() >= holiday.back)
    assert first["due"], f"the first session after the holiday ({first['at']}) hears no sleep due, {first['since']} h since the last sleep\n{chart(holiday)}"
    n = holiday.days[(holiday.back - START).days]["sleeps"]
    assert n <= 2, f"{n} sleeps on the first day back, with {len([s for s in holiday.sessions if s['at'].date() == holiday.back])} sessions\n{chart(holiday)}"


def test_the_holiday_leaves_the_rhythm_intact(holiday):
    rhythm(holiday)


# ---- broken sleeps: abort, forgotten done, twice in a row, overnight (Z6) -------------------------------------------

DAY = ["09:00", "13:00", "18:00", "21:30"]
BROKEN = {
    "abandoned once": dict(sleeper=Sleeper("a", cap=20, abandon=(0,)), sessions=DAY, broken=(0,)),
    "abandoned twice in a row": dict(sleeper=Sleeper("a", cap=20, abandon=(0, 1)), sessions=DAY, broken=(0, 1)),
    "abandoned overnight": dict(sleeper=Sleeper("a", cap=20, abandon=(0,)), sessions=["21:30", "33:00"], broken=(0,)),
    "done forgotten": dict(sleeper=SLEEPER, sessions=DAY, broken=(0,), skip_done=(1,)),
}


@pytest.fixture(scope="module", params=list(BROKEN))
def broken(request, tmp_path_factory):
    kw = dict(BROKEN[request.param])
    idx = kw.pop("broken")
    return build(tmp_path_factory, request.param, 5, const(**REAL), unchecked=40, inbox=5, log=[LOG_ROW], extra=dict(broken=idx, kind=request.param), **kw)


def test_a_broken_sleep_is_replaced_within_a_day(broken):
    """A sleep that stopped without `done` (limit, context, forgotten) is noticed: the next sleep begins within 24 hours
    of the broken one, not after the marker has aged out."""
    for i in broken.broken:
        assert i + 1 < len(broken.recs), f"{broken.kind}: no sleep followed the broken sleep {i} in the rest of the run\n{chart(broken)}"
        a, b = broken.recs[i], broken.recs[i + 1]
        assert b["at"] - a["at"] <= timedelta(hours=24), (
            f"{broken.kind}: the sleep after the broken one {i} begins {b['at'] - a['at']} later (limit 24 h); "
            f"{sum(1 for s in broken.sessions if a['at'] < s['at'] < b['at'])} sessions heard nothing in between\n{chart(broken)}")


def test_the_rhythm_is_normal_again_after_a_broken_sleep(broken):
    at_most_three_a_day(broken)
    not_twice_within_an_hour(broken)
    never_without_work(broken)


def test_a_broken_sleep_books_nothing_twice(broken):
    """One begin row per begun sleep, one sleep row per finished one, and the use the main session logged while the
    marker stood is given back once."""
    v = Vault(broken.root)
    usage_rows = v.rows("usage.tsv", 4)
    begins = sum(r[1:] == ["sleep", "begin", "-"] for r in usage_rows)
    assert begins == len(broken.recs), f"{begins} begin rows for {len(broken.recs)} sleeps\n{chart(broken)}"
    finished = len(broken.recs) - len(broken.broken)
    rows = len(v.rows("sleep.tsv", 3)) - 1
    assert rows == finished, f"{rows} sleep rows for {finished} finished sleeps\n{chart(broken)}"
    work = sum(r[1:3] == ["work", "show"] for r in usage_rows)
    marker = (Path(broken.root) / ".sb" / SLEEPING).exists()
    assert work <= broken.spy["shows"] and (marker or work == broken.spy["shows"]), \
        f"{work} work rows of use for {broken.spy['shows']} shows (the main session's use is booked twice or lost)\n{chart(broken)}"


def test_a_second_done_after_a_crash_books_the_use_once(tmp_path, monkeypatch):
    """`sleep done` that dies half way and is run again does not give back the main session's use twice."""
    from scientific_brain import sleep as sleepmod
    life = sim.make_life(tmp_path, notes=6)
    root = life.root
    life.clock_at(datetime(2026, 11, 2, 9, 0))
    run(root, "sleep", "begin")
    slug = life.pool[0][0]
    run(root, "show", slug)  # the main session, while the marker stands

    def crash(v):
        raise OSError("disk full")

    real = sleepmod.settle
    monkeypatch.setattr(sleepmod, "settle", crash)
    try:
        sim.sb(root, "sleep", "done", "first try")
    except OSError:
        pass
    monkeypatch.setattr(sleepmod, "settle", real)
    life.clock_at(datetime(2026, 11, 2, 9, 30))
    assert (root / ".sb" / SLEEPING).exists(), "the crash did not leave the marker: the scenario is void"
    code, out, err = sim.sb(root, "sleep", "done", "second try")
    assert code == 0, err
    rows = [r for r in Vault(root).rows("usage.tsv", 4) if r[3] == slug and r[2] == "show" and r[1] == "work"]
    assert len(rows) == 1, f"{len(rows)} work rows for one show of {slug}: {rows}"


# ---- a session inside a running sleep (Z7) --------------------------------------------------------------------------

overlap = fixture(days=3, load=const(captures=14, news=5, edits=2, recalls=3), sessions=["09:00", "15:00", "21:00"], overlap=(0, 1, 2, 3, 4), use_new=True, edit_hook=True,
                  overlap_work=dict(captures=3, news=2, edits=1, recalls=2), unchecked=36, log=[LOG_ROW],
                  sleeper=Sleeper("verifier", skip=("inbox", "condense", "forget")))


def test_a_session_inside_a_sleep_hears_no_sleep_due(overlap):
    """A second session that starts while the sleeper runs gets no 'sleep due' from the hook."""
    ov = [r["overlap"] for r in overlap.recs if "overlap" in r]
    assert len(ov) >= 2, f"{len(ov)} sleeps were overlapped: the scenario is void\n{chart(overlap)}"
    assert not [o for o in ov if o["due"]], f"{sum(o['due'] for o in ov)} of {len(ov)} sessions inside a sleep heard 'sleep due': {[o['hook'] for o in ov if o['due']][:1]}"


def test_a_session_inside_a_sleep_starts_no_second_sleep(overlap):
    v = Vault(overlap.root)
    begins = sum(r[1:] == ["sleep", "begin", "-"] for r in v.rows("usage.tsv", 4))
    rows = len(v.rows("sleep.tsv", 3)) - 1
    assert begins == len(overlap.recs) == rows, f"{begins} begin rows, {len(overlap.recs)} sleeps, {rows} sleep rows\n{chart(overlap)}"


def test_captures_of_a_session_inside_a_sleep_are_all_kept(overlap):
    """Every capture, also those made while a sleep ran, is a line of the inbox."""
    n = len(inbox.lines(Vault(overlap.root)))
    assert n == overlap.spy["captures"], f"{overlap.spy['captures']} captured, {n} lines in the inbox"


def test_notes_of_a_session_inside_a_sleep_are_not_the_sleepers_work(overlap):
    """The verifier creates no note; the new notes of the session that worked meanwhile are not booked as its sleep work."""
    rows = [r for r in Vault(overlap.root).rows("usage.tsv", 4) if r[2] == "create"]
    by = Counter(r[1] for r in rows)
    sleep_rows = Vault(overlap.root).rows("sleep.tsv", SLEEP_FIELDS)[1:]
    assert by["sleep"] == 0 and sum(int(r[4]) for r in sleep_rows) == 0, \
        f"creations booked to the sleeper: {by['sleep']} of {len(rows)} (sleep rows credit {sum(int(r[4]) for r in sleep_rows)}); the sleeper made none"


def test_use_of_a_session_inside_a_sleep_still_counts(overlap):
    """Every `sb show` of the main session during a sleep is a use of the work session once the sleep is done."""
    work = sum(r[1:3] == ["work", "show"] for r in Vault(overlap.root).rows("usage.tsv", 4))
    assert work == overlap.spy["shows"], f"{work} work rows of use for {overlap.spy['shows']} shows"


def test_archives_of_the_main_session_during_a_sleep_are_not_the_sleepers(tmp_path):
    """While a sleep runs the main session archives five notes (once 56 were booked as the sleeper's work): the sleeper
    that did nothing is credited with none."""
    life = sim.make_life(tmp_path, notes=12)
    root = life.root
    life.clock_at(datetime(2026, 11, 2, 9, 0))
    run(root, "sleep", "begin")
    run(root, "sleep", "plan")
    for slug, _, _ in life.pool[:5]:
        run(root, "archive", slug, "--why", "faded")
    life.clock_at(datetime(2026, 11, 2, 9, 30))
    out = run(root, "sleep", "done", "the sleeper did nothing")
    row = Vault(root).rows("sleep.tsv", SLEEP_FIELDS)[-1]
    assert int(row[3]) == 0, f"the sleep is credited with {row[3]} archivings, the sleeper did none (the main session did 5): {out.strip()}"


def test_an_edit_after_the_sleeper_checked_a_note_is_not_blessed(tmp_path):
    """The main session edits a note the sleeper just verified: it is a changed note again and the next plan lists it."""
    life = sim.make_life(tmp_path, notes=6, unchecked=4)
    root = life.root
    life.clock_at(datetime(2026, 11, 2, 9, 0))
    slug, path, _ = life.pool[-1]
    run(root, "sleep", "begin")
    run(root, "sleep", "plan")
    run(root, "sleep", "verified", slug, "--via", via(root, slug))
    sim.edit_note(root, path, "Remeasured 7 on 2026-11-02.", "2026-11-02")
    life.clock_at(datetime(2026, 11, 2, 9, 30))
    run(root, "sleep", "done", "verified one")
    plan = run(root, "sleep", "plan")
    assert f"- {slug} (changed" in plan, f"{slug} was edited after it was verified and is not listed as changed:\n{plan[:600]}"


# ---- true parallelism: separate processes at the same moment (Z7) ---------------------------------------------------

SRC = str(Path(scientific_brain.__file__).resolve().parents[1])

CAPTURER = """
import os, sys, time
from scientific_brain.cli import main
go, k, rounds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
while not os.path.exists(go): time.sleep(0.001)
import contextlib, io
bad = 0
for i in range(rounds):
    with contextlib.redirect_stdout(io.StringIO()):
        bad += main(["capture", "-p", "par", "-s", "t.py", f"session {k} item {i} measured {i * 7 + k}"]) != 0
        bad += main(["capture", "-p", "par", "-s", "t.py", "the same text from every session"]) != 0
print("bad", bad)
"""

SESSION = """
import contextlib, io, os, sys, time
from scientific_brain.cli import main
go, k, rounds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
while not os.path.exists(go): time.sleep(0.001)
bad, due = 0, 0
for i in range(rounds):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        bad += main(["hook", "session-start"]) != 0
    due += "sleep due" in out.getvalue()
    with contextlib.redirect_stdout(io.StringIO()):
        bad += main(["capture", "-p", "par", "-s", "t.py", f"session {k} item {i} measured {i * 7 + k}"]) != 0
        bad += main(["recall", "-n", "3", f"zq{(i + k) % 8}"]) != 0
        bad += main(["show", f"note-{(i + k) % 8}"]) != 0
print("bad", bad, "due", due)
"""

SLEEPER_PROC = """
import os, sys, time
from scientific_brain.cli import main
ready, finish = sys.argv[1], sys.argv[2]
rc = main(["sleep", "begin"])
open(ready, "w").close()
while not os.path.exists(finish): time.sleep(0.01)
sys.exit(rc or main(["sleep", "plan", "--out", ready + ".plan"]) or main(["sleep", "done", "slept while others worked"]))
"""

BEGINNER = """
import os, sys, time
from scientific_brain.cli import main
go = sys.argv[1]
while not os.path.exists(go): time.sleep(0.001)
print("rc", main(["sleep", "begin"]))
"""


def start(root, code, tmp, n, rounds=None, now="2026-11-10T10:00"):
    """n processes of `code`, each with the go file, its number and the rounds; they wait for the go file."""
    env = dict(os.environ, PYTHONPATH=SRC, SB_VAULT=str(root), SB_TODAY=now, SB_NO_UPDATE="1")
    go = tmp / "go"
    ps = [subprocess.Popen([sys.executable, "-c", code, str(go), str(k), str(rounds)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
          for k in range(n)]
    return go, ps


def finish(ps):
    outs = [p.communicate(timeout=120) for p in ps]
    for p, (out, err) in zip(ps, outs):
        assert p.returncode == 0, f"process failed ({p.returncode}): {out}{err}"
    return [o for o, _ in outs]


def parallel_vault(tmp, notes=8):
    root = init_vault(tmp)
    for i in range(notes):
        add_note(root, f"note-{i}", project="par", title=f"Measurement of heat zq{i}", cue=f"heat cue zq{i}", gist=f"Gist of zq{i}.")
    return root


@pytest.fixture(scope="module")
def captured(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("parallel-captures")
    def make():
        root = init_vault(tmp)
        go, ps = start(root, CAPTURER, tmp, 4, 6)
        go.write_text("")
        return World(root=root, outs=finish(ps))

    return shared(tmp_path_factory, "parallel-captures", make)


def test_parallel_captures_are_all_kept(captured):
    """Four sessions capture at the same moment (some with the very same text): every capture is a line with its own id."""
    root, outs = captured.root, captured.outs
    assert outs == ["bad 0\n"] * 4, outs
    raw = Vault(root).rows(inbox.INBOX, 5)
    ids = [r[0] for r in raw]
    assert len(raw) == 48 == len(set(ids)), f"{len(raw)} rows for 48 captures, {len(set(ids))} different ids"
    assert len(inbox.lines(Vault(root))) == 48 and all(r[4].strip() for r in raw)


@pytest.fixture(scope="module")
def race(tmp_path_factory):
    """Three sessions (hook, capture, recall, show) work while a sleep runs in a fourth process."""
    def make():
        tmp = tmp_path_factory.mktemp("parallel-sleep")
        root = parallel_vault(tmp)
        env = dict(os.environ, PYTHONPATH=SRC, SB_VAULT=str(root), SB_TODAY="2026-11-10T10:00", SB_NO_UPDATE="1")
        ready, end = tmp / "ready", tmp / "end"
        sleeper = subprocess.Popen([sys.executable, "-c", SLEEPER_PROC, str(ready), str(end)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        t0 = time.time()
        while not ready.exists() and time.time() - t0 < 60:
            time.sleep(0.01)
        go, ps = start(root, SESSION, tmp, 3, 5)
        go.write_text("")
        outs = finish(ps)
        end.write_text("")
        sout, serr = sleeper.communicate(timeout=120)
        return World(root=root, outs=outs, sleeper=(sleeper.returncode, sout, serr))

    return shared(tmp_path_factory, "parallel-sleep", make)


def test_sessions_working_during_a_running_sleep_hear_no_sleep_due(race):
    assert race.sleeper[0] == 0, race.sleeper
    assert race.outs == ["bad 0 due 0\n"] * 3, f"(bad = failed calls, due = hooks that said 'sleep due' during the sleep) {race['outs']}"


def test_parallel_sessions_during_a_sleep_lose_no_capture(race):
    n = len(inbox.lines(Vault(race.root)))
    assert n == 15, f"{n} inbox lines for 15 captures"


def test_the_logs_stay_whole_when_sessions_and_a_sleep_write_together(race):
    """usage.tsv has only complete rows; every show is given back to the work session; exactly one sleep row."""
    v = Vault(race.root)
    text = (v.sb_dir / "usage.tsv").read_text(encoding="utf-8")
    torn = [ln for ln in text.splitlines() if len(ln.split("\t")) != 4]
    assert not torn, f"{len(torn)} torn rows in usage.tsv, first: {torn[0]!r}"
    work = sum(r[1:3] == ["work", "show"] for r in v.rows("usage.tsv", 4))
    assert work == 15, f"{work} work rows of use for 15 shows"
    assert len(v.rows("sleep.tsv", 3)) == 1 and not (v.sb_dir / SLEEPING).exists()


def test_parallel_sleep_begins_make_exactly_one_sleep(tmp_path):
    """Six sessions hear 'sleep due' and begin at the same moment: one sleeps, the others are refused, one begin row."""
    root = parallel_vault(tmp_path)
    go, ps = start(root, BEGINNER, tmp_path, 6, 0)
    go.write_text("")
    outs = [p.communicate(timeout=120)[0].strip().splitlines()[-1] for p in ps]
    assert Counter(outs)["rc 0"] == 1, f"{Counter(outs)['rc 0']} sleeps began: {outs}"
    begins = [r for r in Vault(root).rows("usage.tsv", 4) if r[2] == "begin"]
    assert len(begins) == 1, f"{len(begins)} begin rows"
    code, out, err = sim.sb(root, "sleep", "done", "the one sleep")
    assert code == 0 and len(Vault(root).rows("sleep.tsv", 3)) == 1, (out, err)


# ---- the clock (Z6) -------------------------------------------------------------------------------------------------

def date_only(mp):
    """The clock of the process gives a date and no time of day (SB_TODAY=YYYY-MM-DD)."""
    mp.setattr(sim.Life, "clock_at", lambda self, t: os.environ.__setitem__("SB_TODAY", t.strftime("%Y-%m-%d")))
    mp.setattr(sim.Life, "clock", lambda self, day, hour, minute=0: os.environ.__setitem__("SB_TODAY", day.isoformat()))


dateonly = fixture(days=5, load=const(**HEAVY), sessions=["09:00", "14:00", "21:00"], unchecked=30, log=[LOG_ROW], patch=date_only)


def test_a_date_without_time_of_day_still_gives_a_rhythm(dateonly):
    """SB_TODAY with a date only (noon): never two sleeps at the same stamp, at most three a day, one every few days."""
    rows = Vault(dateonly.root).rows("sleep.tsv", SLEEP_FIELDS)[1:]
    stamps = [r[0] for r in rows]
    assert len(rows) >= 2, f"{len(rows)} sleeps in 5 days: the rhythm stalled\n{chart(dateonly)}"
    assert len(set(stamps)) == len(stamps), f"two sleeps carry the same stamp: {Counter(stamps).most_common(2)}"
    per = Counter(s[:10] for s in stamps)
    assert max(per.values()) <= 3, f"{max(per.values())} sleeps on one day: {per}"
    days = sorted(date.fromisoformat(s[:10]) for s in stamps)
    assert all((b - a).days <= FEW_DAYS.days for a, b in zip(days, days[1:])), f"sleeps on {[str(d) for d in days]}"
    never_without_work(dateonly)


backward = fixture(days=6, load=const(**HEAVY), sessions=["09:00", "14:00", "21:00"], clock_shift={2: -30}, unchecked=30, log=[LOG_ROW])


def test_a_clock_that_jumps_back_a_day_and_a_half_is_no_sleep_storm(backward):
    """The clock falls back by 30 hours on day 2: no day has more than three sleeps, none begins without work."""
    for d in backward.days:
        assert d["sleeps"] <= 3, f"day {d['d']} has {d['sleeps']} sleeps\n{chart(backward)}"
    never_without_work(backward)


def test_after_a_clock_jump_back_the_rhythm_is_normal_within_a_day(backward):
    """From the first session on the clock is right again, sleeps are an interval apart and none is overdue."""
    after = datetime.combine(START + timedelta(days=3), datetime.min.time())
    ds = [r for r in backward.recs if r["at"] >= after and not r["abandoned"]]
    assert len(ds) >= 1, f"no sleep on days 3 to 5\n{chart(backward)}"
    for a, b in zip(ds, ds[1:]):
        assert GAP <= b["at"] - a["done_at"] <= FEW_DAYS, f"sleeps {a['i']} and {b['i']} are {b['at'] - a['done_at']} apart\n{chart(backward)}"
    first = ds[0]["at"] - after
    assert first <= timedelta(hours=24), f"the first sleep after the jump is {first} after the clock was right again\n{chart(backward)}"


def test_a_clock_set_back_an_hour_does_not_start_a_second_sleep_at_once(tmp_path):
    """Winter time: a sleep ends at 02:40, the clock goes back to 02:10: no 'sleep due' within the hour that follows."""
    life = sim.make_life(tmp_path, notes=10, unchecked=60, sleep_minutes=40, sessions=["02:00"], log=[("2026-11-01T12:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0)])
    life.clock_at(datetime(2026, 11, 2, 2, 0))
    assert life.due(), "no sleep is due at 02:00: the scenario is void"
    r = life.sleep(Sleeper("nap", cap=5, skip=("condense", "forget")))
    assert r["done_at"] == datetime(2026, 11, 2, 2, 40)
    life.clock_at(datetime(2026, 11, 2, 2, 10))
    waiting, full = sum(life.queues().values()), total_budget(Vault(life.root))
    assert waiting >= full, f"{waiting} waiting against a full plan of {full}: the scenario is void"
    out = sim.run(life.root, "hook", "session-start")
    assert "sleep due" not in out, f"the clock went from 02:40 back to 02:10 and the hook says: {out.strip()} ({waiting} waiting)"


future = fixture(days=4, load=const(**REAL), sessions=["09:00", "14:00", "21:00"], unchecked=30,
                 log=[LOG_ROW, ("2026-11-20T10:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0), ("2027-03-01T10:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0)])


def test_log_rows_dated_in_the_future_do_not_stop_the_sleeps(future):
    """Two rows of sleep.tsv lie after today (a wrong clock once): the sleeps go on as if they were not there."""
    sleeps_every_few_days(future)
    rhythm(future)
    assert "last sleep:" in sim.run(future.root, "stats")


def test_a_sleep_over_midnight_expires_no_line_the_plan_did_not_call_due(tmp_path):
    """A line that is 30 days old (not yet due) when the plan is made must not expire at `done` after midnight, unseen
    as due and undecided: the sleeper judged it on the old day."""
    life = sim.make_life(tmp_path, notes=10, sleep_minutes=60)
    life.clock(START - timedelta(days=30), 12)
    for _ in range(8):
        life.capture()
    life.clock_at(datetime(2026, 11, 2, 23, 30))
    r = life.sleep(Sleeper("slow", cap=2, skip=("condense", "forget", "verify")))
    assert r["done_at"].date() == START + timedelta(days=1) and r["listed"]["due"] == 0, "scenario is void"
    assert r["expired"] == 0, f"{r['expired']} of {r['listed']['inbox']} listed lines expired at {r['done_at']}, none was due when the plan was made ({r['listed']['due']} due)"
