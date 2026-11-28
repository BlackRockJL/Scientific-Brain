"""sb 0.3.8 part budgets (inbox, verify, upkeep): learning, capacity, clock, plan filling, the log, cut pairs, display, scenarios.

The expectations come from the specifications (_labor/projekte/sb-verify-anteil/spec.md for 0.3.7 and spec_038.md, section
"Stand 3", for what 0.3.8 changes), worked out by hand, not from reading the code. A few tests restate a rule as a small
reference model; they say so. Stand 3: a row has 26 fields, the last three are `held` per part (work that waited at the start
of the plan and found no room). A part budget never falls; it grows only when the part finished (at most a tenth left) and
held work: b = max(b, done + held). An unfinished part holds. F grows after a finished plan only if work was held; the
capacity is C = max(F, D, H).
"""
import os
import random
import re
import time
from datetime import date, datetime, timedelta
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


@pytest.fixture(params=["UTC", "Asia/Tokyo", "America/Los_Angeles"])
def zone(request):
    """The local time zone of the process (the log's times with a zone are read in it); June has no change of clocks."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = request.param
    time.tzset()
    yield request.param
    os.environ.pop("TZ") if old is None else os.environ.__setitem__("TZ", old)
    time.tzset()


def ago(n):
    return TODAY - timedelta(days=n)


# ---- sleep.tsv rows ---------------------------------------------------------------------------------------------

def old(size, left, park=None, stamp="2026-11-01T12:00"):
    """A row of sb <= 0.3.6: eight fields, then plan size, items left and (as of 0.3.5) the parked ones."""
    return [stamp, 0, 0, 0, 0, 0, 0, "s", size, left] + ([] if park is None else [park])


def row(stamp="2026-11-01T12:00", total=(0, 0), park=0, queues=("", "", ""), held=None, **parts):
    """A row of 23 fields (sb 0.3.7): total size and left, parked, per part (budget, size, left), the queues after the sleep.
    With held=(inbox, verify, upkeep) the three fields of 0.3.8 follow (26 fields). A part without a triple gets empty
    fields, which is what `sleep done` writes for it."""
    out = [stamp, 0, 0, 0, 0, 0, 0, "s", *total, park]
    for k in PARTS:
        out += list(parts.get(k, ("", "", "")))
    return out + list(queues) + ([] if held is None else list(held))


def want(stamp="2026-11-01T12:00", total=(0, 0), **budgets):
    """A row after which each named part has exactly this budget b >= 1: a finished plan of b items, nothing waiting."""
    return row(stamp=stamp, total=total, **{k: (b, b, 0) for k, b in budgets.items()})


def one(k, logged, size, left, after="", **kw):
    """A row of sb 0.3.7 with the triple of part k and that part's queue after the sleep (empty: none logged); without
    the held fields the queue after the sleep stands for the work held."""
    queues = ["", "", ""]
    queues[PARTS.index(k)] = after
    return row(queues=queues, **{k: (logged, size, left)}, **kw)


def held1(k, logged, size, left, held, queue=""):
    """A row of sb 0.3.8 with the triple of part k and held work of that part; the queue after the sleep may differ."""
    h, queues = ["", "", ""], ["", "", ""]
    h[PARTS.index(k)] = held
    queues[PARTS.index(k)] = queue
    return row(queues=queues, held=h, **{k: (logged, size, left)})


def learn(root, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.budgets(Vault(root))


def learned(root, *rows):
    return learn(root, *rows)[0]


def chain(root, k, first, n, left_all=True):
    """n sleeps of part k, each a plan of the budget the replay gave before (the first: `first`) in which nothing was done
    (left_all) or all was: budgets after sleeps 1..n."""
    rows, got, b = [], [], first
    for _ in range(n):
        rows.append(row(**{k: (b, b, b if left_all else 0)}))
        b = learned(root, *rows)[k]
        got.append(b)
    return got


@pytest.fixture
def root(tmp_path):
    return init_vault(tmp_path)


# ---- 1. no part columns: the total F of 0.3.6, the capacity max(F, D) --------------------------------------------

OLD_LOGS = [  # rows, F = total_budget (the 0.3.6 rule), C = budget = max(F, D, H): D the best of the week (a finished plan
    # counts with its size, else what was done), H the plan of the latest sleep if it left more than a tenth
    ([], 40, 40), ([old(40, 0)], 50, 50), ([old(40, 4)], 50, 50),
    ([old(40, 5)], 35, 40),  # H: the plan of 40 left 5 (more than a tenth): the next one is not smaller
    ([old(40, 20)], 20, 40), ([old(40, 40)], 10, 40), ([old(40, 99)], 10, 40),
    ([old(39, 0)], 40, 40), ([old(0, 0), old(0, 9)], 40, 40),
    ([old(40, 20), old(20, 0)], 25, 25), ([old(40, 0), old(50, 0), old(62, 0)], 78, 78), ([old(38, 0, 2)], 50, 50),
    ([old(40, 20), old(25, 0), old(31, 0)], 31, 31),
    ([old(60, 0)], 50, 60),  # 60 done beat F = 50
    ([old(40, 20), old(60, 0)], 25, 60),  # F fell to 25 after the first, the second did 60
    ([old(40, 0), old(60, 50)], 10, 60),  # one weak sleep (10 of 60) does not throttle: D = 40, H = 60, the plan stays at 60
    ([old(40, 0, stamp="2026-10-01T12:00"), old(60, 50)], 10, 60),  # the 40 is a week older (D = 10), H = 60 holds it anyway
]


@pytest.mark.parametrize("rows,f,c", OLD_LOGS)
def test_without_part_columns_the_total_is_that_of_0_3_6_and_the_capacity_the_more_of_it_and_the_best_sleep(root, rows, f, c):
    write_log(root, "sleep.tsv", *rows)
    v = Vault(root)
    assert usage.total_budget(v) == f and usage.budget(v) == c and usage.budgets(v) == ({}, c)


def test_the_total_is_not_clamped_when_no_part_is_learned(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 5)  # below B_MIN: the start value stands
    assert learn(root) == ({}, 5) and usage.budget(Vault(root)) == 5
    monkeypatch.setattr(usage, "B0", 300)  # above B_MAX: the capacity is not cut below F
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
    assert learn(root, *rows) == ({"verify": 10}, 50)  # F: the 11-field row filled the plan (50); 20 < 50 says nothing
    assert usage.budget(Vault(root)) == 50  # the capacity is F (D = 40 is less): the parts do not enter it


def test_the_total_reads_the_parked_column_of_a_row_with_part_columns(root):
    # 38 + 2 parked fill the plan of 40; the part columns must not hang on to the parked field
    assert learn(root, row(total=(38, 0), park=2, verify=("", "", ""))) == ({}, 50)
    assert learn(root, row(total=(38, 0), park=0)) == ({}, 40)


def test_the_total_of_a_23_field_row_is_that_of_0_3_6(root):
    assert learn(root, row(total=(40, 20))) == ({}, 40)  # F = 20; H = 40, the plan that left half
    assert learn(root, row(total=(40, 20)), row(total=(20, 0))) == ({}, 25)  # F = 25; D = 20, H = 0 after a finished plan


# ---- 3. a part's budget: start, rise while work waits, never fall ------------------------------------------------

@EACH_PART
@pytest.mark.parametrize("logged,size,nb", [(5, 5, 5), (5, 9, 9), (5, 7, 7), (5, 20, 20), (8, 8, 8), (1, 1, 1), (40, 40, 40)])
def test_a_plan_the_budget_filled_with_nothing_waiting_keeps_the_budget_or_what_was_done(root, k, logged, size, nb):
    # start: size at least the budget, so the part is learned from the budget it had; nothing waits: max(b, size - left)
    assert learned(root, one(k, logged, size, 0, 0)) == {k: nb}
    assert learned(root, one(k, logged, size, 0)) == {k: nb}  # no queue logged: nothing waits either


@EACH_PART
def test_nothing_waiting_the_budget_follows_what_was_done_but_never_falls(root, k):
    first = want(**{k: 8})
    assert learned(root, first, one(k, 8, 12, 0, 0)) == {k: 12}  # more done than the budget: the budget rises to it
    assert learned(root, first, one(k, 8, 12, 0, 0), one(k, 12, 6, 0, 0)) == {k: 12}  # a small plan does not lower it
    assert learned(root, first, one(k, 8, 3, 0, 0), one(k, 8, 1, 0, 0)) == {k: 8}


@EACH_PART
@pytest.mark.parametrize("logged,size,left,after,nb", [
    (8, 8, 0, 5, 13),    # finished, 5 waiting: the next plan may take what it did plus all that waited
    (8, 8, 0, 20, 28),
    (8, 5, 0, 3, 8),     # a plan below the budget with work waiting is learned too; 5 + 3 = 8
    (8, 5, 0, 6, 11),
    (4, 20, 0, 1, 21),   # spill: the part did 20 of a budget of 4
    (8, 10, 1, 5, 14),   # exactly a tenth left is finished: 9 + 5
    (8, 10, 1, 0, 9),    # one left waits (no queue after it): finished, max(8, 10 - 1 + 0)
    (8, 20, 2, 5, 23),   # a tenth of 20 is 2: finished, 18 + 5
    (8, 10, 0, 0, 10),   # nothing waiting: max(b, size - left)
])
def test_waiting_work_and_a_finished_part_raise_the_budget_to_what_was_done_plus_what_waits(root, k, logged, size, left, after, nb):
    assert learned(root, one(k, logged, size, left, after)) == {k: nb}


@EACH_PART
@pytest.mark.parametrize("logged,size,left,after,nb", [
    (8, 8, 4, 0, 8),      # not finished: the budget holds, max(8, 4); a plan the sleeper cannot do gains nothing from more
    (8, 8, 8, 0, 8),      # nothing done: it still does not fall
    (4, 4, 2, 0, 4),
    (1, 1, 1, 0, 1),
    (2, 2, 1, 0, 2),
    (3, 3, 1, 0, 3),
    (12, 12, 6, 3, 12),   # work waiting after it does not matter for an unfinished part
    (8, 8, 4, 9, 8),
    (40, 40, 20, 0, 40),
    (4, 30, 20, 0, 10),   # done 10 is more than the budget of 4: the budget rises to what was done, not by a quarter
    (8, 10, 2, 5, 8),     # 2 of 10 is more than a tenth: max(8, 8) = 8
    (8, 20, 3, 5, 17),    # 3 of 20 is more than a tenth: max(8, 17)
    (8, 7, 3, 0, 7),      # a plan below its budget with work left is learned at what the plan gave it: 7, then max(7, 4)
    (8, 3, 99, 0, 3),     # left beyond the size: all of it left, nothing done (not a negative done); learned at the size 3
])
def test_an_unfinished_part_holds_its_budget_or_rises_to_what_was_done_and_never_grows_by_a_quarter(root, k, logged, size, left, after, nb):
    assert learned(root, one(k, logged, size, left, after)) == {k: nb}


@EACH_PART
@pytest.mark.parametrize("logged,size,left,held,nb", [
    (8, 8, 4, 0, 8), (8, 8, 4, 30, 8),  # held work does not make an unfinished part grow (not in 0.3.7 either: no quarter)
    (8, 8, 8, 50, 8), (4, 30, 20, 7, 10), (8, 20, 3, 9, 17),
])
def test_held_work_does_not_make_an_unfinished_part_grow_in_a_row_with_held_fields(root, k, logged, size, left, held, nb):
    assert learned(root, held1(k, logged, size, left, held, queue=held)) == {k: nb}


@EACH_PART
def test_a_plan_below_the_budget_with_nothing_waiting_teaches_nothing_until_a_part_is_learned(root, k):
    for triple in [(10, 9, 0), (10, 1, 0), (3, 2, 0), (8, 7, 0)]:
        assert learned(root, one(k, *triple, 0)) == {}, triple
        assert learned(root, one(k, *triple)) == {}, triple
    assert learned(root, one(k, 8, 7, 0, 2)) == {k: 9}  # as soon as work waits after it, it is learned: 7 + 2


@EACH_PART
def test_a_part_that_is_learned_takes_a_small_plan_as_a_lesson_only_when_work_waits(root, k):
    first = want(**{k: 8})
    assert learned(root, first, one(k, 8, 5, 0, 0)) == {k: 8}  # 5 < 8, nothing waits: nothing changes
    assert learned(root, first, one(k, 8, 5, 5, 0)) == {k: 8}  # the same plan with everything left: it holds, no growth
    assert learned(root, first, one(k, 8, 5, 0, 4)) == {k: 9}  # finished with 4 waiting: max(8, 5 + 4)
    assert learned(root, first, held1(k, 8, 5, 0, 4)) == {k: 9}  # the same with the held field


@EACH_PART
def test_after_the_first_row_the_replayed_budget_counts_not_the_one_a_row_logged(root, k):
    first = want(**{k: 8})
    assert learned(root, first, one(k, 100, 4, 4, 0)) == {k: 8}  # unfinished: holds the replayed 8, not the logged 100
    assert learned(root, first, one(k, 1, 1, 0, 3)) == {k: 8}  # max(8, 1 + 3)


@EACH_PART
def test_the_queue_of_another_part_does_not_matter(root, k):
    others = [x for x in PARTS if x != k]
    queues = ["50", "50", "50"]
    queues[PARTS.index(k)] = ""
    got = learned(root, row(queues=queues, **{k: (8, 8, 0)}, **{x: (8, 8, 0) for x in others}))
    assert got[k] == 8 and all(got[x] == 58 for x in others)  # each of the others: finished with 50 waiting


@EACH_PART
def test_a_part_whose_queue_after_the_sleep_is_longer_than_it_did_takes_the_queue(root, k):
    assert learned(root, one(k, 10, 10, 0, 7)) == {k: 17}
    assert learned(root, one(k, 10, 10, 0, 3)) == {k: 13}
    assert learned(root, one(k, 10, 10, 0, 0)) == {k: 10}


def test_the_budget_does_not_fall_after_one_bad_sleep(root):
    good = want(inbox=12, verify=12, upkeep=12)
    bad = row(stamp="2026-11-02T12:00", total=(36, 36), inbox=(12, 12, 12), verify=(12, 12, 12), upkeep=(12, 12, 12))
    assert learned(root, good) == {k: 12 for k in PARTS}
    assert learned(root, good, bad) == {k: 12 for k in PARTS}  # nothing done: it holds at 12 (no fall, no growth)


@EACH_PART
def test_a_part_that_finished_while_another_left_all_undone_keeps_its_budget(root, k):
    rows = [row(**{x: (6, 6, 6 if x == k else 0) for x in PARTS})]
    got = learned(root, *rows)
    assert all(got[x] == 6 for x in PARTS)  # the one that left all holds at 6 as well: it neither falls nor grows


@EACH_PART
def test_size_zero_rows_say_nothing(root, k):
    assert learned(root, row(**{k: (5, 0, 0)}), row(**{k: (0, 0, 0)})) == {}
    assert learned(root, row(**{k: (5, 0, 0)}), row(**{k: (5, 5, 0)})) == {k: 5}


@EACH_PART
def test_the_first_row_decides_the_start_and_a_row_before_it_that_taught_nothing_is_skipped(root, k):
    skipped = one(k, 20, 5, 0, 0)  # below its budget, nothing waits
    assert learned(root, skipped, one(k, 6, 6, 0, 0)) == {k: 6}  # learned only from the second, with its budget 6


# ---- 4. a part that left everything undone is not throttled and does not grow ----------------------------------------

@EACH_PART
@pytest.mark.parametrize("first,n", [(1, 7), (2, 6), (8, 6)])
def test_sleeps_that_did_nothing_hold_the_budget_it_neither_falls_nor_grows(root, k, first, n):
    assert chain(root, k, first, n) == [first] * n


@EACH_PART
def test_a_finishing_sleeper_with_held_work_takes_it_all_each_time_then_holds(root, k):
    """Chain by hand: finished plans of the budget while work was held: b -> b + held; held shrinks to none; then it holds."""
    rows = [held1(k, 4, 4, 0, 10)]
    assert learned(root, *rows) == {k: 14}  # 4 done + 10 held
    rows.append(held1(k, 14, 14, 0, 6))
    assert learned(root, *rows) == {k: 20}  # 14 + 6
    rows.append(held1(k, 20, 20, 0, 0))
    assert learned(root, *rows) == {k: 20}  # nothing held: holds
    rows.append(held1(k, 20, 12, 0, 0))
    assert learned(root, *rows) == {k: 20}  # a small plan, nothing held: no fall


@EACH_PART
def test_sleeps_that_do_everything_while_work_waits_take_all_that_waited_at_once(root, k):
    rows = [one(k, 4, 4, 0, 40)]  # 40 waiting after a finished plan of 4
    assert learned(root, *rows) == {k: 44}
    rows.append(one(k, 44, 44, 0, 0))  # the plan took them all
    assert learned(root, *rows) == {k: 44}


@EACH_PART
def test_a_backlog_that_a_sleep_cannot_finish_does_not_make_the_plan_larger(root, k):
    rows, got, b = [], [], 4
    for _ in range(4):  # a sleeper that does one item of every plan while 60 wait: the plan is offered the same each time
        rows.append(one(k, b, b, b - 1, 60))
        b = learned(root, *rows)[k]
        got.append(b)
    assert got == [4, 4, 4, 4], got  # more on offer would not help a sleeper who cannot do what it is offered


# ---- 5. parked notes ---------------------------------------------------------------------------------------------

def test_parked_notes_fill_the_verify_plan_but_are_neither_size_nor_left(root):
    assert learned(root, row(park=2, verify=(5, 3, 0))) == {"verify": 5}  # 3 + 2 parked fill the plan of 5: learned, 5
    assert learned(root, row(park=1, verify=(5, 3, 0))) == {}  # 3 + 1 do not, nothing waits
    assert learned(root, row(park=1, verify=(5, 4, 1))) == {"verify": 5}  # 4 + 1 fill 5: learned at 5; 1 of 4 left is unfinished: holds
    assert learned(root, row(park=0, verify=(5, 4, 1))) == {"verify": 4}  # 4 < 5: work left makes it learned at the size 4, then max(4, 3)
    assert learned(root, row(park=4, verify=(8, 4, 0))) == {"verify": 8}  # 4 + 4 fill 8; done 4, parked is no done


@pytest.mark.parametrize("k", ["inbox", "upkeep"])
def test_for_inbox_and_upkeep_the_parked_column_does_not_fill_the_plan(root, k):
    assert learned(root, row(park=2, **{k: (5, 3, 0)})) == {}
    assert learned(root, row(park=0, **{k: (5, 5, 0)})) == {k: 5}


# ---- 6. broken part fields and missing columns -------------------------------------------------------------------

BROKEN = [("x", "5", "0"), ("5", "y", "0"), ("5", "5", "z"), ("", "", ""), ("-5", "5", "0"), ("5", "-5", "0"), ("5", "5", "-1"),
          ("²", "5", "0"), ("5", "²", "0"), ("5", "5", "²"), (" 5", "5", "0"), ("5.5", "5", "0"), ("5", "5", ""),
          ("٣", "5", "0")]


@EACH_PART
@pytest.mark.parametrize("bad", BROKEN)
def test_a_broken_part_triple_skips_that_part_only_the_total_still_counts(root, k, bad):
    good = {x: (10, 10, 0) for x in PARTS if x != k}
    got = learn(root, row(total=(40, 0), **good, **{k: bad}))
    assert got == ({x: 10 for x in PARTS if x != k}, 50)


@EACH_PART
def test_a_broken_row_between_good_ones_does_not_disturb_the_chain(root, k):
    rows = [row(**{k: (8, 8, 0)}), row(**{k: ("x", "y", "z")}), "garbage", row(**{k: (8, 8, 0)}, queues=("9", "9", "9"))]
    assert learned(root, *rows) == {k: 17}  # the broken rows say nothing; the last finished plan took the 9 held


def test_rows_that_end_before_a_triple_leave_that_part_alone(root):
    short = row(total=(40, 0), inbox=(10, 10, 0), verify=(10, 10, 0), upkeep=(10, 10, 0))[:14]  # only the inbox triple is there
    assert learn(root, short) == ({"inbox": 10}, 50)
    assert learn(root, short[:13]) == ({}, 50)  # the inbox triple is cut short
    assert learn(root, short[:16]) == ({"inbox": 10}, 50)  # the verify triple is cut short


def test_a_broken_total_does_not_hide_the_parts(root):
    assert learn(root, row(total=("x", "y"), inbox=(10, 10, 0))) == ({"inbox": 10}, 40)


@EACH_PART
def test_a_row_without_the_queue_columns_has_nothing_waiting_after_it(root, k):
    full = row(**{k: (8, 8, 0)}, queues=("30", "30", "30"))
    assert learned(root, full) == {k: 38}
    assert learned(root, full[:20]) == {k: 8}  # no queues: after = 0, the budget stays
    assert learned(root, row(**{k: (8, 8, 4)})[:20]) == {k: 8}  # work left, unfinished: it holds
    assert learned(root, held1(k, 8, 8, 0, 5)[:20]) == {k: 8}  # no queues and no held fields (a row cut short): nothing held


@EACH_PART
@pytest.mark.parametrize("bad", ["x", "-3", "²", " 4", "4.0", "", "٣"])
def test_a_broken_queue_field_counts_as_nothing_waiting(root, k, bad):
    assert learned(root, one(k, 8, 8, 0, bad)) == {k: 8}
    assert learned(root, one(k, 8, 8, 4, bad)) == {k: 8}  # unfinished with no readable queue: holds
    assert learned(root, held1(k, 8, 8, 0, bad, queue=bad)) == {k: 8}  # neither held nor queue readable: nothing held


# ---- 7. the constants are live ----------------------------------------------------------------------------------

def test_b_max_bounds_a_part(root, monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 30)
    assert learned(root, row(inbox=(28, 28, 0))) == {"inbox": 28}  # no growth without waiting work
    assert learned(root, row(inbox=(28, 28, 28))) == {"inbox": 28}  # unfinished: it holds
    assert learned(root, row(inbox=(40, 40, 0))) == {"inbox": 30}  # what was done, cut
    assert learned(root, one("inbox", 20, 20, 0, 100)) == {"inbox": 30}  # 120 cut
    assert learned(root, held1("inbox", 20, 20, 0, 100)) == {"inbox": 30}  # 120 cut
    assert learned(root, row(inbox=(20, 20, 20), verify=(20, 20, 20), upkeep=(20, 20, 20))) == {"inbox": 20, "verify": 20, "upkeep": 20}


def test_a_part_is_at_least_one_item_and_b_min_does_not_bound_it(root, monkeypatch):
    assert learned(root, row(inbox=(0, 1, 1), verify=(0, 3, 3), upkeep=(0, 1, 1))) == {"inbox": 1, "verify": 1, "upkeep": 1}
    monkeypatch.setattr(usage, "B_MIN", 15)
    assert learn(root, row(total=(40, 40), inbox=(5, 5, 5))) == ({"inbox": 5}, 40)  # F falls to the floor 15 (the part not); H holds C at 40


def test_b0_starts_the_total(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 20)
    assert learn(root) == ({}, 20)
    assert learn(root, row(inbox=(10, 10, 0))) == ({"inbox": 10}, 20)
    assert usage.budget(Vault(root)) == 20


# ---- 8. never falling over long mixed logs -----------------------------------------------------------------------

def junk_rows(rng, n):
    """n rows of every kind: any budget, size, left and queue, broken fields, a part missing, old rows, garbage."""
    rows = []
    for i in range(n):
        r = rng.random()
        if r < 0.05:
            rows.append("garbage")
        elif r < 0.10:
            rows.append(old(rng.choice([0, 10, 40]), rng.choice([0, 5, 99])))
        else:
            parts = {k: (rng.choice([0, 1, 3, 8, 20, 60]), rng.choice([0, 1, 2, 5, 8, 30]), rng.choice([0, 0, 1, 4, 8, 50, "x"]))
                     for k in PARTS if rng.random() > 0.2}
            held = rng.choice([None, [rng.choice([0, 0, 1, 7, 40, "", "x"]) for _ in PARTS]])  # None: a row of 0.3.7
            rows.append(row(stamp=f"2026-10-{i % 28 + 1:02d}T12:00", park=rng.choice([0, 2]), queues=[rng.choice([0, 0, 1, 7, 40, "", "x"]) for _ in PARTS],
                            held=held, **parts))
    return rows


@pytest.mark.parametrize("seed", range(8))
def test_no_part_budget_ever_falls_over_a_long_mixed_log(root, seed):
    rng, rows, prev = random.Random(100 + seed), [], {}
    for r in junk_rows(rng, 40):
        rows.append(r)
        got = learned(root, *rows)
        for k, b in prev.items():
            assert k in got and got[k] >= b, (k, b, got, rows[-1])
        assert all(1 <= b <= usage.B_MAX for b in got.values()), got
        prev = got
    assert prev, "a log of 40 rows teaches at least one part"


# ---- 9. the demonstrated capacity D and the capacity C = max(F, D) ------------------------------------------------

def sl(day, size, left, month="11"):
    return old(size, left, stamp=f"2026-{month}-{day:02d}T12:00")


def demo(root, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.demonstrated(Vault(root))


def test_sleep_rows_are_the_rows_with_a_readable_time_oldest_first_padded_to_23_fields(root, zone):
    write_log(root, "sleep.tsv", sl(5, 10, 0), "garbage", ["", 0, 0], ["2026-11-02", 0, 0, 0, 0, 0, 0, "midnight"],
              ["2026-06-12T02:00-05:00", 0, 0, 0, 0, 0, 0, "aware"], sl(3, 10, 0))
    got = usage.sleep_rows(Vault(root))
    assert [r[7] for _, r in got] == ["aware", "midnight", "s", "s"] and all(len(r) == usage.SLEEP_FIELDS for _, r in got)
    assert all(at.tzinfo is None for at, _ in got)  # naive local times
    assert [at for at, _ in got] == [datetime.fromisoformat("2026-06-12T02:00-05:00").astimezone().replace(tzinfo=None),
                                     datetime(2026, 11, 2), datetime(2026, 11, 3, 12), datetime(2026, 11, 5, 12)]


@pytest.mark.parametrize("args,out", [
    ((40, None, 40, 4, 0, 10), (50, None)),      # exactly a tenth left of a full plan: finished, a quarter more
    ((40, None, 40, 5, 0, 10), (35, 40)),        # more than a tenth: what was done, 40 is the known limit
    ((40, None, 39, 0, 0, 10), (40, None)),      # a plan below the budget says nothing
    ((40, None, 39, 0, 1, 10), (50, None)),      # a parked note fills it
    ((40, 40, 36, 0, 0, 10), (40, 40)),
    ((39, 40, 39, 0, 0, 10), (40, 41)),          # just below the limit: halfway towards it, and the limit rises by one
    ((40, None, 40, 40, 0, 10), (10, None)),     # nothing done: the floor, and no limit (below the floor says nothing)
    ((40, None, 20, 0, 0, 1, 20), (25, None)),   # the plan was made with a budget of 20
    ((100, None, 100, 0, 0, 10), (125, None)),
    ((190, None, 190, 0, 0, 10), (200, None)),   # capped at B_MAX
])
def test_step_is_the_learning_rule_of_0_3_6_that_the_total_keeps(args, out):
    assert usage.step(*args) == out


def test_demonstrated_is_zero_without_a_row_that_says_what_a_sleep_did(root):
    assert demo(root) == 0  # no log at all
    assert demo(root, ["2026-11-01T12:00", 0, 0, 0, 0, 0, 0, "s"], ["2026-09-01", 3, 1, 0, 2, "summary"]) == 0  # rows of before 0.3
    assert demo(root, sl(5, 0, 0)) == 0  # a sleep with an empty plan did nothing


def test_demonstrated_is_the_most_done_in_the_week_up_to_the_latest_sleep(root):
    # latest 11-08; the sleep of 10-31 is 8 days older: out; 11-01 is exactly WEEK days older: in
    assert demo(root, sl(31, 100, 10, "10"), sl(1, 40, 10), sl(5, 30, 10), sl(8, 12, 7)) == 30
    assert demo(root, sl(31, 100, 10, "10"), sl(5, 30, 10), sl(8, 12, 7)) == 20  # without the one of 11-01
    assert demo(root, sl(8, 12, 7)) == 5


def test_demonstrated_runs_from_the_latest_sleep_not_from_today(root, monkeypatch):
    rows = [sl(31, 100, 10, "10"), sl(1, 40, 10), sl(5, 30, 10), sl(8, 12, 7)]
    assert demo(root, *rows) == 30
    for today in ("2026-11-09", "2026-12-24", "2027-06-01", "2026-11-02"):
        monkeypatch.setenv("SB_TODAY", today)
        assert usage.demonstrated(Vault(root)) == 30, today


def test_demonstrated_takes_the_latest_by_time_not_the_last_appended(root):
    # the last appended is 11-01, the latest sleep 11-08: 10-31 is out of the window (taken from 11-01 the 90 would count)
    assert demo(root, sl(8, 12, 7), sl(31, 100, 10, "10"), sl(1, 30, 10)) == 20
    assert demo(root, sl(31, 100, 10, "10"), sl(1, 30, 10), sl(8, 12, 7)) == 20  # and in file order as well


def test_demonstrated_does_not_look_at_what_today_is_and_takes_rows_dated_ahead(root):
    # SB_TODAY is 11-08: a row of 11-14 is the latest and the one of 11-10 is within the week before it
    assert demo(root, sl(14, 8, 0), sl(10, 50, 0), sl(1, 99, 0)) == 50


def test_left_beyond_the_size_is_the_size_so_nothing_is_done_not_a_negative(root):
    assert demo(root, sl(5, 10, 99)) == 0


def test_done_is_size_minus_left(root):
    assert demo(root, sl(5, 10, 3)) == 7
    assert demo(root, sl(5, 10, 10)) == 0
    assert demo(root, sl(5, 10, 0)) == 10


def test_demonstrated_skips_broken_rows(root):
    broken = [["garbage", 0, 0, 0, 0, 0, 0, "s", 90, 0], ["", 0, 0, 0, 0, 0, 0, "s", 90, 0], old("x", 3), old(40, "y"),
              old("-5", 0), old(40, "-1"), old("²", 0), old(" 40", 0), old("4.0", 0), old("", ""), "garbage", sl(2, 20, 4)]
    assert demo(root, *broken) == 16
    # an unreadable time does not make a row the latest, nor does it count
    assert demo(root, sl(2, 20, 4), ["not a time", 0, 0, 0, 0, 0, 0, "s", 90, 0]) == 16


def test_a_row_with_a_date_only_counts_from_midnight(root):
    # latest: 11-08 12:00 (done 5). A date-only 11-02 is 6.5 days older: in. A date-only 10-31 is 8.5 days older: out
    latest = sl(8, 12, 7)
    assert demo(root, old(40, 10, stamp="2026-11-02"), old(99, 0, stamp="2026-10-31"), latest) == 30
    # a date-only row as the latest sleep is midnight: 11-01 12:00 is 6.5 days before it (in), 10-30 12:00 8.5 days (out)
    assert demo(root, sl(1, 40, 10), sl(30, 99, 0, "10"), old(8, 7, stamp="2026-11-08")) == 30


def test_demonstrated_reads_times_with_a_zone_in_local_time(root, zone):
    # in UTC: B 06-04T07:00 is 8 days before A (06-12T07:00): out; B2 06-05T07:00 is 7 days before: in. Read as written
    # without the zone, A (02:00) would be 7 days 19 h after B and B would count
    a = ["2026-06-12T02:00-05:00", 0, 0, 0, 0, 0, 0, "s", 8, 0]
    b = ["2026-06-04T07:00+00:00", 0, 0, 0, 0, 0, 0, "s", 90, 0]
    b2 = ["2026-06-05T07:00+00:00", 0, 0, 0, 0, 0, 0, "s", 30, 0]
    assert demo(root, b, b2, a) == 30
    assert demo(root, a, b2, b) == 30  # the order of the file does not matter
    assert demo(root, b, a) == 8  # without the 7-day one, only A itself is left


def test_a_row_with_a_zone_and_one_without_mix_in_local_time(root):
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        aware = ["2026-06-12T07:00+00:00", 0, 0, 0, 0, 0, 0, "s", 8, 0]
        naive = ["2026-06-11T12:00", 0, 0, 0, 0, 0, 0, "s", 50, 0]
        far = ["2026-06-04T06:59", 0, 0, 0, 0, 0, 0, "s", 90, 0]  # 8 days and 1 minute before the latest
        assert demo(root, far, naive, aware) == 50
    finally:
        os.environ.pop("TZ") if old_tz is None else os.environ.__setitem__("TZ", old_tz)
        time.tzset()


def test_the_capacity_is_the_more_of_the_total_and_the_best_sleep_of_the_week(root):
    assert usage.budget(Vault(root)) == 40  # no log: B0
    write_log(root, "sleep.tsv", old(40, 0), old(60, 50))  # F fell to 10, the best sleep did 40
    v = Vault(root)
    assert (usage.total_budget(v), usage.demonstrated(v), usage.budget(v)) == (10, 40, 60)  # H: the plan of 60 left most
    write_log(root, "sleep.tsv", old(40, 0), old(60, 20))  # F = 40 (40 done), best 40; the plan of 60 left a third: H = 60
    assert usage.budget(Vault(root)) == 60
    write_log(root, "sleep.tsv", old(40, 0), old(60, 10))  # F = 50, best 50, but 10 of 60 is more than a tenth: H = 60
    assert usage.budget(Vault(root)) == 60
    write_log(root, "sleep.tsv", old(40, 0), old(60, 6))  # exactly a tenth left is finished: D = 60, no H; F grows to 62
    assert (usage.demonstrated(Vault(root)), usage.total_budget(Vault(root)), usage.budget(Vault(root))) == (60, 62, 62)
    write_log(root, "sleep.tsv", old(40, 0), old(45, 4))  # a finished plan of 45: F = 50 (45 + 0 < 50 says nothing), D = 45
    assert usage.budget(Vault(root)) == 50


def test_the_real_start_of_2026_11_27_the_latest_plan_that_left_work_sets_the_capacity(root):
    # budget 12 after weak sleeps, the best of last week 22 done; the last plan of 40 left 28: H = 40, so the next one is 40
    rows = [sl(20, 30, 8, "11"), sl(24, 40, 28, "11"), sl(25, 20, 8, "11"), sl(26, 40, 28, "11")]
    write_log(root, "sleep.tsv", *rows)
    v = Vault(root)
    assert usage.total_budget(v) == 12 and usage.demonstrated(v) == 22 and usage.budget(v) == 40
    write_log(root, "sleep.tsv", *rows[:3])  # the last plan of 20 left 8 (more than a tenth): H = 20; D = 22 is more
    assert usage.budget(Vault(root)) == 22


def test_the_capacity_is_cut_at_b_max_unless_the_total_is_above_it(root, monkeypatch):
    write_log(root, "sleep.tsv", old(300, 0))  # F = 50, D = 300
    assert usage.budget(Vault(root)) == 200
    monkeypatch.setattr(usage, "B_MAX", 30)  # F is cut to 30 too, and so is the capacity
    assert (usage.total_budget(Vault(root)), usage.budget(Vault(root))) == (30, 30)
    monkeypatch.setattr(usage, "B_MAX", 100)
    write_log(root, "sleep.tsv", old(100, 0))
    assert usage.budget(Vault(root)) == 100  # D = 100 is within the cut max(B_MAX, F)
    write_log(root, "sleep.tsv", old(150, 0))
    assert usage.budget(Vault(root)) == 100  # D = 150 is cut
    monkeypatch.setattr(usage, "B0", 300)  # a start value above B_MAX stands, the capacity is not cut below F
    write_log(root, "sleep.tsv")
    assert usage.budget(Vault(root)) == 300
    write_log(root, "sleep.tsv", old(250, 0))  # a row puts F within the bounds (0.3.6): 100; D = 250 is cut to it
    assert (usage.total_budget(Vault(root)), usage.budget(Vault(root))) == (100, 100)


def test_after_a_weak_sleep_the_threshold_falls_and_the_capacity_holds_at_the_best_of_the_week(root):
    """Spec 0.3.8: a sleep is due at F, which falls after a weak sleep (sleep again soon); the plan capacity C holds at the
    most a sleep did in the week, so the next plan is not throttled."""
    first = old(40, 0, stamp="2026-11-01T12:00")  # F = 50 after it, D = 40: C = 50
    weak = old(60, 50, stamp="2026-11-02T12:00")  # a plan of 60 of which 50 stayed undone: F = 10, D = 40
    write_log(root, "sleep.tsv", first, weak)
    v = Vault(root)
    assert usage.total_budget(v) == 10 and usage.demonstrated(v) == 40 and usage.budget(v) == 60  # H: the weak plan of 60


def test_the_capacity_does_not_depend_on_the_parts(root):
    assert learn(root, want(inbox=12)) == ({"inbox": 12}, 40) and usage.budget(Vault(root)) == 40
    assert learned(root, want(inbox=12, verify=6, upkeep=5)) == {"inbox": 12, "verify": 6, "upkeep": 5}
    assert usage.budget(Vault(root)) == 40  # not 23
    assert learned(root, want(inbox=30, verify=20)) == {"inbox": 30, "verify": 20} and usage.budget(Vault(root)) == 40


def test_a_shrunk_total_does_not_shrink_the_capacity_below_the_plan_that_left_work_and_the_parts_stay(root):
    got = learn(root, row(total=(40, 30), inbox=(8, 8, 0)))  # 10 of 40 done: F = 10, D = 10, H = 40
    assert got == ({"inbox": 8}, 40) and usage.total_budget(Vault(root)) == 10


def test_the_capacity_is_not_clamped_for_a_start_value_outside_the_bounds(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 5)
    assert learn(root, want(inbox=1)) == ({"inbox": 1}, 5) and usage.budget(Vault(root)) == 5


# ---- 10. SB_TODAY with a time of day -----------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["2026-11-08", "2026-11-08T00:00", "2026-11-08T09:15", "2026-11-08T17:30", "2026-11-08T23:59"])
def test_today_is_the_date_of_sb_today_with_or_without_a_time(monkeypatch, value):
    monkeypatch.setenv("SB_TODAY", value)
    assert usage.today() == date(2026, 11, 8)


def test_stamp_carries_the_time_of_sb_today_noon_without_one_and_the_clock_without_sb_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-08T17:30")
    assert usage.stamp(date(2026, 11, 8)) == "2026-11-08T17:30"
    assert usage.stamp(date(2026, 11, 9)) == "2026-11-09T17:30"  # the time stays, the day is the one asked for
    monkeypatch.setenv("SB_TODAY", "2026-11-08T00:00")
    assert usage.stamp(TODAY) == "2026-11-08T00:00"
    monkeypatch.setenv("SB_TODAY", "2026-11-08")
    assert usage.stamp(TODAY) == "2026-11-08T12:00" and usage.stamp(date(2026, 12, 1)) == "2026-12-01T12:00"
    monkeypatch.delenv("SB_TODAY")
    now = datetime.now()
    got = usage.stamp(now.date())  # the clock without SB_TODAY: the current time to the minute
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", got) and abs((datetime.fromisoformat(got) - now).total_seconds()) < 120
    assert usage.today() == date.today()


@pytest.mark.parametrize("value", ["2026-11-08", "2026-11-08T00:00", "2026-11-08T09:15", "2026-11-08T23:59"])
def test_the_cli_takes_a_date_or_a_date_with_a_time(root, monkeypatch, value):
    monkeypatch.setenv("SB_TODAY", value)
    code, out, err = sb(root, "stats")
    assert code == 0 and err == "" and out


@pytest.mark.parametrize("value", ["2026-11-08T9:15", "2026-11-08 09:15", "2026-11-08T09:15:30", "2026-11-08T09", "2026-11-08T25:00",
                                   "2026-11-08T12:60", "2026-11-08T09:15Z", "2026-11-08T09:15+02:00", "20261108", "2026-W45-1",
                                   "2026-13-01", "2026-02-30", "tomorrow", "2026-11-08T", "2026-11-08t09:15", "2026-11-08T09.15"])
def test_the_cli_refuses_other_forms_of_sb_today(root, monkeypatch, value):
    monkeypatch.setenv("SB_TODAY", value)
    code, out, err = sb(root, "stats")
    assert code == 2 and out == "" and "SB_TODAY" in err and "YYYY-MM-DDTHH:MM" in err


def test_a_sleep_under_a_time_of_day_logs_that_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-08T17:30")
    root = world(tmp_path, inbox=2)
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"])
    assert last_row(root)[0] == "2026-11-08T17:30"
    assert usage.last_sleep_at(Vault(root)) == datetime(2026, 11, 8, 17, 30)


@pytest.mark.parametrize("now,due", [("2026-11-08T12:59", False), ("2026-11-08T13:00", True), ("2026-11-08T13:01", True),
                                     ("2026-11-08T08:00", False), ("2026-11-08T08:01", False)])
def test_the_gap_of_five_hours_between_two_times_on_the_same_day(root, monkeypatch, now, due):
    write_log(root, "sleep.tsv", ["2026-11-08T08:00", 0, 0, 0, 0, 0, 0, "s"])  # a sleep at 08:00; F = 40
    monkeypatch.setenv("SB_TODAY", now)
    v = Vault(root)
    got = usage.sleep_due(v, 3, 0, TODAY, {"inbox": 40})
    assert got == ("sleep due: 40 items waiting (inbox 40)" if due else None), now
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 39}) is None  # less than the capacity never makes a sleep due


def test_the_gap_runs_across_midnight_and_the_other_reasons_ignore_it(root, monkeypatch):
    write_log(root, "sleep.tsv", ["2026-11-07T22:00", 0, 0, 0, 0, 0, 0, "s"])
    v = Vault(root)
    monkeypatch.setenv("SB_TODAY", "2026-11-08T02:59")
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 40}) is None
    monkeypatch.setenv("SB_TODAY", "2026-11-08T03:00")
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 40}) == "sleep due: 40 items waiting (inbox 40)"
    # never slept (with notes): due at any time of day; a sleep more than a week ago too, with no work waiting at all
    write_log(root, "sleep.tsv")
    monkeypatch.setenv("SB_TODAY", "2026-11-08T00:01")
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 0}) == "sleep due: never slept"
    write_log(root, "sleep.tsv", ["2026-10-31T23:59", 0, 0, 0, 0, 0, 0, "s"])
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 0}) == "sleep due: 8 days since the last sleep"


def test_a_sleep_row_after_the_time_of_now_is_a_wrong_clock_and_does_not_hold_the_next_one_back(root, monkeypatch):
    write_log(root, "sleep.tsv", ["2026-11-08T17:00", 0, 0, 0, 0, 0, 0, "s"], ["2026-11-08T09:00", 0, 0, 0, 0, 0, 0, "s"])
    monkeypatch.setenv("SB_TODAY", "2026-11-08T16:59")
    assert usage.last_sleep_at(Vault(root)) == datetime(2026, 11, 8, 9, 0)  # the one of 17:00 is ahead
    monkeypatch.setenv("SB_TODAY", "2026-11-08T17:00")
    assert usage.last_sleep_at(Vault(root)) == datetime(2026, 11, 8, 17, 0)


# ---- 11. rooms of a plan -----------------------------------------------------------------------------------------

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


# ---- 12. fair: water filling -------------------------------------------------------------------------------------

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
    """The rule of spec_038 (Stand 3) for part k, restated: replay over rows with a valid triple; only the first row that
    teaches takes the budget its plan logged, later rows work on the replayed budget. Held work is the held field, and for a
    row without it (0.3.7) the queue after the sleep. Finished: b = max(b, done + held); unfinished: b = max(b, done)."""
    c, q, h = usage.PART_COL[k], usage.QUEUE_COL + PARTS.index(k), usage.HELD_COL + PARTS.index(k)
    b = None
    for r in rows:
        trip = [str(x) for x in r[c:c + 3]]
        if len(trip) < 3 or not all(x.isascii() and x.isdigit() for x in trip) or int(trip[1]) == 0:
            continue
        logged, size, left = map(int, trip)
        left = min(left, size)
        qa = str(r[h]) if len(r) > h and str(r[h]).isascii() and str(r[h]).isdigit() else str(r[q]) if len(r) > q else ""
        after = int(qa) if qa.isascii() and qa.isdigit() else 0
        extra = int(r[10]) if k == "verify" and str(r[10]).isdigit() else 0
        waiting = after > 0 or left > 0
        if b is None:
            if size + extra < logged and not waiting:
                continue
            b = logged if size + extra >= logged else size  # start: the budget if it bound, else what the plan gave
        b = max(b, size - left + after) if left * 10 <= size else max(b, size - left)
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
            size = max(rng.choice([0, 1, logged - 1, logged, logged, logged + 2, 50]), 0)
            parts[k] = (logged, size, rng.choice([0, 0, 0, 1, size // 2, size, size + 3]))
        queues = [rng.choice([0, 0, 0, 1, 4, 20, ""]) for _ in PARTS]
        held = rng.choice([None, None, [rng.choice([0, 0, 1, 4, 20, ""]) for _ in PARTS]])  # None: a row of 0.3.7
        rows.append(row(stamp=f"2026-10-{i + 1:02d}T12:00", park=rng.choice([0, 0, 2]), queues=queues, held=held, **parts))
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
    """The same, with the capacity C at B_MIN: a plan of 40 with 39 left drops F to B_MIN but leaves H = 40, so a later
    finished plan of 1 with nothing held (F holds, D = 1, H = 0) follows it; the plan total is then the sum of the rooms."""
    return [want(total=(40, 39), inbox=inbox_, verify=verify_, upkeep=upkeep_),
            row(stamp="2026-11-02T12:00", total=(1, 0), held=(0, 0, 0))]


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
    assert r[23:26] == ["25", "25", "0"]  # 30 lines and 30 notes waited, 5 of each got room, nothing is shared by upkeep
    assert learn_now(root)[0] == {"inbox": 5, "verify": 5}  # 5 planned, none done: unfinished, they hold at 5; upkeep says nothing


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
    assert learn_now(root)[0]["verify"] == 4  # 3 of 6 left: unfinished, it holds at the 4 it had (done 3 is less)
    never = {f"v{i:02d}" for i in range(10)} - set(first)
    seen = set(first)
    for n in range(8):  # every later sleep verifies what it lists; the ones that waited go behind the ones never listed
        sb(root, "sleep", "begin")
        got = listed_verify(plan(root))
        assert got, n
        if n == 0:
            # the room is the part's 4 plus the 2 the total C = 6 (H, the plan of 6 left half) spills to it: the four never
            # listed come first, two deferred checks follow
            assert never <= set(got) and len(got) == 6 and set(got) - never <= set(first[3:]), got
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


def test_the_row_has_26_fields_budget_size_left_per_part_the_queues_after_the_sleep_and_held_per_part(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 12)
    root = world(tmp_path, inbox=3, verify=4, forget=2)
    out = plan(root)
    assert parts_line(out) == {"inbox": (3, 3, True), "verify": (4, 4, True), "upkeep": (2, 2, True)}
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"],
            ["sleep", "verified", "v00", "v01", "v02"], ["archive", "f00", "--why", "faded"])
    r = last_row(root)
    assert len(r) == usage.SLEEP_FIELDS == 26 and usage.HELD_COL == 23
    assert lone(root) == {"total": ["9", "3", "0"], "inbox": ["12", "3", "1"], "verify": ["12", "4", "1"],
                          "upkeep": ["12", "2", "1"], "queues": ["1", "1", "1"]}
    assert r[23:26] == ["0", "0", "0"]  # every queue fitted in its room: nothing was held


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


def test_a_sleep_with_a_plan_writes_all_26_fields_even_for_parts_without_work(tmp_path):
    root = world(tmp_path, inbox=2)
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"])
    r = last_row(root)
    assert len(r) == 26 and r[23:26] == ["0", "0", "0"]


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
    assert stats_line(root) == ("40", "shared", "shared", "shared")  # F fell to 20, but the plan of 40 left half: C = H = 40
    write_log(root, "sleep.tsv", old(40, 0), old(20, 0))
    assert stats_line(root) == ("50", "shared", "shared", "shared")  # finished plans: F = 50 after the first, the second (20 < 50) says nothing
    write_log(root, "sleep.tsv", row(total=(40, 20), inbox=(24, 24, 12)))
    assert stats_line(root) == ("40", "24", "shared", "shared")  # 24 planned, half left: the part holds at 24; F fell to 20, H = 40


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
    write_log(root, "sleep.tsv", want(total=(40, 4), inbox=12, verify=6, upkeep=5))  # a finished plan of 40: F = 50, C = 50
    learned_ = sb(root, "rules")[1]
    assert re.search(r"\b50\b", learned_) and not re.search(r"\b50\b", plain)
    for word in ("inbox", "verify", "forget"):
        assert word in learned_
    assert learned_ != plain


def test_review_names_the_capacity_and_the_parts_in_fading(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", want(total=(40, 4), inbox=12, verify=6, upkeep=5))  # a finished plan of 40: F = 50, C = 50
    out = sb(root, "review")[1]
    fading = out.split("## Fading")[1].split("\n## ")[0]
    assert "50 items" in fading and "inbox 12, verify 6, upkeep 5" in fading


def growth(*pairs_):
    """Rows (days ago, queues after the sleep); the first carries triples that make every part learned at 24 (24 planned,
    half left: unfinished, the budget holds), the latest one a finished plan of 10; as the rows have no held fields, the queue
    after the sleep is the work held: a part rises to 10 + that queue when it is more than 24."""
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
    assert grown(root) == [("inbox", 10, 20)] and learned(root, *growth((8, (10, 5, 3)), (1, (20, 5, 3)))) == {"inbox": 30, "verify": 24, "upkeep": 24}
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
    assert learned(root, *growth((8, (5, 5, 3)), (1, (12, 5, 3)))) == {k: 24 for k in PARTS}  # inbox: 10 + 12 held is less than 24
    assert grown(root) == [("inbox", 5, 12)] and len(warned(root)) == 1  # the last sleep did 10 of the inbox, the queue is 12


def test_a_part_that_got_spill_room_is_judged_by_what_it_did_not_by_the_plan_it_got(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    first = row(stamp=f"{ago(8)}T12:00", queues=(5, 5, 3), inbox=(12, 12, 6))  # half left: unfinished, the budget holds at 12
    last = row(stamp=f"{ago(1)}T12:00", queues=(15, 5, 3), inbox=(15, 20, 14))  # a plan of 20 (spill) with 14 left: 6 done
    assert learned(root, first, last) == {"inbox": 12}  # it holds at 12: no fall to what was done, no growth
    assert grown(root) == [("inbox", 5, 15)] and len(warned(root)) == 1  # 15 is more than the 6 the sleep did (the warning does not use the budget)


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


def test_a_sleeper_that_often_leaves_verify_undone_shrinks_no_part_and_verify_grows(tmp_path, monkeypatch):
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
    assert None not in verify_b and all(b >= a for a, b in zip(verify_b, verify_b[1:])), verify_b  # what was left does not shrink it
    assert verify_b[-1] > verify_b[0]  # it grew: work left waits, and work that waits calls for more room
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


# ---- 32. Stand 3: held, the start rule, F without a ratchet, C = max(F, D, H), the log ----------------------------------

def held_chain(root, k, first, held_after, n=6):
    """n finished plans of part k, each of the budget the replay gave before (the first: `first`), with this much held each time."""
    rows, got, b = [], [], first
    for _ in range(n):
        rows.append(held1(k, b, b, 0, held_after))
        b = learned(root, *rows)[k]
        got.append(b)
    return got


@EACH_PART
@pytest.mark.parametrize("logged,size,left,held,nb", [
    (8, 8, 0, 5, 13), (8, 8, 0, 0, 8),        # finished (nothing left): done + held, or no change
    (8, 10, 1, 5, 14), (8, 10, 1, 0, 9),      # exactly a tenth left is finished: 9 + 5; 9 + 0
    (8, 20, 2, 3, 21), (8, 20, 2, 0, 18),
    (8, 5, 0, 20, 25),                        # a small plan that held 20: 5 + 20
    (4, 20, 0, 1, 21),                        # spill: the part did 20 of a budget of 4 and held one
    (40, 40, 0, 200, 200),                    # cut at B_MAX
])
def test_a_finished_part_takes_what_it_did_plus_what_it_held_back(root, k, logged, size, left, held, nb):
    assert learned(root, held1(k, logged, size, left, held)) == {k: nb}


@EACH_PART
def test_the_held_field_not_the_queue_after_the_sleep_decides(root, k):
    assert learned(root, held1(k, 8, 8, 0, 2, queue=50)) == {k: 10}  # held 2, though 50 wait after the sleep (made during it)
    assert learned(root, held1(k, 8, 8, 0, 0, queue=50)) == {k: 8}  # held 0: the 50 are no evidence
    assert learned(root, held1(k, 8, 8, 0, 30, queue=0)) == {k: 38}  # 30 held, though nothing waits after the sleep


@EACH_PART
def test_a_row_of_0_3_7_without_held_fields_takes_the_queue_after_the_sleep_as_held(root, k):
    assert learned(root, one(k, 8, 8, 0, 6)) == {k: 14}
    assert learned(root, one(k, 8, 8, 0, 6)[:23]) == {k: 14}  # explicitly 23 fields
    assert learned(root, one(k, 8, 8, 0, 0)) == {k: 8}
    # the same row with the three held fields empty (written by hand) reads like 0.3.7
    r = held1(k, 8, 8, 0, "", queue=6)
    assert learned(root, r) == {k: 14}


@EACH_PART
def test_rows_of_both_formats_in_one_log_take_each_its_own_held(root, k):
    rows = [one(k, 8, 8, 0, 4), held1(k, 12, 12, 0, 3, queue=99), one(k, 15, 15, 0, 5)]
    assert learned(root, *rows[:1]) == {k: 12} and learned(root, *rows[:2]) == {k: 15} and learned(root, *rows) == {k: 20}


@EACH_PART
def test_a_finishing_sleeper_that_holds_work_each_time_climbs_by_the_held_work_only(root, k):
    assert held_chain(root, k, 4, 3) == [7, 10, 13, 16, 19, 22]  # done + held each time, not a quarter more
    assert held_chain(root, k, 4, 0) == [4] * 6  # nothing held: it stays, however often it finishes


# ---- the start rule: a part is learned from its first plan that its budget bound, held work back or left some ---------

@EACH_PART
def test_start_a_plan_that_bound_the_budget_and_held_nothing_starts_at_the_budget_it_had(root, k):
    assert learned(root, held1(k, 6, 6, 0, 0)) == {k: 6}  # size = budget: bound
    assert learned(root, held1(k, 6, 9, 0, 0)) == {k: 9}  # size above the budget: bound; done 9
    assert learned(root, held1(k, 6, 9, 5, 0)) == {k: 6}  # bound, unfinished, nothing done beyond... max(6, 4) = 6


@EACH_PART
def test_start_a_plan_that_did_not_bind_the_budget_says_nothing_without_held_and_left(root, k):
    assert learned(root, held1(k, 10, 4, 0, 0)) == {}
    assert learned(root, held1(k, 10, 4, 0, 0), held1(k, 10, 4, 0, 0)) == {}


@EACH_PART
def test_start_a_plan_that_did_not_bind_but_held_work_starts_at_its_size(root, k):
    assert learned(root, held1(k, 10, 4, 0, 3)) == {k: 7}  # start 4 (not 10), finished: 4 + 3
    assert learned(root, held1(k, 10, 4, 0, 30)) == {k: 34}


@EACH_PART
def test_start_a_plan_that_did_not_bind_but_left_work_starts_at_its_size(root, k):
    assert learned(root, held1(k, 10, 4, 3, 0)) == {k: 4}  # unfinished: max(4, 1) = 4, not the logged 10
    assert learned(root, held1(k, 10, 4, 4, 0)) == {k: 4}
    assert learned(root, held1(k, 10, 4, 4, 9)) == {k: 4}  # held work does not grow an unfinished start


@EACH_PART
def test_start_a_plan_that_bound_the_budget_and_held_or_left_work_starts_at_the_logged_budget(root, k):
    assert learned(root, held1(k, 6, 6, 0, 2)) == {k: 8}  # 6 + 2 held
    assert learned(root, held1(k, 6, 6, 5, 0)) == {k: 6}  # unfinished: the logged budget holds
    assert learned(root, held1(k, 6, 8, 0, 2)) == {k: 10}  # bound by spill: start 6, done 8 + 2


def test_start_the_parked_notes_of_verify_make_the_plan_bind_the_budget(root):
    assert learned(root, row(park=2, verify=(5, 3, 0), held=(0, 0, 0))) == {"verify": 5}  # 3 + 2 parked bind 5
    assert learned(root, row(park=1, verify=(5, 3, 0), held=(0, 0, 0))) == {}  # 4 < 5 and nothing held or left
    assert learned(root, row(park=1, verify=(5, 3, 0), held=(0, 2, 0))) == {"verify": 5}  # did not bind, held 2: start 3, then 3 + 2
    assert learned(root, row(park=2, inbox=(5, 3, 0), held=(0, 0, 0))) == {}  # parked ones fill only verify


@EACH_PART
def test_a_row_that_taught_nothing_before_the_start_row_is_skipped_for_the_start_budget(root, k):
    skipped = held1(k, 20, 5, 0, 0)  # did not bind, nothing held or left
    assert learned(root, skipped, held1(k, 6, 6, 0, 0)) == {k: 6}  # the start is the second row's own budget
    assert learned(root, skipped, held1(k, 20, 5, 0, 4)) == {k: 9}  # the second starts at its size 5, then 5 + 4


@EACH_PART
def test_after_the_start_the_replayed_budget_counts_in_a_row_with_held_fields(root, k):
    first = held1(k, 8, 8, 0, 0)
    assert learned(root, first, held1(k, 500, 4, 0, 6)) == {k: 10}  # max(8, 4 + 6): the logged 500 means nothing now
    assert learned(root, first, held1(k, 1, 1, 0, 2)) == {k: 8}  # max(8, 3)
    assert learned(root, first, held1(k, 500, 4, 4, 6)) == {k: 8}  # unfinished: holds


# ---- what counts as held in a real sleep -------------------------------------------------------------------------------

def test_a_note_created_during_a_sleep_does_not_make_the_verify_part_larger(tmp_path, monkeypatch):
    """B0 = 3: the plan checks three of four unchecked notes, held is 1. A note made while the sleep runs waits after it (the
    queue is 2) but was not waiting when the plan was made: held stays 1, and the part rises to 3 + 1, not to 3 + 2."""
    monkeypatch.setattr(usage, "B0", 3)
    root = world(tmp_path, verify=4)
    sb(root, "sleep", "begin")
    out = plan(root)
    got = listed_verify(out)
    assert len(got) == 3 and parts_line(out)["verify"][0] == 3
    mkn(root, "midsleep", 99, created="2026-11-08", updated="2026-11-08")
    assert sb(root, "sleep", "verified", *got)[0] == 0
    assert sb(root, "sleep", "done", "three checked, one note made meanwhile")[0] == 0
    r = last_row(root)
    assert r[23:26] == ["0", "1", "0"] and r[20:23][1] == "2"  # queue after: the unlisted one and the new one
    assert learn_now(root)[0]["verify"] == 4  # 3 + held 1; the 0.3.7 rule (queue after) would give 5


def test_a_line_captured_during_a_sleep_does_not_make_the_inbox_part_larger(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 3)
    root = world(tmp_path, inbox=4)
    sb(root, "sleep", "begin")
    got = listed_lines(plan(root))
    assert len(got) == 3
    assert sb(root, "capture", "-p", "p", "a remark made meanwhile on midsleeptopic")[0] == 0
    for i in got:
        assert sb(root, "inbox", "resolve", i, "--drop")[0] == 0
    assert sb(root, "sleep", "done", "three settled, one line captured meanwhile")[0] == 0
    r = last_row(root)
    assert r[23:26] == ["1", "0", "0"] and r[20] == "2"  # queue after: the unlisted line and the new one
    assert learn_now(root)[0]["inbox"] == 4  # 3 + 1, not 3 + 2


@tiny
def test_held_is_per_part_what_waited_and_found_no_room_with_a_pair_counted_twice(tmp_path):
    """Rooms 3, 2, 4 under a total of 1 (C at B_MIN = 1): the plan is their sum 9. Queues: 10 lines, 7 unchecked notes, 5 forget
    candidates and 3 near-duplicate pairs. Held per part = queue - listed, a pair costing two; nothing is done."""
    root = world(tmp_path, inbox=10, verify=7, forget=5, pairs=3, log=tight(3, 2, 4))
    sb(root, "sleep", "begin")
    out = plan(root)
    assert header(out)[:2] == (9, 9) and sizes(out) == {"inbox": 3, "verify": 2, "upkeep": 4}
    want_ = [10 - len(listed_lines(out)), 7 - len(listed_verify(out)), (5 - len(listed_forget(out))) + 2 * (3 - len(listed_pairs(out)))]
    assert want_[0] == 7 and want_[1] == 5 and 1 <= want_[2] <= 9 + 1, want_  # the hand count for inbox and verify; upkeep from the listing
    assert len(listed_forget(out)) + 2 * len(listed_pairs(out)) == 4  # upkeep took its room: held = 11 - 4 = 7 (5 + 2 * 3 = 11 items)
    assert sb(root, "sleep", "done", "nothing done")[0] == 0
    r = last_row(root)
    assert len(r) == 26 and r[23:26] == [str(x) for x in want_] == ["7", "5", "7"]
    assert r[11:20] == ["3", "3", "3", "2", "2", "2", "4", "4", "4"]  # nothing done: all left


@tiny
def test_held_of_upkeep_counts_two_for_each_pair_that_got_no_room(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, pairs=4, log=tight(1, 1, 3))
    sb(root, "sleep", "begin")
    out = plan(root)
    assert len(listed_pairs(out)) == 1 and not listed_forget(out)  # room 3: one pair (2), a second would not fit
    assert sb(root, "sleep", "done", "nothing done")[0] == 0
    assert last_row(root)[23:26] == ["0", "0", "6"]  # three pairs waited, 3 * 2


def test_a_plan_where_everything_fits_holds_nothing_and_a_second_plan_does_not_change_it(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 12)
    root = world(tmp_path, inbox=4, verify=4, forget=2)
    sb(root, "sleep", "begin")
    first = plan(root)
    sb(root, "sleep", "verified", *listed_verify(first)[:2])
    plan(root)  # a second plan only shows what is left
    assert sb(root, "sleep", "done", "after two plans")[0] == 0
    assert last_row(root)[23:26] == ["0", "0", "0"]


# ---- F, the threshold of a due sleep: no ratchet -------------------------------------------------------------------

def total_of(root, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.total_budget(Vault(root))


def test_f_a_finished_full_plan_never_lifts_f_above_b0_whatever_was_held(root):
    """A due sleep always has a full plan, mostly with a few items held: growing F there would raise the threshold at
    every sleep (the ratchet). In 0.3.8 rows a finished plan lifts F only back up to B0."""
    for held in ((0, 0, 0), (0, 1, 0), (2, 0, 0), (0, 0, 4), (9, 9, 9)):
        assert total_of(root, row(total=(40, 0), held=held)) == 40, held
        assert total_of(root, row(total=(40, 4), held=held)) == 40, held  # exactly a tenth left is finished as well
    assert total_of(root, row(total=(60, 7), held=(0, 0, 0))) == 40  # even an unfinished plan above B0 that did 53 stays at B0


def test_f_without_held_fields_is_the_rule_of_0_3_6(root):
    assert total_of(root, row(total=(40, 0))) == 50  # a row of 23 fields
    assert total_of(root, row(total=(40, 0), held=("", "", ""))) == 50  # empty fields
    assert total_of(root, old(40, 0)) == 50 and total_of(root, old(40, 0, 2)) == 50  # rows of 10 and 11 fields
    assert total_of(root, row(total=(40, 0)), row(total=(50, 0))) == 62  # two old rows climb like 0.3.6


def test_f_still_falls_after_work_was_left_to_what_was_done_whatever_was_held(root):
    assert total_of(root, row(total=(40, 20), held=(0, 0, 0))) == 20
    assert total_of(root, row(total=(40, 20), held=(5, 5, 5))) == 20  # held work does not soften the fall
    assert total_of(root, row(total=(40, 40), held=(9, 9, 9))) == usage.B_MIN
    assert total_of(root, row(total=(40, 5), held=(0, 0, 0))) == 35


def test_f_a_plan_that_did_not_fill_the_threshold_says_nothing_whatever_was_held(root):
    assert total_of(root, row(total=(30, 0), held=(0, 9, 0))) == 40
    assert total_of(root, row(total=(30, 20), held=(0, 9, 0))) == 40


def test_f_after_a_fall_finished_plans_lift_it_back_towards_b0_and_never_beyond(root):
    fall = row(stamp="2026-11-01T12:00", total=(40, 20), held=(0, 0, 0))  # F = 20, the limit 40
    for held in ((0, 0, 0), (3, 0, 0)):  # held makes no difference to F
        assert total_of(root, fall, row(stamp="2026-11-02T12:00", total=(20, 0), held=held)) == 25  # a quarter, halfway to 40: 25
    rows, got = [fall], []
    for i in range(12):
        rows.append(row(stamp=f"2026-11-{2 + i:02d}T12:00", total=(got[-1] if got else 20, 0), held=(0, 0, 0)))
        got.append(total_of(root, *rows))
    assert got[0] == 25 and got == sorted(got) and max(got) <= usage.B0 and got[-1] >= 38, got


def test_f_stays_within_b_min_and_b_max(root, monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 50)
    assert total_of(root, row(total=(40, 0)), row(total=(50, 0))) == 50  # old rows climb like 0.3.6: 62 cut to 50
    assert total_of(root, row(total=(40, 40), held=(1, 0, 0))) == usage.B_MIN


def test_step_without_grow_keeps_the_budget_of_a_finished_plan_and_still_falls():
    assert usage.step(40, None, 40, 4, 0, 10, grow=False) == (40, None)  # finished, no growth
    assert usage.step(40, None, 40, 4, 0, 10) == (50, None)
    assert usage.step(40, None, 40, 5, 0, 10, grow=False) == (35, 40)  # unfinished: the fall is the same


@pytest.mark.parametrize("held", [(0, 0, 0), (0, 3, 0)])
def test_no_ratchet_a_diligent_sleeper_whose_plans_take_all_keeps_f_over_many_sleeps(root, held):
    """Plans always as large as F and always finished: F is the same after each of 15 sleeps, held work or not (0.3.7 grew it
    to 200)."""
    rows, got, f = [], [], usage.B0
    for i in range(15):
        rows.append(row(stamp=f"2026-10-{i + 1:02d}T12:00", total=(f, 0), held=held))
        f = total_of(root, *rows)
        got.append(f)
    assert got == [40] * 15
    assert usage.budget(Vault(root)) == 40  # C too: D is the plan of 40, H none


def test_no_ratchet_in_real_sleeps_that_finish_a_full_plan_each_day(tmp_path, monkeypatch):
    """B0 = 6 and six lines a day, all settled: every plan is full and finished, nothing held. F stays 6 after each of 6
    sleeps. (With nine lines a day three are held: the part grows, F does not.)"""
    monkeypatch.setattr(usage, "B0", 6)
    monkeypatch.setattr(usage, "B_MIN", 1)
    root = init_vault(tmp_path)
    for k in range(6):
        monkeypatch.setenv("SB_TODAY", (TODAY + timedelta(days=k)).isoformat())
        write_log(root, "inbox.tsv", *[f"{k}{i:05x}\t{TODAY + timedelta(days=k)}\tp\t\tremark {i} of day {k} on topic{k}x{i}z" for i in range(6)])
        sb(root, "sleep", "begin")
        for i in listed_lines(plan(root)):
            assert sb(root, "inbox", "resolve", i, "--drop")[0] == 0
        assert sb(root, "sleep", "done", "all settled")[0] == 0
        assert last_row(root)[8:11] == ["6", "0", "0"] and last_row(root)[23:26] == ["0", "0", "0"], k
        assert (usage.total_budget(Vault(root)), usage.budget(Vault(root))) == (6, 6), k


def test_real_sleeps_that_hold_work_back_lift_f_and_the_part(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 6)
    monkeypatch.setattr(usage, "B_MIN", 1)
    root = world(tmp_path, inbox=9)
    sb(root, "sleep", "begin")
    got = listed_lines(plan(root))
    assert len(got) == 6
    for i in got:
        assert sb(root, "inbox", "resolve", i, "--drop")[0] == 0
    assert sb(root, "sleep", "done", "six of nine")[0] == 0
    assert last_row(root)[23:26] == ["3", "0", "0"]
    assert usage.total_budget(Vault(root)) == 6 and usage.budgets(Vault(root))[0] == {"inbox": 9}  # F stays at B0; the part: 6 + 3


# ---- C = max(F, D, H) ----------------------------------------------------------------------------------------------

def test_c_d_counts_a_finished_plan_with_its_size_and_an_unfinished_one_with_what_was_done(root):
    assert demo(root, sl(5, 45, 4)) == 45 and demo(root, sl(5, 45, 5)) == 40  # a tenth of 45 is 4.5: 4 is finished, 5 not
    assert demo(root, sl(5, 40, 0)) == 40 and demo(root, sl(5, 40, 8)) == 32
    assert demo(root, sl(4, 20, 2), sl(5, 40, 8)) == 32  # the best of the week
    assert demo(root, row(stamp="2026-11-05T12:00", total=(45, 4), held=(0, 0, 0))) == 45  # also from a row of 26 fields


def test_c_h_is_the_plan_of_the_latest_sleep_when_it_left_more_than_a_tenth(root):
    write_log(root, "sleep.tsv", row(total=(60, 7), held=(0, 0, 0)))  # 7 of 60 is more than a tenth (6): F stays B0, D = 53, H = 60
    v = Vault(root)
    assert (usage.total_budget(v), usage.demonstrated(v), usage.budget(v)) == (40, 53, 60)
    write_log(root, "sleep.tsv", row(total=(60, 6), held=(0, 0, 0)))  # exactly a tenth: finished, no H; D = 60, F holds (nothing held)
    v = Vault(root)
    assert (usage.total_budget(v), usage.demonstrated(v), usage.budget(v)) == (40, 60, 60)


def test_c_h_looks_at_the_latest_sleep_by_time_not_the_last_appended(root):
    late_weak = row(stamp="2026-11-05T12:00", total=(60, 30), held=(0, 0, 0))
    early_small = row(stamp="2026-11-02T12:00", total=(10, 0), held=(0, 0, 0))
    write_log(root, "sleep.tsv", late_weak, early_small)  # appended in the other order: the weak one is the latest
    v = Vault(root)
    assert (usage.total_budget(v), usage.demonstrated(v), usage.budget(v)) == (30, 30, 60)  # H = 60; the last appended would give 30


def test_c_h_does_not_hold_after_a_later_finished_sleep(root):
    weak = row(stamp="2026-11-02T12:00", total=(60, 30), held=(0, 0, 0))  # H = 60 right after it
    assert (write_log(root, "sleep.tsv", weak), usage.budget(Vault(root)))[1] == 60
    good = row(stamp="2026-11-03T12:00", total=(10, 0), held=(0, 0, 0))  # a small finished plan after it: H is gone
    write_log(root, "sleep.tsv", weak, good)
    v = Vault(root)
    assert usage.total_budget(v) == 30 and usage.demonstrated(v) == 30 and usage.budget(v) == 30


def test_c_is_capped_at_the_larger_of_b_max_and_f(root, monkeypatch):
    write_log(root, "sleep.tsv", old(300, 150))  # F = 150, D = 150, H = 300: cut to B_MAX
    assert usage.budget(Vault(root)) == 200
    monkeypatch.setattr(usage, "B_MAX", 100)
    assert usage.budget(Vault(root)) == 100  # F is cut to 100 too
    monkeypatch.setattr(usage, "B0", 300)  # a start value above B_MAX: F stands, so does C = F
    write_log(root, "sleep.tsv")
    assert usage.budget(Vault(root)) == 300
    write_log(root, "sleep.tsv", old(250, 100))  # F falls to 100 (the bounds of 0.3.6), H = 250 is cut to it
    assert (usage.total_budget(Vault(root)), usage.budget(Vault(root))) == (100, 100)


def test_c_does_not_enter_the_threshold_of_a_due_sleep(tmp_path):
    """A sleep is due at F, which fell to 10 after a plan of 40 that left 30; C is 40 (H) and the plan takes 40."""
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", row(stamp=f"{ago(1)}T12:00", total=(40, 30), held=(0, 0, 0)))
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 10}) == "sleep due: 10 items waiting (inbox 10)"
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 9}) is None
    assert usage.budget(Vault(root)) == 40


def test_c_gives_the_parts_without_history_and_the_plan_total_the_larger_capacity(tmp_path, monkeypatch):
    """After a plan of 40 that left 34, F = 6 (B_MIN 1) but C = 40 (H): the parts without a learned budget share 40, not 6."""
    monkeypatch.setattr(usage, "B_MIN", 1)
    root = world(tmp_path, inbox=20, verify=20)
    write_log(root, "sleep.tsv", row(total=(40, 34), held=(0, 0, 0)))  # F = 6, H = 40
    out = plan(root)
    assert usage.total_budget(Vault(root)) == 6 and header(out)[:2] == (40, 40)  # the plan total is C
    assert sizes(out) == {"inbox": 20, "verify": 20, "upkeep": 0}  # the shared 40 fits both queues


@pytest.mark.parametrize("seed", range(4))
def test_a_part_budget_rises_only_after_a_finished_plan_or_to_what_was_done(root, seed):
    """Property over long mixed logs: no part budget ever rises because a plan was left unfinished, and a rise after a finished
    plan is at most to what it did plus what it held (the held field, or the queue after the sleep in a row of 0.3.7)."""
    rng, rows, prev = random.Random(300 + seed), [], {}
    for r in junk_rows(rng, 40):
        rows.append(r)
        got = learned(root, *rows)
        if isinstance(r, list) and len(r) >= 20:
            for i, k in enumerate(PARTS):
                trip = [str(x) for x in r[usage.PART_COL[k]:usage.PART_COL[k] + 3]]
                if k not in prev or got.get(k, 0) <= prev[k] or not all(x.isascii() and x.isdigit() for x in trip):
                    continue
                size, left = int(trip[1]), min(int(trip[2]), int(trip[1]))
                fields = [str(x) for x in r[usage.HELD_COL + i:usage.HELD_COL + i + 1] + r[usage.QUEUE_COL + i:usage.QUEUE_COL + i + 1]]
                held = next((int(x) for x in fields[:1] if x.isascii() and x.isdigit()),
                            next((int(x) for x in fields[1:] if x.isascii() and x.isdigit()), 0))
                limit = size - left + (held if left * 10 <= size else 0)
                assert got[k] <= min(max(prev[k], limit), usage.B_MAX), (k, prev[k], got[k], r)
        prev = got
