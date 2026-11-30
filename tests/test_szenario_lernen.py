"""Learning errors of the final review (H_gutachten, 2026-11-30): what sb learns from a sleep must not teach it the wrong thing.

The user's goals, never sb's own numbers as the measure (except where the rule itself is the goal, marked below):
- FB 3: notes to check again in quiet times fill every plan and a sleeper that gives up on the long list used to push plan
  and threshold from 40 to 14, 2.6 times as many sleeps. Goal: not more than half as many sleeps again as the same
  sleeper that does not give up (it gets less done per sleep, so a few more are right), and a rest of rechecks teaches only their own reach, never the total or the threshold.
- FB 4: Z4, a sleeper that gives up on lists over 25 keeps at least 80 % of the weekly throughput of the same sleeper that
  does not, in every week from the third on: a failed probe costs nearly a whole sleep, so probes above a known failure are
  rare.
- FB 6: the week starts at the size the sleeper confirmed, B0 only before there is one.
- FB 7: no hidden number: a plan never offers more than the work that waits; without the sleeper's word a part stopped at
  teaches on the second day in a row like every failure (no third sleep).
- FB 8: no sleep after seven days when nothing waits (Z5).
Probes: H_gutachten exp_ruhig2 (FB 3), exp_z4 (FB 4), exp_rueck (FB 6).
"""
from datetime import date, timedelta

import pytest
import sim
from helpers import init_vault, write_log
from sim import Sleeper, sleeps
from test_sleep_parts import ago, full, row

from scientific_brain import usage
from scientific_brain.vault import Vault

COST = {"derivation": 5, "source": 5}  # units a verify item costs the real sleeper; everything else costs 1
QUIET = dict(captures=3, news=1, edits=1, recalls=2)  # a quiet day
HEAVY = dict(captures=0, news=30, edits=0, recalls=0)  # more new notes a day than the sleeper checks: work always waits
SESS = ["09:00", "14:00", "19:00", "22:00"]
RATIO = 1.5  # a sleeper that gets 22 items a sleep done against 32 sleeps more often; the old case was 2.6 times
GIVE_UP = 25  # the sleeper's own threshold: a verify list over it gets 3 items (katalog: from about 25)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-08")  # `ago` of test_sleep_parts counts from this day; lives set the clock themselves


def table(r) -> str:
    return "\n".join(f"sleep {x['i']} {x['at']:%m-%d %H:%M} C {x.get('C')} F {x.get('F')} listed new {x['listed']['verify']} hot "
                     f"{x['listed']['hot']} done {x['verify_done']} gave_up {x['gave_up']}" for x in r.recs if not x["abandoned"])


# ---- FB 3: the notes to check again --------------------------------------------------------------------------------

def build_quiet(factory):
    base, own = factory.mktemp("lernen_ruhig"), dict(notes=300, sessions=SESS)  # 300 checked notes: plenty to check again
    return sim.in_parallel({
        "give": lambda: sim.lived(base / "give", [(21, QUIET, Sleeper("gives up", cost=COST, give_up=(GIVE_UP, 3)))], **own),
        "ctrl": lambda: sim.lived(base / "ctrl", [(21, QUIET, Sleeper("never gives up", cost=COST))], **own),
    })


@pytest.fixture
def quiet(tmp_path_factory):
    return sim.shared_run(tmp_path_factory, "lernen_ruhig", lambda: build_quiet(tmp_path_factory))


def test_rechecks_in_quiet_times_do_not_make_a_sleeper_that_gives_up_sleep_more_often(quiet):
    """Quiet days (3 captures, 1 new note), 300 notes to check again: the sleeper gives up on lists over 25, the control does
    not. Over 21 days not more than 1.5 times the sleeps of the control (old case: 18 against 7)."""
    r, ctrl = quiet["give"], quiet["ctrl"]
    ref, mine = sleeps(ctrl, 0, 21), sleeps(r, 0, 21)
    assert ref >= 4, f"the control sleeps rarely, the scenario is void\n{table(ctrl)}"
    assert mine <= RATIO * ref, f"{mine} sleeps in 21 days, the control has {ref} (limit {RATIO * ref:.1f})\n{table(r)}"


def hot_log(*days):
    """Rows of sb 0.3.9: the 6 new notes checked, 10 notes to check again listed and none verified, one row per day ago."""
    out = []
    for n in days:
        r = row(stamp=f"{ago(n)}T12:00", total=(16, 10), inbox=(40, 0, 0), verify=(40, 6, 0), upkeep=(40, 0, 0),
                queues=(0, 0, 0), held=(0, 0, 0))
        out.append(r + [10, 10])  # the notes to check again: 10 listed, 10 left (columns 27 and 28)
    return out


def test_a_rest_of_rechecks_on_two_days_teaches_neither_plan_nor_threshold(tmp_path):
    """The rule itself is the goal: the new notes were all checked, only the notes to check again were left, on two days in a
    row: total and threshold stay as they are, and the checking of new notes gets no limit from it."""
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", *hot_log(2, 1))
    v = Vault(root)
    assert usage.plan_size(v) == usage.due_size(v) == usage.B0, (usage.plan_size(v), usage.due_size(v))
    limits = usage.budgets(v)[0]
    assert "verify" not in limits and limits.get("recheck", 10) < 10, limits  # their rest teaches their own reach


# ---- FB 4: Z4 in the vault life ----------------------------------------------------------------------------------

def take_give(n, left):
    return n if n <= GIVE_UP else 3


