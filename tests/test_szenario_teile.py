"""Everyday scenarios for the parts of a sleep (inbox, verify, forget, condense, dream) and the feedback between them.

The user wants no queue, no part starved, nothing that runs away by itself. The goals use fixed limits and what a sleeper
visibly does, never sb's own numbers (budgets, C, T, F):
- Z3: every part with waiting work gets at least one item in every sleep, the dream in every third sleep;
- Z8: used notes are never forgetting candidates, a wave after an import is gone within a week, a kept note does not
  come back in every sleep;
- Z5: runs of three to four weeks with the real clock: parked notes, finished plans, a sleeper that marks nothing or marks blindly and
  quiet weeks never turn into a permanent sleep rhythm or shrink what a plan offers.
A scenario runs once for all workers (lock file and pickle, as in test_alltag.py); each test checks one goal on it.
"""
import fcntl
import os
import pickle
import re
from dataclasses import dataclass
from datetime import date, timedelta

import pytest
import sim
from sim import Sleeper
from test_alltag import deadline_kept

from scientific_brain import usage
from scientific_brain.vault import Vault

GAP = timedelta(hours=usage.GAP_HOURS)
SESS3 = ["09:00", "14:00", "20:00"]
SESS2 = ["09:00", "17:00"]
FIRST = 2  # sleeps before sb can have seen what a sleeper does; later ones must serve every part


def const(**kw):
    return lambda d, day: dict(kw)


def per_day(*captures, **base):
    """Captures by day (the last value repeats), the rest constant."""
    return lambda d, day: dict(base, captures=captures[min(d, len(captures) - 1)])


class VetoLife(sim.Life):
    """A life whose sleeper vetoes 84 % of the forgetting candidates, archives the others, drops each inbox line and
    marks each verify note: one sleep goes begin, plan, work, check, done."""

    def sleep(self, sl, nth=1):
        v, root, i, day = self.root, Vault(self.root), len(self.recs), self.at().date()
        rec = dict(i=i, at=self.at(), day=day, nth=nth, abandoned=False, before=sim.backlog(root, day), idle=False)
        sim.run(v, "sleep", "begin")
        sec = sim.sections(sim.run(v, "sleep", "plan"))
        lines = [m[1] for ln in sec[1] if (m := sim.LINE.match(ln))]
        cands = [m[1] for ln in sec[3] if (m := re.match(r"^- (\S+) \[", ln))]
        items = [m[1] for ln in sec[4] if (m := re.match(r"^- (\S+) \((?:new|changed|R=)", ln))]
        for x in lines:
            sim.run(v, "inbox", "resolve", x, "--drop")
        vetoed = []
        for s in cands:
            if self.rng.random() < 0.84:
                sim.run(v, "sleep", "veto", s, f"{' '.join(sim.title_words(v, s))} is needed for the next measurement")
                vetoed.append(s)
            else:
                sim.run(v, "archive", s, "--why", "faded")
        sim.verified(v, items)
        assert " 0 errors" in sim.run(v, "check")
        rec.update(forget=cands, vetoed=vetoed, idle=not (lines or cands or items))
        self.clock_at(rec["at"] + timedelta(minutes=self.sleep_minutes))
        sim.run(v, "sleep", "done", f"veto sleep {i}")
        rec["done_at"] = self.at()
        self.recs.append(rec)
        self.busy = max(self.busy, self.at())
        return rec


# ---- scenarios ------------------------------------------------------------------------------------------------------

def show_used(life):
    """Ten of the notes that are forgetting candidates at the start are used today (a `show` in a work session)."""
    life.used = sorted(life.fading)[:10]
    for s in life.used:
        sim.run(life.root, "show", s)


def plant_pairs(life, n=30):
    """n near duplicate pairs, all new at once (an import): same title and cue words, one unique tag each."""
    life.pairs = []
    for k in range(n):
        t, c, g = (" ".join(life.vocab.pick(life.rng, m)) for m in (4, 3, 12))
        for x in "ab":
            sim.write_note(life.root, f"pair-{k:02d}{x}", "heat", "finding", f"{t} zq{k}{x}", c, g, (life.start - timedelta(days=1)).isoformat())
        life.pairs.append((f"pair-{k:02d}a", f"pair-{k:02d}b"))


REAL = Sleeper("real", cap=25)  # median real throughput is 15 items a sleep
REAL_HONEST = Sleeper("real, says why it ended", cap=25, says="honest")
DREAMER = Sleeper("gives up on long lists, dreams", give_up=(20, 3), dream=True)
QUIET = dict(captures=1)


