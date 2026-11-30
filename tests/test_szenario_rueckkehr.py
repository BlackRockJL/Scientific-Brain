"""Return after load: when the weak phase or the flood is over, sb gives the rhythm and the plans back (no ratchet).

The user wants one thing: the same load and the same sleeper give the same sleeps, whatever came before. The goals use
fixed limits against a control life with the same random numbers (a strong sleeper, normal load, from day 0), never sb's
own numbers (F, C, T, learned limits):
- in the last 10 days at most 1.25 times as many sleeps as the control, and at most one more plan too long for the sleeper
  (given up or more than a tenth left) than the control's (sb learns capacity only by probing; a failed probe is its
  price); a longer plan the sleeper finishes is shown capacity, after 8 days of a weak sleeper (10 units a sleep), under the real load and under a light one (40 days), and after 10 days of a flood (50 captures, 14 new notes a day);
- Z1: from five days after the load both queues stay under two days of the usual inflow, Z2: no note waits unchecked for
  more than 14 days;
- Z6: one row of sleep.tsv dated a year ahead (a wrong clock once) changes rhythm and plan lengths no more than a day later.
Probes: audit 2026-11-29, B_probe_rueckkehr_*.py (weak then strong: 2.0 against 1.5 sleeps a day for 50 days).
The four lives run once at the same time in forked processes (`sim.in_parallel`); the tests read their records.
"""
import pytest
import sim
from sim import Sleeper, jam_free, plan_length, sleeps
from test_alltag import deadline_kept, table

from scientific_brain.vault import Vault

COST = {"derivation": 5, "source": 5}  # units a verify item costs the real sleeper; everything else costs 1
NORMAL = dict(captures=16, news=4, edits=2, recalls=0)  # the real day: inbox 16, new notes 4.2
BUSY = dict(captures=50, news=14, edits=8, recalls=0)  # a flood: three times the real day
LIGHT = dict(captures=6, news=2, edits=1, recalls=0)  # a light day, inside the catalogue's span of 4 to 51 captures
LDAYS = 40  # days of the light lives: a ratchet shows over weeks
SESS = ["09:00", "14:00", "19:00", "22:00"]
DAYS, LAST = 24, 10  # days of a life, days that count at its end
WEAK, FLOOD = 8, 10  # days of the weak sleeper, days of the flood
RATIO = 1.25  # the user's limit against the control: a quarter more
FUTURE = "2027-11-29T10:00"  # a year ahead of the lives


def strong():
    return Sleeper("strong", cap=60, cost=COST, give_up=(25, 3))  # gives up on lists above 25, as the real one does


def weak():
    return Sleeper("weak", cap=10, cost=COST)


def future_row(life):
    """A weak plan (48 listed, 44 left) dated a year ahead, as a clock that was wrong once would write it."""
    v = Vault(life.root)
    row = list(v.rows("sleep.tsv", 28)[-1])
    row[0], row[8], row[9] = FUTURE, "48", "44"
    v.append("sleep.tsv", *row)


def build_all(factory):
    base, own = factory.mktemp("rueckkehr"), dict(notes=30, fade=[2] * DAYS, sessions=SESS)
    light = dict(notes=30, fade=[2] * LDAYS, sessions=SESS)
    return sim.in_parallel({
        "ctrl": lambda: sim.lived(base / "ctrl", [(DAYS, NORMAL, strong())], **own),
        "weak": lambda: sim.lived(base / "weak", [(WEAK, NORMAL, weak()), (DAYS - WEAK, NORMAL, strong())], **own),
        "flood": lambda: sim.lived(base / "flood", [(FLOOD, BUSY, strong()), (DAYS - FLOOD, NORMAL, strong())], **own),
        "clock": lambda: sim.lived(base / "clock", [(3, NORMAL, strong()), (7, NORMAL, strong())], after={0: future_row}, **own),
        "light_ctrl": lambda: sim.lived(base / "light_ctrl", [(LDAYS, LIGHT, strong())], **light),
        "light_weak": lambda: sim.lived(base / "light_weak", [(WEAK, LIGHT, weak()), (LDAYS - WEAK, LIGHT, strong())], **light),
    })


@pytest.fixture
def world(tmp_path_factory):
    return sim.shared_run(tmp_path_factory, "rueckkehr", lambda: build_all(tmp_path_factory))


