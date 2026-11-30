"""Scenario tests, package 1: throughput and queues. A sleeper with a realistic cost per note type and a real workload.

The goals use fixed limits from the user's side (never sb's own numbers):
- Z1 no jam: with reserve, the verify and inbox queues at the end of a day stay under two days of the usual inflow from day 7 on,
  and after a burst within 5 days;
- Z2 deadline: every new note is checked (or parked) within 14 days, no inbox line expires;
- Z4 feasible plans: a sleeper that gives up on long lists builds no backlog and gets 80 % of the work done;
- Z5 rhythm: at most 3 sleeps a day, none without work, none within an hour of another.
"""
import fcntl
import os
import pickle
from dataclasses import dataclass
from datetime import date, timedelta

import pytest
import sim
from sim import Sleeper
from test_alltag import REAL_LOG, inbox_never_expires, table, verify_gets_room

COST = {"derivation": 5, "source": 5}  # units a verify item costs the real sleeper; everything else costs 1
CAP = 40  # units per sleep: with two sleeps a day about twice the inflow of REAL
REAL = dict(captures=16, news=4, edits=2, recalls=0)  # the real day (inbox 16, new notes 4.2); no recalls: they cost time and touch no queue
MIX = {"finding": 45, "source": 17, "question": 10, "decision": 9, "concept": 4, "derivation": 3}  # real mix of new notes
HEAVY_MIX = {"derivation": 40, "source": 30, "finding": 30}
PAPER_MIX = {"source": 40, "derivation": 30, "finding": 20, "concept": 10}
# sleep.tsv rows of 2026-11-28 and 29 (the last three), text blanked: the jam that nobody saw
LOG_28 = [
    ('2026-11-28T08:04', 8, 3, 1, 0, 5, 0, 's', 30, 0, 0, 30, 8, 0, 17, 17, 0, 30, 5, 0, 0, 44, 0, 0, 43, 0),
    ('2026-11-28T17:55', 4, 4, 0, 1, 0, 0, 's', 48, 42, 0, 48, 4, 0, 60, 44, 42, 48, 0, 0, 0, 46, 0, 0, 0, 0),
    ('2026-11-29T10:43', 2, 2, 0, 0, 0, 0, 's', 48, 44, 0, 48, 2, 0, 60, 46, 44, 48, 0, 0, 0, 44, 0, 0, 0, 0),
]
ALLOWED = 2  # sleeps a day the sleeper is credited with when the reserve is computed (the rhythm allows three)
DEADLINE = 14  # days until a new note is checked
SESSIONS = ["11:30", "14:00", "17:00", "21:00"]  # the day of the replay: after the last real sleep at 10:43
STRONG, WEAK = 60, 15  # alternating days: the average is 37 units a sleep


def const(**kw):
    return lambda d, day: dict(kw)


def sleeper(cap=CAP, **kw):
    return Sleeper("real", cap=cap, cost=COST, **kw)


def bump(d, **extra):
    return lambda dd, day: dict(REAL, **(extra if dd == d else {}))


# name -> days, load, sleeper; burst: day of a flood or of the standing backlog (Z1 holds 5 days later); seed: (n, age, mix) old unchecked notes
SCENARIOS = {
    "ok": dict(days=10, load=const(**REAL), sleeper=sleeper(), burst=None),
    "giveup": dict(days=10, load=const(**REAL), sleeper=sleeper(give_up=(20, 3)), burst=None),
    "flood": dict(days=9, load=bump(1, captures=51), sleeper=sleeper(), burst=1),
    "paper": dict(days=7, load=const(**REAL), sleeper=sleeper(), burst=0, seed=(20, 9, PAPER_MIX)),
    "head": dict(days=7, load=const(**REAL), sleeper=sleeper(head_blocks=True), burst=0, mix=HEAVY_MIX, seed=(12, 9, HEAVY_MIX)),
    "alt": dict(days=10, load=const(**REAL), sleeper=None, burst=None),
    "replay": dict(days=7, load=const(**REAL), sleeper=sleeper(give_up=(20, 3)), burst=0, replay=True),
}


@dataclass
class Run:
    """What a scenario leaves: sleep records, end-of-day queues, notes made (date, type) and each day's load."""
    name: str
    recs: list
    days: list
    start: date
    made: list
    loads: dict
    burst: int | None
    sleeper: Sleeper | None


