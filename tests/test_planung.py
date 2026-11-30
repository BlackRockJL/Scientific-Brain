"""The plan after the review of fixA (2026-11-29): each test is one finding of the review, stated as what the user wants.

Every test here failed on the state after wave 2 and holds now. Numbers in the asserts are the user's (Z1 to Z9 of the
catalogue) or follow from the setup, never sb's own budgets.
"""
import random
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
import sim
from helpers import add_note, sb, write_log, via
from sim import Sleeper
from test_sleep_parts import TODAY, ago, full, header, listed_hot, listed_lines, listed_verify, mkn, pk, plan, row, sizes, world

from scientific_brain import sleep, usage
from scientific_brain.vault import Vault

PARTS = usage.PARTS
SRC = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", TODAY.isoformat())


def limits(root, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.budgets(Vault(root))[0]


# ---- 1. a sleeper who gives up on a long plan gets a shorter one (Z4) ---------------------------------------------------

COST = {"derivation": 5, "source": 5}


def whole_plan_run(tmp_path, give_up: bool, days=7):
    """A sleeper of 30 units who does 3 when the whole plan lists more than 25 items (all parts left unfinished, every
    plan of the same size), on a real day's load; returns the life."""
    sl = Sleeper("whole", cap=30, cost=COST)
    orig = sim.run

    def run(v, *args, ok=(0,)):
        out = orig(v, *args, ok=ok)
        if args[:2] == ("sleep", "plan") and give_up:
            sl.cap = 3 if int(re.search(r"touched: (\d+) of", out)[1]) > 25 else 30
        return out
    tmp_path.mkdir(parents=True, exist_ok=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("SB_TODAY", "2026-11-01T12:00")
        life = sim.make_life(tmp_path, notes=20, unchecked=40, inbox=10, fade=[2] * days, sessions=["09:00", "17:00"])
        mp.setattr(sim, "run", run)
        life.live(days, lambda d, day: dict(captures=8, news=2, edits=1, recalls=0), sl)
    return life


def test_a_sleeper_who_gives_up_on_a_long_plan_gets_plans_it_finishes(tmp_path):
    giving, steady = whole_plan_run(tmp_path / "g", True), whole_plan_run(tmp_path / "s", False)
    units = lambda life: sum(r["units"] for r in life.recs if r["day"] >= life.start + timedelta(days=2))  # noqa: E731
    table = " ".join(f"{r['i']}:{r['day'].day}/{r['T']}/{r['touched']}/{r['units']}" for r in giving.recs)  # sleep:day/total/touched/units
    assert units(giving) >= 0.8 * units(steady), f"{units(giving)} units against {units(steady)}: {table}"
    late = [r["touched"] > 25 for r in giving.recs if r["day"] >= giving.start + timedelta(days=2)]
    assert sum(late) <= len(late) // 3 and not any(a and b for a, b in zip(late, late[1:])), table  # failed probes grow rare
    q = [d["q_verify"] + d["q_inbox"] for d in giving.days]
    assert q[-1] <= q[2], f"queues grow: {q}"


# ---- 2. a second plan in the same sleep shows the same verify list; done counts what was done ----------------------------

def test_a_second_plan_lists_the_same_notes_to_check_and_done_counts_the_work(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 12)
    root = world(tmp_path, verify=30)
    sb(root, "sleep", "begin")
    first, second = listed_verify(plan(root)), listed_verify(plan(root))
    assert first == second and len(first) == 12, (first, second)
    assert sb(root, "sleep", "verified", *first[:5], "--via", via(root, *first[:5]))[0] == 0
    third = listed_verify(plan(root))
    assert third[:7] == first[5:], (first, third)  # the open ones of the first list, first
    assert sb(root, "sleep", "verified", *third[:7], "--via", via(root, *third[:7]))[0] == 0
    sb(root, "sleep", "done", "both lists")
    r = Vault(root).rows("sleep.tsv", usage.SLEEP_FIELDS)[-1]
    assert (r[8], r[9]) == ("12", "0"), r[8:20]  # 12 planned, all 12 checked: nothing left


# ---- 3. a learned limit is not forgotten, and is not approached from above by failures -----------------------------------

def give_up_log(root, threshold, sleeps, part="verify", queue=60):
    """Sleeps twice a day of a sleeper who finishes a list of the part up to threshold and does 3 of a longer one; each
    plan offers the learned limit (or the queue). Returns the sizes offered."""
    rows, sizes_ = [], []
    for i in range(sleeps):
        n = min(usage.budgets(Vault(root))[0].get(part, queue), queue)
        d = n if n <= threshold else 3
        sizes_.append(n)
        at = (date(2026, 10, 20) + timedelta(days=i // 2)).isoformat() + ("T09:00" if i % 2 == 0 else "T17:00")
        rows.append(row(stamp=at, **{part: (n, n, n - d)}))
        write_log(root, "sleep.tsv", *rows)
    return sizes_


def test_a_limit_learned_from_giving_up_stays_and_failures_grow_rare(tmp_path):
    root = sim.init_vault(tmp_path)
    offered = give_up_log(root, 20, 40)
    fails = [i for i, n in enumerate(offered) if n > 20]
    ok = next(i for i, n in enumerate(offered) if n <= 20)
    assert ok <= 5 and len(fails) <= 10, offered  # learning costs a few failed sleeps, not one every few sleeps
    assert not any(b == a + 1 for a, b in zip(fails, fails[1:]) if a > ok), offered  # once known, no failure follows a failure
    assert sum(n > 20 for n in offered[20:]) <= 2, offered  # probes above the known failure grow rare
    assert min(offered[ok:]) >= 15, offered  # and the list does not shrink far below what the sleeper finishes


def test_a_limit_stays_through_a_week_of_plans_finished_at_it(tmp_path):
    root = sim.init_vault(tmp_path)
    over = [pk(9, "verify", 12, 12), pk(8, "verify", 30, 3), pk(7, "verify", 30, 2)]
    lim = limits(root, *over)["verify"]
    at = [row(stamp=f"{ago(6 - k // 2)}T{9 + 8 * (k % 2):02d}:00", verify=(lim, lim, 0)) for k in range(14)]
    assert limits(root, *over, *at).get("verify", 99) < 30  # a week of confirmations never drops it beyond the failure


# ---- 4. the plan follows what the sleeper finishes, not the backlog -------------------------------------------------------

def test_a_short_queue_plan_and_a_large_unfinished_one_give_no_long_verify_list(tmp_path):
    log = [full(2, (2, 3, 0), (2, 3, 0)), full(1, (10, 30, 4), (10, 5, 4), held=(20, 50, 16))]  # limits.py case 4
    out = plan(world(tmp_path, inbox=30, verify=80, forget=20, log=log))
    s = sizes(out)
    assert s["verify"] <= s["inbox"] + 1 and s["verify"] <= 25, s  # no list of 57 notes to check
    assert header(out)[1] <= 44, header(out)  # not more than the larger plan offered


def test_a_backlog_after_a_finished_plan_does_not_make_the_next_plan_larger_at_once(tmp_path):
    log = [full(1, (5, 10, 5), (5, 10, 5), held=(40, 120, 0))]  # 20 finished, 160 waited
    out = plan(world(tmp_path, inbox=45, verify=130, forget=0, log=log))
    assert header(out)[1] <= usage.B0, header(out)  # 20 finished below the start value: it confirms nothing
    big = Vault(world(tmp_path, log=[full(1, (13, 14, 13), (13, 14, 13), held=(40, 120, 0))], name="b"))
    assert usage.plan_size(big) <= usage.B0 + usage.B0 // 2  # one probe, halfway to the work that waited, at most the plan again


# ---- 5. the most active notes count as done only once verified ----------------------------------------------------------

def test_most_active_notes_left_unverified_are_not_counted_as_done(tmp_path):
    root = world(tmp_path, verify=2, active=12)
    sb(root, "sleep", "begin")
    out = plan(root)
    hot, todo = listed_hot(out), listed_verify(out)
    assert hot and todo, out
    assert sb(root, "sleep", "verified", *todo, "--via", via(root, *todo))[0] == 0
    sb(root, "sleep", "done", "verify (a) only")
    p = usage.week_parts(Vault(root))[-1]
    assert p["hot"] == len(hot) and p["verify"] == (2 + len(hot), 2), p  # the unchecked most active notes are not done


# ---- 6, 13, 14. sleeper, rules and code say the same --------------------------------------------------------------------

def test_sleeper_and_rules_allow_no_deferral_and_name_the_subagent():
    agent = (SRC / "plugin" / "agents" / "sleeper.md").read_text(encoding="utf-8")
    rules = (SRC / "src" / "scientific_brain" / "RULES.md").read_text(encoding="utf-8")
    for text in (agent, rules):
        assert not re.search(r"lack(ed)? (of )?time|comes first (in a later plan|next time)", text), text
    assert "model: opus" in agent and "no `sb` command" in agent and "sb show" in agent  # the subagent: a model, no use
    assert "quarter" not in rules and "clearly more often than the vault did before" in rules  # E1, not 25 %
    assert "lack of time" not in Path(sleep.__file__).read_text(encoding="utf-8")
    design = (SRC / "docs" / "design.md").read_text(encoding="utf-8")
    assert "more than a quarter of at least ten" not in design


# ---- 7. one weak sleep sets no limit ------------------------------------------------------------------------------------

def test_one_weak_sleep_as_the_only_row_of_the_week_sets_no_limit(tmp_path):
    root = sim.init_vault(tmp_path)
    weak = row(stamp=f"{ago(0)}T12:00", inbox=(5, 5, 0), verify=(30, 30, 27), upkeep=(2, 2, 0))
    assert limits(root, weak) == {}
    assert usage.plan_size(Vault(root)) == usage.B0
    two = [row(stamp=f"{ago(0)}T{h}:00", inbox=(5, 5, 0), verify=(30, 30, 27), upkeep=(2, 2, 0)) for h in (9, 17)]
    assert limits(root, *two) == {}  # two weak sleeps of one day: a weak day, still no limit


# ---- 8. at most three sleeps a day; a burst does not bring small sleeps for a week ---------------------------------------

def test_at_most_three_sleeps_a_calendar_day_however_long_the_day(tmp_path, monkeypatch):
    root = sim.init_vault(tmp_path)
    write_log(root, "sleep.tsv", *[[f"2026-11-08T{h}", 0, 0, 0, 0, 0, 0, "s"] for h in ("00:30", "06:00", "11:30")])
    monkeypatch.setenv("SB_TODAY", "2026-11-08T17:00")
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 500}) is None
    monkeypatch.setenv("SB_TODAY", "2026-11-09T00:10")  # a new day
    assert usage.sleep_due(Vault(root), 3, 0, date(2026, 11, 9), {"inbox": 500})


def test_one_burst_does_not_count_as_the_usual_inflow(tmp_path, monkeypatch):
    root = sim.init_vault(tmp_path)
    rows = []
    for k, (h, found) in enumerate([("2026-11-02T09:00", 4), ("2026-11-03T09:00", 4), ("2026-11-04T09:00", 64),
                                    ("2026-11-05T09:00", 4), ("2026-11-06T09:00", 4), ("2026-11-07T09:00", 4)]):
        rows.append(row(stamp=h, queues=("0", "0", "0"), held=(0, 0, 0), inbox=(40, found // 2, 0), verify=(40, found // 2, 0), upkeep=(40, 0, 0)))
    write_log(root, "sleep.tsv", *rows)
    week = usage.week_parts(Vault(root))
    assert usage.inflow(week) == pytest.approx(4.0)  # four a day, the burst of 64 aside
    monkeypatch.setenv("SB_TODAY", "2026-11-08T15:00")
    assert usage.sleep_due(Vault(root), 3, 0, date(2026, 11, 8), {"inbox": 2}) is None  # no sleep for 2 items after 30 h


# ---- 9. near-duplicate pairs are no inflow -----------------------------------------------------------------------------

def test_pairs_found_in_every_plan_are_no_inflow(tmp_path):
    root = sim.init_vault(tmp_path)
    rows = [row(stamp=f"2026-11-0{d}T09:00", queues=("0", "0", "0"), held=(0, 0, 0), inbox=(40, 2, 0), verify=(40, 2, 0),
                upkeep=(40, 20, 0)) for d in range(2, 8)]  # each plan: 4 new items, 10 pairs it found again
    write_log(root, "sleep.tsv", *rows)
    assert usage.inflow(usage.week_parts(Vault(root))) == pytest.approx(4.0)


# ---- 10. filling the plan keeps each part within its limit --------------------------------------------------------------

def test_filling_the_plan_keeps_a_limited_part_within_its_limit(tmp_path):
    log = [pk(3, "inbox", 3, 3), pk(2, "inbox", 8, 1), pk(1, "inbox", 9, 1)]  # the inbox: 3 finished, 8 and 9 left mostly
    root = world(tmp_path, inbox=25, log=log)
    for i in range(3):  # unchecked and forget candidates at once: the plan counts each once and fills the room it saves
        mkn(root, f"old{i}", 90 + i, created="2025-01-01", updated="2025-01-01")
    lim = usage.budgets(Vault(root))[0]["inbox"]
    out = plan(root)
    assert len(listed_lines(out)) <= lim < 25, (lim, sizes(out))


# ---- 11. a note edited again and again still comes up for its check (Z2) ------------------------------------------------

def test_a_note_edited_every_day_is_listed_before_newer_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 5)
    root = world(tmp_path, verify=20)  # 20 new notes of 11-02
    add_note(root, "busy", project="p", title="omega1x zeta1x", cue="eta1x theta1x", gist="Gist: iota1x.",
             extra={"created": "2026-10-20", "updated": "2026-11-08"})  # new since 10-20, edited today
    assert "busy" in listed_verify(plan(root))  # it waited longest (19 days): within the deadline of 14 it is due first


# ---- 12. stats shows what a plan offers, not a capacity the sleeper never showed ------------------------------------------

def test_stats_shows_the_plan_size_not_a_backlog(tmp_path):
    log = [full(n, (5, 10, 0), (5, 10, 0), held=(40, 120, 0)) for n in (3, 2, 1)]  # plans of 15 done, 160 waiting each time
    root = world(tmp_path, inbox=45, verify=130, log=log)
    m = re.search(r"a sleep takes (\d+) items", sb(root, "stats")[1])
    assert int(m[1]) <= usage.B0 and header(plan(root))[1] <= usage.B0 + 2, (m[0], header(plan(root)))


# ---- lost protections, as goals --------------------------------------------------------------------------------------

def valid_rows(rng, n):
    """n sleep rows of a week or more with all three parts: any size, done and held, in time order."""
    out = []
    for i in range(n):
        parts = {k: (40, s, s - rng.randint(0, s)) for k in PARTS for s in [rng.choice([0, 1, 3, 8, 20, 40])]}
        out.append(row(stamp=f"2026-10-{1 + i // 2:02d}T{9 + 8 * (i % 2):02d}:00", queues=("0", "0", "0"),
                       held=[rng.choice([0, 0, 5, 50]) for _ in PARTS], **parts))
    return out


@pytest.mark.parametrize("seed", range(6))
def test_over_random_logs_the_plan_moves_only_with_the_evidence(tmp_path, seed):
    """Property check in place of a reference model: after any log, one more plan finished in full at the plan size never
    lowers it, one more plan left mostly undone in every part never raises it beyond what a sleep of the week did, and
    the size stays within its bounds and at least the best of the week."""
    rng, root = random.Random(seed), sim.init_vault(tmp_path)
    rows = valid_rows(rng, 24)
    for k in range(1, len(rows)):
        write_log(root, "sleep.tsv", *rows[:k])
        v = Vault(root)
        p, d = usage.plan_size(v), usage.demonstrated(v)
        assert usage.B_MIN <= p <= usage.B_MAX and p >= d, (k, p, d)
        at = f"2026-10-{1 + k // 2:02d}T{9 + 8 * (k % 2):02d}:30"
        split = [p // 3, p // 3, p - 2 * (p // 3)]
        write_log(root, "sleep.tsv", *rows[:k], row(stamp=at, **{x: (40, s, 0) for x, s in zip(PARTS, split)}))
        assert usage.plan_size(Vault(root)) >= p, (k, p)
        write_log(root, "sleep.tsv", *rows[:k], row(stamp=at, **{x: (40, s, s - s // 4) for x, s in zip(PARTS, split)}))
        best = max(sum(w[x][1] for x in PARTS) for w in usage.week_parts(Vault(root)) if all(x in w for x in PARTS))
        assert usage.plan_size(Vault(root)) <= max(p, best), (k, p, best)  # never above what a sleep of the week did


def test_a_sleeper_who_skips_verify_keeps_its_share_of_the_plan(tmp_path):
    rows = [row(stamp=f"{ago(6 - k // 2)}T{9 + 8 * (k % 2):02d}:00", inbox=(40, 8, 0), verify=(40, 12, 12), upkeep=(40, 3, 0))
            for k in range(12)]  # six days: inbox and upkeep finished, nothing of verify
    root = world(tmp_path, inbox=8, verify=30, forget=3, log=rows)
    assert usage.budgets(Vault(root))[0] == {}
    assert sizes(plan(root))["verify"] >= 12  # verify keeps at least what it had


def test_the_plan_fills_up_to_its_total_while_work_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 9)
    root = world(tmp_path, inbox=6, verify=6, forget=6)
    touched, total, deferred = header(plan(root))
    assert touched == total == 9 and deferred == 9, (touched, total, deferred)
