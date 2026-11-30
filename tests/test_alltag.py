"""sb in everyday use: days hour by hour with the hook's own due check, then goals, not mechanics.

A scenario is a workload (what happens each day) and a sleeper profile (how a sleep goes); `sim.Life` drives it with
SB_TODAY at real hours and the real due rule. The goals use fixed limits, never sb's own numbers (C, T, F, limits):
- a sleeper with reserve (capacity times allowed sleeps a day above the inflow) leaves no backlog: waiting work at the
  start of a sleep, the queues at the end of a day and the gap between sleeps stay under fixed limits, 30 days long;
  verify is done, not only planned; no new note waits unchecked for more than 14 days (Z2);
- an overloaded sleeper gets the maximum: every session the 5 h rule allows becomes a sleep, a plan lists at least what
  the last sleep got done (counted from the plan text and the sleeper's own work), every part with waiting work has a place
  in every plan (Z3), `sb review` warns; a backlog is allowed there.
"""
import fcntl
import os
import pickle
import random
import time
from dataclasses import dataclass
from datetime import date, timedelta

import pytest
import sim
from sim import Sleeper

from scientific_brain import usage

GAP = timedelta(hours=usage.GAP_HOURS)
NORMAL = dict(captures=5, news=3, edits=2, recalls=2)  # about 15 items a day
BUSY = dict(captures=22, news=12, edits=8, recalls=2)  # about 45 items a day
BUSY30 = dict(captures=18, news=8, edits=6, recalls=2)  # the same kind of day, lighter, for the 30-day run (about 40)
DILIGENT = Sleeper("diligent")
CAP10 = Sleeper("capacity 10", cap=10)
CAP30 = Sleeper("capacity 30", cap=30)


def const(**kw):
    return lambda d, day: dict(kw)


def quiet(d, day):
    r = random.Random(d)
    return dict(captures=r.randint(0, 2), news=r.randint(0, 1))


def burst(base, first, last, **extra):
    """base load, with extra added on days first..last."""
    return lambda d, day: {k: base.get(k, 0) + (extra.get(k, 0) if first <= d <= last else 0) for k in {*base, *extra}}


# the real log of 2026-11-27, from the 14th on (earlier rows carry no plan size); text columns blanked
REAL_LOG = [
    ('2026-11-14T10:40', 27, 23, 3, 8, 0, 0, 's', 40, 9),
    ('2026-11-15T14:22', 17, 7, 0, 2, 0, 0, 's', 31, 13),
    ('2026-11-15T19:55', 2, 2, 0, 1, 0, 0, 's', 18, 9),
    ('2026-11-16T09:31', 3, 3, 0, 1, 0, 0, 's', 10, 5),
    ('2026-11-16T16:44', 5, 5, 0, 2, 0, 0, 's', 10, 2),
    ('2026-11-17T08:21', 7, 7, 0, 1, 0, 0, 's', 10, 1),
    ('2026-11-17T14:03', 12, 8, 0, 1, 0, 0, 's', 12, 0, 0),
    ('2026-11-17T14:38', 7, 6, 0, 0, 0, 0, 's', 11, 0, 4),
    ('2026-11-18T09:28', 4, 3, 0, 1, 0, 0, 's', 15, 0, 4),
    ('2026-11-19T15:25', 19, 14, 0, 1, 0, 0, 's', 24, 0, 0),
    ('2026-11-21T13:06', 19, 15, 1, 3, 2, 0, 's', 30, 0, 0),
    ('2026-11-21T13:12', 0, 0, 0, 0, 2, 0, 's', 23, 5, 0),
    ('2026-11-21T13:15', 0, 0, 0, 0, 0, 0, 's', 17, 7, 0),
    ('2026-11-22T18:42', 17, 9, 0, 0, 0, 0, 's', 38, 21, 0),
    ('2026-11-23T08:27', 2, 2, 0, 1, 1, 0, 's', 15, 0, 2),
    ('2026-11-23T14:48', 9, 6, 0, 2, 1, 0, 's', 21, 7, 0),
    ('2026-11-24T09:08', 5, 3, 0, 1, 1, 0, 's', 14, 0, 0),
    ('2026-11-24T17:06', 10, 4, 0, 0, 1, 0, 's', 17, 0, 0),
    ('2026-11-24T22:58', 5, 5, 0, 1, 1, 0, 's', 19, 0, 0),
    ('2026-11-25T08:29', 3, 3, 0, 1, 3, 0, 's', 19, 0, 1),
    ('2026-11-25T13:33', 20, 14, 0, 3, 0, 0, 's', 21, 0, 0),
    ('2026-11-25T22:47', 21, 18, 0, 11, 0, 0, 's', 22, 0, 0),
    ('2026-11-26T10:40', 10, 10, 0, 0, 2, 0, 's', 16, 0, 7),
    ('2026-11-27T08:53', 3, 3, 0, 1, 3, 0, 's', 23, 2, 1),
    ('2026-11-27T15:25', 4, 3, 0, 2, 3, 0, 's', 25, 17, 0),
    ('2026-11-27T20:42', 10, 10, 0, 3, 0, 0, 's', 10, 0, 0),
]