def quiet_load(d, day):
    return QUIET if d % 5 == 2 else {}


# name -> days, load, sleeper and start vault; prep(life) before the first day
SCEN = {
    "flood_cap": dict(days=6, load=per_day(20, 35, 51, 40, 25, 20, news=3), sleeper=REAL, fade=[2] * 6, notes=15, sessions=SESS3),
    "flood_cap_honest": dict(days=6, load=per_day(20, 35, 51, 40, 25, 20, news=3), sleeper=REAL_HONEST, fade=[2] * 6, notes=15,
                             sessions=SESS3),
    "flood_cap_choice": dict(days=6, load=per_day(20, 35, 51, 40, 25, 20, news=3), sleeper=Sleeper("real, always says choice", cap=25,
                             says="always_choice"), fade=[2] * 6, notes=15, sessions=SESS3),
    "flood_dream": dict(days=6, load=per_day(20, 35, 51, 40, 25, 20, news=3), sleeper=DREAMER, fade=[2] * 6, notes=15, sessions=SESS3),
    "wave": dict(days=11, load=const(captures=4, news=2), sleeper=REAL, forget=50, fade=[0, 0, 0, 50] + [1] * 7, notes=15,
                 sessions=SESS3, prep=show_used),
    "veto": dict(days=30, load=const(captures=2, news=1), sleeper=Sleeper("vetoes"), forget=50, notes=15, sessions=["10:00"],
                 cls=VetoLife),
    "pairs": dict(days=8, load=const(captures=3, news=1), sleeper=REAL, notes=15, sessions=SESS3, prep=plant_pairs),
    "parked": dict(days=30, load=const(captures=2, news=3), sleeper=Sleeper("parks", park=2, cap=20), notes=8, unchecked=30,
                   sessions=SESS2),
    "finished": dict(days=21, load=const(captures=14, news=8), sleeper=Sleeper("diligent"), notes=5, sessions=SESS2),
    "blind": dict(days=30, load=const(captures=3, news=2), sleeper=Sleeper("marks all"), notes=8, unchecked=10, sessions=SESS2),
    "nothing": dict(days=21, load=const(captures=3, news=2), sleeper=Sleeper("marks nothing", skip=("verify",)), notes=8,
                    unchecked=10, sessions=SESS2),
    "quiet": dict(days=30, load=quiet_load, sleeper=Sleeper("diligent"), notes=6, unchecked=2, inbox=1, sessions=["10:00"]),
}


@dataclass
class Run:
    """What a finished scenario leaves: sleep records, end-of-day queues, sessions, the plan of each sleep, extras."""
    recs: list
    days: list
    start: date
    sessions: list
    plans: list
    extra: dict


def build(factory, name) -> Run:
    sc = dict(SCEN[name])
    days, load, sleeper = sc.pop("days"), sc.pop("load"), sc.pop("sleeper")
    prep, cls = sc.pop("prep", None), sc.pop("cls", None)
    plans, orig = [], sim.run

    def spy(v, *a, **k):
        out = orig(v, *a, **k)
        if a[:2] == ("sleep", "plan"):
            plans.append(out)
        return out
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("SB_TODAY", "2026-11-01T12:00")
        life = sim.make_life(factory.mktemp(name), **sc)
        if cls:
            life.__class__ = cls
        if prep:
            prep(life)
        mp.setattr(sim, "run", spy)
        life.live(days, load, sleeper)
    extra = {k: getattr(life, k) for k in ("used", "pairs") if hasattr(life, k)}
    return Run(life.recs, life.days, life.start, life.sessions, plans, extra)


