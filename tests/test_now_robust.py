"""Present lines under hostile files: junk and cut-off rows, ids without an inbox line, many rows, files of other editors.

Goals: a now.tsv row that is not a row (no tab, empty fields, no readable date, cut off inside the date) neither makes a
line present nor ends a presence, and never keeps a later capture from working; the last real row of an id decides; an
id without an inbox line is never present; a duplicated inbox id counts once; CRLF line ends and a BOM do not break the
listing; rows that are rows but carry an odd time never crash a command; two thousand rows and hundreds of present lines
give correct, sorted answers; a clock that jumps back brings expired lines back, as the rule says; a missing now.tsv,
an empty one or no .sb folder at all is just 'nothing present'.
"""
import shutil
import time

import pytest
from now_helpers import (at, cap, init_vault, listing, now_rows, parse, present_ids, prompt, put, put_now, read_bytes, rows, sb, sbp,  # noqa: F401
                         start, watch)

GOOD = "aaaaaa\t2026-12-09T12:00\t2026-12-04T12:00\n"


def write_now(v, text):
    (v / ".sb" / "now.tsv").write_text(text, encoding="utf-8", newline="")


def world(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", text="line a")
    put(v, "bbbbbb", text="line b")
    return v


# ---- junk rows -------------------------------------------------------------------------------------------------------

JUNK = ["garbage without a tab", "\t\t", "bbbbbb\t", "bbbbbb\t\t2026-12-04T12:00", "bbbbbb\tnot-a-time\t2026-12-04T12:00",
        "bbbbbb\t2026-13-45T10:00\t2026-12-04T12:00", "bbbbbb\t2026-12-0", "\tbbbbbb\t2026-12-09T12:00", "bbbbbb\t26-12-09T12:00\tx",
        "#bbbbbb\t2026-12-09T12:00\tx", "   ", "bbbbbb 2026-12-09T12:00 x", "bbbbbb\t2026/12/09\tx", "bbbbbb\ttomorrow\tx"]


@pytest.mark.parametrize("junk", JUNK)
def test_a_junk_row_makes_nothing_present(tmp_path, junk):
    v = world(tmp_path)
    write_now(v, GOOD + junk + "\n")
    assert present_ids(v) == ["aaaaaa"]


@pytest.mark.parametrize("junk", [j.replace("bbbbbb", "aaaaaa") for j in JUNK if "bbbbbb" in j])
def test_a_junk_row_after_a_real_one_does_not_end_the_presence(tmp_path, junk):
    v = world(tmp_path)
    write_now(v, GOOD + junk + "\n")
    assert listing(v) == ["aaaaaa  until 2026-12-09 12:00  _unsorted  line a"]


def test_every_command_survives_a_file_of_junk(tmp_path, monkeypatch):
    v = world(tmp_path)
    write_now(v, "\n".join(JUNK) + "\n" + GOOD + "\n".join(JUNK) + "\n")
    assert present_ids(v) == ["aaaaaa"]
    assert start(v, monkeypatch)[0] == 0 and prompt(v, monkeypatch) == (0, "", "")
    assert sb(v, "stats")[0] == 0 and "present: 1 (sb now)" in sb(v, "stats")[1]
    assert sb(v, "inbox")[0] == 0 and sb(v, "now", "aaaaaa", "--until", "2026-12-10")[0] == 0
    assert cap(v, "another line", "--now")[1] is not None and sb(v, "now", "aaaaaa", "--end")[0] == 0


def test_a_cut_off_last_row_stays_apart_from_the_next_capture(tmp_path):
    v = world(tmp_path)
    write_now(v, GOOD + "bbbbbb\t2026-12-0")  # no newline: the writer died inside the date
    assert present_ids(v) == ["aaaaaa"]
    i, until = cap(v, "a new present line", "--now")
    raw = read_bytes(v, "now.tsv").decode()
    assert raw.startswith(GOOD + "bbbbbb\t2026-12-0\n") and raw.endswith("\n") and raw.count("\n") == 3
    assert sorted(present_ids(v)) == sorted(["aaaaaa", i])


def test_a_cut_off_row_is_completed_by_nobody(tmp_path):
    """The cut row 'bbbbbb<tab>2026-12-0' is not 'bbbbbb until 2026-12-0x'; a later extension is a row of its own."""
    v = world(tmp_path)
    write_now(v, GOOD + "bbbbbb\t2026-12-0")
    assert sb(v, "now", "bbbbbb", "--until", "2026-12-07")[0] == 0
    assert "bbbbbb  until 2026-12-07 23:59  _unsorted  line b" in listing(v)


def test_empty_and_blank_files_mean_nothing_present(tmp_path):
    v = world(tmp_path)
    for text in ("", "\n", "\n\n\n", "   \n\t\n"):
        write_now(v, text)
        assert sb(v, "now") == (0, "(nothing present)\n", "")


# ---- ids -------------------------------------------------------------------------------------------------------------

def test_an_id_without_an_inbox_line_is_never_present_and_blocks_nothing(tmp_path, monkeypatch):
    v = world(tmp_path)
    write_now(v, "ghost1\t2026-12-09T12:00\t2026-12-04T12:00\n" + GOOD)
    assert present_ids(v) == ["aaaaaa"]
    assert start(v, monkeypatch)[1].count("\n- ") == 1
    assert prompt(v, monkeypatch) == (0, "", "")
    assert "present: 1 (sb now)" in sb(v, "stats")[1]


def test_an_id_is_matched_whole_not_as_a_prefix(tmp_path):
    v = init_vault(tmp_path)
    put(v, "abcdef", text="short id"), put(v, "abcdef1", text="long id")
    put_now(v, "abcdef", "2026-12-05T12:00"), put_now(v, "abcdef1", "2026-12-06T12:00")
    assert present_ids(v) == ["abcdef", "abcdef1"]
    assert sb(v, "now", "abcdef", "--end")[0] == 0 and present_ids(v) == ["abcdef1"]
    assert sbp(v, "now", "abcde", "--until", "2026-12-07")[0] == 2


def test_a_duplicated_inbox_id_counts_once_with_its_first_line(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", text="the first line")
    put(v, "aaaaaa", text="a merged duplicate")
    put_now(v, "aaaaaa", "2026-12-05T12:00")
    assert listing(v) == ["aaaaaa  until 2026-12-05 12:00  _unsorted  the first line"]
    assert start(v, monkeypatch)[1].count("aaaaaa") == 1


def test_ids_that_look_alike_are_different_ids(tmp_path):
    v = init_vault(tmp_path)
    for i in ("a1b2c3", "A1B2C3", "a1b2c30", "0a1b2c3"):
        put(v, i, text=f"line {i}")
        put_now(v, i, "2026-12-05T12:00")
    assert len(listing(v)) == 4


# ---- other editors ---------------------------------------------------------------------------------------------------

def test_crlf_line_ends_do_not_leak_into_the_listing(tmp_path):
    v = world(tmp_path)
    write_now(v, "aaaaaa\t2026-12-09T12:00\t2026-12-04T12:00\r\nbbbbbb\t2026-12-05T12:00\t2026-12-04T12:00\r\n")
    assert listing(v) == ["bbbbbb  until 2026-12-05 12:00  _unsorted  line b", "aaaaaa  until 2026-12-09 12:00  _unsorted  line a"]
    assert all("\r" not in ln for ln in sb(v, "now")[1].splitlines())


def test_a_bom_at_the_start_never_breaks_the_listing(tmp_path):
    v = world(tmp_path)
    write_now(v, "﻿" + GOOD + "bbbbbb\t2026-12-05T12:00\t2026-12-04T12:00\n")
    code, out, err = sb(v, "now")
    assert code == 0 and "bbbbbb  until 2026-12-05 12:00  _unsorted  line b" in out.splitlines()


@pytest.mark.parametrize("until", ["2026-12-05", "2026-12-05T1", "2026-12-05T", "2026-12-05 12:00", "2026-12-05T12:00:30",
                                   "2026-12-05T25:61", "2026-12-05T12:00Z", "2026-12-05T12:00+01:00"])
def test_a_row_with_an_odd_time_never_crashes_a_command(tmp_path, monkeypatch, until):
    v = world(tmp_path)
    write_now(v, f"aaaaaa\t{until}\t2026-12-04T12:00\n")
    assert sbp(v, "now")[0] in (0, 2) and sbp(v, "stats")[0] in (0, 2) and sbp(v, "inbox")[0] in (0, 2)
    assert start(v, monkeypatch)[0] == 0 and prompt(v, monkeypatch)[0] == 0
    assert sbp(v, "capture", "a new one", "--now")[0] == 0
    assert sbp(v, "now", "aaaaaa", "--until", "2026-12-07")[0] in (0, 2)


def test_a_row_without_the_written_column_still_counts(tmp_path):
    """The third column is for people reading the file; two fields are a row."""
    v = world(tmp_path)
    write_now(v, "aaaaaa\t2026-12-09T12:00\n")
    assert present_ids(v) == ["aaaaaa"]


def test_extra_columns_of_a_later_release_are_ignored(tmp_path):
    v = world(tmp_path)
    write_now(v, "aaaaaa\t2026-12-09T12:00\t2026-12-04T12:00\textra\tmore\n")
    assert listing(v) == ["aaaaaa  until 2026-12-09 12:00  _unsorted  line a"]


# ---- missing files ---------------------------------------------------------------------------------------------------

def test_no_now_file_and_no_inbox_file_mean_nothing_present(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    assert sb(v, "now") == (0, "(nothing present)\n", "")
    assert start(v, monkeypatch) == (0, "", "") and prompt(v, monkeypatch) == (0, "", "")
    assert "present:" not in sb(v, "stats")[1]


def test_a_vault_without_its_sb_folder_works_and_the_capture_makes_it(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    shutil.rmtree(v / ".sb")
    assert sb(v, "now") == (0, "(nothing present)\n", "")
    code, out, err = prompt(v, monkeypatch)
    assert code == 0 and len((out + err).splitlines()) <= 1
    i, until = cap(v, "a present line", "--now")
    assert until == "2026-12-05 12:00" and present_ids(v) == [i]


def test_a_deleted_now_file_ends_every_presence_for_the_sessions(tmp_path, monkeypatch):
    v = world(tmp_path)
    write_now(v, GOOD)
    start(v, monkeypatch)
    (v / ".sb" / "now.tsv").unlink()
    gone, new = parse(prompt(v, monkeypatch)[1])
    assert gone == [("aaaaaa", "2026-12-09 12:00", "line a")] and new == []
    assert start(v, monkeypatch) == (0, "", "")


# ---- many rows -------------------------------------------------------------------------------------------------------

def test_two_thousand_rows_and_the_last_one_of_each_id_decides(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    ids = [f"{k + 1:06x}" for k in range(60)]
    for i in ids:
        put(v, i, text=f"line {i}")
    lines, last = [], {}
    for k in range(2000):
        i = ids[k % 60]
        until = "2026-12-03T12:00" if k % 3 == 0 else f"2026-12-{5 + k % 20:02d}T{k % 24:02d}:{k % 60:02d}"
        lines.append(f"{i}\t{until}\t2026-12-04T12:00")
        last[i] = until
    for k in range(200):  # rows of ids without an inbox line
        lines.append(f"ghost{k:03d}\t2026-12-20T12:00\t2026-12-04T12:00")
    (v / ".sb" / "now.tsv").write_text("\n".join(lines) + "\n")
    want = sorted((u, i) for i, u in last.items() if u > "2026-12-04T12:00")
    assert want and len(want) < 60
    t0 = time.time()
    got = listing(v)
    assert [ln.split("  ")[0] for ln in got] == [i for _, i in want]
    assert [ln.split("  ")[1] for ln in got] == [f"until {u[:10]} {u[11:]}" for u, _ in want]
    out = start(v, monkeypatch)[1]
    assert out.count("\n- ") == len(want) and prompt(v, monkeypatch) == (0, "", "")
    assert time.time() - t0 < 20


def test_many_present_lines_are_listed_sorted_and_said_once(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    spec = []
    for k in range(300):
        i = f"{(k * 7919) % 99991 + 1:06x}"
        put(v, i, text=f"line {k}")
        u = f"2026-12-{5 + (k * 13) % 20:02d}T{(k * 5) % 24:02d}:{(k * 11) % 60:02d}"
        put_now(v, i, u)
        spec.append((u, i))
    want = [i for u, i in sorted(spec)]
    assert present_ids(v) == want
    out = start(v, monkeypatch)[1]
    assert [ln.split()[1] for ln in out.splitlines()[1:]] == want
    assert prompt(v, monkeypatch) == (0, "", "")
    new = cap(v, "one more", "--now")[0]
    assert parse(prompt(v, monkeypatch)[1])[1][0][0] == new


# ---- the clock -------------------------------------------------------------------------------------------------------

def test_a_clock_that_jumps_back_brings_back_what_expired(tmp_path, at):
    v = init_vault(tmp_path)
    at("2026-12-10T12:00")
    i, until = cap(v, "gamma is busy", "--now")
    assert until == "2026-12-11 12:00"
    at("2026-12-12T00:00")
    assert listing(v) == []
    at("2026-12-04T09:00")  # a wrong clock: the line is present again, by the rule
    assert present_ids(v) == [i]
    at("2026-12-10T12:00")
    assert present_ids(v) == [i]


def test_a_clock_that_jumps_back_does_not_break_the_30_day_rule_for_new_lines(tmp_path, at):
    v = init_vault(tmp_path)
    at("2026-12-10T12:00")
    cap(v, "first", "--now")
    at("2026-12-01T12:00")
    assert cap(v, "second", "--now", "--until", "2026-12-31T12:00")[1] == "2026-12-31 12:00"  # 30 days from the clock now
    assert sbp(v, "capture", "third", "--now", "--until", "2026-12-31T12:01")[0] == 2


def test_the_written_column_may_lie_in_the_future_of_the_clock(tmp_path, at):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", day="2026-12-20")
    put_now(v, "aaaaaa", "2026-12-21T12:00", written="2026-12-20T12:00")
    assert present_ids(v) == ["aaaaaa"]  # until is after now; the written time plays no part


def test_ending_a_line_with_a_clock_that_runs_slow_still_ends_it(tmp_path, at):
    v = init_vault(tmp_path)
    at("2026-12-10T12:00")
    i, _ = cap(v, "gamma is busy", "--now", "--until", "2026-12-20")
    at("2026-12-10T11:00")
    assert sb(v, "now", i, "--end")[0] == 0
    assert present_ids(v) == []


# ---- the files stay whole --------------------------------------------------------------------------------------------

def test_now_tsv_rows_always_have_three_complete_columns(tmp_path):
    v = init_vault(tmp_path)
    ids = [cap(v, f"line {k}", "--now")[0] for k in range(5)]
    sb(v, "now", ids[0], "--until", "2026-12-09")
    sb(v, "now", ids[1], "--end")
    text = (v / ".sb" / "now.tsv").read_text()
    assert text.endswith("\n") and all(len(r) == 3 and all(r) for r in now_rows(v)) and len(now_rows(v)) == 7


def test_a_failed_command_leaves_now_tsv_byte_for_byte(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    before = watch(v)
    for args in (("now", i, "--until", "Freitag"), ("now", i, "--until", "2020-01-01"), ("now", "zzzzzz", "--end"),
                 ("now", "zzzzzz", "--until", "2026-12-06"), ("capture", "x", "--now", "--until", "2099-01-01"),
                 ("capture", "x", "--until", "2026-12-06")):
        assert sbp(v, *args)[0] == 2
    assert watch(v) == before
