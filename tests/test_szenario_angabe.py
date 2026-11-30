"""The sleeper's word at `sleep done` (`--out-of-time`, `--no-out-of-time`): what it writes, how sb reads it, and that a
sleeper who says nothing or says the wrong thing still gets plans it can work.

Goals, not mechanics: with an honest word every part is served under a flood (flood_cap_honest in test_szenario_teile.py);
without it nothing changes; a liar never makes plans shrink in a spiral below what the sleeper manages, nor grow without
limit, and sb never needs the word to keep serving the first parts.
"""
from datetime import date

import pytest
import sim
from helpers import make_vault, sb, write_log
from sim import Sleeper
from test_szenario_teile import SCEN, done, run, table  # noqa: F401  (run is the scenario fixture)

from scientific_brain import usage
from scientific_brain.vault import Vault

CAP = 25  # units per sleep of the sleepers of flood_cap


# ---- the column ------------------------------------------------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-08")


@pytest.mark.parametrize("flags, word, ended", [([], "", None), (["--out-of-time"], "time", True), (["--no-out-of-time"], "choice", False)])
def test_sleep_done_writes_the_sleepers_word_as_the_last_column(tmp_path, clock, flags, word, ended):
    v = make_vault(tmp_path)
    assert sb(v, "sleep", "begin")[0] == 0
    assert sb(v, "sleep", "done", "a sleep", *flags)[0] == 0
    raw = (v / ".sb" / "sleep.tsv").read_text().split("\n")[-2].split("\t")
    assert usage.ENDED_COL == usage.SLEEP_FIELDS - 1 and (raw[usage.ENDED_COL:] == [word] if word else len(raw) <= usage.ENDED_COL), raw  # no word, no column
    assert usage.part_row(Vault(v).rows("sleep.tsv", usage.SLEEP_FIELDS)[-1])["ended"] is ended


def test_the_two_flags_exclude_neither_but_the_last_wins_and_the_word_is_not_a_summary(tmp_path, clock):
    v = make_vault(tmp_path)
    sb(v, "sleep", "begin")
    assert sb(v, "sleep", "done", "--out-of-time", "--no-out-of-time", "s")[0] == 0
    assert (v / ".sb" / "sleep.tsv").read_text().split("\n")[-2].split("\t")[usage.ENDED_COL] == "choice"


def test_rows_without_the_column_read_as_none_whatever_their_length(tmp_path):
    v = make_vault(tmp_path)
    # an 11-field row (sb before the parts), a 28-field one (before the word) and a 20-field one cut short
    write_log(v, "sleep.tsv", ["2026-11-01T20:00", *["0"] * 6, "s", "12", "3", "0"],
              ["2026-11-02T20:00", *["0"] * 6, "s", "12", "3", "0", *["1"] * 17],
              ["2026-11-03T20:00", *["0"] * 6, "s", "12", "3", "0", *["1"] * 9])
    rows = Vault(v).rows("sleep.tsv", usage.SLEEP_FIELDS)
    assert len(rows) == 3 and all(len(r) == usage.SLEEP_FIELDS and r[usage.ENDED_COL] == "" for r in rows)
    assert [usage.part_row(r)["ended"] for r in rows] == [None, None, None]


def test_a_row_without_parts_keeps_the_word_in_its_own_column(tmp_path, clock):
    """No plan, no part columns: the row is padded, so the word is not read as a part's size."""
    v = make_vault(tmp_path)
    sb(v, "sleep", "begin")
    sb(v, "sleep", "done", "no plan", "--out-of-time")
    row = Vault(v).rows("sleep.tsv", usage.SLEEP_FIELDS)[-1]
    assert row[usage.ENDED_COL] == "time" and usage.part_row(row)["ended"] is True
    assert not any(k in usage.part_row(row) for k in usage.PARTS)


# ---- how observations read it ----------------------------------------------------------------------------------------

def row(ended, inbox=(10, 10), verify=(5, 5), upkeep=(3, 0), day=0):
    """(day, part_row, size, done) of a sleep that stopped before upkeep."""
    p = dict(inbox=inbox, verify=verify, upkeep=upkeep, ended=ended, held_parts=None)
    return date(2026, 11, 1 + day), p, sum(x[0] for x in (inbox, verify, upkeep)), sum(x[1] for x in (inbox, verify, upkeep))


def failed(rows):
    tot, parts = usage.observations(rows)
    return [t[3] for t in tot], {k: [x[3] for x in v] for k, v in parts.items()}


def test_without_the_word_a_sleep_that_stopped_before_a_part_is_a_failed_plan_like_any_other():
    """No third sleep as a rule of its own (FB 7): the stop fails the plan on the day it happens, `learn_state` sets a limit
    only for failed plans on two days in a row (`test_szenario_lernen`)."""
    assert failed([row(None, day=d) for d in range(3)])[0] == [True, True, True]


def test_without_the_word_a_stop_with_less_done_than_an_earlier_sleep_counts_as_a_choice():
    """A sleeper that did more before had time left: a part it leaves out by choice is no reason to shrink the plan (it would
    shrink step by step to what the sleeper does of one part, the inbox-only sleeper of the import)."""
    big = row(None, inbox=(20, 20), verify=(10, 10), upkeep=(0, 0), day=0)  # 30 done
    assert failed([big, row(None, day=1)])[0] == [False, False]  # 15 done, upkeep left with nothing
    assert failed([row(None, day=0), row(None, day=1)])[0] == [True, True]  # as much as before: time ran out