def take_ctrl(n, left):
    return min(n, GIVE_UP)


def build_z4(factory):
    base, own = factory.mktemp("lernen_z4"), dict(notes=10, sessions=["09:00"])  # one sleep a day
    return sim.in_parallel({
        "give": lambda: sim.lived(base / "give", [(35, HEAVY, Sleeper("gives up", verify_take=take_give))], **own),
        "ctrl": lambda: sim.lived(base / "ctrl", [(35, HEAVY, Sleeper("does what it can", verify_take=take_ctrl))], **own),
    })


@pytest.fixture
def z4(tmp_path_factory):
    return sim.shared_run(tmp_path_factory, "lernen_z4", lambda: build_z4(tmp_path_factory))


def done_in(r, a, b) -> int:
    return sum(x["verify_done"] for x in r.recs if a <= (x["day"] - r.start).days < b and not x["abandoned"])


def test_a_sleeper_that_gives_up_keeps_four_fifths_of_the_throughput_in_every_week(z4):
    """Z4: work always waits (30 new notes a day), one sleep a day; the sleeper gives up on lists over 25 (3 items), the
    control does what it can (25). In each full week from the third on at least 80 % of the control's items."""
    r, ctrl = z4["give"], z4["ctrl"]
    for a in (14, 21, 28):
        mine, ref = done_in(r, a, a + 7), done_in(ctrl, a, a + 7)
        assert ref >= 150, f"the control did {ref} items in days {a} to {a + 6}, the scenario is void\n{table(ctrl)}"
        assert mine >= 0.8 * ref, f"days {a} to {a + 6}: {mine} items against {ref} ({mine / ref:.0%})\n{table(r)}"


# ---- FB 6: the week starts at the confirmed size ----------------------------------------------------------------------

def test_the_threshold_of_a_due_sleep_starts_the_week_at_the_confirmed_size(tmp_path):
    """The rule itself is the goal: plans of 40 and 50 were finished with work held back 19 and 18 days ago, so 50 is
    confirmed (the probe after the first is 50, halfway to the work that waited); in the quiet week since, only a small plan was finished: plan and threshold start at the 50 the sleeper showed,
    not again at B0."""
    root = init_vault(tmp_path)
    held = (0, 20, 0)  # 20 notes to check waited beyond each plan: the limit bound it
    write_log(root, "sleep.tsv", full(19, size=(20, 20, 0), done=(20, 20, 0), held=held),
              full(18, size=(25, 25, 0), done=(25, 25, 0), held=held), full(2, size=(4, 4, 0), done=(4, 4, 0)))
    v = Vault(root)
    assert usage.plan_size(v) == 50, usage.plan_size(v)
    assert usage.due_size(v) == 50, usage.due_size(v)


def test_before_the_first_sleep_the_start_is_b0(tmp_path):
    root = init_vault(tmp_path)
    assert usage.plan_size(Vault(root)) == usage.due_size(Vault(root)) == usage.B0


# ---- FB 7: no hidden numbers ----------------------------------------------------------------------------------------

def test_a_plan_does_not_grow_beyond_the_work_that_waits(tmp_path):
    """A plan of 40 finished while 5 more items waited: the next plan offers at most those 45, not a fixed quarter more."""
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", full(2, size=(20, 20, 0), done=(20, 20, 0), held=(0, 5, 0)))
    assert usage.plan_size(Vault(root)) <= 45, usage.plan_size(Vault(root))


def stop_row(n):
    """A silent sleep n days ago: inbox 5 and verify 10 done, the 5 items of upkeep got nothing (the sleeper stopped there)."""
    return full(n, size=(5, 10, 5), done=(5, 10, 0), held=(0, 0, 0))


def test_one_stop_teaches_nothing_the_second_day_in_a_row_does(tmp_path):
    """Without the sleeper's word a part stopped at is a failed plan like any other: one weak sleep sets nothing, failed plans
    on two days in a row set the limit (no third sleep as a rule of its own)."""
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", stop_row(1))
    assert usage.plan_size(Vault(root)) == usage.B0
    write_log(root, "sleep.tsv", stop_row(2), stop_row(1))
    assert usage.plan_size(Vault(root)) < 20, usage.plan_size(Vault(root))


# ---- FB 8: no sleep after a week when nothing waits ---------------------------------------------------------------------

def quiet_life(tmp_path, **kw):
    start = date(2026, 11, 20)
    log = [((start - timedelta(days=9)).isoformat() + "T21:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0)]  # the last sleep 9 days ago
    return sim.make_life(tmp_path, start=start, notes=20, log=log, sessions=["10:00"], **kw)


def test_no_sleep_after_a_week_when_nothing_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-20T10:00")
    life = quiet_life(tmp_path)
    assert sum(life.queues().values()) == 0, life.queues()
    assert not life.due(), "a sleep is due after nine days with nothing waiting"


def test_after_a_week_a_sleep_is_due_when_anything_waits(tmp_path, monkeypatch):
    """Z5: at the latest after seven days one, when something waits: a capture, or a forget candidate alone."""
    monkeypatch.setenv("SB_TODAY", "2026-11-20T10:00")
    life = quiet_life(tmp_path / "capture")
    life.capture()
    assert life.due()
    life2 = quiet_life(tmp_path / "forget", forget=1)
    assert life2.queues()["forget"] == 1 and sum(life2.queues().values()) == 1, life2.queues()
    assert life2.due()