def back_to_normal(r, ctrl, b=DAYS):
    a = b - LAST
    mine, ref = sleeps(r, a, b), sleeps(ctrl, a, b)
    assert mine <= RATIO * ref, f"{mine} sleeps in days {a} to {b - 1}, the control has {ref} (limit {RATIO * ref:.1f})\n{table(r)}"
    mine, ref = overloaded(r, a, b), overloaded(ctrl, a, b)  # sb learns capacity without a constant only by probing; one
    # failed probe in the window is its price (decision of 2026-11-30)
    assert mine <= ref + 1, f"{mine} plans in days {a} to {b - 1} were too long for the sleeper, the control's {ref}\n{table(r)}"


def overloaded(r, a, b) -> int:
    """Plans of days a to b - 1 the sleeper gave up on or left more than a tenth of: the harm of a plan grown too long.
    A longer plan the sleeper finishes is capacity it has shown, not a ratchet."""
    return sum(1 for x in r.recs if a <= (x["day"] - r.start).days < b and not x["abandoned"]
               and (x.get("gave_up") or 10 * x.get("left", 0) > x.get("size", 0)))


# ---- the weak phase ------------------------------------------------------------------------------------------------

def test_after_a_weak_sleeper_the_strong_one_gets_the_rhythm_of_a_strong_one(world):
    """8 days with a sleeper of 10 units a sleep, then the strong one: in the last 10 days not more sleeps than the same
    strong sleeper would have caused from the start (old case: 2.0 a day against 1.5 for 50 days)."""
    r, ctrl = world["weak"], world["ctrl"]
    assert sleeps(ctrl, 0, DAYS) >= 15, f"the control sleeps rarely, the scenario is void\n{table(ctrl)}"
    assert any(d["q_inbox"] > sim.two_days(r, "inbox") or d["q_verify"] > sim.two_days(r, "verify") for d in r.days[:WEAK]), \
        f"the weak sleeper kept up, the scenario is void\n{table(r)}"
    back_to_normal(r, ctrl)


def test_after_a_weak_sleeper_under_a_light_load_the_rhythm_comes_back(world):
    """The same weak phase under a light load (6 captures, 2 new notes, 1 edit a day) for 40 days: in the last 10 days not
    more sleeps than the strong sleeper alone would have (audit 2026-11-29, G_gutachten exp_rueck: 2.4 to 2.9 times as
    many while failures stayed in the plan size)."""
    r, ctrl = world["light_weak"], world["light_ctrl"]
    assert any(x["left"] * 10 > x["size"] for x in r.recs[:6] if not x["abandoned"]), f"the weak sleeper kept up, the scenario is void\n{table(r)}"
    back_to_normal(r, ctrl, LDAYS)


def test_after_a_weak_sleeper_the_queues_are_small_and_notes_are_checked_in_time(world):
    """Z1 and Z2 from five days after the weak phase: both queues under two days of inflow, no note unchecked for more than
    14 days."""
    r = world["weak"]
    jam_free(r, WEAK + 5, table)
    deadline_kept(r, WEAK + 5)


# ---- the flood ------------------------------------------------------------------------------------------------------

def test_after_a_flood_the_rhythm_and_the_plans_are_those_of_a_calm_vault(world):
    """10 days of three times the real inflow, then the real one: in the last 10 days not more sleeps than the control, and
    at most one more plan too long for the sleeper (given up or more than a tenth left) than the control's."""
    r, ctrl = world["flood"], world["ctrl"]
    assert plan_length(r, 0, FLOOD) > plan_length(ctrl, 0, FLOOD), f"the flood brought no longer plans, the scenario is void\n{table(r)}"
    back_to_normal(r, ctrl)


def test_after_a_flood_the_queues_are_small_and_notes_are_checked_in_time(world):
    """Z1 five days after the flood, Z2 from then on."""
    r = world["flood"]
    jam_free(r, FLOOD + 5, table)
    deadline_kept(r, FLOOD + 5)


# ---- the clock ------------------------------------------------------------------------------------------------------

def test_a_log_row_dated_a_year_ahead_changes_rhythm_and_plans_no_more_than_a_day_later(world):
    """A weak plan with the date of a year ahead is written on day 3: from day 4 on the sleeps and the plans are those of the
    life without that row (it counts nowhere, not in the week's capacity, not in the inflow)."""
    r, ctrl = world["clock"], world["ctrl"]
    a, b = 4, len(r.days)
    mine, ref = sleeps(r, a, b), sleeps(ctrl, a, b)
    assert ref / RATIO <= mine <= RATIO * ref, f"{mine} sleeps in days {a} to {b - 1} with the row, {ref} without it\n{table(r)}"
    mine, ref = plan_length(r, a, b), plan_length(ctrl, a, b)
    assert ref / RATIO <= mine <= RATIO * ref, f"plans list {mine:.1f} items with the row, {ref:.1f} without it\n{table(r)}"
    jam_free(r, a, table)