def test_out_of_time_makes_the_stopped_part_a_lesson_for_the_whole_plan_at_once():
    tot, parts = failed([row(True)])
    assert tot == [True] and parts["upkeep"] == [], (tot, parts)  # time ran out before it: the plan was too long, not the part


def test_out_of_time_counts_a_plan_left_a_little_undone_as_failed():
    """The tenth of tolerance is for a note skipped for a reason; the word names the reason."""
    day, p, n, d = row(True, inbox=(20, 20), verify=(5, 5), upkeep=(1, 0))
    assert not usage.unfinished(n, d) and failed([(day, p, n, d)])[0] == [True]
    assert failed([(day, p | {"ended": None}, n, d)])[0] == [False]


def test_a_choice_leaves_no_part_to_a_guess_and_teaches_nothing_itself():
    tot, parts = failed([row(False)])
    assert tot == [False] and parts["upkeep"] == [False]  # a stopped part is no lesson
    assert failed([row(False, day=d) for d in range(5)])[0] == [False] * 5  # however often it stops
    assert failed([row(None, day=0), row(None, day=1), row(False, day=2), row(None, day=3)])[0] == [True, True, False, True]  # a choice
    # the part left unfinished with nothing done after it, and the last part left unfinished, teach nothing either
    tot, parts = failed([row(False, inbox=(10, 6), verify=(5, 0), upkeep=(0, 0))])
    assert tot == [False] and parts["inbox"] == [False] and failed([row(None, inbox=(10, 6), verify=(5, 0), upkeep=(0, 0))])[0] == [True]


def test_a_part_passed_over_still_teaches_its_part_and_the_plan_whatever_the_word():
    for ended in (None, True, False):
        tot, parts = failed([row(ended, inbox=(10, 2), verify=(5, 5), upkeep=(0, 0))])
        assert tot == [True] and parts["inbox"] == [True], (ended, tot, parts)


def test_a_word_out_of_time_with_less_done_than_the_last_one_counts_as_a_choice():
    """A sleeper out of time works at its pace: a later word out of time with less done shows it had time left."""
    assert usage.believed(True, 15, 0) == (True, 15) and usage.believed(True, 4, 15) == (False, 15)
    assert usage.believed(None, 4, 15) == (None, 15) and usage.believed(False, 4, 15) == (False, 15)
    first = row(True, day=0)  # 15 of 18 done
    stopped = row(True, inbox=(10, 6), verify=(5, 0), upkeep=(0, 0), day=1)  # 6 done: nothing was passed over, time left
    assert failed([first, stopped])[0] == [True, False]
    passed = row(True, inbox=(10, 4), verify=(5, 0), upkeep=(0, 0), day=1)  # a part passed over still teaches the plan
    assert failed([first, passed])[0] == [True, True]


# ---- a sleeper who lies ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("says", ["honest", "always_time", "always_choice"])
def test_a_sleeper_who_does_the_inbox_only_gets_the_import_worked_off_whatever_it_says(tmp_path, says):
    """The goal of the chat-import test in test_szenario_notizen.py (150 lines gone within four days), with a sleeper who stops
    after the inbox and says every time it ran out of time (always_time), or that it chose to stop: the plan neither shrinks
    in a spiral nor stays out of its reach."""
    life = sim.make_life(tmp_path, notes=20, inbox=150, inbox_age=(0, 0), sessions=["08:00", "13:30", "19:00"])
    sl = Sleeper("real", cap=27, skip=("condense", "forget", "verify"), says=says)
    life.live(4, lambda d, day: dict(captures=16), sl)
    q = [d["q_inbox"] for d in life.days]
    assert q[-1] < 2 * 16, f"inbox at the end of each day: {q}; settled per sleep {[r['did']['inbox'] for r in life.recs]}"
    for r in life.recs[2:]:  # while more waits than the sleeper manages, the plan offers it about that much (not a spiral down)
        if r["before"]["inbox"] >= sl.cap:
            assert 3 * r["listed"]["inbox"] >= 2 * sl.cap, f"sleep {r['i']}: {r['before']['inbox']} lines wait, the plan lists {r['listed']['inbox']}"


@pytest.fixture
def flood(run):
    return run("flood_cap_choice")


def test_a_sleeper_who_always_says_choice_still_gets_the_inbox_in_every_sleep_and_a_plan_that_does_not_run_away(flood):
    """sb learns nothing from a sleeper that says it stopped by choice, so the plan stays as long as it was; it does not grow
    without limit (at most twice the first plan), the inbox is served in every sleep, and verify in every sleep whose inbox list
    leaves room for it. While the inbox list alone fills the sleeper's capacity (the peak of the flood) verify and forgetting
    have to wait: sb cannot tell that from a sleeper that does not want them, which is accepted."""
    ds = done(flood)
    for x in ds:
        if x["before"]["inbox"] > 0:
            assert x["did"]["inbox"] >= 1, f"sleep {x['i']}: the inbox is not served\n{table(flood)}"
    assert max(x["T"] for x in ds) <= 2 * ds[0]["T"], f"the plan grows: {[x['T'] for x in ds]}\n{table(flood)}"
    for x in ds[1:]:
        if x["before"]["verify"] > 0 and x["listed"]["inbox"] < CAP:
            assert x["did"]["verify"] >= 1, f"sleep {x['i']}: the inbox list ({x['listed']['inbox']}) leaves room, verify got nothing\n{table(flood)}"