# name -> workload, sleeper and the vault it starts from
SCENARIOS = {
    "quiet": dict(days=14, load=quiet, sleeper=DILIGENT, fade=[0] * 14),
    "normal_cap10": dict(days=10, load=const(**NORMAL), sleeper=CAP10, fade=[2] * 10),
    "busy_cap10": dict(days=10, load=const(**BUSY), sleeper=CAP10, fade=[4] * 10, review=True),
    "old_inbox": dict(days=8, load=const(**NORMAL), sleeper=DILIGENT, fade=[2] * 8, inbox=8, inbox_age=(31, 32)),
    "flood": dict(days=10, load=burst(NORMAL, 0, 4, captures=20), sleeper=DILIGENT, fade=[2] * 10),
    "flood_cap10": dict(days=10, load=burst(NORMAL, 0, 4, captures=20), sleeper=CAP10, fade=[2] * 10, review=True),
    "edit_burst": dict(days=11, load=burst(NORMAL, 3, 3, edits=30), sleeper=DILIGENT, fade=[2] * 11),
    "import": dict(days=11, load=burst(NORMAL, 3, 3, news=200), sleeper=DILIGENT, fade=[2] * 11),
    "forget_wave": dict(days=11, load=const(**NORMAL), sleeper=DILIGENT, fade=[2, 2, 2, 80] + [2] * 7),
    "holiday": dict(days=22, load=const(**NORMAL), sleeper=DILIGENT, fade=[2] * 22, holiday=range(4, 18)),
    "skip_verify": dict(days=12, load=const(**NORMAL), sleeper=Sleeper("skips verify", skip=("verify",)), fade=[2] * 12, review=True),
    "lazy_verify": dict(days=10, load=const(**NORMAL), sleeper=Sleeper("lazy verifier", lazy=0.45), fade=[2] * 10),
    "bad_sleep": dict(days=8, load=const(**BUSY), sleeper=Sleeper("one bad sleep", bad=(2,)), fade=[4] * 8),
    "abandoned": dict(days=10, load=const(**NORMAL), sleeper=Sleeper("abandons the second", abandon=(1,)), fade=[2] * 10),
    "parks": dict(days=10, load=const(**NORMAL), sleeper=Sleeper("parks", park=3), fade=[2] * 10),
    "normal30": dict(days=30, load=const(**NORMAL), sleeper=DILIGENT, fade=[2] * 30),
    "busy30": dict(days=30, load=const(**BUSY30), sleeper=DILIGENT, fade=[4] * 30),
    "real30": dict(days=30, load=const(**NORMAL), sleeper=DILIGENT, fade=[0] + [1] * 29, notes=40, unchecked=60, inbox=7, forget=5,
                   log=REAL_LOG, start=date(2026, 11, 28)),
    "real30_cap25": dict(days=30, load=const(**NORMAL), sleeper=Sleeper("capacity 25", cap=25), fade=[0] + [1] * 29, notes=40,
                         unchecked=60, inbox=7, forget=5, log=REAL_LOG, start=date(2026, 11, 28)),
    "cap30_import": dict(days=30, load=burst(NORMAL, 20, 20, news=150), sleeper=CAP30, fade=[2] * 30),
}
for _sc in SCENARIOS.values():
    _sc.setdefault("notes", 30)  # small vaults keep the 30-day runs fast


