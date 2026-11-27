"""sb 0.3.7 learned part budgets (inbox, verify, upkeep): learning, plan filling, the log, cut pairs, display, scenarios.

The expectations come from the specification (_labor/projekte/sb-verify-anteil/spec.md), worked out by hand, not from
reading the code. A few tests restate a rule as a small reference model; they say so.
"""
import random
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
import sim
from helpers import add_note, init_vault, sb, write_log

from scientific_brain import inbox, sleep, usage
from scientific_brain.vault import Vault

TODAY = date(2026, 11, 8)
PARTS = usage.PARTS
EACH_PART = pytest.mark.parametrize("k", PARTS)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", TODAY.isoformat())


@pytest.fixture
def b_min_one(monkeypatch):
    """Plans of a few items: the capacity may not fall below B_MIN, which would add room the test does not want."""
    monkeypatch.setattr(usage, "B_MIN", 1)


tiny = pytest.mark.usefixtures("b_min_one")


def ago(n):
    return TODAY - timedelta(days=n)


# ---- sleep.tsv rows ---------------------------------------------------------------------------------------------

def old(size, left, park=None, stamp="2026-11-01T12:00"):
    """A row of sb <= 0.3.6: eight fields, then plan size, items left and (as of 0.3.5) the parked ones."""
    return [stamp, 0, 0, 0, 0, 0, 0, "s", size, left] + ([] if park is None else [park])


def row(stamp="2026-11-01T12:00", total=(0, 0), park=0, queues=("", "", ""), **parts):
    """A row of 23 fields: total size and left, parked, per part (budget, size, left), the queues after the sleep.
    A part without a triple gets empty fields, which is what `sleep done` writes for it."""
    out = [stamp, 0, 0, 0, 0, 0, 0, "s", *total, park]
    for k in PARTS:
        out += list(parts.get(k, ("", "", "")))
    return out + list(queues)


def want(stamp="2026-11-01T12:00", total=(0, 0), **budgets):
    """A row after which each named part has exactly this budget b >= 1: a plan of 2b with b left sets it to b."""
    return row(stamp=stamp, total=total, **{k: (2 * b, 2 * b, b) for k, b in budgets.items()})