def build(factory, name) -> Run:
    sc = SCENARIOS[name]
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("SB_TODAY", "2026-11-01T12:00")
        if sc.get("replay"):
            life = sim.make_life(factory.mktemp(name), notes=40, log=REAL_LOG + LOG_28, start=date(2026, 11, 29),
                                 sessions=SESSIONS, fade=[0] + [1] * 20)
            for k in range(46):  # the 46 notes the plan named on 28 and 29 November, a good half of them dear
                life.note("finding" if k % 2 == 0 else ("derivation", "source")[k // 2 % 2], day=date(2026, 11, 28) - timedelta(days=k % 6))
        else:
            life = sim.make_life(factory.mktemp(name), notes=30, fade=[2] * sc["days"])
        if "seed" in sc:
            n, age, mix = sc["seed"]
            for _ in range(n):
                life.note(life.rng.choices(list(mix), list(mix.values()))[0], day=life.start - timedelta(days=age))
        made, loads, orig = [], {}, life.note

        def note(typ=None, day=None, project=None):
            if typ is None:
                mix = sc.get("mix", MIX)
                typ = life.rng.choices(list(mix), list(mix.values()))[0]
            if day is None:
                made.append((life.at().date(), typ))
            return orig(typ, day, project)
        life.note = note
        if name == "alt":  # strong and weak days in turn
            life.sleep = lambda sl, nth=1: sim.Life.sleep(life, sleeper(STRONG if (life.at().date() - life.start).days % 2 == 0 else WEAK), nth)

        def load(d, day):
            loads[d] = sc["load"](d, day)
            return loads[d]
        life.live(sc["days"], load, sc["sleeper"] or sleeper())
    return Run(name, life.recs, life.days, life.start, made, loads, sc["burst"], sc["sleeper"])


def simulate(factory, name) -> Run:
    """Run a scenario once for all workers (a lock file in the shared temp root); the result is pickled for the others."""
    shared = factory.getbasetemp().parent / f"stau-{os.environ.get('PYTEST_XDIST_TESTRUNUID') or os.getpid()}"
    shared.mkdir(exist_ok=True)
    with open(shared / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = shared / f"{name}.pickle"
        if not out.exists():
            out.write_bytes(pickle.dumps(build(factory, name)))
        return pickle.loads(out.read_bytes())


@pytest.fixture
def run(tmp_path_factory):
    return lambda name: simulate(tmp_path_factory, name)


# ---- measures -------------------------------------------------------------------------------------------------------

def made_on(r: Run, d) -> int:
    return sum(1 for day, _ in r.made if day == r.start + timedelta(days=d))


def inflow(r: Run, d, queue) -> int:
    """Items that came into a queue on day d: captures, or new notes (those the sleeper made from the inbox included) and edits."""
    return r.loads[d]["captures"] if queue == "inbox" else made_on(r, d) + r.loads[d]["edits"]


def units_per_day(r: Run, forget=2) -> float:
    """Units of work a day brings: inbox lines, verify cost of the notes made, edits at the mean cost, forgetting candidates."""
    cost = [COST.get(t, 1) for _, t in r.made]
    mean = sum(cost) / len(cost)
    return (sum(x["captures"] + x["edits"] * mean for x in r.loads.values()) + sum(cost)) / len(r.days) + forget


def reserve_holds(r: Run, cap=None):
    """The premise of Z1: the sleeper (units per sleep times the sleeps it is credited with) covers the inflow with 50 % reserve."""
    cap = cap or r.sleeper.cap
    need = 1.5 * units_per_day(r)
    assert cap * ALLOWED >= need, f"{r.name}: the sleeper is too weak for the test ({cap} x {ALLOWED} units a day, need {need:.0f})"


def two_days(r: Run, queue) -> int:
    """Two days of the usual inflow into a queue (twice the median day: a burst does not raise it)."""
    days = sorted(inflow(r, d["d"], queue) for d in r.days)
    return 2 * days[len(days) // 2]


def jam_free(r: Run, first, queues=("verify", "inbox")):
    """From day `first` on, every queue holds at the end of a day no more than two days of the usual inflow."""
    for d in r.days[first:]:
        for k in queues:
            assert d["q_" + k] <= two_days(r, k), \
                f"{r.name} day {d['d']}: the {k} queue holds {d['q_' + k]}, two days of inflow are {two_days(r, k)}\n{table(r)}"


def deadline_kept(r: Run):
    """No unchecked note (and none parked) is older than DEADLINE days at the end of any day."""
    ages = [(d["d"], d["oldest"]) for d in r.days if d["oldest"] is not None and d["oldest"] > DEADLINE]
    assert not ages, f"{r.name}: notes unchecked for more than {DEADLINE} days (day, age): {ages}; oldest by day {[d['oldest'] for d in r.days]}\n{table(r)}"


def rhythm_kept(r: Run):
    """At most 3 sleeps a day, none without work, none within an hour of the one before."""
    for d in r.days:
        assert d["sleeps"] <= 3, f"{r.name} day {d['d']}: {d['sleeps']} sleeps\n{table(r)}"
    assert not [x for x in r.recs if x["idle"]], f"{r.name}: sleeps without work: {[x['i'] for x in r.recs if x['idle']]}\n{table(r)}"
    for a, b in zip(r.recs, r.recs[1:]):
        assert b["at"] - a["at"] >= timedelta(hours=1), f"{r.name}: sleeps {a['i']} and {b['i']} start {b['at'] - a['at']} apart\n{table(r)}"


def worked(r: Run, first, last) -> int:
    """Units the sleeper spent on the days first..last."""
    return sum(x["units"] for x in r.recs if first <= (x["day"] - r.start).days <= last)


# ---- a sleeper with reserve ------------------------------------------------------------------------------------------

def test_a_sleeper_with_reserve_leaves_no_jam(run):
    """A realistic week: 16 captures, 4 new notes a day, derivations and sources cost 5 units, the rest 1. The sleeper covers
    the inflow with reserve, so the queues stay small."""
    r = run("ok")
    reserve_holds(r)
    jam_free(r, 7)
    inbox_never_expires(r)


# ---- a sleeper that gives up on long lists ----------------------------------------------------------------------------

def test_a_sleeper_that_gives_up_on_long_lists_builds_no_backlog(run):
    """The sleeper looks at 3 notes when the list holds more than 20 (28/29 November: plan 46, 2 or 3 done). sb has to offer
    plans it manages, so the verify queue stays under two days of the usual inflow."""
    r = run("giveup")
    reserve_holds(r)
    jam_free(r, 7, ("verify",))


def test_plans_stay_within_the_reach_of_a_sleeper_that_gives_up(run):
    """After a few sleeps no plan lists more verify notes than the sleeper takes on (20)."""
    r = run("giveup")
    late = [x for x in r.recs if x["i"] >= 3]
    over = [(x["i"], x["verify_planned"]) for x in late if x["verify_planned"] > 20]
    assert len(over) <= len(late) // 5, f"{len(over)} of {len(late)} plans after the third sleep list more than 20 verify notes (sleep, listed): {over}\n{table(r)}"


def test_a_sleeper_that_gives_up_gets_most_of_the_work_done(run):
    """Over days 4 to 9 the sleeper that gives up spends at least 80 % of the units of the same sleeper that does not."""
    giving, steady = worked(run("giveup"), 4, 9), worked(run("ok"), 4, 9)
    assert giving >= 0.8 * steady, f"units worked on days 4 to 9: {giving} against {steady} ({giving / steady:.0%})\n{table(run('giveup'))}"


# ---- bursts ----------------------------------------------------------------------------------------------------------

def test_an_inbox_flood_is_gone_within_five_days(run):
    """51 captures in one day: verify keeps its room meanwhile and both queues are small again five days later."""
    r = run("flood")
    reserve_holds(r)
    verify_gets_room(r)
    jam_free(r, r.burst + 5)
    inbox_never_expires(r)


def test_a_paper_day_is_checked_within_the_deadline(run):
    """20 new notes a week ago, most of them sources and derivations, still unchecked: the queues are small five days later
    and none of the notes is older than 14 days unchecked."""
    r = run("paper")
    reserve_holds(r)
    jam_free(r, r.burst + 5)
    deadline_kept(r)


# ---- uneven sleepers --------------------------------------------------------------------------------------------------

def test_a_sleeper_that_stops_at_a_heavy_note_leaves_no_jam(run):
    """The notes are mostly derivations and sources (12 of them waiting, more coming), the sleeper stops at the first one he
    cannot afford. Every sleep still checks something, the queue is small after five days, the deadline holds."""
    r = run("head")
    reserve_holds(r)
    for x in r.recs:
        if x["before"]["verify"] > 0:
            assert x["verify_done"] > 0, f"sleep {x['i']} checked nothing, {x['before']['verify']} notes waited\n{table(r)}"
    jam_free(r, r.burst + 5, ("verify",))
    deadline_kept(r)


def test_strong_and_weak_days_in_turn_leave_no_jam(run):
    """The sleeper manages 60 units on one day and 15 on the next. Plans do not shrink to the weak day's size, so the strong
    day gets its work, and the queues stay under three days of inflow."""
    r = run("alt")
    reserve_holds(r, (STRONG + WEAK) // 2)
    for x in r.recs:
        listed = x["listed"]
        work = listed["inbox"] + 2 * listed["condense"] + listed["forget"] + listed["verify"]
        strong = (x["day"] - r.start).days % 2 == 0
        if strong and x["i"] >= 2:
            assert work >= min(STRONG, sum(x["before"].values())), f"strong sleep {x['i']} is offered {work} items, {sum(x['before'].values())} wait\n{table(r)}"
    for d in r.days[7:]:
        for k in ("verify", "inbox"):
            limit = 3 * two_days(r, k) // 2
            assert d["q_" + k] <= limit, f"day {d['d']}: the {k} queue holds {d['q_' + k]}, three days of inflow are {limit}\n{table(r)}"


# ---- the jam of 28/29 November ----------------------------------------------------------------------------------------

def test_the_real_jam_of_28_november_is_worked_off(run):
    """The real log and 46 unchecked notes (half of them derivations and sources) with the sleeper who gave up at 48:
    the verify queue is under two days of the usual inflow again within five days."""
    r = run("replay")
    assert r.recs[0]["before"]["verify"] >= 46, r.recs[0]["before"]
    jam_free(r, 5, ("verify",))
    inbox_never_expires(r)


# ---- rhythm in all of them -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", SCENARIOS)
def test_rhythm_in_every_scenario(run, name):
    rhythm_kept(run(name))