@dataclass
class Run:
    """What a finished scenario leaves: sleep records, end-of-day queues and `sb review`."""
    recs: list
    days: list
    start: date
    hours: tuple
    review: str = ""
    sessions: tuple = ()


def simulate(factory, name) -> Run:
    """Run a scenario once for all workers (a lock file in the shared temp root); results are pickled for the others."""
    shared = factory.getbasetemp().parent / f"alltag-{os.environ.get('PYTEST_XDIST_TESTRUNUID') or os.getpid()}"
    shared.mkdir(exist_ok=True)
    with open(shared / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = shared / f"{name}.pickle"
        if not out.exists():
            sc = dict(SCENARIOS[name])
            days, load, sleeper, holiday, review = sc.pop("days"), sc.pop("load"), sc.pop("sleeper"), sc.pop("holiday", ()), sc.pop("review", False)
            with pytest.MonkeyPatch.context() as mp:
                mp.setenv("SB_TODAY", "2026-11-01T12:00")
                life = sim.make_life(factory.mktemp(name), **sc)
                life.live(days, load, sleeper, holiday)
                text = sim.run(life.root, "review") if review else ""
            out.write_bytes(pickle.dumps(Run(life.recs, life.days, life.start, life.hours, text, life.sessions)))
        return pickle.loads(out.read_bytes())


@pytest.fixture
def run(tmp_path_factory):
    return lambda name: simulate(tmp_path_factory, name)


# ---- goals ----------------------------------------------------------------------------------------------------------

MAX_WAITING = 60  # items waiting when a sleep begins: four days of normal inflow, one and a half default plans (B0 is 40)
MAX_QUEUE = 40  # items in one queue at the end of a day: the default plan
SETTLE = 3  # days after a burst until the limits hold again
NORMAL_GAP, BUSY_GAP = timedelta(days=4), timedelta(days=2)  # the default plan over normal inflow is 2.7 days of work
DEADLINE = 14  # days until a new or changed note is checked (Z2)


def table(life) -> str:
    """The history, for the failure message: one line per sleep, one per day."""
    out = ["sleep  start             F   C   T  rooms(i/v/u)  before(i/v/f)  size left  pleft(i/v/u)  after(i/v/f)  learned"]
    for r in life.recs:
        if r["abandoned"]:
            out.append(f"{r['i']:>4}  {r['at']:%m-%d %H:%M}   abandoned: T {r['T']} before {tuple(r['before'].values())}")
            continue
        out.append(f"{r['i']:>4}  {r['at']:%m-%d %H:%M}  {r['F']!s:>3} {r['C']!s:>3} {r['T']:>3}  {tuple(r['room'].values())!s:<13} "
                   f"{tuple(r['before'].values())!s:<14} {r['size']:>4} {r['left']:>4}  {tuple(r['pleft'].values())!s:<13} "
                   f"{tuple(r['after'].values())!s:<13} {r['learned']}")
    out += ["day queues (inbox, verify, forget) and sleeps: "
            + " ".join(f"{d['d']}:{d['q_inbox']}/{d['q_verify']}/{d['q_forget']}" + "*" * d["sleeps"] for d in life.days)]
    return "\n".join(out)


def done(life):
    return [r for r in life.recs if not r["abandoned"]]


def day_no(life, day) -> int:
    return (day - life.start).days


def calm(win, d) -> bool:
    """Do the limits hold on day d? Not during a burst (first, last days) and the SETTLE days after it."""
    return win is None or d < win[0] or d >= win[1] + SETTLE


def keeps_up(life, win, gap):
    """No backlog, by fixed limits: work waiting when a sleep begins, every queue at the end of a day, and the time
    from the end of one sleep to the start of the next stay under them whenever the day is calm."""
    ds = done(life)
    for r in ds:
        if calm(win, day_no(life, r["day"])):
            assert sum(r["before"].values()) <= MAX_WAITING, \
                f"sleep {r['i']} begins with {sum(r['before'].values())} items waiting (limit {MAX_WAITING})\n{table(life)}"
    for a, b in zip(ds, ds[1:]):
        if calm(win, day_no(life, b["day"])):
            assert b["at"] - a["done_at"] <= gap, f"sleeps {a['i']} and {b['i']} are {b['at'] - a['done_at']} apart (limit {gap})\n{table(life)}"
    for d in life.days:
        if calm(win, d["d"]):
            for k in ("inbox", "verify", "forget"):
                assert d["q_" + k] <= MAX_QUEUE, f"day {d['d']}: the {k} queue holds {d['q_' + k]} (limit {MAX_QUEUE})\n{table(life)}"


def queues_under(life, queues, first):
    """From day `first` on, each of the queues holds at most MAX_QUEUE at the end of a day."""
    for d in life.days[first:]:
        for k in queues:
            assert d["q_" + k] <= MAX_QUEUE, f"day {d['d']}: the {k} queue holds {d['q_' + k]} (limit {MAX_QUEUE})\n{table(life)}"


def verify_is_done(life, run):
    """Not `run` sleeps in a row verify nothing (or park) while unchecked notes waited at each of them: it is done, not
    only planned. A sleeper that spends its capacity on earlier phases may need a few sleeps to reach verify."""
    ds = done(life)
    for k in range(len(ds) - run + 1):
        w = ds[k:k + run]
        if all(r["before"]["verify"] > 0 for r in w):
            assert sum(r["did"]["verify"] + r["parked"] for r in w) > 0, \
                f"sleeps {w[0]['i']}..{w[-1]['i']}: {[r['before']['verify'] for r in w]} unchecked notes waited, none was verified\n{table(life)}"


def listed_items(r) -> int:
    """Items a plan lists (counted from its text): inbox lines, forget candidates, notes to check, condense pairs twice."""
    li = r["listed"]
    return li["inbox"] + li["forget"] + li["verify"] + li["hot"] + 2 * li["condense"]


def done_items(r) -> int:
    """Items the sleeper itself worked on in a sleep (a parked note counts, a condense pair twice)."""
    return r["did"]["inbox"] + r["did"]["forget"] + 2 * r["did"]["condense"] + r["verify_done"]


def offers_what_was_done(life, cap=None, logged=False):
    """A plan lists at least what the sleeper got done in the sleep before (or all that waits), whether that sleep was weak,
    lazy or strong: sb does not offer less than the sleeper just managed. A sleeper with capacity cap gets at least cap
    items of work (a condense pair counts two) or all that waits."""
    ds = done(life)
    for a, b in zip(ds, ds[1:]):
        got, waiting = done_items(a), sum(b["before"].values())
        assert listed_items(b) >= min(got, waiting), \
            f"sleep {b['i']} lists {listed_items(b)} items, the sleep before it got {got} done, {waiting} wait\n{table(life)}"
    # A life that starts with a log (logged): the first plans come from what the log told sb before it met this sleeper, so
    # the goal is Z4: the first plan is one the sleeper finishes, and the first week gets at least 80 % of what the sleeper
    # could do; after that week a plan offers at least cap items of work or all that waits. cap is the test's sleeper, not
    # an sb number; without a log the start value already offers it.
    start = 0
    if cap and ds and logged:
        first = ds[0]
        assert 10 * first["left"] <= first["size"], f"the first plan ({first['size']} items) was too long for the sleeper\n{table(life)}"
        wk = [r for r in ds if r["at"] - first["at"] < timedelta(days=7)]
        got, could = sum(done_items(r) for r in wk), sum(min(cap, sum(r["before"].values())) for r in wk)
        assert got >= 0.8 * could, f"the first week got {got} items done of {could} the sleeper could do\n{table(life)}"
        start = len(wk)
    for r in ds[start:] if cap else ():
        lst, waiting = r["listed"], sum(r["before"].values())
        work = lst["inbox"] + 2 * lst["condense"] + lst["forget"] + lst["verify"]
        assert work >= min(cap, waiting), f"sleep {r['i']} lists {work} items of work for a sleeper of {cap}, {waiting} wait\n{table(life)}"


def deadline_kept(life, first=0, show=None):
    """Z2: from day `first` on no note is unchecked for more than 14 days at the end of a day (a parked one is not waiting)."""
    late = [(d["d"], d["oldest"]) for d in life.days[first:] if d["oldest"] is not None and d["oldest"] > DEADLINE]
    assert not late, f"notes unchecked for more than {DEADLINE} days (day, age): {late}; oldest by day {[d['oldest'] for d in life.days]}\n{(show or table)(life)}"


def verify_gets_room(life):
    for r in life.recs:
        if r["before"]["verify"] > 0:
            assert r["room"]["verify"] >= 1 and r["listed"]["verify"] >= 1, \
                f"sleep {r['i']}: {r['before']['verify']} unchecked notes wait, verify room {r['room']['verify']}, listed {r['listed']['verify']}\n{table(life)}"


def gap_kept(life):
    ds = done(life)
    for a, b in zip(ds, ds[1:]):
        assert b["at"] - a["done_at"] >= GAP, f"sleeps {a['i']} and {b['i']} are {b['at'] - a['done_at']} apart\n{table(life)}"


def never_while_idle(life):
    """A sleep comes only with work waiting, or after a week without one."""
    for r in life.recs:
        week = r["last"] is None or (r["day"] - r["last"].date()).days > usage.WEEK
        assert week or sum(r["before"].values()) > 0, f"sleep {r['i']} at {r['at']} with nothing waiting\n{table(life)}"


def inbox_never_expires(life):
    assert sum(r["expired"] for r in done(life)) == 0, f"inbox lines expired undecided\n{table(life)}"
    for r in life.recs:  # what a plan lists is the oldest lines first: due ones before the rest
        want = [x[1] for x in r["undecided"][:len(r["listed"]["ids"])]]
        assert r["listed"]["ids"] == want, f"sleep {r['i']}: the plan did not take the oldest inbox lines first\n{table(life)}"


def worked_per_day(life, days=8) -> float:
    """Items the sleeper itself worked on per day over the first `days` days (what it did, not what the plan counts)."""
    end = life.start + timedelta(days=days)
    return sum(sum(r["did"].values()) for r in done(life) if r["day"] < end) / days


# ---- a sleeper with reserve: no backlog, fixed limits -----------------------------------------------------------------

# name -> (burst days (first, last) or None, longest gap between sleeps on a calm day)
RESERVE = {
    "normal30": (None, NORMAL_GAP), "busy30": (None, BUSY_GAP), "normal_cap10": (None, NORMAL_GAP),
    "real30": ((0, 0), NORMAL_GAP), "real30_cap25": ((0, 0), NORMAL_GAP), "cap30_import": ((20, 20), NORMAL_GAP),
    "flood": ((0, 4), NORMAL_GAP), "edit_burst": ((3, 3), NORMAL_GAP),
    "import": ((3, 3), NORMAL_GAP), "forget_wave": ((3, 3), NORMAL_GAP), "holiday": ((4, 17), NORMAL_GAP),
    "old_inbox": (None, NORMAL_GAP),
}


def no_backlog(life, name):
    keeps_up(life, *RESERVE[name])


def verify_done(life, name):
    verify_gets_room(life)
    verify_is_done(life, 1 if SCENARIOS[name]["sleeper"].cap is None else 4)


def plans_hold(life, name):
    offers_what_was_done(life, SCENARIOS[name]["sleeper"].cap, logged="log" in SCENARIOS[name])
    gap_kept(life)
    inbox_never_expires(life)


CHECKS = dict(backlog=no_backlog, verify=verify_done, plans=plans_hold)


@pytest.mark.parametrize("name", RESERVE)
def test_a_sleeper_with_reserve(run, name):
    """Leaves no backlog (fixed limits), gets verify done, and its plans offer what it got done while the rhythm holds."""
    life = run(name)
    for check in CHECKS.values():
        check(life, name)


@pytest.mark.parametrize("name", [n for n in SCENARIOS if n.endswith("30") or n.endswith("30_cap25") or n == "cap30_import"])
def test_every_new_note_of_a_month_is_checked_within_14_days(run, name):
    """Z2 in the 30-day lives (normal, busy, the real start, a sleeper of 25 units, an import of 150 notes): at the end of
    no day is a note that changed more than 14 days ago still unchecked, parked notes apart."""
    deadline_kept(run(name))


# ---- an overloaded sleeper: the maximum is done -----------------------------------------------------------------------

OVERLOADED = {"flood_cap10": (0, 4), "busy_cap10": None}  # capacity 10 times two sleeps a day is below the inflow


@pytest.mark.parametrize("name", OVERLOADED)
def test_an_overloaded_sleeper_gets_the_maximum(run, name):
    """Every session the 5 h rule allows becomes a sleep while a sleeper's worth of work waits, plans list what the last
    sleep got done, `sb review` warns. A backlog is allowed here."""
    life, cap = run(name), SCENARIOS[name]["sleeper"].cap
    first = done(life)[0]["done_at"]  # before it, nobody knows what the sleeper can do
    idle = [s for s in life.sessions if s["at"] > first and s["waiting"] is not None and s["waiting"] >= cap]
    assert not idle, f"{len(idle)} sessions could sleep with a sleeper's worth waiting, first at {idle[0]['at']} ({idle[0]['waiting']} waiting)\n{table(life)}"
    offers_what_was_done(life, cap)
    gap_kept(life)
    inbox_never_expires(life)
    assert "queue grew" in life.review, life.review


def test_after_the_flood_the_overloaded_sleeper_works_the_backlog_off(run):
    """Once the burst is over the capacity exceeds the inflow (10 times two sleeps against about 16): the total shrinks."""
    life = run("flood_cap10")
    total = [d["q_inbox"] + d["q_verify"] + d["q_forget"] for d in life.days]
    first = OVERLOADED["flood_cap10"][1] + SETTLE
    assert total[-1] < total[first], f"the queues hold {total[first]} on day {first} and {total[-1]} on the last day\n{table(life)}"


# ---- quiet ----------------------------------------------------------------------------------------------------------

def test_quiet_week_sleeps_rarely_and_only_with_work(run):
    life = run("quiet")
    assert all(d["sleeps"] <= 2 for d in life.days), table(life)
    assert len(life.recs) <= 3, f"a quiet fortnight brought {len(life.recs)} sleeps\n{table(life)}"
    gap_kept(life)
    never_while_idle(life)
    inbox_never_expires(life)


# ---- bursts, standing backlog ---------------------------------------------------------------------------------------

def test_inbox_flood_keeps_verify_room(run):
    life = run("flood")
    verify_gets_room(life)  # also during the flood
    inbox_never_expires(life)


def test_old_inbox_lines_are_settled_before_they_expire(run):
    life = run("old_inbox")
    assert sum(r["listed"]["due"] for r in life.recs) >= 8, f"no due line was ever listed\n{table(life)}"
    inbox_never_expires(life)


def test_holiday_first_session_sleeps(run):
    life = run("holiday")
    back = [r for r in life.recs if r["day"] >= life.start + timedelta(days=18)]
    assert back and back[0]["day"] == life.start + timedelta(days=18) and back[0]["at"].hour == life.hours[0], \
        f"no sleep at the first session after the holiday\n{table(life)}"


def test_real_start_of_2026_11_27(run):
    """The real queues (inbox 7, verify 60, forget 5) and the real log, a diligent sleeper: the verify queue is gone
    within two days (at most a day's inflow), then sleeps come at most about twice a day under normal load."""
    life = run("real30")
    assert life.recs[0]["before"] == dict(inbox=7, verify=60, forget=5), life.recs[0]["before"]
    assert life.days[1]["q_verify"] <= 15, f"verify still {life.days[1]['q_verify']} after two days\n{table(life)}"
    late = [d["sleeps"] for d in life.days[2:]]
    assert max(late) <= 2 and sum(late) / len(late) <= 1.5, f"sleeps a day after the backlog: {late}\n{table(life)}"
    late = [d["sleeps"] for d in life.days[4:]]  # the five hour rhythm of a standing backlog is over: sleeps follow the work
    assert sum(late) / len(late) <= 1.0, f"{sum(late)} sleeps in {len(late)} days after the backlog\n{table(life)}"


# ---- sleepers that do not keep up -----------------------------------------------------------------------------------

def test_skipped_verify_does_not_starve_the_rest(run):
    life = run("skip_verify")
    queues_under(life, ("inbox", "forget"), 3)
    for r in life.recs:
        for k, q in (("inbox", "inbox"), ("upkeep", "forget")):
            if r["before"][q] > 0:
                assert r["room"][k] >= 1, f"sleep {r['i']}: no room for {k}\n{table(life)}"
    for r in life.recs:  # verify keeps a place while its queue grows, though nothing of it gets done
        if r["before"]["verify"] > 0:
            assert r["room"]["verify"] >= 1, f"sleep {r['i']}: no room for verify\n{table(life)}"
    assert "verify queue grew" in life.review, life.review


def test_a_lazy_verifier_does_not_cut_the_plans(run):
    life = run("lazy_verify")
    offers_what_was_done(life)
    verify_gets_room(life)
    gap_kept(life)


def test_one_bad_sleep_does_not_shrink_the_next_plan(run):
    """A sleeper who does one item in one sleep: the plan after it lists what he finished before (or all that waits), so the
    next strong sleep is not offered less work than he manages (Z4 asks the same of a sleeper who gives up)."""
    life = run("bad_sleep")
    bad, nxt = life.recs[2], life.recs[3]
    assert done_items(bad) <= 3, f"the bad sleep did {done_items(bad)} items, the scenario is void\n{table(life)}"
    best = max((listed_items(r) for r in life.recs[:2] if done_items(r) >= listed_items(r)), default=0)  # a plan he finished
    assert listed_items(nxt) >= min(best, sum(nxt["before"].values())), \
        f"the plan after the bad sleep lists {listed_items(nxt)} items, a plan of {best} was finished before it, {sum(nxt['before'].values())} wait\n{table(life)}"
    offers_what_was_done(life)
    gap_kept(life)


def test_an_abandoned_sleep_leaves_the_plans_and_the_due_rule_sane(run):
    """A sleep that begins and plans and then stops is no evidence of a weak sleeper: the next plan lists as much as the
    abandoned one (or all that waits), and the next sleep comes within three days."""
    life = run("abandoned")
    ab = life.recs[1]
    assert ab["abandoned"]
    nxt = life.recs[2]
    assert (nxt["day"] - ab["day"]).days <= 3, f"the next sleep came {(nxt['day'] - ab['day']).days} days after the abandoned one\n{table(life)}"
    assert listed_items(nxt) >= min(listed_items(ab), sum(nxt["before"].values())), \
        f"the plan after the abandoned sleep lists {listed_items(nxt)} items, the abandoned one {listed_items(ab)}\n{table(life)}"
    offers_what_was_done(life)
    gap_kept(life)
    assert len(life.recs) <= len(life.days), f"{len(life.recs)} sleeps in {len(life.days)} days\n{table(life)}"


def test_parking_notes_keeps_the_plans_and_the_rhythm(run):
    life = run("parks")
    assert sum(r["parked"] for r in done(life)) > 0, table(life)
    offers_what_was_done(life)
    verify_gets_room(life)
    gap_kept(life)
    assert len(life.recs) <= len(life.days), f"{len(life.recs)} sleeps in {len(life.days)} days\n{table(life)}"
    queues_under(life, ("inbox", "verify", "forget"), 4)


# ---- inflow and throughput ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("names", [("quiet", "normal30", "busy30"), ("normal_cap10", "busy_cap10")])
def test_more_inflow_never_lowers_throughput(run, names):
    """Items the sleeper worked on per day over the first eight days rise with the inflow. (`size - left` of the log
    is no measure: it counts the optional verify-b notes of a plan with spare room as done, so a calmer vault looks busier.)"""
    rates = [worked_per_day(run(n)) for n in names]
    assert rates == sorted(rates), f"items worked on a day for {names}: {[round(x, 1) for x in rates]}"


# ---- runtime --------------------------------------------------------------------------------------------------------

def test_plan_on_a_few_hundred_notes_is_fast(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-01T12:00")
    life = sim.make_life(tmp_path, notes=300, unchecked=60, inbox=20, forget=10)
    sim.run(life.root, "sleep", "begin")
    t = time.perf_counter()
    plan = sim.run(life.root, "sleep", "plan")
    dt = time.perf_counter() - t
    assert "## 4. Verify" in plan
    assert dt < 1.0, f"sb sleep plan took {dt:.2f} s on 390 notes"


# ---- plans never shrink while work waits ----------------------------------------------------------------------------

LAGGING = ("normal_cap10", "skip_verify", "lazy_verify", "busy_cap10", "bad_sleep", "flood_cap10")


PART_QUEUE = {"inbox": "inbox", "verify": "verify", "forget": "forget"}  # waiting queue -> what the plan lists of it


def every_part_has_a_place(life):
    """Z3: whenever inbox, verify or forgetting work waits, the plan lists at least one item of it, in every sleep: another
    queue, a sleeper who did little or a sleep before that left work never push a part out of the plan. A near-duplicate
    pair a plan listed and the sleeper left keeps a place in the next plan, and the dream comes in every third sleep at
    least (when the life has pairs to dream on at all)."""
    ds = done(life)
    for r in ds:
        for part, key in PART_QUEUE.items():
            if r["before"][part] > 0:
                assert r["listed"][key] >= 1, f"sleep {r['i']}: {r['before'][part]} {part} items wait, the plan lists none\n{table(life)}"
    for a, b in zip(ds, ds[1:]):
        if a["listed"]["condense"] > a["did"].get("condense", 0):
            assert b["listed"]["condense"] >= 1, f"sleep {b['i']}: a pair of sleep {a['i']} waits, the plan lists none\n{table(life)}"
    if any(r["listed"]["dream"] for r in ds):
        for k in range(len(ds) - 2):
            assert any(r["listed"]["dream"] for r in ds[k:k + 3]), f"no dream in sleeps {ds[k]['i']} to {ds[k + 2]['i']}\n{table(life)}"


@pytest.mark.parametrize("name", [n for n in SCENARIOS if n not in ("quiet", "holiday")])
def test_every_part_with_waiting_work_has_a_place_in_every_plan(run, name):
    every_part_has_a_place(run(name))


@pytest.mark.parametrize("name", LAGGING)
def test_a_sleeper_that_leaves_work_sleeps_again_within_a_day(run, name):
    """With 20 items or more left waiting after a sleep, the next one comes within a day (the 5 h rule allows two a day)."""
    ds = done(run(name))
    for a, b in zip(ds, ds[1:]):
        if sum(a["after"].values()) >= 20:
            assert b["at"] - a["at"] <= timedelta(days=1), f"sleep {b['i']} came {b['at'] - a['at']} after {a['i']}\n{table(run(name))}"