def learn(root, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.budgets(Vault(root))


def learned(root, *rows):
    return learn(root, *rows)[0]


def chain(root, k, first, n, other=None):
    """n full, finished sleeps of part k, each logging the budget the replay gave before: budgets after sleeps 1..n."""
    rows, got, b = [], [], first
    for _ in range(n):
        rows.append(row(**{k: (b, b, 0)}))
        b = learned(root, *rows)[k]
        got.append(b)
    return got


@pytest.fixture
def root(tmp_path):
    return init_vault(tmp_path)


# ---- 1. no part columns: exactly 0.3.6 ---------------------------------------------------------------------------

OLD_LOGS = [
    ([], 40), ([old(40, 0)], 50), ([old(40, 4)], 50), ([old(40, 5)], 35), ([old(40, 20)], 20), ([old(40, 40)], 10),
    ([old(40, 99)], 10), ([old(39, 0)], 40), ([old(0, 0), old(0, 9)], 40), ([old(40, 20), old(20, 0)], 25),
    ([old(40, 0), old(50, 0), old(62, 0)], 78), ([old(38, 0, 2)], 50), ([old(40, 20), old(25, 0), old(31, 0)], 31), ([old(60, 0)], 50), ([old(40, 20), old(60, 0)], 25),
]


@pytest.mark.parametrize("rows,total", OLD_LOGS)
def test_without_part_columns_the_budget_is_the_total_of_0_3_6(root, rows, total):
    assert learn(root, *rows) == ({}, total) and usage.budget(Vault(root)) == total


def test_the_total_is_not_clamped_when_no_part_is_learned(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 5)  # below B_MIN: the start value stands
    assert learn(root) == ({}, 5) and usage.budget(Vault(root)) == 5
    monkeypatch.setattr(usage, "B0", 300)  # above B_MAX
    assert usage.budget(Vault(root)) == 300


# ---- 2. rows of 6, 8, 11 and 23 fields ---------------------------------------------------------------------------

def test_rows_with_six_eight_and_eleven_fields_leave_the_parts_untouched(root):
    six = ["2026-09-01", 3, 1, 0, 2, "summary"]
    eight = old(None, None)[:8]
    eleven = old(40, 0, 0)
    assert learn(root, six, eight, eleven) == ({}, 50)
    assert learn(root, eleven, six, eight) == ({}, 50) and usage.budget(Vault(root)) == 50


def test_old_and_new_rows_mix_the_total_from_all_the_parts_from_the_new_ones(root):
    rows = [["2026-09-01", 3, 1, 0, 2, "summary"], old(None, None)[:8], old(40, 0, 0), row(total=(20, 0), verify=(10, 10, 0))]
    got = learn(root, *rows)
    assert got == ({"verify": 12}, 50)  # F: the 11-field row filled the plan (50); 20 < 50 says nothing
    assert usage.budget(Vault(root)) == 12 + (50 - 12)  # the pool for the parts not learned yet


def test_the_total_reads_the_parked_column_of_a_row_with_part_columns(root):
    # 38 + 2 parked fill the plan of 40; the part columns must not hang on to the parked field
    assert learn(root, row(total=(38, 0), park=2, verify=("", "", ""))) == ({}, 50)
    assert learn(root, row(total=(38, 0), park=0)) == ({}, 40)


def test_the_total_of_a_23_field_row_is_that_of_0_3_6(root):
    assert learn(root, row(total=(40, 20))) == ({}, 20)
    assert learn(root, row(total=(40, 20)), row(total=(20, 0))) == ({}, 25)


def test_only_verify_left_undone_shrinks_only_verify(root):
    got = learned(root, row(total=(30, 10), inbox=(10, 10, 0), verify=(10, 10, 5), upkeep=(10, 10, 0)))
    assert got == {"inbox": 12, "verify": 5, "upkeep": 12}  # the others finished a full plan: they grow
    assert usage.budget(Vault(root)) == 40  # the capacity is the total F: 30 of 40 is no full plan, whatever the parts do


def test_a_part_that_is_learned_and_not_full_stays_when_another_shrinks(root):
    first = row(inbox=(10, 10, 0), verify=(10, 10, 0), upkeep=(10, 10, 0))
    second = row(stamp="2026-11-02T12:00", inbox=(12, 5, 5), verify=(12, 12, 6), upkeep=(12, 3, 3))
    assert learned(root, first, second) == {"inbox": 12, "verify": 6, "upkeep": 12}  # 5 < 12 and 3 < 12 say nothing


@EACH_PART
def test_work_left_in_one_part_changes_that_part_alone(root, k):
    others = {x: (8, 8, 0) for x in PARTS}
    others[k] = (8, 8, 4)
    got = learned(root, row(**others))
    assert got[k] == 4 and all(got[x] == 10 for x in PARTS if x != k)


@EACH_PART
def test_a_part_that_finished_while_another_left_all_undone_keeps_growing(root, k):
    rows = [row(**{x: (6, 6, 6 if x == k else 0) for x in PARTS})]
    got = learned(root, *rows)
    assert got[k] == 1 and all(got[x] == 8 for x in PARTS if x != k)  # 6 -> 8 (7.5), and the floor of a part is one item


# ---- 5. growth and shrinking of one part -------------------------------------------------------------------------

GROW = [(1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (8, 10), (12, 15), (40, 50), (160, 200), (180, 200), (200, 200)]


@EACH_PART
@pytest.mark.parametrize("b,nb", GROW)
def test_a_full_finished_part_grows_by_a_quarter_at_least_by_one_up_to_the_cap(root, k, b, nb):
    assert learned(root, row(**{k: (b, b, 0)})) == {k: nb}


@EACH_PART
@pytest.mark.parametrize("size,left,nb", [(10, 0, 12), (10, 1, 12), (10, 2, 8), (10, 10, 1), (10, 99, 1), (20, 2, 25), (20, 3, 17),
                                          (5, 1, 4), (1, 1, 1), (2, 1, 1)])
def test_more_than_a_tenth_left_sets_the_part_to_what_was_done_with_a_floor_of_one(root, k, size, left, nb):
    assert learned(root, row(**{k: (size, size, left)})) == {k: nb}  # exactly a tenth left counts as finished


@EACH_PART
def test_a_part_that_is_not_full_is_not_learned_whatever_is_left(root, k):
    for triple in [(10, 9, 0), (10, 9, 5), (10, 1, 1), (3, 2, 2)]:
        assert learned(root, row(**{k: triple})) == {}, triple


@EACH_PART
def test_a_plan_of_exactly_the_budget_is_full_and_a_larger_finished_one_sets_what_was_done(root, k):
    assert learned(root, row(**{k: (5, 5, 0)})) == {k: 6}
    # done_counts: a part may exceed its budget by spill, and a finished plan of 9 sets at least the 9
    assert learned(root, row(**{k: (5, 9, 0)})) == {k: 9}
    assert learned(root, row(**{k: (5, 9, 1)})) == {k: 8}  # more than a tenth left: what was done, as ever
    assert learned(root, row(**{k: (10, 10, 5)}), row(stamp="2026-11-02T12:00", **{k: (5, 9, 0)})) == {k: 9}  # also below a known limit of 10


def test_the_total_never_counts_what_was_done_beyond_the_budget(root):
    assert learn(root, row(total=(60, 0))) == ({}, 50)  # 0.3.6: grows from the budget, not from the plan


@EACH_PART
def test_the_other_parts_are_not_learned_from_a_row_that_has_no_triple_for_them(root, k):
    assert set(learned(root, row(**{k: (5, 5, 0)}))) == {k}


@EACH_PART
def test_each_row_is_judged_by_the_budget_its_plan_logged_not_by_the_replay(root, k):
    first = row(**{k: (10, 10, 0)})  # the replay says 12
    assert learned(root, first, row(stamp="2026-11-02T12:00", **{k: (6, 6, 0)})) == {k: 8}  # the plan had 6: full, grows to 8
    assert learned(root, first, row(stamp="2026-11-02T12:00", **{k: (6, 6, 6)})) == {k: 1}  # and all of it left: nothing done


# ---- 6. a short queue says nothing -------------------------------------------------------------------------------

@EACH_PART
def test_a_part_with_a_queue_shorter_than_its_budget_says_nothing_once_learned(root, k):
    first = row(**{k: (10, 10, 0)})  # learned: 12
    short = row(stamp="2026-11-02T12:00", **{k: (12, 4, 0)})
    short_left = row(stamp="2026-11-03T12:00", **{k: (12, 11, 11)})  # not full: undone work of a short plan is no lesson
    assert learned(root, first, short) == {k: 12}
    assert learned(root, first, short, short_left) == {k: 12}
    assert learned(root, first, short, short_left, row(stamp="2026-11-04T12:00", **{k: (12, 12, 0)})) == {k: 15}


@EACH_PART
def test_size_zero_rows_say_nothing(root, k):
    assert learned(root, row(**{k: (5, 0, 0)}), row(**{k: (0, 0, 0)})) == {}
    assert learned(root, row(**{k: (5, 0, 0)}), row(**{k: (5, 5, 0)})) == {k: 6}


# ---- 7. a part of one or two grows back --------------------------------------------------------------------------

@EACH_PART
@pytest.mark.parametrize("first,want_", [(1, [2, 3, 4, 5, 6, 8, 10, 12, 15]), (2, [3, 4, 5, 6, 8, 10])])
def test_a_part_of_one_or_two_grows_back_after_full_sleeps(root, k, first, want_):
    assert chain(root, k, first, len(want_)) == want_


# ---- 8. a known limit per part -----------------------------------------------------------------------------------

@EACH_PART
def test_after_overshooting_a_part_creeps_towards_the_limit_and_the_limit_rises_by_one(root, k):
    # 4 was too much (2 done): the limit is 4. Quarter growth would give 2, 3, 4, 5, 6, 8; halfway towards the limit, and
    # once just below it with the limit rising by one per sleep, the part creeps by one
    rows, got = [row(**{k: (4, 4, 2)})], []
    got.append(learned(root, *rows)[k])
    for _ in range(8):
        rows.append(row(**{k: (got[-1], got[-1], 0)}))
        got.append(learned(root, *rows)[k])
    assert got == [2, 3, 4, 5, 6, 7, 8, 9, 10]


def test_the_known_limit_of_a_big_part_is_the_one_of_0_3_6(root):
    rows, got = [row(verify=(40, 40, 20))], [20]
    for _ in range(9):
        rows.append(row(verify=(got[-1], got[-1], 0)))
        got.append(learned(root, *rows)["verify"])
    assert got == [20, 25, 31, 35, 37, 38, 39, 40, 41, 42]


def test_the_limits_of_the_parts_are_independent(root):
    rows = [row(inbox=(4, 4, 2), verify=(4, 4, 0), upkeep=(4, 4, 0))]
    assert learned(root, *rows) == {"inbox": 2, "verify": 5, "upkeep": 5}
    rows.append(row(inbox=(2, 2, 0), verify=(5, 5, 0), upkeep=(5, 5, 0)))
    assert learned(root, *rows) == {"inbox": 3, "verify": 6, "upkeep": 6}
    rows.append(row(inbox=(3, 3, 0), verify=(6, 6, 0), upkeep=(6, 6, 0)))
    assert learned(root, *rows) == {"inbox": 4, "verify": 8, "upkeep": 8}  # inbox is bound by its limit; the others run free


# ---- 9. parked notes ---------------------------------------------------------------------------------------------

def test_parked_notes_fill_the_verify_plan_but_are_neither_size_nor_left(root):
    assert learned(root, row(park=2, verify=(5, 3, 0))) == {"verify": 6}  # 3 + 2 parked fill the plan of 5
    assert learned(root, row(park=1, verify=(5, 3, 0))) == {}  # 3 + 1 do not
    assert learned(root, row(park=1, verify=(5, 4, 1))) == {"verify": 3}  # 1 of 4 left: 3 done (parked is not size)
    assert learned(root, row(park=0, verify=(5, 4, 1))) == {}  # without the parked one the plan was not full


@pytest.mark.parametrize("k", ["inbox", "upkeep"])
def test_for_inbox_and_upkeep_the_parked_column_does_not_fill_the_plan(root, k):
    assert learned(root, row(park=2, **{k: (5, 3, 0)})) == {}
    assert learned(root, row(park=0, **{k: (5, 5, 0)})) == {k: 6}


def test_parked_notes_fill_a_verify_plan_that_the_part_already_learned_too(root):
    first = row(verify=(5, 5, 0))  # learned 6
    second = row(stamp="2026-11-02T12:00", park=4, verify=(6, 2, 0))  # 2 + 4 fill the plan of 6, all done
    assert learned(root, first, second) == {"verify": 8}


# ---- 10. broken part fields --------------------------------------------------------------------------------------

BROKEN = [("x", "5", "0"), ("5", "y", "0"), ("5", "5", "z"), ("", "", ""), ("-5", "5", "0"), ("5", "-5", "0"), ("5", "5", "-1"),
          ("²", "5", "0"), ("5", "²", "0"), ("5", "5", "²"), (" 5", "5", "0"), ("5.5", "5", "0"), ("5", "5", ""),
          ("٣", "5", "0")]


@EACH_PART
@pytest.mark.parametrize("bad", BROKEN)
def test_a_broken_part_triple_skips_that_part_only_the_total_still_counts(root, k, bad):
    good = {x: (10, 10, 0) for x in PARTS if x != k}
    got = learn(root, row(total=(40, 0), **good, **{k: bad}))
    assert got == ({x: 12 for x in PARTS if x != k}, 50)


@EACH_PART
def test_a_broken_row_between_good_ones_does_not_disturb_the_chain(root, k):
    rows = [row(**{k: (10, 10, 0)}), row(**{k: ("x", "y", "z")}), "garbage", row(**{k: (12, 12, 0)})]
    assert learned(root, *rows) == {k: 15}


def test_rows_that_end_before_a_triple_leave_that_part_alone(root):
    short = row(total=(40, 0), inbox=(10, 10, 0), verify=(10, 10, 0), upkeep=(10, 10, 0))[:14]  # only the inbox triple is there
    assert learn(root, short) == ({"inbox": 12}, 50)
    assert learn(root, short[:13]) == ({}, 50)  # the inbox triple is cut short
    assert learn(root, short[:16]) == ({"inbox": 12}, 50)  # the verify triple is cut short


def test_a_broken_total_does_not_hide_the_parts(root):
    assert learn(root, row(total=("x", "y"), inbox=(10, 10, 0))) == ({"inbox": 12}, 40)


# ---- 11. the constants are live ----------------------------------------------------------------------------------

def test_b_max_bounds_a_part(root, monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 30)
    assert learned(root, row(inbox=(28, 28, 0))) == {"inbox": 30}
    assert learned(root, row(inbox=(40, 40, 0))) == {"inbox": 30}
    assert learned(root, row(inbox=(20, 20, 0), verify=(20, 20, 0), upkeep=(20, 20, 0))) == {"inbox": 25, "verify": 25, "upkeep": 25}


def test_b_min_bounds_the_total_but_not_a_part(root, monkeypatch):
    got = learned(root, row(inbox=(10, 10, 9), verify=(10, 10, 9), upkeep=(10, 10, 9)))
    assert got == {"inbox": 1, "verify": 1, "upkeep": 1}  # a part may be one item
    monkeypatch.setattr(usage, "B_MIN", 15)
    assert learn(root, row(total=(40, 40), inbox=(5, 5, 5))) == ({"inbox": 1}, 15)


def test_b0_starts_the_total(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 20)
    assert learn(root) == ({}, 20)
    assert learn(root, row(inbox=(10, 10, 0))) == ({"inbox": 12}, 20)
    assert usage.budget(Vault(root)) == 20


# ---- 12. capacity and the rooms of a plan ------------------------------------------------------------------------

def test_the_capacity_is_the_total_f_whatever_the_parts_learned(root):
    assert learn(root, want(inbox=12)) == ({"inbox": 12}, 40) and usage.budget(Vault(root)) == 40
    assert learned(root, want(inbox=12, verify=6, upkeep=5)) == {"inbox": 12, "verify": 6, "upkeep": 5}
    assert usage.budget(Vault(root)) == 40  # not 23: the sleep period stays as in 0.3.6
    assert learned(root, want(inbox=30, verify=20)) == {"inbox": 30, "verify": 20} and usage.budget(Vault(root)) == 40


def test_a_shrunk_total_is_the_capacity_and_the_parts_stay(root):
    got = learn(root, row(total=(40, 30), inbox=(8, 8, 0)))  # 10 of 40 done: F = 10
    assert got == ({"inbox": 10}, 10) and usage.budget(Vault(root)) == 10


def test_the_capacity_is_not_clamped_for_a_start_value_outside_the_bounds(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 5)
    assert learn(root, want(inbox=1)) == ({"inbox": 1}, 5) and usage.budget(Vault(root)) == 5


def rooms(learned_, f, **queue):
    return usage.plan_parts(learned_, f, {k: queue.get(k, 0) for k in PARTS})


def test_a_learned_part_keeps_its_budget_as_room_at_most_its_queue_the_total_is_f(root):
    room, total = rooms({"inbox": 12}, 40, inbox=30, verify=20, upkeep=5)
    assert room == {"inbox": 12, "verify": 20, "upkeep": 5} and total == 40
    assert rooms({"inbox": 12}, 40, inbox=7, verify=20)[0]["inbox"] == 7  # a short queue: the room is the queue
    assert rooms({"inbox": 12}, 40, inbox=0, verify=5) == ({"inbox": 0, "verify": 5, "upkeep": 0}, 40)  # no work, no room


def test_a_part_not_learned_gets_its_max_min_fair_share_of_f_among_all_demands(root):
    assert rooms({}, 40, inbox=60, verify=20, upkeep=8) == ({"inbox": 16, "verify": 16, "upkeep": 8}, 40)
    # the learned part's demand takes part in the water filling: 12, 20, 5 all fit
    assert rooms({"inbox": 12}, 40, inbox=30, verify=20, upkeep=5)[0] == {"inbox": 12, "verify": 20, "upkeep": 5}
    # inbox demands 12, verify 100, upkeep 100: shares 12, 14, 14
    assert rooms({"inbox": 12}, 40, inbox=30, verify=100, upkeep=100)[0] == {"inbox": 12, "verify": 14, "upkeep": 14}


def test_a_part_not_learned_gets_at_least_one_while_work_waits(root):
    room, total = rooms({"inbox": 50}, 2, inbox=100, verify=100, upkeep=100)  # F = 2: the shares are 1, 1, 0
    assert room == {"inbox": 50, "verify": 1, "upkeep": 1} and total == 52
    assert rooms({}, 2, inbox=0, verify=100, upkeep=0)[0] == {"inbox": 0, "verify": 2, "upkeep": 0}


@pytest.mark.parametrize("f,got,total", [(40, {"inbox": 12, "verify": 6, "upkeep": 5}, 40), (10, {"inbox": 12, "verify": 6, "upkeep": 5}, 23),
                                         (23, {"inbox": 12, "verify": 6, "upkeep": 5}, 23), (24, {"inbox": 12, "verify": 6, "upkeep": 5}, 24)])
def test_the_plan_total_is_f_or_the_sum_of_the_rooms_whichever_is_larger(f, got, total):
    assert rooms(got, f, inbox=99, verify=99, upkeep=99)[1] == total


def test_rooms_beyond_b_max_are_cut_max_min_fair_to_b_max(monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 20)
    room, total = rooms({"inbox": 10, "verify": 10, "upkeep": 10}, 5, inbox=30, verify=30, upkeep=30)
    assert room == {"inbox": 7, "verify": 7, "upkeep": 6} and total == 20


# ---- 13. fair: water filling -------------------------------------------------------------------------------------

@pytest.mark.parametrize("total,queues,out", [
    (10, {"a": 3, "b": 100}, {"a": 3, "b": 7}),
    (10, {"a": 100, "b": 100}, {"a": 5, "b": 5}),
    (9, {"a": 100, "b": 100, "c": 100}, {"a": 3, "b": 3, "c": 3}),
    (10, {"a": 100, "b": 100, "c": 100}, {"a": 4, "b": 3, "c": 3}),
    (2, {"a": 5, "b": 5, "c": 5}, {"a": 1, "b": 1, "c": 0}),
    (3, {"c": 5, "a": 5}, {"c": 2, "a": 1}),
    (10, {"a": 1, "b": 2, "c": 100}, {"a": 1, "b": 2, "c": 7}),
    (6, {"a": 1, "b": 100, "c": 100}, {"a": 1, "b": 3, "c": 2}),
    (5, {"a": 0, "b": 9}, {"a": 0, "b": 5}),
    (5, {"a": 0, "b": 0}, {"a": 0, "b": 0}),
    (0, {"a": 4, "b": 9}, {"a": 0, "b": 0}),
    (100, {"a": 3, "b": 4}, {"a": 3, "b": 4}),
    (7, {"a": 7}, {"a": 7}),
    (7, {}, {}),
])
def test_fair_fills_the_water_level_and_gives_the_remainder_in_order(total, queues, out):
    assert usage.fair(total, queues) == out


def test_fair_over_random_queues_keeps_its_invariants():
    rng = random.Random(7)
    for _ in range(300):
        queues = {k: rng.choice([0, 0, 1, 2, 5, 9, 30]) for k in "abcd"[:rng.randint(1, 4)]}
        total = rng.randint(0, 40)
        out = usage.fair(total, queues)
        assert sum(out.values()) == min(total, sum(queues.values())), (total, queues, out)
        assert all(0 <= out[k] <= queues[k] for k in queues)
        for k in queues:  # max-min fair: nobody short of his queue holds more than one less than another's share
            if out[k] < queues[k]:
                assert all(out[j] <= out[k] + 1 for j in queues), (total, queues, out)


# ---- cross-check: the learning rule as a reference model ---------------------------------------------------------

def model(rows, k):
    """The spec's rule for part k, restated: replay over rows with a valid triple, the plan's budget is the logged one."""
    c = usage.PART_COL[k]
    b = high = None
    for r in rows:
        trip = [str(x) for x in r[c:c + 3]]
        if len(trip) < 3 or not all(x.isascii() and x.isdigit() for x in trip) or int(trip[1]) == 0:
            continue
        logged, size, left = map(int, trip)
        extra = int(r[10]) if k == "verify" else 0
        if b is None and size + extra < logged:
            continue
        b, left = logged, min(left, size)
        full = size + extra >= b
        if left * 10 > size:
            if full:
                high, b = (size if size - left >= 1 else None), size - left
        elif full:
            nb = max(round(b * 1.25), b + 1)
            if high is not None:
                if b >= high - 1:
                    high += 1
                nb = min(nb, (b + high) // 2)
            b = max(nb, b, size - left)  # done_counts: a finished plan sets at least what was done
        b = min(max(b, 1), usage.B_MAX)
    return b


@pytest.mark.parametrize("seed", range(6))
def test_random_logs_with_consistent_budgets_follow_the_reference_model(root, seed):
    rng = random.Random(seed)
    rows = []
    for i in range(25):
        parts = {}
        for k in PARTS:
            if rng.random() < 0.15:
                continue
            cur = model([r for r in rows], k)
            logged = cur if cur is not None else rng.choice([1, 2, 3, 5, 8, 20])
            size = rng.choice([0, 1, logged - 1, logged, logged, logged + 2, 50])
            size = max(size, 0)
            parts[k] = (logged, size, rng.choice([0, 0, 0, 1, size // 2, size, size + 3]))
        rows.append(row(stamp=f"2026-10-{i + 1:02d}T12:00", park=rng.choice([0, 0, 2]), **parts))
        got = learned(root, *rows)
        assert got == {k: m for k in PARTS if (m := model(rows, k)) is not None}, (i, rows[-1])


# ---- plan filling: a vault with the three queues -----------------------------------------------------------------

def mkn(root, slug, n, **extra):
    """A note whose words no other note shares (n numbers them), so no near-duplicate pair arises by chance."""
    add_note(root, slug, project="p", title=f"alpha{n}x beta{n}x", cue=f"gamma{n}x delta{n}x", gist=f"Gist: epsilon{n}x.", extra=extra)


def world(tmp_path, inbox=0, verify=0, forget=0, pairs=0, active=0, due=0, log=(), name="w"):
    """A vault with queues of exactly this size: `inbox` fresh lines (c000..) and `due` lines older than 30 days (d00..,
    dated 2026-09-01 on, ids in reverse order of age), `verify` unchecked notes (v00..), `forget` checked notes unused for
    400 days (f00..), `pairs` pairs of checked near-duplicate notes (e00a, e00b), `active` checked recent notes (a00..).
    `log` are the rows of sleep.tsv."""
    root, n = init_vault(tmp_path, name), 0

    def note(slug, **extra):
        nonlocal n
        n += 1
        mkn(root, slug, n, **extra)
    for i in range(verify):
        note(f"v{i:02d}", created="2026-11-02", updated="2026-11-02")
    for i in range(forget):
        note(f"f{i:02d}", created="2025-10-04", updated="2025-10-04", verified="2026-10-01")
    for i in range(active):
        note(f"a{i:02d}", created="2026-11-02", updated="2026-11-02", verified="2026-11-02")
    for i in range(pairs):
        n += 1
        for s in "ab":
            add_note(root, f"e{i:02d}{s}", project="p", title=f"pairalpha{n}x pairbeta{n}x", cue=f"pairgamma{n}x pairdelta{n}x",
                     gist=f"Gist: pairepsilon{n}x.", extra={"created": "2026-11-02", "updated": "2026-11-02", "verified": "2026-11-02"})
    lines = [f"{0xfff000 - i:06x}\t{date(2026, 9, 1) + timedelta(days=i)}\tp\t\tdue remark {i} on duetopic{i}z" for i in range(due)]
    lines += [f"{i:06x}\t2026-11-07\tp\t\tremark {i} on topic{i}z" for i in range(inbox)]
    if lines:
        write_log(root, "inbox.tsv", *lines)
    if log:
        write_log(root, "sleep.tsv", *log)
    return root


def plan(root):
    code, out, err = sb(root, "sleep", "plan")
    assert code == 0, err
    return out


def header(out):
    m = re.search(r"touched: (\d+) of (\d+) \(notes and inbox lines\), deferred: (\d+)", out)
    return int(m[1]), int(m[2]), int(m[3])


def parts_line(out) -> dict:
    """part -> (size, budget shown, shared) of the `parts:` line of the plan header."""
    m = re.search(r"^parts: (.*)$", out, re.M)
    assert m, out
    return {k: (int(a), int(b), bool(s)) for k, a, b, s in re.findall(r"(\w+) (\d+) of (\d+)( \(shared\))?", m[1])}


def sizes(out) -> dict:
    return {k: v[0] for k, v in parts_line(out).items()}


def section(out, n):
    return sim.sections(out)[n]


def listed_lines(out) -> list:
    return [m[1] for ln in section(out, 1) if (m := re.match(r"^- `(\w+)` \d+d ", ln))]


def listed_verify(out) -> list:
    return [m[1] for ln in section(out, 4) if (m := re.match(r"^- (\S+) \((?:new|changed)\) ", ln))]


def listed_hot(out) -> list:
    return [m[1] for ln in section(out, 4) if (m := re.match(r"^- (\S+) \(R=", ln))]


def listed_forget(out) -> list:
    return [m[1] for ln in section(out, 3) if (m := re.match(r"^- (\S+) \[", ln))]


def listed_pairs(out) -> list:
    return [(m[1], m[2]) for ln in section(out, 2) if (m := re.match(r"^- (\S+) ~ (\S+) \(coverage", ln))]


def three(inbox_, verify_, upkeep_):
    """Sleep log in which the three parts have exactly these budgets; the total F stays at B0."""
    return [want(inbox=inbox_, verify=verify_, upkeep=upkeep_)]


def tight(inbox_, verify_, upkeep_):
    """The same, with a total F at B_MIN (a plan of 40 with 39 left): the plan total is then the sum of the rooms."""
    return [want(total=(40, 39), inbox=inbox_, verify=verify_, upkeep=upkeep_)]


def spill_model(learned_, f, queue):
    """Spec steps 1 to 6 for learned parts and queues with unit items, restated: rooms min(b, queue), T = max(F, sum of rooms), the
    room under T one item at a time to the part with the highest remaining queue / max(room, 1), ties in part order."""
    from fractions import Fraction
    room = {k: min(learned_[k], queue[k]) for k in PARTS}
    total, size = max(f, sum(room.values())), dict(room)
    rest = {k: queue[k] - room[k] for k in PARTS}
    while sum(size.values()) < total and any(rest.values()):
        k = max((k for k in PARTS if rest[k]), key=lambda k: (Fraction(rest[k], max(room[k], 1)), -PARTS.index(k)))
        size[k] += 1
        rest[k] -= 1
    return size


@pytest.mark.parametrize("flood", [13, 30, 60])
def test_an_inbox_flood_takes_its_part_and_leaves_verify_its_own(tmp_path, flood):
    root = world(tmp_path, inbox=flood, verify=20, forget=8, log=tight(12, 6, 5))  # the total is the sum of the rooms: no spill
    out = plan(root)
    assert header(out)[:2] == (23, 23)
    assert parts_line(out) == {"inbox": (12, 12, False), "verify": (6, 6, False), "upkeep": (5, 5, False)}
    assert len(listed_lines(out)) == 12 and len(listed_verify(out)) == 6 and len(listed_forget(out)) == 5
    assert listed_hot(out) == listed_forget(out)  # the only active notes left are listed anyway: verify (b) got no room


@pytest.mark.parametrize("flood", [13, 30, 60])
def test_with_room_to_spill_a_flood_never_takes_verify_below_its_part(tmp_path, flood):
    root = world(tmp_path, inbox=flood, verify=20, forget=8, log=three(12, 6, 5))  # F = 40, rooms 12 + 6 + 5
    out = plan(root)
    assert header(out)[:2] == (40, 40)
    got = sizes(out)
    assert got == spill_model({"inbox": 12, "verify": 6, "upkeep": 5}, 40, {"inbox": flood, "verify": 20, "upkeep": 8}), got
    assert got["verify"] >= 6 and got["inbox"] >= 12 and got["upkeep"] >= 5
    assert len(listed_verify(out)) == got["verify"] and len(listed_lines(out)) == got["inbox"]


def test_with_nothing_learned_a_flood_shares_the_total_max_min_fair_with_verify(tmp_path):
    root = world(tmp_path, inbox=60, verify=20, forget=8)
    out = plan(root)
    assert header(out)[:2] == (40, 40)
    # water filling of 40 over the queues 60, 20, 8: 13 each, upkeep keeps its 8 and the 5 it leaves go to the two long queues
    assert parts_line(out) == {"inbox": (16, 16, True), "verify": (16, 16, True), "upkeep": (8, 8, True)}


def test_the_verify_part_is_a_floor_even_when_the_inbox_is_far_larger(tmp_path):
    root = world(tmp_path, inbox=200, verify=9, forget=0, log=three(20, 7, 3))
    out = plan(root)
    assert len(listed_verify(out)) == 7 and parts_line(out)["verify"] == (7, 7, False)  # the room upkeep leaves goes to the inbox
    assert header(out)[:2] == (40, 40) and len(listed_lines(out)) == 33


# ---- 15. due lines are not forced, oldest first, an unshown one does not expire ----------------------------------

def test_due_lines_are_not_forced_the_oldest_come_first_and_an_unshown_one_does_not_expire(tmp_path):
    root = world(tmp_path, inbox=18, due=12, verify=20, forget=8, log=tight(10, 6, 5))
    assert sb(root, "sleep", "begin")[0] == 0
    out = plan(root)
    ids = listed_lines(out)
    assert len(ids) == 10 and parts_line(out)["inbox"] == (10, 10, False)
    assert ids == [f"{0xfff000 - i:06x}" for i in range(10)]  # by date (ids run the other way), only due lines, 2 left out
    code, text, err = sb(root, "sleep", "done", "showed ten due lines, settled none")
    assert code == 0, err
    assert "10 expired" in text  # a due line expires once a plan showed it and nobody booked it
    left_open = {r[0] for r in inbox.open_lines(Vault(root))}
    assert {f"{0xfff000 - i:06x}" for i in (10, 11)} <= left_open  # the two due lines the plan did not show wait
    assert {r[0] for r in inbox.expired(Vault(root))} == set(ids)


def test_a_line_that_was_not_shown_is_shown_in_the_next_sleep(tmp_path):
    root = world(tmp_path, inbox=0, due=12, verify=20, forget=8, log=tight(10, 6, 5))
    sb(root, "sleep", "begin")
    first = listed_lines(plan(root))
    for i in first:
        assert sb(root, "inbox", "resolve", i, "--drop")[0] == 0
    assert sb(root, "sleep", "done", "ten dropped")[0] == 0
    assert inbox.expired(Vault(root)) == []
    sb(root, "sleep", "begin")
    second = listed_lines(plan(root))
    assert {f"{0xfff000 - i:06x}" for i in (10, 11)} <= set(second)
    assert not set(second) & set(first)


def test_an_empty_inbox_gives_its_room_to_verify_and_the_plan_has_the_size_of_the_total(tmp_path):
    root = world(tmp_path, inbox=0, verify=50, forget=0, log=three(12, 6, 5))  # rooms 0, 6, 0; F = 40
    out = plan(root)
    assert header(out)[:2] == (40, 40)  # the whole total is used while work waits
    assert parts_line(out) == {"inbox": (0, 0, False), "verify": (40, 6, False), "upkeep": (0, 0, False)}
    assert len(listed_verify(out)) == 40


def test_the_room_of_an_empty_inbox_is_given_to_the_parts_with_waiting_work_by_pressure(tmp_path):
    root = world(tmp_path, inbox=0, verify=30, forget=7, log=three(12, 6, 5))
    out = plan(root)
    got = sizes(out)
    assert got == spill_model({"inbox": 12, "verify": 6, "upkeep": 5}, 40, {"inbox": 0, "verify": 30, "upkeep": 7}), got
    assert got["inbox"] == 0 and sum(got.values()) == 37 and header(out)[0] == 37 + len(listed_hot(out)) - len(set(listed_hot(out)) & set(listed_forget(out)))


SPILL = [  # learned (inbox, verify, upkeep), queues (inbox lines, unchecked notes, forget candidates), sizes after the spill, F
    ((4, 4, 1), (6, 6, 0), {"inbox": 5, "verify": 4, "upkeep": 0}, 9),   # rooms 4, 4, 0: tie inbox and verify: the first in part order
    ((1, 4, 4), (0, 6, 6), {"inbox": 0, "verify": 5, "upkeep": 4}, 9),   # rooms 0, 4, 4: tie verify and upkeep: verify
    ((4, 1, 4), (6, 0, 6), {"inbox": 5, "verify": 0, "upkeep": 4}, 9),   # rooms 4, 0, 4: tie inbox and upkeep: inbox
    ((4, 4, 4), (0, 12, 6), {"inbox": 0, "verify": 8, "upkeep": 4}, 12),  # the longer queue per room takes all four
    ((8, 2, 4), (12, 4, 0), {"inbox": 10, "verify": 4, "upkeep": 0}, 14),  # pressure is queue per room: 1.0 against .5 at first
]


@tiny
@pytest.mark.parametrize("budgets_,queues,out,f", SPILL)
def test_spilled_room_goes_one_item_at_a_time_to_the_highest_pressure_ties_in_part_order(tmp_path, monkeypatch, budgets_, queues, out, f):
    monkeypatch.setattr(usage, "B0", f)
    root = world(tmp_path, inbox=queues[0], verify=queues[1], forget=queues[2], log=three(*budgets_))
    plan_out = plan(root)
    assert sizes(plan_out) == out, plan_out.split("\n##")[0]
    assert header(plan_out)[0] == f and len(listed_lines(plan_out)) == out["inbox"]
    assert len(listed_verify(plan_out)) == out["verify"] and len(listed_forget(plan_out)) == out["upkeep"]


@tiny
def test_spill_counts_to_the_size_of_the_part_that_took_it_and_shows_it(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 6)
    root = world(tmp_path, inbox=0, verify=10, log=three(2, 3, 1))  # rooms 0, 3, 0
    out = plan(root)
    assert parts_line(out)["verify"] == (6, 3, False) and header(out)[:2] == (6, 6)


def test_rooms_beyond_b_max_are_cut_and_the_plan_takes_b_max(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 20)
    monkeypatch.setattr(usage, "B0", 10)
    root = world(tmp_path, inbox=30, verify=30, forget=30, log=three(10, 10, 10))
    out = plan(root)
    assert header(out)[:2] == (20, 20)
    assert parts_line(out) == {"inbox": (7, 7, False), "verify": (7, 7, False), "upkeep": (6, 6, False)}


# ---- 18. upkeep: forget and condense -----------------------------------------------------------------------------

@tiny
def test_upkeep_splits_by_the_queue_shares_a_pair_costs_two(tmp_path):
    # part 6; forget 6 and 3 pairs (6 items): shares of 3 and 3 items: 3 candidates and 1 pair (cost 2), the rest to forget
    root = world(tmp_path, inbox=1, verify=1, forget=6, pairs=3, log=tight(1, 1, 6))
    out = plan(root)
    assert parts_line(out)["upkeep"] == (6, 6, False)
    assert listed_forget(out) == [f"f{i:02d}" for i in range(4)] and listed_pairs(out) == [("e00a", "e00b")]


@tiny
def test_upkeep_gives_a_pair_heavy_queue_its_pairs(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, forget=2, pairs=5, log=tight(1, 1, 6))
    out = plan(root)
    assert parts_line(out)["upkeep"] == (6, 6, False)
    assert listed_forget(out) == ["f00", "f01"] and listed_pairs(out) == [("e00a", "e00b"), ("e01a", "e01b")]


@tiny
def test_a_part_of_one_takes_one_pair_when_nothing_else_waits(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, pairs=2, log=tight(1, 1, 1))
    out = plan(root)
    assert parts_line(out)["upkeep"][0] == 2 and listed_pairs(out) == [("e00a", "e00b")]  # a pair is one pair, not half


@tiny
def test_a_part_of_one_takes_a_candidate_when_only_candidates_wait(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, forget=3, log=tight(1, 1, 1))
    out = plan(root)
    assert parts_line(out)["upkeep"][0] == 1 and listed_forget(out) == ["f00"]


@tiny
def test_a_pair_that_does_not_fit_the_part_waits(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, pairs=4, log=tight(1, 1, 5))
    out = plan(root)
    assert len(listed_pairs(out)) == 2 and parts_line(out)["upkeep"][0] == 4  # 5 of 5 would need a half pair


@tiny
def test_upkeep_that_is_not_learned_shares_the_pool_by_its_queue(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, forget=4, pairs=2, log=[want(inbox=1, verify=1)])  # F = 40, pool 38
    out = plan(root)
    assert parts_line(out)["upkeep"][2] and len(listed_forget(out)) == 4 and len(listed_pairs(out)) == 2


# ---- 19. verify (b) only gets what is left under the total --------------------------------------------------------

def test_verify_b_takes_ten_of_the_most_active_when_the_total_has_room(tmp_path):
    root = world(tmp_path, inbox=3, verify=2, active=12)
    out = plan(root)
    assert header(out)[:2] == (15, 40) and len(listed_hot(out)) == 10 and sizes(out) == {"inbox": 3, "verify": 2, "upkeep": 0}


def test_verify_b_gets_only_the_room_under_the_total(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = world(tmp_path, inbox=3, verify=2, active=12)
    out = plan(root)
    assert header(out)[:2] == (10, 10) and len(listed_hot(out)) == 5  # 3 + 2 + five


def test_verify_b_gets_nothing_when_the_parts_fill_the_total(tmp_path):
    root = world(tmp_path, inbox=15, verify=15, forget=0, active=12, log=tight(10, 10, 1))  # rooms 10, 10, 0; F = 10: T = 20
    out = plan(root)
    assert header(out)[:2] == (20, 20) and sizes(out) == {"inbox": 10, "verify": 10, "upkeep": 0}
    assert listed_hot(out) == []


def test_verify_b_is_never_left_and_never_in_the_size_of_the_part(tmp_path):
    root = world(tmp_path, inbox=3, verify=2, active=12)
    sb(root, "sleep", "begin")
    out = plan(root)
    assert len(listed_hot(out)) == 10
    for i in listed_lines(out):
        sb(root, "inbox", "resolve", i, "--drop")
    sb(root, "sleep", "verified", *listed_verify(out))
    sb(root, "sleep", "done", "settled all but the ten most active")
    r = last_row(root)
    assert r[8:11] == ["15", "0", "0"] and r[14:17] == ["40", "2", "0"]  # touched counts them, left never does


def test_the_header_shows_the_room_and_marks_the_shared_parts(tmp_path):
    root = world(tmp_path, inbox=3, verify=4, forget=2, log=[want(inbox=6)])  # F = 40; rooms 3, 4, 2
    out = plan(root)
    assert parts_line(out) == {"inbox": (3, 3, False), "verify": (4, 4, True), "upkeep": (2, 2, True)}
    assert "touched: 9 of 40" in out
    assert re.search(r"^parts: inbox 3 of 3, verify 4 of 4 \(shared\), upkeep 2 of 2 \(shared\)$", out, re.M)


def test_nothing_learned_all_parts_are_shared_and_show_their_room(tmp_path):
    root = world(tmp_path, inbox=3)
    out = plan(root)
    assert re.search(r"^parts: inbox 3 of 3 \(shared\), verify 0 of 0 \(shared\), upkeep 0 of 0 \(shared\)$", out, re.M)


def test_a_shared_part_that_the_share_bound_shows_its_share_as_room(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = world(tmp_path, inbox=30, verify=30)
    out = plan(root)
    assert parts_line(out) == {"inbox": (5, 5, True), "verify": (5, 5, True), "upkeep": (0, 0, True)}


def test_the_total_is_split_between_the_demands_by_water_filling(tmp_path):
    root = world(tmp_path, inbox=10, verify=50, forget=10, log=[want(inbox=6)])  # demands 6, 50, 10 of F = 40
    out = plan(root)
    assert header(out)[:2] == (40, 40)
    assert parts_line(out) == {"inbox": (6, 6, False), "verify": (24, 24, True), "upkeep": (10, 10, True)}


def test_a_shared_part_with_a_dried_up_queue_logs_the_pool_so_it_is_not_learned(tmp_path):
    root = world(tmp_path, inbox=3)
    sb(root, "sleep", "begin")
    out = plan(root)
    for i in listed_lines(out):
        assert sb(root, "inbox", "resolve", i, "--drop")[0] == 0
    sb(root, "sleep", "done", "three lines")
    r = last_row(root)
    assert r[11:14] == ["40", "3", "0"] and r[14:17] == ["40", "0", "0"] and r[17:20] == ["40", "0", "0"]
    assert learn_now(root) == ({}, 40)  # a queue of 3 that was done must not look like a full plan of 3


def test_a_shared_part_that_the_share_bound_logs_its_share_and_is_learned_from_it(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = world(tmp_path, inbox=30, verify=30)
    sb(root, "sleep", "begin")
    plan(root)
    sb(root, "sleep", "done", "did nothing")
    r = last_row(root)
    assert r[11:14] == ["5", "5", "5"] and r[14:17] == ["5", "5", "5"] and r[17:20] == ["10", "0", "0"]
    assert learn_now(root)[0] == {"inbox": 1, "verify": 1}  # 5 planned, none done: the floor, and upkeep says nothing


def test_a_learned_part_logs_its_budget_even_when_its_queue_is_shorter(tmp_path):
    root = world(tmp_path, inbox=3, log=three(12, 6, 5))
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"], ["inbox", "resolve", "000002", "--drop"])
    t = lone(root)
    assert t["inbox"] == ["12", "3", "0"] and t["verify"] == ["6", "0", "0"] and t["upkeep"] == ["5", "0", "0"]
    assert learn_now(root)[0] == {"inbox": 12, "verify": 6, "upkeep": 5}  # a short queue that was done says nothing


@tiny
def test_checks_the_plan_deferred_come_back_and_nothing_starves(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 6)
    root = world(tmp_path, verify=10, log=three(1, 4, 1))  # room 4 and 2 spilled: six checks in the first plan
    sb(root, "sleep", "begin")
    first = listed_verify(plan(root))
    assert len(first) == 6
    sb(root, "sleep", "verified", *first[:3])  # three of six left open
    sb(root, "sleep", "done", "half")
    assert learn_now(root)[0]["verify"] == 3  # 3 of 6 left: 3 done
    never = {f"v{i:02d}" for i in range(10)} - set(first)
    seen = set(first)
    for n in range(8):  # every later sleep verifies what it lists; the ones that waited go behind the ones never listed
        sb(root, "sleep", "begin")
        got = listed_verify(plan(root))
        assert got, n
        if n == 0:
            assert not set(got) & set(first[3:]) and set(got) <= never  # four never listed wait for the room of three
        seen |= set(got)
        sb(root, "sleep", "verified", *got)
        sb(root, "sleep", "done", "verified what it listed")
        if sleep.backlog(Vault(root), TODAY)["verify"] == 0:
            break
    assert sleep.backlog(Vault(root), TODAY)["verify"] == 0 and seen == {f"v{i:02d}" for i in range(10)}


# ---- 22. the log line --------------------------------------------------------------------------------------------

def last_row(root):
    return [ln.split("\t") for ln in (Path(root) / ".sb" / "sleep.tsv").read_text().splitlines()][-1]


def learn_now(root):
    return usage.budgets(Vault(root))


def lone(root):
    """First row's columns by part."""
    r = last_row(root)
    return {"total": r[8:11], "inbox": r[11:14], "verify": r[14:17], "upkeep": r[17:20], "queues": r[20:23]}


def session(root, *steps):
    """begin, plan, the steps (each a CLI call as a list of words), done; returns the plan text."""
    assert sb(root, "sleep", "begin")[0] == 0
    out = plan(root)
    for s in steps:
        code, _, err = sb(root, *s)
        assert code == 0, (s, err)
    code, _, err = sb(root, "sleep", "done", "test sleep")
    assert code == 0, err
    return out


def test_the_row_has_23_fields_budget_size_left_per_part_and_the_queues_after_the_sleep(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 12)
    root = world(tmp_path, inbox=3, verify=4, forget=2)
    out = plan(root)
    assert parts_line(out) == {"inbox": (3, 3, True), "verify": (4, 4, True), "upkeep": (2, 2, True)}
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"],
            ["sleep", "verified", "v00", "v01", "v02"], ["archive", "f00", "--why", "faded"])
    r = last_row(root)
    assert len(r) == usage.SLEEP_FIELDS == 23
    assert lone(root) == {"total": ["9", "3", "0"], "inbox": ["12", "3", "1"], "verify": ["12", "4", "1"],
                          "upkeep": ["12", "2", "1"], "queues": ["1", "1", "1"]}


def test_the_queues_are_counted_after_the_snapshot_a_checked_changed_note_is_gone(tmp_path):
    root = init_vault(tmp_path)
    for i in range(3):
        mkn(root, f"u{i}", i)
    assert sb(root, "sleep", "baseline")[0] == 0
    for s in ("u0", "u1"):  # edited since the check: changed
        p = root / "notes" / "p" / f"{s}.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nA new sentence.\n", encoding="utf-8")
    out = session(root, ["sleep", "verified", "u0"])
    assert listed_verify(out) == ["u0", "u1"]
    t = lone(root)
    assert t["verify"] == ["40", "2", "1"] and t["queues"] == ["0", "1", "0"]  # u0 no longer waits


def test_a_note_verified_and_edited_afterwards_still_waits_in_the_queue(tmp_path):
    root = init_vault(tmp_path)
    for i in range(2):
        mkn(root, f"u{i}", i)
    sb(root, "sleep", "baseline")
    for s_ in ("u0", "u1"):
        p = root / "notes" / "p" / f"{s_}.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nA new sentence.\n", encoding="utf-8")
    sb(root, "sleep", "begin")
    plan(root)
    assert sb(root, "sleep", "verified", "u0")[0] == 0
    p = root / "notes" / "p" / "u0.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nEdited after the check.\n", encoding="utf-8")
    sb(root, "sleep", "done", "u0 edited after its check")
    assert lone(root)["queues"] == ["0", "2", "0"]  # u0 changed since its check, u1 was never checked


def test_the_queue_after_the_sleep_counts_the_inbox_lines_not_booked(tmp_path):
    root = world(tmp_path, inbox=4)
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--wait"])
    assert lone(root)["queues"][0] == "2"  # a line on wait is settled for now


# ---- 23. what counts as left per part ----------------------------------------------------------------------------

def test_inbox_left_is_a_line_not_booked_any_outcome_but_expired_books(tmp_path):
    root = world(tmp_path, inbox=4, due=1)
    session(root, ["inbox", "resolve", f"{0xfff000:06x}", "--drop"], ["inbox", "resolve", "000000", "--drop"],
            ["inbox", "resolve", "000001", "--wait"], ["inbox", "resolve", "000002", "--drop"])
    assert lone(root)["inbox"][1:] == ["5", "1"]  # 000003 was not booked


def test_a_due_line_that_expires_in_the_sleep_is_left_not_booked(tmp_path):
    root = world(tmp_path, inbox=1, due=2)
    session(root, ["inbox", "resolve", "000000", "--drop"])
    assert lone(root)["inbox"][1:] == ["3", "2"]
    assert inbox.expired(Vault(root)) and len(inbox.expired(Vault(root))) == 2


def test_a_line_settled_into_a_note_counts_as_booked(tmp_path):
    root = world(tmp_path, inbox=2, verify=1)
    session(root, ["inbox", "resolve", "000000", "--note", "v00"], ["inbox", "resolve", "000001", "--drop"])
    assert lone(root)["inbox"][1:] == ["2", "0"]


def test_verify_left_is_a_note_not_verified_not_parked_and_not_checked(tmp_path):
    root = world(tmp_path, verify=6)
    sb(root, "sleep", "begin")
    listed = listed_verify(plan(root))
    assert listed == [f"v{i:02d}" for i in range(6)]
    assert sb(root, "sleep", "verified", "v00")[0] == 0
    assert sb(root, "sleep", "unverifiable", "v01", "nothing to check it against")[0] == 0
    assert sb(root, "rename", "v03", "v03-new")[0] == 0
    assert sb(root, "sleep", "verified", "v03-new")[0] == 0  # verified under the new name
    assert sb(root, "rename", "v04", "v04-new")[0] == 0  # renamed, still open
    sb(root, "sleep", "done", "mixed")
    t = lone(root)
    assert t["verify"] == ["40", "5", "3"]  # v02, v04 and v05: the parked one is out of size and left
    assert t["total"] == ["5", "3", "1"]  # size 6 - 1 parked, left 3, parked 1


def test_a_note_edited_after_a_check_elsewhere_is_left_when_it_was_not_verified(tmp_path):
    root = init_vault(tmp_path)
    for i in range(2):
        mkn(root, f"u{i}", i)
    sb(root, "sleep", "baseline")
    p = root / "notes" / "p" / "u0.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nedited.\n", encoding="utf-8")
    session(root)
    assert lone(root)["verify"] == ["40", "1", "1"]


def test_upkeep_left_forget_is_a_candidate_that_is_still_one(tmp_path):
    root = world(tmp_path, forget=4)
    sb(root, "sleep", "begin")
    assert listed_forget(plan(root)) == [f"f{i:02d}" for i in range(4)]
    sb(root, "archive", "f00", "--why", "faded")
    sb(root, "sleep", "veto", "f01", "still the reference")
    sb(root, "rename", "f03", "f03-new")  # renamed and still a candidate
    sb(root, "sleep", "done", "two of four")
    t = lone(root)
    assert t["upkeep"] == ["40", "4", "2"] and t["total"] == ["4", "2", "0"]
    assert t["queues"][2] == "2"


def test_a_candidate_archived_under_its_new_name_is_done(tmp_path):
    root = world(tmp_path, forget=2)
    sb(root, "sleep", "begin")
    plan(root)
    sb(root, "rename", "f01", "f01-new")
    assert sb(root, "archive", "f01-new", "--why", "faded")[0] == 0
    sb(root, "sleep", "done", "one archived after a rename")
    assert lone(root)["upkeep"] == ["40", "2", "1"]


def pair_world(tmp_path, name="w"):
    root = world(tmp_path, pairs=1, name=name, log=[["2026-11-01T12:00", 0, 0, 0, 0, 0, 0, "s"]])
    return root


def test_an_untouched_pair_is_two_left_but_never_in_the_total_left(tmp_path):
    root = pair_world(tmp_path)
    out = session(root)
    assert listed_pairs(out) == [("e00a", "e00b")]
    t = lone(root)
    assert t["upkeep"] == ["40", "2", "2"] and t["total"][:2] == ["2", "0"]


@pytest.mark.parametrize("how", ["archive", "link", "unrelated", "edit", "link-back"])
def test_a_pair_is_settled_by_archive_link_unrelated_or_an_edit_in_this_sleep(tmp_path, how):
    root = pair_world(tmp_path)
    steps = {"archive": [["archive", "e00b", "--why", "superseded", "--superseded-by", "e00a"]],
             "unrelated": [["sleep", "unrelated", "e00a", "e00b", "different quantities despite shared words"]],
             "link": [], "link-back": [], "edit": []}[how]
    sb(root, "sleep", "begin")
    plan(root)
    for s in steps:
        assert sb(root, *s)[0] == 0
    if how in ("link", "link-back"):
        a, b = ("e00a", "e00b") if how == "link" else ("e00b", "e00a")
        sim.add_link(root, f"notes/p/{a}.md", b, "same topic, sharper title")
    if how == "edit":
        sim.edit_note(root, "notes/p/e00a.md", "Remeasured.", TODAY.isoformat())
    sb(root, "sleep", "done", "settled the pair")
    assert lone(root)["upkeep"] == ["40", "2", "0"], how


def unchecked_pair_world(tmp_path):
    """A pair whose note e00a is new (on the verify list of the plan), e00b checked."""
    root = pair_world(tmp_path)
    p = root / "notes" / "p" / "e00a.md"
    p.write_text(re.sub(r"(?m)^verified: .*\n", "", p.read_text(encoding="utf-8")), encoding="utf-8")
    return root


@pytest.mark.parametrize("how,left_", [("edit-listed", 2), ("edit-other", 0), ("verify-listed", 2)])
def test_an_edit_settles_a_pair_only_for_a_note_that_is_not_on_this_plans_verify_list(tmp_path, how, left_):
    root = unchecked_pair_world(tmp_path)
    sb(root, "sleep", "begin")
    out = plan(root)
    assert listed_verify(out) == ["e00a"] and listed_pairs(out) == [("e00a", "e00b")]
    if how == "edit-listed":
        sim.edit_note(root, "notes/p/e00a.md", "Fixed a number while checking.", TODAY.isoformat())
    elif how == "edit-other":
        sim.edit_note(root, "notes/p/e00b.md", "Merged text.", TODAY.isoformat())
    else:
        assert sb(root, "sleep", "verified", "e00a")[0] == 0
    sb(root, "sleep", "done", how)
    assert lone(root)["upkeep"] == ["40", "2", str(left_)], how


@pytest.mark.parametrize("unchecked,linker,target", [("a", "e00a", "e00b"), ("ab", "e00a", "e00b"), ("ab", "e00b", "e00a")])
def test_a_link_settles_a_pair_even_when_the_edit_that_made_it_is_on_the_verify_list(tmp_path, unchecked, linker, target):
    root = pair_world(tmp_path)
    for x in unchecked:
        p = root / "notes" / "p" / f"e00{x}.md"
        p.write_text(re.sub(r"(?m)^verified: .*\n", "", p.read_text(encoding="utf-8")), encoding="utf-8")
    sb(root, "sleep", "begin")
    assert listed_pairs(plan(root)) == [("e00a", "e00b")]
    sim.add_link(root, f"notes/p/{linker}.md", target, "same topic, sharper title")  # an edit of a listed note: no judgement, the link is
    sb(root, "sleep", "done", "linked")
    assert lone(root)["upkeep"] == ["40", "2", "0"]


def test_a_pair_stays_open_after_a_rename_and_is_settled_after_a_rename_and_unrelated(tmp_path):
    root = pair_world(tmp_path)
    sb(root, "sleep", "begin")
    plan(root)
    assert sb(root, "rename", "e00a", "e00a-new")[0] == 0
    sb(root, "sleep", "done", "only renamed")
    assert lone(root)["upkeep"] == ["40", "2", "2"]
    root2 = pair_world(tmp_path, name="second")
    sb(root2, "sleep", "begin")
    plan(root2)
    assert sb(root2, "rename", "e00a", "e00a-new")[0] == 0
    assert sb(root2, "sleep", "unrelated", "e00a-new", "e00b", "different quantities despite shared words")[0] == 0
    sb(root2, "sleep", "done", "renamed, then judged")
    assert lone(root2)["upkeep"] == ["40", "2", "0"]


def test_a_pair_is_settled_when_one_note_is_gone(tmp_path):
    root = pair_world(tmp_path)
    session(root, ["archive", "e00a", "--why", "faded"])
    assert lone(root)["upkeep"] == ["40", "2", "0"]


# ---- 24. the total columns stay as in 0.3.6 ----------------------------------------------------------------------

def test_the_total_columns_do_not_count_condense_in_left_and_count_every_note_of_a_pair_in_size(tmp_path):
    root = world(tmp_path, inbox=2, verify=2, forget=1, pairs=1, log=[["2026-11-01T12:00", 0, 0, 0, 0, 0, 0, "s"]])
    session(root)
    t = lone(root)
    assert t["total"] == ["7", "5", "0"]  # inbox 2 + verify 2 + forget 1 + the two notes of the pair; the pair is not left
    assert t["inbox"] == ["40", "2", "2"] and t["verify"] == ["40", "2", "2"] and t["upkeep"] == ["40", "3", "3"]


def test_the_total_left_equals_the_parts_left_without_pairs(tmp_path):
    root = world(tmp_path, inbox=3, verify=3, forget=3)
    session(root, ["inbox", "resolve", "000000", "--drop"], ["archive", "f00", "--why", "faded"])
    t = lone(root)
    assert int(t["total"][1]) == sum(int(t[k][2]) for k in PARTS) == 7


def test_parked_notes_stay_in_column_11_only(tmp_path):
    root = world(tmp_path, verify=3)
    session(root, ["sleep", "unverifiable", "v00", "nothing to check it against"])
    t = lone(root)
    assert t["total"] == ["2", "2", "1"] and t["verify"][1:] == ["2", "2"]


# ---- 25. a second plan in the same sleep -------------------------------------------------------------------------

def test_a_second_plan_in_the_same_sleep_changes_neither_the_part_budgets_nor_the_work(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 12)
    root = world(tmp_path, inbox=4, verify=4, forget=2)
    sb(root, "sleep", "begin")
    first = plan(root)
    v = Vault(root)
    before = {k: sleep.remembered(v, k) for k in ("parts", "work", "size")}
    for i in listed_lines(first):
        sb(root, "inbox", "resolve", i, "--drop")
    sb(root, "sleep", "verified", *listed_verify(first)[:2])
    second = plan(root)  # a smaller plan: the rest of the work
    assert parts_line(second) != parts_line(first) or header(second) != header(first)
    assert {k: sleep.remembered(v, k) for k in ("parts", "work", "size")} == before
    sb(root, "sleep", "done", "after two plans")
    t = lone(root)
    assert t["inbox"] == ["12", "4", "0"] and t["verify"] == ["12", "4", "2"] and t["upkeep"] == ["12", "2", "2"]


# ---- 26. a sleep without a plan ----------------------------------------------------------------------------------

def test_a_sleep_without_a_plan_writes_no_part_columns(tmp_path):
    root = world(tmp_path, inbox=2, verify=2)
    assert sb(root, "sleep", "begin")[0] == 0
    assert sb(root, "sleep", "done", "no plan")[0] == 0
    r = last_row(root)
    assert len(r) == 11 and r[8:11] == ["0", "0", "0"]
    assert learn_now(root) == ({}, 40)


def test_a_sleep_with_a_plan_writes_all_23_fields_even_for_parts_without_work(tmp_path):
    root = world(tmp_path, inbox=2)
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"])
    assert len(last_row(root)) == 23


# ---- 27. cut condense pairs --------------------------------------------------------------------------------------

def cut_slugs(root):
    """Slugs of the notes of pairs the last plan cut, by condense.tsv."""
    return sleep.cut_pending(Vault(root), sleep.load(Vault(root)))


def cut_rows(*slugs):
    """Rows of condense.tsv: date, slug, renames so far."""
    return [(date(2026, 11, 1).isoformat(), slug, 0) for slug in slugs]


def test_cut_pending_is_the_notes_in_the_file_that_still_exist(tmp_path):
    root = world(tmp_path, pairs=2)
    write_log(root, "condense.tsv", *cut_rows("e00a", "e00b", "gone"))
    assert cut_slugs(root) == {"e00a", "e00b"}  # `gone` is no note; e01a and e01b are not in the file
    write_log(root, "condense.tsv")
    assert cut_slugs(root) == set()


def test_cut_pending_follows_a_rename_and_ignores_broken_rows(tmp_path):
    root = world(tmp_path, pairs=1)
    write_log(root, "condense.tsv", "2026-11-01\te00a\t0", "garbage", "", "2026-11-01", "2026-11-01\te00b")
    assert cut_slugs(root) == {"e00a", "e00b"}
    assert sb(root, "rename", "e00a", "e00a-new")[0] == 0
    assert cut_slugs(root) == {"e00a-new", "e00b"}


def cut_world(tmp_path):
    """Pairs old enough that no plan finds them unless it is their first sleep, their turn, or they were cut: the first
    sleep is on 2026-11-02 (everything is new to it), the budget of 10 cuts all but five of the pairs."""
    root = world(tmp_path, pairs=6)
    for p in root.glob("notes/p/e*.md"):  # created long before: not fresh in any later plan
        p.write_text(re.sub(r"(?m)^(created|updated|verified): .*$", lambda m: f"{m[1]}: 2026-10-01", p.read_text(encoding="utf-8")), encoding="utf-8")
    return root


def at(monkeypatch, day):
    monkeypatch.setenv("SB_TODAY", day.isoformat())


def judge_all(root, out):
    for a, b in listed_pairs(out):
        assert sb(root, "sleep", "unrelated", a, b, "different quantities despite shared words")[0] == 0


def one_sleep(root, monkeypatch, day, judge=True):
    at(monkeypatch, day)
    assert sb(root, "sleep", "begin")[0] == 0
    out = plan(root)
    if judge:
        judge_all(root, out)
    assert sb(root, "sleep", "done", "test sleep")[0] == 0
    return out


def turn_days(slug, last, day):
    """The rolling condense's own day of a note lies in the days since the last sleep: the rule of docs/design.md, Condense."""
    import hashlib
    h = int(hashlib.sha1(slug.encode()).hexdigest()[:8], 16)
    return any((last + timedelta(days=k)).toordinal() % 30 == h % 30 for k in range(1, min((day - last).days, 30) + 1))


PAIR_SLUGS = [f"e{i:02d}{x}" for i in range(6) for x in "ab"]


def quiet_start():
    """A first sleep day such that no note of cut_world is in its turn on the next two days: only the cut mark can bring a pair back."""
    d = date(2026, 11, 20)
    while any(turn_days(s, d, d + timedelta(1)) or turn_days(s, d + timedelta(1), d + timedelta(2)) for s in PAIR_SLUGS + [x + "-new" for x in PAIR_SLUGS]):
        d += timedelta(1)
    return d


def test_a_pair_the_budget_cut_is_found_again_in_the_next_sleep_without_being_fresh_or_in_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)  # upkeep gets 10 items, five pairs
    root = cut_world(tmp_path)
    d0 = quiet_start()
    first = one_sleep(root, monkeypatch, d0)
    assert len(listed_pairs(first)) == 5, first.split("\n##")[0]
    allp = {(f"e{i:02d}a", f"e{i:02d}b") for i in range(6)}
    cut = allp - set(listed_pairs(first))
    assert len(cut) == 1
    (a, b), = cut
    assert cut_slugs(root) == {a, b}  # the vormerkung
    d1 = d0 + timedelta(days=1)
    second = one_sleep(root, monkeypatch, d1, judge=False)
    assert (a, b) in listed_pairs(second), second.split("\n##")[0]
    assert cut_slugs(root) == set()  # a plan listed a pair of theirs: the mark is gone


def test_without_the_cut_mark_the_same_pair_is_not_found_the_next_day(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = cut_world(tmp_path)
    d0 = quiet_start()
    first = one_sleep(root, monkeypatch, d0)
    (a, b), = {(f"e{i:02d}a", f"e{i:02d}b") for i in range(6)} - set(listed_pairs(first))
    write_log(root, "condense.tsv")  # the mark removed
    at(monkeypatch, d0 + timedelta(days=1))
    assert (a, b) not in listed_pairs(plan(root))  # not fresh, not in turn: nothing brings it back


def test_each_live_plan_replaces_the_file_with_the_pairs_it_cut_and_did_not_list(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = cut_world(tmp_path)
    d0 = quiet_start()
    first = one_sleep(root, monkeypatch, d0)
    (a, b), = {(f"e{i:02d}a", f"e{i:02d}b") for i in range(6)} - set(listed_pairs(first))
    rows = [ln.split("\t") for ln in (root / ".sb" / "condense.tsv").read_text().splitlines()]
    assert sorted(r[1] for r in rows) == [a, b] and all(len(r) == 3 and r[0] == d0.isoformat() for r in rows)  # date, slug, renames
    with open(root / ".sb" / "condense.tsv", "a", encoding="utf-8") as f:
        f.write(f"{d0}\tjunk-note\t0\n")
    at(monkeypatch, d0 + timedelta(days=1))
    assert sb(root, "sleep", "begin")[0] == 0
    out = plan(root)
    assert (a, b) in listed_pairs(out)
    assert (root / ".sb" / "condense.tsv").read_text() == ""  # replaced: the junk row and the listed pair are gone


def test_the_listed_pair_does_not_come_back_in_the_sleep_after(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = cut_world(tmp_path)
    d0 = quiet_start()
    first = one_sleep(root, monkeypatch, d0)
    (a, b), = {(f"e{i:02d}a", f"e{i:02d}b") for i in range(6)} - set(listed_pairs(first))
    one_sleep(root, monkeypatch, d0 + timedelta(days=1), judge=False)  # lists it, nobody judges it
    at(monkeypatch, d0 + timedelta(days=2))
    assert (a, b) not in listed_pairs(plan(root))


def test_a_cut_pair_is_found_again_after_one_of_its_notes_was_renamed(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = cut_world(tmp_path)
    d0 = quiet_start()
    first = one_sleep(root, monkeypatch, d0)
    (a, b), = {(f"e{i:02d}a", f"e{i:02d}b") for i in range(6)} - set(listed_pairs(first))
    assert sb(root, "rename", a, a + "-new")[0] == 0
    at(monkeypatch, d0 + timedelta(days=1))
    assert (a + "-new", b) in [tuple(sorted(p)) for p in listed_pairs(plan(root))] or (b, a + "-new") in listed_pairs(plan(root))


def test_a_plan_without_a_running_sleep_writes_no_cut_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = cut_world(tmp_path)
    at(monkeypatch, quiet_start())
    plan(root)
    assert not (root / ".sb" / "condense.tsv").exists() or (root / ".sb" / "condense.tsv").read_text() == ""


@tiny
def test_a_note_in_a_cut_pair_and_in_a_listed_pair_is_not_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 2)  # room for one pair
    root = init_vault(tmp_path)
    for s_ in ("c00a", "c00b", "c00c"):  # three duplicates: the pairs a~b and a~c
        add_note(root, s_, project="p", title="pairalpha1x pairbeta1x", cue="pairgamma1x pairdelta1x", gist="Gist: pairepsilon1x.",
                 extra={"created": "2026-11-02", "updated": "2026-11-02", "verified": "2026-11-02"})
    write_log(root, "sleep.tsv", ["2026-11-01T12:00", 0, 0, 0, 0, 0, 0, "s"])
    sb(root, "sleep", "begin")
    assert listed_pairs(plan(root)) == [("c00a", "c00b")]
    assert cut_slugs(root) == {"c00c"}  # c00a is in the pair that was listed


# ---- 28. display: stats and rules --------------------------------------------------------------------------------

STATS = re.compile(r"a sleep takes (\d+) items \(inbox (\w+), verify (\w+), upkeep (\w+)\)")


def stats_line(root):
    m = STATS.search(sb(root, "stats")[1])
    assert m, sb(root, "stats")[1]
    return m.groups()


def test_stats_shows_the_capacity_and_the_parts(tmp_path):
    root = init_vault(tmp_path)
    assert stats_line(root) == ("40", "shared", "shared", "shared")
    write_log(root, "sleep.tsv", want(inbox=12, verify=6))
    assert stats_line(root) == ("40", "12", "6", "shared")
    write_log(root, "sleep.tsv", want(inbox=12, verify=6, upkeep=5))
    assert stats_line(root) == ("40", "12", "6", "5")  # the capacity is the total, not the sum of the parts
    write_log(root, "sleep.tsv", old(40, 20))
    assert stats_line(root) == ("20", "shared", "shared", "shared")
    write_log(root, "sleep.tsv", row(total=(40, 20), inbox=(24, 24, 12)))
    assert stats_line(root) == ("20", "12", "shared", "shared")


def test_sleep_is_due_at_the_total_not_at_the_sum_of_the_parts(tmp_path):
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", want(stamp=f"{ago(1)}T12:00", inbox=12, verify=6, upkeep=5))
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 39}) is None  # 23 would be the sum of the parts
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 40}) == "sleep due: 40 items waiting (inbox 40)"


def test_rules_have_no_open_placeholder_and_stay_within_1200_words(tmp_path):
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", want(inbox=12, verify=6, upkeep=5))
    for where in (sb("unused", "rules"), sb(root, "rules")):
        code, out, _ = where
        assert code == 0 and not re.search(r"\{\w*\}", out) and len(out.split()) <= 1200


def test_rules_state_the_capacity_and_describe_the_three_parts(tmp_path):
    root = init_vault(tmp_path)
    plain = sb(root, "rules")[1]
    write_log(root, "sleep.tsv", row(total=(40, 5), inbox=(24, 24, 12), verify=(12, 12, 6), upkeep=(10, 10, 5)))  # F = 35
    learned_ = sb(root, "rules")[1]
    assert re.search(r"\b35\b", learned_) and not re.search(r"\b35\b", plain)
    for word in ("inbox", "verify", "forget"):
        assert word in learned_
    assert learned_ != plain


def test_review_names_the_capacity_and_the_parts_in_fading(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", row(total=(40, 5), inbox=(24, 24, 12), verify=(12, 12, 6), upkeep=(10, 10, 5)))
    out = sb(root, "review")[1]
    fading = out.split("## Fading")[1].split("\n## ")[0]
    assert "35 items" in fading and "inbox 12, verify 6, upkeep 5" in fading


def growth(*pairs_):
    """Rows (days ago, queues after the sleep); the first carries triples that make every part learned at 12, the latest
    one a plan of 10 that was not full (it says nothing about the budget)."""
    rows = []
    for i, (n, q) in enumerate(pairs_):
        t = {k: (24, 24, 12) for k in PARTS} if i == 0 else ({k: (12, 10, 0) for k in PARTS} if i == len(pairs_) - 1 else {})
        rows.append(row(stamp=f"{ago(n)}T12:00", queues=q, **t))
    return rows


def grown(root):
    return [x[:3] for x in usage.queue_growth(Vault(root), TODAY)]


def warned(root):
    out = sb(root, "review")[1]
    return [ln for ln in out.splitlines() if "queue" in ln and "grew" in ln]


def test_a_queue_that_grew_over_the_week_and_exceeds_its_part_is_warned_about(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", *growth((8, (10, 5, 3)), (1, (20, 5, 3))))
    assert grown(root) == [("inbox", 10, 20)] and learned(root, *growth((8, (10, 5, 3)), (1, (20, 5, 3)))) == {k: 12 for k in PARTS}
    w = warned(root)
    assert len(w) == 1 and "inbox" in w[0] and "10" in w[0] and "20" in w[0]


@pytest.mark.parametrize("old_q,new_q", [((5, 5, 3), (10, 5, 3)), ((8, 5, 3), (9, 5, 3)), ((20, 5, 3), (20, 5, 3)),
                                         ((20, 9, 3), (15, 5, 3)), ((13, 5, 3), (12, 5, 3)), ((0, 0, 0), (0, 0, 0)), ((3, 3, 3), (10, 10, 10))])
def test_no_warning_when_the_queue_stays_within_the_part_does_not_grow_or_shrinks(tmp_path, old_q, new_q):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", *growth((8, old_q), (1, new_q)))
    assert grown(root) == [] and warned(root) == []


def test_no_warning_with_less_than_a_week_of_history(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", *growth((6, (10, 5, 3)), (0, (50, 50, 50))))
    assert grown(root) == [] and warned(root) == []


def test_exactly_a_week_of_history_counts_and_the_comparison_row_is_the_latest_one_old_enough(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", *growth((30, (1, 1, 1)), (10, (15, 5, 3)), (8, (5, 5, 3)), (6, (50, 5, 3)), (1, (20, 5, 3))))
    assert grown(root) == [("inbox", 5, 20)]  # the row of 8 days ago, not 30 or 10
    write_log(root, "sleep.tsv", *growth((7, (5, 5, 3)), (0, (20, 5, 3))))
    assert grown(root) == [("inbox", 5, 20)]
    write_log(root, "sleep.tsv", *growth((7, (5, 5, 3)), (6, (20, 5, 3))))  # the latest row is only a day newer
    assert grown(root) == []


def test_each_part_is_judged_by_its_own_queue_and_budget(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", *growth((9, (10, 4, 4)), (1, (30, 13, 13))))
    assert grown(root) == [("inbox", 10, 30), ("verify", 4, 13), ("upkeep", 4, 13)]
    assert len(warned(root)) == 3


def test_rows_without_valid_queues_are_no_history(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    rows = growth((9, (10, 5, 3)), (1, ("x", "5", "3")))
    write_log(root, "sleep.tsv", *rows)
    assert grown(root) == [] and warned(root) == []



def test_a_queue_longer_than_what_the_last_sleep_did_warns_even_at_the_part_budget(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", *growth((8, (5, 5, 3)), (1, (12, 5, 3))))
    assert learned(root, *growth((8, (5, 5, 3)), (1, (12, 5, 3)))) == {k: 12 for k in PARTS}
    assert grown(root) == [("inbox", 5, 12)] and len(warned(root)) == 1  # the last sleep did 10 of the inbox, the queue is 12


def test_a_part_that_got_spill_room_is_judged_by_what_it_did_not_by_the_plan_it_got(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    first = row(stamp=f"{ago(8)}T12:00", queues=(5, 5, 3), inbox=(12, 12, 6))  # part budget 6
    last = row(stamp=f"{ago(1)}T12:00", queues=(15, 5, 3), inbox=(6, 20, 14))  # a plan of 20 (spill) with 14 left: back to 6
    assert learned(root, first, last) == {"inbox": 6}
    assert grown(root) == [("inbox", 5, 15)] and len(warned(root)) == 1  # 15 is more than the part budget of 6


# ---- 30. 31. scenarios with the simulated sleeper ----------------------------------------------------------------

def sim_world(tmp_path, monkeypatch, notes=60, seed=11):
    monkeypatch.setattr(usage, "B0", 12)  # small plans keep the scenario fast
    rng = random.Random(seed)
    vocab = sim.Vocab(rng)
    root, _, _ = sim.build_vault(tmp_path, rng, vocab, n=notes, pairs=0, d0=TODAY)
    return root, rng, vocab


def flood(root, rng, k, n=25):
    for i in range(n):
        sim.run(root, "capture", "-p", "heat", "-s", "tests/sim.py", f"flood {k} item {i} measured {rng.randrange(10 ** 6)} on subject{k}q{i}z")


def sleep_rows(root):
    return [ln.split("\t") for ln in (Path(root) / ".sb" / "sleep.tsv").read_text().splitlines()]


def test_a_sleeper_that_often_leaves_verify_undone_does_not_shrink_the_inbox_part(tmp_path, monkeypatch):
    root, rng, vocab = sim_world(tmp_path, monkeypatch)
    v = Vault(root)
    old_due = [f"{0xeee000 + i:06x}" for i in range(15)]  # lines older than 30 days: they must be shown before they can expire
    write_log(root, "inbox.tsv", *[f"{i}\t2026-09-{1 + n:02d}\theat\t\tolder remark {n} on oldtopic{n}z" for n, i in enumerate(old_due)])
    inbox_b, verify_b = [], []
    for k in range(8):
        monkeypatch.setenv("SB_TODAY", (TODAY + timedelta(days=k)).isoformat())
        flood(root, rng, k)
        sim.sleeper(root, rng, vocab=vocab, lazy_every=2, unverifiable_every=0, veto_every=0)  # every second check is left open
        got, _ = usage.budgets(v)
        inbox_b.append(got.get("inbox"))
        verify_b.append(got.get("verify"))
        assert inbox.expired(v) == [], k  # a due line expires only after a plan showed it and the sleeper left it
    assert None not in inbox_b and all(b >= a for a, b in zip(inbox_b, inbox_b[1:])), inbox_b  # booked lines are never left
    assert inbox_b[-1] > inbox_b[0]  # and it grew with the work that was done
    assert any(b < a for a, b in zip(verify_b, verify_b[1:])), verify_b  # verify fell with what was left of it
    rows = sleep_rows(root)
    assert all(r[13] == "0" for r in rows)  # inbox: nothing left, every sleep
    assert sum(int(r[16]) > 0 for r in rows) >= 6  # verify: almost every sleep left something
    assert not {r[0] for r in inbox.open_lines(v)} & set(old_due)  # the due lines were shown and settled, none waits


def test_a_week_of_inbox_flood_still_verifies_notes_in_every_sleep(tmp_path, monkeypatch):
    root, rng, vocab = sim_world(tmp_path, monkeypatch, notes=60, seed=5)
    verified, listed = [], []
    for k in range(7):
        monkeypatch.setenv("SB_TODAY", (TODAY + timedelta(days=k)).isoformat())
        flood(root, rng, k, n=30)
        res = sim.sleeper(root, rng, vocab=vocab)
        verified.append(res["verified"])
        listed.append(res["verify_listed"])
    assert all(n > 0 for n in verified), (verified, listed)
    assert all(n >= 3 for n in listed), listed  # a share, not the one or two slots a flood left in 0.3.6