@pytest.fixture
def run(tmp_path_factory):
    """name -> Run, computed once for all workers (a lock file in the shared temp root, results pickled for the others)."""
    def get(name) -> Run:
        shared = tmp_path_factory.getbasetemp().parent / f"teile-{os.environ.get('PYTEST_XDIST_TESTRUNUID') or os.getpid()}"
        shared.mkdir(exist_ok=True)
        with open(shared / f"{name}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            out = shared / f"{name}.pickle"
            if not out.exists():
                out.write_bytes(pickle.dumps(build(tmp_path_factory, name)))
            return pickle.loads(out.read_bytes())
    return get


# ---- helpers --------------------------------------------------------------------------------------------------------

def table(r: Run) -> str:
    """The history for a failure message: one line per sleep, then the queues at the end of each day."""
    out = ["sleep  start        T  before(i/v/f)  listed(i/c/f/v/d)  did(i/c/f/v)  parked dream  units  after(i/v/f)"]
    for x in r.recs:
        if x["abandoned"] or "listed" not in x:
            out.append(f"{x['i']:>4}  {x['at']:%m-%d %H:%M}  before {tuple(x['before'].values())}  forget {len(x.get('forget', ()))}")
            continue
        li, d = x["listed"], x["did"]
        out.append(f"{x['i']:>4}  {x['at']:%m-%d %H:%M} {x['T']:>3}  {tuple(x['before'].values())!s:<14} "
                   f"{(li['inbox'], li['condense'], li['forget'], li['verify'], li['dream'])!s:<18} {tuple(d.values())!s:<13} "
                   f"{x['parked']:>4} {x['dream']['done']:>4}/{x['dream']['listed']:<3} {x['units']:>4}  {tuple(x['after'].values())}")
    out.append("end of day queues (inbox/verify/forget) and sleeps: "
               + " ".join(f"{d['d']}:{d['q_inbox']}/{d['q_verify']}/{d['q_forget']}" + "*" * d["sleeps"] for d in r.days))
    return "\n".join(out)


def done(r: Run) -> list:
    return [x for x in r.recs if not x["abandoned"] and "listed" in x]


def plan_sections(r: Run) -> list:
    return [sim.sections(p) for p in r.plans]


def forget_lists(r: Run) -> list:
    return [[m[1] for ln in s[3] if (m := re.match(r"^- (\S+) \[", ln))] for s in plan_sections(r)]


def condense_lists(r: Run) -> list:
    return [[(m[1], m[2]) for ln in s[2] if (m := re.match(r"^- (\S+) ~ (\S+) \(coverage", ln))] for s in plan_sections(r)]


# ---- Z3: every part gets an item in every sleep ---------------------------------------------------------------------

PART_KEYS = {"inbox": "inbox", "verify": "verify", "forget": "forget"}  # backlog queue -> listed and did


@pytest.mark.parametrize("part", PART_KEYS)
def test_a_flood_of_captures_leaves_every_part_a_place_in_the_plan(run, part):
    """20 to 51 inbox lines a day for six days: whenever inbox, verify or forgetting work waits, the plan lists at least
    one item of it, in every sleep."""
    r = run("flood_cap")
    assert sum(x["before"][part] > 0 for x in done(r)) >= 3, f"the scenario never had {part} work waiting\n{table(r)}"
    for x in done(r):
        if x["before"][part] > 0:
            assert x["listed"][PART_KEYS[part]] >= 1, f"sleep {x['i']}: {x['before'][part]} {part} items wait, the plan lists none\n{table(r)}"


SILENT_FORGET = pytest.mark.xfail(strict=True, reason="a sleeper that stops before forgetting and says nothing: the plan learns its pace "
                                  "from the second failing day, but every probe above it puts forgetting last again and the sleeper "
                                  "gets none of it done (FB 2, the order of forget in the plan; with `--out-of-time` it works: "
                                  "flood_cap_honest)")


@pytest.mark.parametrize("name, part", [("flood_cap", "inbox"), ("flood_cap", "verify"), pytest.param("flood_cap", "forget", marks=SILENT_FORGET),
                                        ("flood_cap_honest", "inbox"), ("flood_cap_honest", "verify"), ("flood_cap_honest", "forget")])
def test_a_flood_of_captures_does_not_starve_a_part_of_a_real_sleeper(run, name, part):
    """A sleeper that does 25 items a sleep (inbox first) gets at least one verify and inbox item done in every sleep once
    sb has seen its pace: the inbox does not eat the whole capacity. Forgetting (Z3 as for the dream): every plan with
    candidates lists one, and the sleeper gets one done at least in every third sleep with candidates; it comes last (new
    knowledge before cleanup, sleeper.md), so time may run out before it in a single sleep. Without a word at `sleep done`
    sb cannot tell a sleeper that ran out of time before forgetting from one that stopped by choice: forgetting stays
    last under a constant flood and gets no item done in three sleeps (flood_cap, a known limit, FB 2); a sleeper that
    says it ran out of time (flood_cap_honest) has forgetting served at once."""
    r = run(name)
    ds = done(r)[FIRST:]
    if part != "forget":
        for x in ds:
            if x["before"][part] > 0:
                assert x["did"][part] >= 1, f"sleep {x['i']}: {x['before'][part]} {part} items wait, the sleeper did {x['did'][part]} (inbox {x['did']['inbox']}, units {x['units']})\n{table(r)}"
        return
    waiting = [x for x in ds if x["before"]["forget"] > 0]
    for x in waiting:
        assert x["listed"]["forget"] >= 1, f"sleep {x['i']}: {x['before']['forget']} candidates wait, the plan lists none\n{table(r)}"
    for k in range(len(waiting) - 2):
        assert any(x["did"]["forget"] >= 1 for x in waiting[k:k + 3]), f"no forgetting in sleeps {waiting[k]['i']} to {waiting[k + 2]['i']}\n{table(r)}"


def test_the_dream_runs_in_every_third_sleep_although_verify_is_not_finished(run):
    """A sleeper that gives up on verify lists above 20 and dreams only after verify: during a flood it dreams in at least
    one of any three sleeps, so the dream does not wait for an empty verify queue."""
    r = run("flood_dream")
    ds = done(r)
    assert sum(x["listed"]["dream"] > 0 for x in ds) >= 3, f"no dream pairs were offered\n{table(r)}"
    for k in range(len(ds) - 2):
        w = ds[k:k + 3]
        if any(x["listed"]["dream"] for x in w):
            assert sum(x["dream"]["done"] for x in w) >= 1, \
                f"sleeps {w[0]['i']}..{w[-1]['i']}: dream pairs {[x['listed']['dream'] for x in w]} offered, none dreamed (open verify {[x['verify_open'] for x in w]})\n{table(r)}"


def test_verify_stays_served_while_the_sleeper_gives_up_on_long_lists(run):
    """The same flood and a sleeper that does 3 notes when the list is above 20: it gets verify items in every sleep and is
    offered lists it can finish in at least two of three sleeps (a plan it gives up on feeds neither verify nor the dream)."""
    r = run("flood_dream")
    ds = done(r)[FIRST:]
    for x in ds:
        if x["before"]["verify"] > 0:
            assert x["verify_done"] >= 1, f"sleep {x['i']}: {x['before']['verify']} unchecked wait, none checked\n{table(r)}"
    gave = sum(x["gave_up"] for x in ds)
    assert gave * 3 <= len(ds), f"the sleeper gave up on the verify list in {gave} of {len(ds)} sleeps (lists {[x['verify_planned'] for x in ds]})\n{table(r)}"


# ---- forget: wave after an import, used notes, vetoes -------------------------------------------------------------------

def test_a_forgetting_wave_after_an_import_is_gone_within_a_week(run):
    """50 candidates at the start and 50 more on day 3: a sleeper of 25 items a sleep has emptied the forget queue a week
    after the second wave."""
    r = run("wave")
    last = r.days[3 + 7]
    assert last["q_forget"] <= 2, f"{last['q_forget']} candidates still wait on day {last['d']}\n{table(r)}"


def test_a_forgetting_wave_does_not_starve_inbox_and_verify(run):
    """While 100 notes fade, inbox and verify keep a place in every plan, and a 25-item sleeper does at least one item
    of each once it has been seen."""
    r = run("wave")
    for x in done(r):
        for part, key in (("inbox", "inbox"), ("verify", "verify")):
            if x["before"][part] > 0:
                assert x["listed"][key] >= 1, f"sleep {x['i']}: {x['before'][part]} {part} items wait, the plan lists none\n{table(r)}"
    for x in done(r)[FIRST:]:
        for part in ("inbox", "verify"):
            if x["before"][part] > 0:
                assert x["did"][part] >= 1, f"sleep {x['i']}: {part} waits ({x['before'][part]}), the sleeper did none; forget listed {x['listed']['forget']}\n{table(r)}"


def test_a_note_in_use_is_never_a_forgetting_candidate(run):
    """Ten notes that would fade are used on day 0: no plan of the following days lists any of them."""
    r = run("wave")
    used = set(r.extra["used"])
    assert len(used) == 10
    for k, cands in enumerate(forget_lists(r)):
        hit = used & set(cands)
        assert not hit, f"plan {k} lists used notes as forgetting candidates: {sorted(hit)}\n{table(r)}"


def test_forgetting_candidates_vetoed_at_84_percent_do_not_come_back_every_sleep(run):
    """A sleeper that keeps 84 % of the candidates: the queue still runs out and a note it kept is not offered again within
    30 days (no endless loop of the same decisions; old case: a kept note came back after 22 days)."""
    r = run("veto")
    lists = forget_lists(r)
    vetoed = sum(len(x["vetoed"]) for x in r.recs)
    assert vetoed >= 20, f"only {vetoed} vetoes, the scenario did not test anything\n{table(r)}"
    seen: dict = {}
    for k, cands in enumerate(lists):
        for s in cands:
            seen.setdefault(s, []).append(k)
    again = {s: ks for s, ks in seen.items() if len(ks) > 1}
    assert not again, f"{len(again)} candidates were listed in more than one sleep, e.g. {dict(list(again.items())[:5])}\n{table(r)}"
    assert r.days[-1]["q_forget"] <= 2, f"{r.days[-1]['q_forget']} candidates still wait on the last day\n{table(r)}"


def test_vetoes_do_not_make_the_sleeper_sleep_again_and_again(run):
    """No sleep without work and at most three a day while the candidates are vetoed; the number of sleeps falls once the
    queue is empty."""
    r = run("veto")
    assert not [x["i"] for x in r.recs if x["idle"]], f"idle sleeps\n{table(r)}"
    assert max(d["sleeps"] for d in r.days) <= 3, table(r)
    gaps = [b["at"] - a["done_at"] for a, b in zip(r.recs, r.recs[1:])]
    assert all(g >= GAP for g in gaps), f"sleeps less than {GAP} apart: {[str(g) for g in gaps if g < GAP]}\n{table(r)}"
    late = sum(d["sleeps"] for d in r.days[-10:])
    assert late <= 5, f"{late} sleeps on the last ten days, after the candidates were settled\n{table(r)}"


# ---- condense ------------------------------------------------------------------------------------------------------

def test_thirty_near_duplicate_pairs_at_once_are_all_listed_within_a_week(run):
    """An import brings 30 near-duplicate pairs: each pair is listed in some plan within eight days."""
    r = run("pairs")
    listed = {frozenset(p) for ps in condense_lists(r) for p in ps}
    miss = [p for p in r.extra["pairs"] if frozenset(p) not in listed]
    assert not miss, f"{len(miss)} of 30 planted pairs never listed in {len(r.recs)} sleeps (first {miss[:3]})\n{table(r)}"


def test_a_burst_of_pairs_does_not_push_out_inbox_and_verify(run):
    """While 30 pairs wait for condense, inbox and verify items are listed in every sleep and a 25-item sleeper gets
    at least one done of each."""
    r = run("pairs")
    assert sum(x["listed"]["condense"] for x in done(r)) >= 5, f"condense work never appeared\n{table(r)}"
    for x in done(r):
        for part in ("inbox", "verify"):
            if x["before"][part] > 0:
                assert x["listed"][part] >= 1, f"sleep {x['i']}: {x['before'][part]} {part} items wait, none listed ({x['listed']['condense']} pairs)\n{table(r)}"
    for x in done(r)[FIRST:]:
        for part in ("inbox", "verify"):
            if x["before"][part] > 0:
                assert x["did"][part] >= 1, f"sleep {x['i']}: {part} waits ({x['before'][part]}), the sleeper did none; condense listed {x['listed']['condense']} pairs\n{table(r)}"


# ---- feedback over 30 days with the real clock ------------------------------------------------------------------------

def work_done(x) -> int:
    """Items the sleeper itself worked on in a sleep (a parked note counts)."""
    return sum(x["did"].values()) + x["parked"]


def plans_offer_what_was_done(r: Run, first=FIRST):
    """After a sleep that got through its plan, the next plan offers at least what the best of the last three sleeps
    worked on, or all that waits: a measure that learns from what is left over would let it fall."""
    ds = done(r)
    for k in range(first, len(ds)):
        got = max(work_done(x) for x in ds[max(0, k - 3):k])
        waiting = sum(ds[k]["before"].values())
        assert ds[k]["touched"] >= min(got, waiting), \
            f"sleep {ds[k]['i']} plans {ds[k]['touched']} items, the sleeper worked on up to {got} in the last three, {waiting} wait\n{table(r)}"


def no_permanent_sleep(r: Run, per_day_max: float, skip_days=5):
    """No sleep without work, none within five hours of another, at most three a day, and over the days after the first
    few no more than per_day_max sleeps a day on average."""
    assert not [x["i"] for x in r.recs if x["idle"]], f"sleeps without work: {[x['i'] for x in r.recs if x['idle']]}\n{table(r)}"
    gaps = [(a["i"], b["at"] - a["done_at"]) for a, b in zip(done(r), done(r)[1:])]
    assert all(g >= GAP for _, g in gaps), f"sleeps less than {GAP} apart after {[i for i, g in gaps if g < GAP]}\n{table(r)}"
    assert max(d["sleeps"] for d in r.days) <= 3, table(r)
    rest = r.days[skip_days:]
    rate = sum(d["sleeps"] for d in rest) / len(rest)
    assert rate <= per_day_max, f"{rate:.2f} sleeps a day after day {skip_days} (limit {per_day_max})\n{table(r)}"


def test_parked_notes_do_not_cut_what_a_plan_offers(run):
    """Notes that cannot be verified and are parked (half of the new ones) are no reason to offer less: plans offer what the
    sleeper got through lately (old case: the budget fell from 40 to 10 while the sleeper did 31)."""
    r = run("parked")
    assert sum(x["parked"] for x in done(r)) >= 20, f"too few parked notes\n{table(r)}"
    plans_offer_what_was_done(r)


def test_parked_notes_do_not_keep_the_sleeper_awake_or_the_queue_standing(run):
    """Parked notes are not waiting work: no sleep without work, an ordinary rhythm, and the verify queue (parked notes
    left out) does not keep growing."""
    r = run("parked")
    no_permanent_sleep(r, 1.5)
    mid, end = max(d["q_verify"] for d in r.days[8:19]), max(d["q_verify"] for d in r.days[19:])
    assert end <= mid + 3, f"the verify queue peaks at {mid} on days 8 to 18 and at {end} on days 19 to 29 (it should not grow)\n{table(r)}"


def test_finished_plans_do_not_push_the_sleep_threshold_up(run):
    """A sleeper that finishes every plan on a busy load, three weeks: sleeps come as often in the last week as in the first
    (old case: the threshold grew from 40 to 200 and sleeps were six days apart)."""
    r = run("finished")
    ds = done(r)
    gaps = [b["at"] - a["done_at"] for a, b in zip(ds, ds[1:])]
    assert max(gaps) <= timedelta(days=2), f"longest gap between sleeps {max(gaps)}\n{table(r)}"
    waiting = [sum(x["before"].values()) for x in ds[3:]]
    assert max(waiting) <= 60, f"up to {max(waiting)} items waited when a sleep began\n{table(r)}"
    first, last = sum(d["sleeps"] for d in r.days[:7]), sum(d["sleeps"] for d in r.days[-7:])
    assert last >= 0.6 * first, f"{first} sleeps in the first seven days, {last} in the last seven\n{table(r)}"


@pytest.mark.parametrize("name", ["blind", "nothing"])
def test_a_sleeper_that_marks_blindly_or_marks_nothing_causes_no_permanent_sleep(run, name):
    """Three weeks with a sleeper that marks every note verified without a check, or leaves verify untouched: no sleep
    without work, none within five hours of another (the user's limit: at most one sleep every 5 h), at most three a day."""
    r = run(name)
    no_permanent_sleep(r, 3.0, skip_days=7)


def test_quiet_weeks_sleep_rarely_but_at_the_latest_after_seven_days(run):
    """Thirty days with a capture every fifth day: few sleeps, each with work waiting or after a week; no session more than
    a week after the last sleep passes without one while something waits."""
    r = run("quiet")
    assert len(r.recs) <= 6, f"{len(r.recs)} sleeps in 30 quiet days\n{table(r)}"
    for x in done(r):
        week = x["last"] is None or (x["day"] - x["last"].date()).days > usage.WEEK
        assert week or sum(x["before"].values()) > 0, f"sleep {x['i']} at {x['at']} with nothing waiting\n{table(r)}"
    late = [s for s in r.sessions if s["waiting"] and s["since"] is not None and s["since"] > 24 * (usage.WEEK + 1) and not s["due"]]
    assert not late, f"{len(late)} sessions {late[0]['since'] / 24:.1f} days after the last sleep with {late[0]['waiting']} items waiting and no sleep\n{table(r)}"


@pytest.mark.parametrize("name", ["veto", "parked", "blind", "quiet"])
def test_every_new_note_of_a_month_is_checked_within_14_days(run, name):
    """Z2 in the 30-day lives (a sleeper who vetoes, one who parks, one who marks blindly, quiet days): at the end of no day is
    a note that changed more than 14 days ago still unchecked, parked notes apart."""
    r = run(name)
    deadline_kept(r, show=table)
