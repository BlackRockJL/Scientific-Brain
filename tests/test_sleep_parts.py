"""sb part limits (inbox, verify, upkeep): week log, limits, capacity, shown size, due clock, plan filling, the log, display.

The expectations come from the docstrings of `usage.py` and `sleep.plan`, worked out by hand, not from reading the code. A
row of sleep.tsv has 26 fields; the last three are `held` per part (work that waited and found no room). `week_parts` reads
the rows of the week up to the latest sleep. A part has a limit only on evidence of overload: two larger plans that got less
done than the best one, or a best plan whose part alone was left mostly undone (a probe halfway down); nothing done, or
several parts unfinished, teaches nothing; a part without a limit is unbounded. The capacity is C = max(F, D, H, the latest
finished plan with its held work), at most max(B_MAX, F); the size K the sleeper has shown is C until a plan of the week was
left unfinished. The parts share K fairly, what C holds beyond K goes to verify, and the plan total is C or more only by
single items. A sleep is due from a full plan, falling linearly with the time since the last sleep to zero after half the
time a full plan takes to come in.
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


def pk(n, k, size, done, **kw):
    """A row, n days ago, with only the part k: a plan of size items of which done were done."""
    return row(stamp=f"{ago(n)}T12:00", **{k: (size, size, size - done)}, **kw)


def limited(**limits):
    """Rows that give each named part exactly this limit: a finished plan of n items, then two larger ones with none done."""
    return [row(stamp=f"2026-11-02T12:{3 * i + j:02d}", **{k: (n, s, left)})
            for i, (k, n) in enumerate(limits.items()) for j, (s, left) in enumerate([(n, 0), (n + 1, n + 1), (n + 2, n + 2)])]


def full(n, size, done, held=(0, 0, 0)):
    """A row, n days ago, with all three parts: sizes and done counts as (inbox, verify, upkeep) tuples; held work per part."""
    return row(stamp=f"{ago(n)}T12:00", **{k: (40, s, s - d) for k, s, d in zip(PARTS, size, done)}, held=held)


def learn(root, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.budgets(Vault(root))


def learned(root, *rows):
    return learn(root, *rows)[0]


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
    assert learn(root, *rows) == ({}, 50)  # F: the 11-field row filled the plan (50); 20 < 50 says nothing; D = 40 is less
    assert ["verify" in p for p in usage.week_parts(Vault(root))] == [False, False, True]  # the three rows of 11-01 are the week


def test_the_total_reads_the_parked_column_of_a_row_with_part_columns(root):
    # 38 + 2 parked fill the plan of 40; the part columns must not hang on to the parked field
    assert learn(root, row(total=(38, 0), park=2, verify=("", "", ""))) == ({}, 50)
    assert learn(root, row(total=(38, 0), park=0)) == ({}, 40)


def test_the_total_of_a_23_field_row_is_that_of_0_3_6(root):
    assert learn(root, row(total=(40, 20))) == ({}, 40)  # F = 20; H = 40, the plan that left half
    assert learn(root, row(total=(40, 20)), row(total=(20, 0))) == ({}, 25)  # F = 25; D = 20, H = 0 after a finished plan


# ---- 3. week_parts reads the part columns --------------------------------------------------------------------------

def test_week_parts_reads_size_done_hot_held_wait_after_and_time_of_a_row(root):
    # 25 touched, 15 in the parts: the 10 most active notes beyond them count to verify, as done
    write_log(root, "sleep.tsv", row(stamp="2026-11-05T12:00", total=(25, 4), park=2, inbox=(40, 5, 1), verify=(40, 5, 0),
                                     upkeep=(40, 5, 5), queues=(3, 4, 5), held=(1, 2, 3)))
    (p,) = usage.week_parts(Vault(root))
    assert p == {"inbox": (5, 4), "verify": (15, 15), "upkeep": (5, 0), "hot": 10, "held": 6, "at": datetime(2026, 11, 5, 12),
                 "after": 12, "wait": 5 + 15 + 5 - 10 + 6}


def test_week_parts_takes_the_rows_within_a_week_of_the_latest_sleep_and_a_row_without_parts_as_empty(root):
    write_log(root, "sleep.tsv", row(stamp="2026-10-31T12:00", inbox=(5, 5, 0)), row(stamp="2026-11-01T12:00", inbox=(6, 6, 0)),
              row(stamp="2026-11-08T12:00"))
    week = usage.week_parts(Vault(root))
    assert [p.get("inbox") for p in week] == [(6, 6), None]  # 11-01 is exactly a week before the latest: in; 10-31 out
    assert week[1] == {"hot": 0, "held": 0, "at": datetime(2026, 11, 8, 12), "after": None, "wait": None}


def test_the_parked_column_is_neither_size_nor_done_of_a_part(root):
    write_log(root, "sleep.tsv", row(park=2, verify=(5, 3, 1)))
    assert usage.week_parts(Vault(root))[0]["verify"] == (3, 2)


BROKEN = [("y", "0"), ("5", "z"), ("", ""), ("-5", "0"), ("5", "-1"), ("²", "0"), ("5", "²"), (" 5", "0"), ("5", "0.5"),
          ("٣", "0"), ("5", "")]  # (size, left) that cannot be read


@EACH_PART
@pytest.mark.parametrize("bad", BROKEN)
def test_a_broken_size_or_left_skips_that_part_only_the_total_still_counts(root, k, bad):
    good = {x: (10, 10, 0) for x in PARTS if x != k}
    write_log(root, "sleep.tsv", row(total=(40, 0), **good, **{k: ("5", *bad)}))
    v = Vault(root)
    (p,) = usage.week_parts(v)
    assert {x for x in PARTS if x in p} == set(good) and usage.budget(v) == 50


@EACH_PART
@pytest.mark.parametrize("logged", ["x", "-5", "", "²"])
def test_the_logged_budget_column_is_not_read_by_the_week(root, k, logged):
    write_log(root, "sleep.tsv", row(**{k: (logged, 8, 2)}))
    assert usage.week_parts(Vault(root))[0][k] == (8, 6)


@EACH_PART
def test_a_broken_row_between_good_ones_does_not_disturb_the_limit(root, k):
    rows = [pk(3, k, 20, 20), row(stamp=f"{ago(2)}T12:00", **{k: ("x", "y", "z")}), "garbage", pk(1, k, 30, 15), pk(0, k, 40, 15)]
    assert learned(root, *rows) == {k: 25}  # the broken rows say nothing


def test_rows_that_end_before_a_triple_leave_that_part_alone(root):
    whole = row(total=(40, 0), inbox=(10, 10, 0), verify=(10, 10, 0), upkeep=(10, 10, 0))
    for cut, keys in [(14, {"inbox"}), (13, set()), (16, {"inbox"}), (17, {"inbox", "verify"})]:  # a triple is 3 columns wide
        write_log(root, "sleep.tsv", whole[:cut])
        v = Vault(root)
        assert {x for x in PARTS if x in usage.week_parts(v)[0]} == keys and usage.budget(v) == 50, cut


def test_a_broken_total_does_not_hide_the_parts(root):
    write_log(root, "sleep.tsv", row(total=("x", "y"), inbox=(10, 10, 0)))
    v = Vault(root)
    assert usage.week_parts(v)[0]["inbox"] == (10, 10) and usage.budgets(v) == ({}, 40)


def three_parts(**kw):
    return row(**{k: (8, 8, 0) for k in PARTS}, **kw)


def test_after_wait_and_held_are_read_from_the_queue_and_held_columns(root):
    write_log(root, "sleep.tsv", three_parts(queues=("5", "6", "7"), held=("1", "2", "3")))
    (p,) = usage.week_parts(Vault(root))
    assert (p["after"], p["held"], p["wait"]) == (18, 6, 24 + 6)  # wait: what the plan found: its parts and what it held


@pytest.mark.parametrize("bad", ["x", "-3", "²", " 4", "4.0", "", "٣"])
def test_a_broken_queue_or_held_field_counts_as_nothing(root, bad):
    write_log(root, "sleep.tsv", three_parts(queues=("5", bad, "7"), held=("1", "2", "3")))
    assert usage.week_parts(Vault(root))[0]["after"] is None  # the queues after the sleep need all three
    write_log(root, "sleep.tsv", three_parts(queues=("5", "6", "7"), held=("1", bad, "3")))
    assert usage.week_parts(Vault(root))[0]["held"] == 4  # a held field that cannot be read is no work held
    write_log(root, "sleep.tsv", three_parts(queues=("5", "6", "7"), held=("1", "2", "3"))[:20])
    p = usage.week_parts(Vault(root))[0]
    assert (p["after"], p["held"], p["wait"]) == (None, 0, 24)  # a row cut short has no queues and nothing held


# ---- 4. a part's limit: only on evidence of overload ----------------------------------------------------------------

LIMITS = [  # plans (days ago, size, done) of one part in the week, and its limit (None: unlimited)
    ([(3, 10, 10), (2, 20, 20), (1, 30, 30)], None),   # finished plans, however large: no overload
    ([(1, 20, 20), (0, 30, 15)], None),                # one larger plan with less done is a weak sleep, not evidence
    ([(3, 20, 20), (2, 30, 15), (1, 40, 15)], 25),     # two do: halfway between the best (20) and the smaller of them (30)
    ([(3, 20, 20), (2, 33, 10), (1, 40, 5)], 26),      # (20 + 33) // 2
    ([(4, 20, 20), (3, 30, 15), (2, 40, 15), (1, 25, 25)], 27),  # the sleeper managed 25: the limit closes in on 30
    ([(3, 20, 15), (2, 30, 15), (1, 40, 15)], None),   # as much done is no overload: the smallest of them is the best
    ([(2, 20, 0), (1, 30, 0)], None),                  # nothing done teaches nothing
    ([(0, 20, 5)], 12),                                # alone and mostly left: probe halfway down to what was done
    ([(0, 20, 10)], None),                             # half left is not mostly left
    ([(2, 10, 3), (1, 20, 5)], None),                  # no probe when a smaller plan was in the week
    ([(2, 30, 5), (1, 20, 5)], 12),                    # a larger one does not stop it: the best is the smaller of the two
    ([(3, 10, 4), (2, 20, 8), (1, 40, 16)], None),     # a sleeper who does a share of every list gets no limit
    ([(3, 10, 5), (2, 20, 10), (1, 40, 20)], None),
]


@EACH_PART
@pytest.mark.parametrize("plans,limit", LIMITS)
def test_a_part_gets_a_limit_only_when_larger_plans_got_less_done(root, k, plans, limit):
    assert learned(root, *[pk(n, k, size, done) for n, size, done in plans]) == ({} if limit is None else {k: limit})


@EACH_PART
@pytest.mark.parametrize("first,limit", [(7, 25), (8, None)])
def test_only_the_week_up_to_the_latest_sleep_counts(root, k, first, limit):
    rows = [pk(first, k, 20, 20), pk(3, k, 30, 15), pk(0, k, 40, 15)]  # the best plan, and the two larger ones
    assert learned(root, *rows) == ({} if limit is None else {k: limit})


def test_a_sleep_that_left_several_parts_unfinished_teaches_no_probe(root):
    only = row(inbox=(10, 10, 0), verify=(20, 20, 15), upkeep=(10, 10, 0))  # verify alone was left mostly undone
    assert learned(root, only) == {"verify": 12}
    out_of_time = row(inbox=(10, 10, 0), verify=(20, 20, 15), upkeep=(10, 10, 8))  # upkeep too: time ran out, not the list
    assert learned(root, out_of_time) == {}


def test_each_part_is_judged_on_its_own_columns(root):
    assert learned(root, *limited(inbox=25, upkeep=27), row(verify=(10, 10, 0))) == {"inbox": 25, "upkeep": 27}


def test_a_limit_is_cut_at_b_max(root, monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 20)
    assert learned(root, pk(3, "verify", 30, 30), pk(2, "verify", 40, 10), pk(1, "verify", 50, 10)) == {"verify": 20}  # 35 cut


def test_b_min_bounds_f_not_a_limit(root, monkeypatch):
    monkeypatch.setattr(usage, "B_MIN", 15)
    write_log(root, "sleep.tsv", row(total=(40, 40), inbox=(20, 20, 15)))
    v = Vault(root)
    assert usage.total_budget(v) == 15 and usage.budgets(v) == ({"inbox": 12}, 40)  # F at its floor; H holds C at 40


def test_b0_starts_the_total(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 20)
    assert learn(root) == ({}, 20)
    assert learn(root, row(inbox=(10, 10, 0))) == ({}, 20)
    assert usage.budget(Vault(root)) == 20


# ---- 5. long mixed logs -------------------------------------------------------------------------------------------


# ---- 5. long mixed logs -------------------------------------------------------------------------------------------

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
def test_limits_over_a_long_mixed_log_stay_within_the_plans_seen(root, seed):
    rng, rows = random.Random(100 + seed), []
    for r in junk_rows(rng, 40):
        rows.append(r)
        for k, b in learned(root, *rows).items():
            c = usage.PART_COL[k]
            seen = [(int(x[c + 1]), int(x[c + 1]) - min(int(x[c + 2]), int(x[c + 1]))) for x in rows
                    if isinstance(x, list) and len(x) > c + 2 and usage.digits(*map(str, x[c + 1:c + 3]))]
            assert 1 <= b <= min(usage.B_MAX, max(n for n, _ in seen)) and any(d for _, d in seen), (k, b, rows[-1])


@pytest.mark.parametrize("seed", range(6))
def test_the_order_of_the_file_does_not_matter(root, seed):
    rng = random.Random(seed)
    rows = limited(inbox=rng.randint(5, 30), verify=rng.randint(5, 30), upkeep=rng.randint(5, 30))
    for _ in range(4):  # some more plans of the week
        size = rng.choice([10, 20, 30, 40, 50])
        rows.append(pk(rng.randint(0, 6), rng.choice(PARTS), size, rng.randint(0, size)))
    expected = learned(root, *rows)
    rng.shuffle(rows)
    assert learned(root, *rows) == expected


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
    assert learn(root, want(inbox=12)) == ({}, 40) and usage.budget(Vault(root)) == 40
    assert learned(root, *limited(inbox=12, verify=6, upkeep=5)) == {"inbox": 12, "verify": 6, "upkeep": 5}
    assert usage.budget(Vault(root)) == 40  # not 23


def test_a_shrunk_total_does_not_shrink_the_capacity_below_the_plan_that_left_work(root):
    got = learn(root, row(total=(40, 30), inbox=(8, 8, 0)))  # 10 of 40 done: F = 10, D = 10, H = 40
    assert got == ({}, 40) and usage.total_budget(Vault(root)) == 10


def test_the_capacity_is_not_clamped_for_a_start_value_outside_the_bounds(root, monkeypatch):
    monkeypatch.setattr(usage, "B0", 5)
    assert learn(root, want(inbox=1)) == ({}, 5) and usage.budget(Vault(root)) == 5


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
    if due:  # five hours into the week the threshold is 40 * (1 - 5/24/7) = 38.8
        assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 38}) is None
        assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 39}) == "sleep due: 39 items waiting (inbox 39)"


@pytest.mark.parametrize("last,none_at,due_at", [("2026-11-07T12:00", 34, 35), ("2026-11-05T00:00", 19, 21),
                                                  ("2026-11-02T12:00", 5, 6)])
def test_the_threshold_falls_linearly_with_the_time_since_the_last_sleep(root, last, none_at, due_at):
    write_log(root, "sleep.tsv", [last, 0, 0, 0, 0, 0, 0, "s"])  # F = 40, no inflow known: the span is a week
    v = Vault(root)  # now is 11-08 12:00: 1, 3.5 and 6 days since, so the threshold is 40 * (1 - days / 7): 34.3, 20, 5.7
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": none_at}) is None
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": due_at}) == f"sleep due: {due_at} items waiting (inbox {due_at})"


def test_after_a_week_one_item_is_due_but_not_none(root):
    write_log(root, "sleep.tsv", ["2026-11-01T12:00", 0, 0, 0, 0, 0, 0, "s"])  # the threshold has fallen to zero, a week is not over
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 1}) == "sleep due: 1 items waiting (inbox 1)"
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 0}) is None


def test_a_sleeper_that_got_less_done_makes_a_sleep_due_sooner(root):
    write_log(root, "sleep.tsv", full(1, (14, 14, 12), (4, 4, 4)))  # a plan of 40 of which 12 were done: managed 12, 1 day ago
    v = Vault(root)  # 12 * (1 - 1/7) = 10.3
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 10}) is None
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": 11}) == "sleep due: 11 items waiting (inbox 11)"


def inflow_rows(a, b):
    """Two sleeps, a and b days ago, each of which found 30 items waiting and left none: an inflow of 30 over a - b days."""
    return [row(stamp=f"{ago(n)}T12:00", queues=("0", "0", "0"), held=(0, 0, 0), **{k: (10, 10, 0) for k in PARTS}) for n in (a, b)]


@pytest.mark.parametrize("now,none_at,due_at", [("2026-11-08T00:00", 24, 26), ("2026-11-08T12:00", 9, 11)])
def test_a_quick_inflow_makes_a_sleep_due_sooner(root, monkeypatch, now, none_at, due_at):
    write_log(root, "sleep.tsv", *inflow_rows(3, 1))  # 15 items a day: a full plan of 40 takes 2.7 days, the span is 1.33
    monkeypatch.setenv("SB_TODAY", now)  # 12 and 24 hours after the last sleep: the threshold is 25 and 10
    v = Vault(root)
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": none_at}) is None
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": due_at}) == f"sleep due: {due_at} items waiting (inbox {due_at})"
    write_log(root, "sleep.tsv", inflow_rows(3, 1)[1])  # without a known inflow the span is a week: 37 and 34 after 12 and 24 h
    assert usage.sleep_due(v, 3, 0, TODAY, {"inbox": due_at}) is None


def test_inflow_is_what_each_plan_found_beyond_what_the_sleep_before_left_per_day(root):
    sizes = [(10, 10, 10), (10, 10, 5), (5, 5, 5)]
    queues = [(4, 3, 3), (2, 2, 1), (0, 0, 0)]
    held = [(0, 0, 0), (0, 0, 0), (0, 5, 0)]
    write_log(root, "sleep.tsv", *[row(stamp=f"{ago(3 - i)}T12:00", queues=q, held=h, **{k: (10, s, 0) for k, s in zip(PARTS, z)})
                                   for i, (z, q, h) in enumerate(zip(sizes, queues, held))])
    week = usage.week_parts(Vault(root))
    assert [p["wait"] for p in week] == [30, 25, 20] and [p["after"] for p in week] == [10, 5, 0]
    assert usage.inflow(week) == 15.0 and usage.inflow(week[:1]) == 0.0  # (25 - 10) + (20 - 5) over two days


def test_managed_is_f_or_what_the_sleeps_of_the_week_showed_a_sleep_gets_done(root):
    def managed(*rows):
        write_log(root, "sleep.tsv", *rows)
        return usage.managed(usage.week_parts(Vault(root)), 40)
    assert managed() == 40
    assert managed(full(1, (5, 5, 5), (5, 5, 5))) == 40  # a small plan finished says nothing: there was no more to do
    assert managed(full(1, (14, 14, 12), (4, 4, 4))) == 12  # an unfinished plan: what it got done
    assert managed(full(1, (7, 7, 6), (7, 7, 6), held=(0, 3, 0))) == 20  # a finished plan that held work back
    assert managed(full(2, (14, 14, 12), (4, 4, 4)), full(1, (2, 2, 1), (2, 2, 1), held=(0, 1, 0))) == 5  # the held one decides
    assert managed(full(1, (40, 40, 40), (20, 20, 20))) == 40  # 60 of 120 done: never more than F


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


def test_a_sleep_row_a_little_after_now_has_just_ended_and_one_far_ahead_is_a_wrong_clock(root, monkeypatch):
    """E7 (2026-11-29): a clock set back by up to GAP_HOURS puts the sleep that just ended ahead of now: it counts as ended
    now, so no second sleep follows at once; a row further ahead is a wrong date and does not hold the next one back."""
    write_log(root, "sleep.tsv", ["2026-11-08T17:00", 0, 0, 0, 0, 0, 0, "s"], ["2026-11-08T09:00", 0, 0, 0, 0, 0, 0, "s"],
              ["2026-11-20T10:00", 0, 0, 0, 0, 0, 0, "s"])
    monkeypatch.setenv("SB_TODAY", "2026-11-08T16:59")
    assert usage.last_sleep_at(Vault(root)) == datetime(2026, 11, 8, 16, 59)  # the one of 17:00 has just ended
    monkeypatch.setenv("SB_TODAY", "2026-11-08T17:00")
    assert usage.last_sleep_at(Vault(root)) == datetime(2026, 11, 8, 17, 0)
    monkeypatch.setenv("SB_TODAY", "2026-11-08T11:00")
    assert usage.last_sleep_at(Vault(root)) == datetime(2026, 11, 8, 9, 0)  # 17:00 is six hours ahead: a wrong clock


# ---- 11. shown: what the sleeper has shown it finishes ----------------------------------------------------------------

def shown_of(root, c, *rows):
    write_log(root, "sleep.tsv", *rows)
    return usage.shown(Vault(root), c)


def test_shown_is_c_while_no_plan_of_the_week_was_left_unfinished(root):
    assert shown_of(root, 40) == 40
    assert shown_of(root, 40, full(2, (10, 10, 10), (10, 10, 10)), full(1, (5, 5, 5), (5, 5, 5))) == 40
    assert shown_of(root, 40, pk(1, "verify", 30, 5)) == 40  # a row of one part is no full plan


def test_shown_is_the_largest_finished_plan_once_a_plan_was_left_unfinished(root):
    rows = [full(3, (14, 14, 12), (4, 4, 4)), full(2, (4, 4, 4), (4, 4, 4)), full(1, (6, 6, 6), (6, 6, 6))]  # 12 of 40, 12, 18
    assert shown_of(root, 40, *rows) == 18
    assert shown_of(root, 10, *rows) == 10  # at most C


def test_shown_is_c_when_no_plan_of_the_week_was_finished(root):
    assert shown_of(root, 40, full(2, (14, 14, 12), (4, 4, 4)), full(1, (14, 14, 12), (2, 2, 2))) == 40


def test_shown_grows_by_a_quarter_when_the_latest_plan_was_finished_while_work_waited(root):
    assert shown_of(root, 40, full(2, (14, 14, 12), (4, 4, 4)), full(1, (4, 4, 4), (4, 4, 4), held=(0, 5, 0))) == 15  # 12 + 3
    assert shown_of(root, 40, full(2, (4, 4, 4), (4, 4, 4)), full(1, (14, 14, 12), (4, 4, 4), held=(0, 5, 0))) == 12  # unfinished


def test_shown_leaves_out_the_most_active_notes_of_a_plan(root):
    hot = row(stamp=f"{ago(1)}T12:00", total=(25, 0), **{k: (40, 5, 0) for k in PARTS})  # 10 most active notes beyond the parts
    assert shown_of(root, 40, full(2, (14, 14, 12), (4, 4, 4)), hot) == 15


# ---- 11b. rooms of a plan -----------------------------------------------------------------------------------------

def rooms(limits, c, k=None, **queue):
    return usage.plan_parts(limits, c, {p: queue.get(p, 0) for p in PARTS}, k)


def test_a_limited_part_gets_at_most_its_limit_as_room_and_at_most_its_queue_the_total_is_c(root):
    room, total = rooms({"inbox": 12}, 40, inbox=30, verify=20, upkeep=5)
    assert room == {"inbox": 12, "verify": 20, "upkeep": 5} and total == 40
    assert rooms({"inbox": 12}, 40, inbox=7, verify=20)[0]["inbox"] == 7  # a short queue: the room is the queue
    assert rooms({"inbox": 12}, 40, inbox=0, verify=5) == ({"inbox": 0, "verify": 5, "upkeep": 0}, 40)  # no work, no room


def test_a_part_without_a_limit_gets_its_max_min_fair_share_of_c_among_all_demands(root):
    assert rooms({}, 40, inbox=60, verify=20, upkeep=8) == ({"inbox": 16, "verify": 16, "upkeep": 8}, 40)
    # the limited part's demand takes part in the water filling: 12, 20, 5 all fit
    assert rooms({"inbox": 12}, 40, inbox=30, verify=20, upkeep=5)[0] == {"inbox": 12, "verify": 20, "upkeep": 5}
    # inbox demands 12, verify 100, upkeep 100: shares 12, 14, 14
    assert rooms({"inbox": 12}, 40, inbox=30, verify=100, upkeep=100)[0] == {"inbox": 12, "verify": 14, "upkeep": 14}


def test_every_part_with_work_gets_at_least_one_item_so_the_total_exceeds_c_by_single_items(root):
    room, total = rooms({"inbox": 50}, 2, inbox=100, verify=100, upkeep=100)  # C = 2: the shares are 1, 1, 0
    assert room == {"inbox": 1, "verify": 1, "upkeep": 1} and total == 3
    assert rooms({}, 2, verify=100)[0] == {"inbox": 0, "verify": 2, "upkeep": 0}


@pytest.mark.parametrize("c,queue,total", [(40, (99, 99, 99), 40), (3, (99, 99, 99), 3), (2, (99, 99, 99), 3),
                                           (1, (99, 99, 0), 2), (1, (0, 0, 99), 1)])
def test_the_plan_total_is_c_or_more_only_by_the_minimum_of_one_item_per_part(c, queue, total):
    assert rooms({}, c, **dict(zip(PARTS, queue)))[1] == total


def test_limits_that_sum_beyond_c_are_cut_max_min_fair():
    room, total = rooms({"inbox": 10, "verify": 10, "upkeep": 10}, 20, inbox=30, verify=30, upkeep=30)
    assert room == {"inbox": 7, "verify": 7, "upkeep": 6} and total == 20


def test_k_below_c_is_shared_fairly_and_what_c_holds_beyond_it_goes_to_verify():
    assert rooms({}, 40, 15, inbox=60, verify=60, upkeep=60) == ({"inbox": 5, "verify": 30, "upkeep": 5}, 40)
    # a short verify queue leaves room: inbox and upkeep take it as long as a sleep that gets 15 done still reaches verify
    assert rooms({}, 40, 15, inbox=60, verify=8, upkeep=60) == ({"inbox": 7, "verify": 8, "upkeep": 7}, 40)
    assert rooms({}, 40, 3, inbox=60, verify=8, upkeep=60) == ({"inbox": 1, "verify": 8, "upkeep": 1}, 40)  # none to spare
    assert rooms({}, 10, 99, inbox=60, verify=60, upkeep=60) == ({"inbox": 4, "verify": 3, "upkeep": 3}, 10)  # k above C is C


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


@pytest.mark.parametrize("flood", [13, 30, 60])
def test_a_flood_in_the_inbox_takes_what_the_limited_parts_leave(tmp_path, flood):
    root = world(tmp_path, inbox=flood, verify=20, forget=8, log=limited(verify=6, upkeep=5))  # C = 40
    out = plan(root)
    got = min(flood, 29)  # what C = 40 leaves beside verify's 6 and upkeep's 5
    assert header(out)[:2] == (got + 11, 40)
    assert parts_line(out) == {"inbox": (got, got, True), "verify": (6, 6, False), "upkeep": (5, 5, False)}
    assert len(listed_lines(out)) == got and len(listed_verify(out)) == 6 and len(listed_forget(out)) == 5
    assert listed_hot(out) == []  # work waits beyond the plan: verify (b) gets no room


@pytest.mark.parametrize("flood", [13, 30, 60])
def test_a_limited_inbox_stays_within_its_limit_and_the_plan_is_not_filled_to_c(tmp_path, flood):
    root = world(tmp_path, inbox=flood, verify=20, forget=8, log=limited(inbox=12, verify=6, upkeep=5))
    out = plan(root)
    assert header(out)[:2] == (23, 40)
    assert parts_line(out) == {"inbox": (12, 12, False), "verify": (6, 6, False), "upkeep": (5, 5, False)}
    assert len(listed_lines(out)) == 12 and len(listed_verify(out)) == 6 and len(listed_forget(out)) == 5


def test_with_nothing_learned_a_flood_shares_the_total_max_min_fair_with_verify(tmp_path):
    root = world(tmp_path, inbox=60, verify=20, forget=8)
    out = plan(root)
    assert header(out)[:2] == (40, 40)
    # water filling of 40 over the queues 60, 20, 8: 13 each, upkeep keeps its 8 and the 5 it leaves go to the two long queues
    assert parts_line(out) == {"inbox": (16, 16, True), "verify": (16, 16, True), "upkeep": (8, 8, True)}


def test_the_verify_part_is_a_floor_even_when_the_inbox_is_far_larger(tmp_path):
    root = world(tmp_path, inbox=200, verify=9, forget=0, log=limited(verify=7))
    out = plan(root)
    assert len(listed_verify(out)) == 7 and parts_line(out)["verify"] == (7, 7, False)  # the inbox takes what verify leaves
    assert header(out)[:2] == (40, 40) and len(listed_lines(out)) == 33


# ---- 15. due lines are not forced, oldest first, an unshown one does not expire ----------------------------------

def test_due_lines_are_not_forced_the_oldest_come_first_and_an_unshown_one_does_not_expire(tmp_path):
    root = world(tmp_path, inbox=18, due=12, verify=20, forget=8, log=limited(inbox=10, verify=6, upkeep=5))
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
    root = world(tmp_path, inbox=0, due=12, verify=20, forget=8, log=limited(inbox=10, verify=6, upkeep=5))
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


def test_an_empty_inbox_leaves_its_room_to_the_other_parts_and_the_plan_has_the_size_of_the_total(tmp_path):
    root = world(tmp_path, inbox=0, verify=50, forget=0, log=limited(inbox=12, upkeep=5))  # nothing waits for inbox or upkeep
    out = plan(root)
    assert header(out)[:2] == (40, 40)  # the whole total is used while work waits
    assert parts_line(out) == {"inbox": (0, 0, False), "verify": (40, 40, True), "upkeep": (0, 0, False)}
    assert len(listed_verify(out)) == 40


def test_rooms_beyond_b_max_are_cut_and_the_plan_takes_b_max(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B_MAX", 20)
    monkeypatch.setattr(usage, "B0", 10)
    root = world(tmp_path, inbox=30, verify=30, forget=30, log=[old(30, 0)])  # a finished plan of 30: C = 30, cut to 20
    out = plan(root)
    assert header(out)[:2] == (20, 20)
    assert parts_line(out) == {"inbox": (7, 7, True), "verify": (7, 7, True), "upkeep": (6, 6, True)}


def test_a_week_with_an_unfinished_plan_shows_less_and_the_rest_of_the_capacity_goes_to_verify(tmp_path):
    rows = [full(3, (14, 14, 12), (4, 4, 4)), full(1, (6, 6, 6), (6, 6, 6))]  # 12 of 40 done, then 18 of 18: shown 18 of C = 40
    root = world(tmp_path, inbox=60, verify=60, forget=60, log=rows)
    out = plan(root)
    assert header(out)[:2] == (40, 40)
    assert parts_line(out) == {"inbox": (6, 6, True), "verify": (28, 28, True), "upkeep": (6, 6, True)}


def test_a_note_up_for_forgetting_is_not_verified_in_the_same_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 6)
    root = world(tmp_path, inbox=5)
    for i in range(3):  # unchecked and long unused: on the verify list and a forget candidate
        mkn(root, f"d{i}", 100 + i, created="2025-10-04", updated="2025-10-04")
    out = plan(root)
    assert header(out)[:2] == (6, 6) and listed_forget(out) == ["d0", "d1"]
    assert not set(listed_verify(out)) & {"d0", "d1"}  # a note up for forgetting is not verified in the same plan


def test_verify_lists_the_oldest_change_first(tmp_path):
    root = init_vault(tmp_path)
    for n, (s, day) in enumerate([("b-mid", "2026-11-03"), ("a-late", "2026-11-05"), ("c-old", "2026-10-20")]):
        mkn(root, s, n, created=day, updated=day)
    assert listed_verify(plan(root)) == ["c-old", "b-mid", "a-late"]  # by the day of the last change, not by name


def test_verify_lists_changed_notes_before_new_ones_of_the_same_day(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "m", 1)
    mkn(root, "n", 2)
    assert sb(root, "sleep", "baseline")[0] == 0
    sim.edit_note(root, "notes/p/n.md", "Remeasured.", TODAY.isoformat())
    mkn(root, "a-new", 3, created=TODAY.isoformat(), updated=TODAY.isoformat())
    assert listed_verify(plan(root)) == ["n", "a-new"]  # by name `a-new` would come first


# ---- 18. upkeep: forget and condense -----------------------------------------------------------------------------

def test_upkeep_splits_by_the_queue_shares_a_pair_costs_two(tmp_path):
    # part 6; forget 6 and 3 pairs (6 items): shares of 3 and 3 items: 3 candidates and 1 pair (cost 2), the rest to forget
    root = world(tmp_path, inbox=1, verify=1, forget=6, pairs=3, log=limited(upkeep=6))
    out = plan(root)
    assert parts_line(out)["upkeep"] == (6, 6, False)
    assert listed_forget(out) == [f"f{i:02d}" for i in range(4)] and listed_pairs(out) == [("e00a", "e00b")]


def test_upkeep_gives_a_pair_heavy_queue_its_pairs(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, forget=2, pairs=5, log=limited(upkeep=6))
    out = plan(root)
    assert parts_line(out)["upkeep"] == (6, 6, False)
    assert listed_forget(out) == ["f00", "f01"] and listed_pairs(out) == [("e00a", "e00b"), ("e01a", "e01b")]


def test_a_part_of_one_takes_one_pair_when_nothing_else_waits(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, pairs=2, log=limited(upkeep=1))
    out = plan(root)
    assert parts_line(out)["upkeep"][0] == 2 and listed_pairs(out) == [("e00a", "e00b")]  # a pair is one pair, not half


def test_a_part_of_one_takes_a_candidate_when_only_candidates_wait(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, forget=3, log=limited(upkeep=1))
    out = plan(root)
    assert parts_line(out)["upkeep"][0] == 1 and listed_forget(out) == ["f00"]


def test_a_pair_that_does_not_fit_the_part_waits(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, pairs=4, log=limited(upkeep=5))
    out = plan(root)
    assert len(listed_pairs(out)) == 2 and parts_line(out)["upkeep"][0] == 4  # 5 of 5 would need a half pair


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


def test_verify_b_gets_nothing_when_the_waiting_work_fills_the_total(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 20)
    root = world(tmp_path, inbox=15, verify=15, forget=0, active=12)  # two queues of 15 share C = 20: work waits beyond the plan
    out = plan(root)
    assert header(out)[:2] == (20, 20) and sizes(out) == {"inbox": 10, "verify": 10, "upkeep": 0}
    assert listed_hot(out) == []


def test_verify_b_stops_at_the_longest_verify_list_a_sleep_finished(tmp_path):
    rows = [row(stamp="2026-11-02T12:00", verify=(8, 8, 6)), row(stamp="2026-11-02T12:01", verify=(4, 4, 0))]  # 2 of 8, 4 of 4
    root = world(tmp_path, inbox=3, verify=2, active=12, log=rows)
    out = plan(root)
    assert header(out)[:2] == (7, 40) and len(listed_hot(out)) == 2 and sizes(out) == {"inbox": 3, "verify": 2, "upkeep": 0}  # 4 - 2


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
    root = world(tmp_path, inbox=3, verify=4, forget=2, log=limited(inbox=6))  # C = 40; rooms 3, 4, 2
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
    root = world(tmp_path, inbox=10, verify=50, forget=10, log=limited(inbox=6))  # demands 6, 50, 10 of C = 40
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


def test_a_shared_part_that_the_share_bound_logs_its_share_and_a_sleep_that_did_nothing_teaches_no_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 10)
    root = world(tmp_path, inbox=30, verify=30)
    sb(root, "sleep", "begin")
    plan(root)
    sb(root, "sleep", "done", "did nothing")
    r = last_row(root)
    assert r[11:14] == ["5", "5", "5"] and r[14:17] == ["5", "5", "5"] and r[17:20] == ["10", "0", "0"]
    assert r[23:26] == ["25", "25", "0"]  # 30 lines and 30 notes waited, 5 of each got room, nothing is shared by upkeep
    assert learn_now(root)[0] == {}  # nothing done teaches nothing


def test_a_limited_part_logs_its_limit_even_when_its_queue_is_shorter(tmp_path):
    root = world(tmp_path, inbox=3, log=limited(inbox=12, verify=6, upkeep=5))
    session(root, ["inbox", "resolve", "000000", "--drop"], ["inbox", "resolve", "000001", "--drop"], ["inbox", "resolve", "000002", "--drop"])
    t = lone(root)
    assert t["inbox"] == ["12", "3", "0"] and t["verify"] == ["6", "0", "0"] and t["upkeep"] == ["5", "0", "0"]
    assert learn_now(root)[0] == {"inbox": 12, "verify": 6, "upkeep": 5}  # a short queue that was done says nothing


@tiny
def test_checks_the_plan_deferred_come_back_and_nothing_starves(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "B0", 6)
    root = world(tmp_path, verify=10)  # C = 6: six checks in the first plan
    sb(root, "sleep", "begin")
    first = listed_verify(plan(root))
    assert len(first) == 6
    sb(root, "sleep", "verified", *first[:3])  # three of six left open
    sb(root, "sleep", "done", "half")
    assert learn_now(root)[0] == {}  # 3 of 6 left: no larger plan got less done, no limit
    never = {f"v{i:02d}" for i in range(10)} - set(first)
    seen = set(first)
    for n in range(8):  # every later sleep verifies what it lists; the ones that waited go behind the ones never listed
        sb(root, "sleep", "begin")
        got = listed_verify(plan(root))
        assert got, n
        if n == 0:
            # the plan is C = 6 (H, the plan of 6 left half): the four never listed come first, two deferred checks follow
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

STATS = re.compile(r"a sleep takes (\d+) items \((.*?)\)")


def stats_line(root):
    m = STATS.search(sb(root, "stats")[1])
    assert m, sb(root, "stats")[1]
    return m.groups()


def test_stats_shows_the_capacity_and_the_limits(tmp_path):
    root = init_vault(tmp_path)
    assert stats_line(root) == ("40", "no part limited")
    write_log(root, "sleep.tsv", *limited(inbox=12, verify=6))
    assert stats_line(root) == ("40", "inbox at most 12, verify at most 6")
    write_log(root, "sleep.tsv", *limited(inbox=12, verify=6, upkeep=5))
    assert stats_line(root) == ("40", "inbox at most 12, verify at most 6, upkeep at most 5")  # C is the total, not the sum
    write_log(root, "sleep.tsv", old(40, 20))
    assert stats_line(root) == ("40", "no part limited")  # F fell to 20, but the plan of 40 left half: C = H = 40
    write_log(root, "sleep.tsv", old(40, 0), old(20, 0))
    assert stats_line(root) == ("50", "no part limited")  # finished plans: F = 50 after the first, the second (20 < 50) says nothing
    write_log(root, "sleep.tsv", row(total=(40, 20), inbox=(24, 24, 18)))
    assert stats_line(root) == ("40", "inbox at most 15")  # 6 of 24 done, alone: the probe goes halfway down; F fell to 20, H = 40


def test_sleep_is_due_at_the_total_not_at_the_sum_of_the_parts(tmp_path):
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", want(stamp=f"{ago(1)}T12:00", inbox=12, verify=6, upkeep=5))  # a day ago: 40 * 6/7 = 34.3
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 34}) is None  # 23 would be the sum of the parts
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 35}) == "sleep due: 35 items waiting (inbox 35)"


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


def test_review_names_the_capacity_and_the_limits_in_fading(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    write_log(root, "sleep.tsv", want(total=(40, 4), inbox=12, verify=6, upkeep=5))  # a finished plan of 40: F = 50, C = 50
    fading = sb(root, "review")[1].split("## Fading")[1].split("\n## ")[0]
    assert "50 items" in fading and "no part limited" in fading
    write_log(root, "sleep.tsv", *limited(inbox=12, verify=6))
    fading = sb(root, "review")[1].split("## Fading")[1].split("\n## ")[0]
    assert "40 items" in fading and "inbox at most 12, verify at most 6" in fading


def growth(*pairs_):
    """Rows (days ago, queues after the sleep); the first has a plan of 24 per part with half left, the latest a finished plan of 10."""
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
    assert grown(root) == [("inbox", 10, 20)]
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
    assert grown(root) == [("inbox", 5, 12)] and len(warned(root)) == 1  # the last sleep did 10 of the inbox, the queue is 12


def test_a_queue_is_judged_by_what_the_last_sleep_did_not_by_the_size_of_its_plan(tmp_path):
    root = init_vault(tmp_path)
    mkn(root, "n", 1)
    first = row(stamp=f"{ago(8)}T12:00", queues=(5, 5, 3), inbox=(12, 12, 6))  # half left
    last = row(stamp=f"{ago(1)}T12:00", queues=(15, 5, 3), inbox=(15, 20, 14))  # a plan of 20 with 14 left: 6 done
    write_log(root, "sleep.tsv", first, last)
    assert grown(root) == [("inbox", 5, 15)] and len(warned(root)) == 1  # 15 is more than the 6 the sleep did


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


def test_a_sleeper_that_often_leaves_verify_undone_gets_no_limit_and_books_every_line(tmp_path, monkeypatch):
    root, rng, vocab = sim_world(tmp_path, monkeypatch)
    v = Vault(root)
    old_due = [f"{0xeee000 + i:06x}" for i in range(15)]  # lines older than 30 days: they must be shown before they can expire
    write_log(root, "inbox.tsv", *[f"{i}\t2026-09-{1 + n:02d}\theat\t\tolder remark {n} on oldtopic{n}z" for n, i in enumerate(old_due)])
    for k in range(8):
        monkeypatch.setenv("SB_TODAY", (TODAY + timedelta(days=k)).isoformat())
        flood(root, rng, k)
        sim.sleeper(root, rng, vocab=vocab, lazy_every=2, unverifiable_every=0, veto_every=0)  # every second check is left open
        assert usage.budgets(v)[0] == {}, k  # it does a share of every list: no larger plan got less done
        assert inbox.expired(v) == [], k  # a due line expires only after a plan showed it and the sleeper left it
    rows = sleep_rows(root)
    assert all(r[13] == "0" for r in rows)  # inbox: nothing left, every sleep
    assert sum(int(r[16]) > 0 for r in rows) >= 6  # verify: almost every sleep left something
    assert all(int(r[15]) > int(r[16]) for r in rows)  # and still checked some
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


# ---- what counts as held in a real sleep -------------------------------------------------------------------------------

def test_a_note_created_during_a_sleep_does_not_make_the_verify_part_larger(tmp_path, monkeypatch):
    """B0 = 3: the plan checks three of four unchecked notes, held is 1. A note made while the sleep runs waits after it (the
    queue is 2) but was not waiting when the plan was made: held stays 1, not 2."""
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
    assert usage.week_parts(Vault(root))[-1]["held"] == 1  # held 1, not the queue after the sleep (2)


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
    assert usage.week_parts(Vault(root))[-1]["held"] == 1  # held 1, not the queue after the sleep (2)


def test_held_is_per_part_what_waited_and_found_no_room_with_a_pair_counted_twice(tmp_path, monkeypatch):
    """Limits 3, 2, 4 within C = 9. Queues: 10 lines, 7 unchecked notes, 5 forget candidates and 3 near-duplicate pairs.
    Held per part = queue - listed, a pair costing two; nothing is done."""
    monkeypatch.setattr(usage, "B0", 9)
    root = world(tmp_path, inbox=10, verify=7, forget=5, pairs=3, log=limited(inbox=3, verify=2, upkeep=4))
    sb(root, "sleep", "begin")
    out = plan(root)
    assert header(out)[:2] == (9, 9) and sizes(out) == {"inbox": 3, "verify": 2, "upkeep": 4}
    assert len(listed_forget(out)) + 2 * len(listed_pairs(out)) == 4  # upkeep took its room: 2 candidates and a pair
    assert sb(root, "sleep", "done", "nothing done")[0] == 0
    r = last_row(root)
    assert len(r) == 26 and r[23:26] == ["7", "5", "7"]  # 10 - 3 lines, 7 - 2 notes, 5 + 2 * 3 = 11 upkeep items less 4
    assert r[11:20] == ["3", "3", "3", "2", "2", "2", "4", "4", "4"]  # the limits; nothing done: all left
    assert usage.week_parts(Vault(root))[-1]["held"] == 19


def test_held_of_upkeep_counts_two_for_each_pair_that_got_no_room(tmp_path):
    root = world(tmp_path, inbox=1, verify=1, pairs=4, log=limited(upkeep=3))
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
    assert usage.budget(Vault(root)) == 40 + sum(held)  # C: D is the plan of 40, and the finished plan takes what it held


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


def test_real_sleeps_that_hold_work_back_lift_the_capacity_not_f(tmp_path, monkeypatch):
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
    v = Vault(root)
    assert usage.total_budget(v) == 6 and usage.budgets(v) == ({}, 9)  # F stays at B0; C: the finished plan of 6 and the 3 it held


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
    """A sleep is due from F, which fell to 10 after a plan of 40 that left 30 (less as time passes); C is 40 (H)."""
    root = init_vault(tmp_path)
    write_log(root, "sleep.tsv", row(stamp=f"{ago(1)}T12:00", total=(40, 30), held=(0, 0, 0)))  # a day ago: 10 * 6/7 = 8.6
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 9}) == "sleep due: 9 items waiting (inbox 9)"
    assert usage.sleep_due(Vault(root), 3, 0, TODAY, {"inbox": 8}) is None
    assert usage.budget(Vault(root)) == 40


def test_c_gives_the_parts_without_history_and_the_plan_total_the_larger_capacity(tmp_path, monkeypatch):
    """After a plan of 40 that left 34, F = 6 (B_MIN 1) but C = 40 (H): the parts without a limit share 40, not 6."""
    monkeypatch.setattr(usage, "B_MIN", 1)
    root = world(tmp_path, inbox=20, verify=20)
    write_log(root, "sleep.tsv", row(total=(40, 34), held=(0, 0, 0)))  # F = 6, H = 40
    out = plan(root)
    assert usage.total_budget(Vault(root)) == 6 and header(out)[:2] == (40, 40)  # the plan total is C
    assert sizes(out) == {"inbox": 20, "verify": 20, "upkeep": 0}  # the shared 40 fits both queues


def test_c_a_finished_plan_takes_the_work_it_held_back_with_it(root):
    write_log(root, "sleep.tsv", row(total=(40, 0), held=(0, 5, 3)))  # a finished plan of 40, and 8 items found no room in it
    v = Vault(root)
    assert (usage.total_budget(v), usage.demonstrated(v), usage.budget(v)) == (40, 40, 48)  # F stays at B0; C: 40 + 8
