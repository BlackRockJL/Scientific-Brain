"""Everyday stories with present lines, lived over several days on a moving clock (SB_TODAY).

Goals, from the user's side: what the user tells a session ("gamma is busy until Friday", "only paper X today", "no, until
Monday", "I am away over the new year") is in every session that starts or prompts while it holds, is said once when it ends,
and is never in the way of a sleep; after the end the next sleep decides about the line like about any other and may drop it;
what lasts belongs in a rule, not in a longer presence. Dates: 2026-12-07 is a Monday, 2026-12-11 a Friday.
"""
import pytest
from now_helpers import (GONE_HEADER, NEW_HEADER, START_HEADER, at, cap, init_vault, listing, make_vault, parse, present_ids, prompt, refused, rows, sb,  # noqa: F401
                         sleep_once, start, state)

TEXT = "gamma is busy with the foam run, start no jobs there"


def told(out):
    """(ids said as gone, ids said as new/changed) of a prompt output."""
    gone, new = parse(out)
    return [e[0] for e in gone], [e[0] for e in new]


def test_gamma_is_busy_until_friday(tmp_path, monkeypatch, at):
    v = make_vault(tmp_path)
    at("2026-12-07T09:00")
    g, until = cap(v, TEXT, "--now", "--until", "2026-12-11 14:00", "-s", "alpha:wsq")
    assert until == "2026-12-11 14:00"
    # Monday: the first session knows it from the start, a prompt adds nothing, /compact brings it back at once
    at("2026-12-07T09:05")
    out = start(v, monkeypatch, "A")[1]
    assert f"- {g} until 2026-12-11 14:00: {TEXT}" in out
    at("2026-12-07T09:10")
    assert prompt(v, monkeypatch, "A") == (0, "", "")
    at("2026-12-07T11:00")
    assert f"- {g} until 2026-12-11 14:00" in start(v, monkeypatch, "A", extra={"source": "compact"})[1]
    # Tuesday: a second session starts and knows it too
    at("2026-12-08T10:00")
    assert f"- {g} until 2026-12-11 14:00" in start(v, monkeypatch, "B")[1]
    at("2026-12-08T10:30")
    assert prompt(v, monkeypatch, "A") == (0, "", "") and prompt(v, monkeypatch, "B") == (0, "", "")
    # Thursday evening: a sleep, which the present line does not concern
    at("2026-12-10T22:00")
    assert "sleep due" in sb(v, "stats")[1]
    text, out = sleep_once(v, resolve=[("d51838", "--drop"), ("c0e92f", "--drop"), ("5c4c87", "--drop")], summary="Thursday")
    assert g not in text
    assert present_ids(v) == [g] and sb(v, "inbox")[1] == f"{g}  3d  _unsorted  {TEXT}  (alpha:wsq)  [present until 2026-12-11 14:00]\n"
    at("2026-12-10T22:30")
    assert prompt(v, monkeypatch, "A") == (0, "", "")
    # Friday: silent until 14:00, then both sessions are told once
    at("2026-12-11T13:59")
    assert prompt(v, monkeypatch, "A") == (0, "", "")
    at("2026-12-11T14:00")
    for sid in ("A", "B"):
        assert told(prompt(v, monkeypatch, sid)[1]) == ([g], []), sid
        assert prompt(v, monkeypatch, sid) == (0, "", "")
    at("2026-12-11T14:05")
    assert "present until" not in start(v, monkeypatch, "C")[1] and listing(v) == []
    # Saturday: the next sleep plans it as an ordinary line, marked as an instruction that ran out, and drops it
    at("2026-12-12T10:00")
    text, out = sleep_once(v, resolve=[(g, "--drop")], summary="Saturday")
    ln = [x for x in text.splitlines() if x.startswith(f"- `{g}`")][0]
    assert "(was present until 2026-12-11 14:00)" in ln and " 5d " in ln
    assert [r[2] for r in rows(v, "inbox-done.tsv") if r[0] == g] == ["dropped"]
    assert g not in sb(v, "inbox")[1] and prompt(v, monkeypatch, "A") == (0, "", "")


def test_only_paper_x_today_and_again_tomorrow(tmp_path, monkeypatch, at):
    v = make_vault(tmp_path)
    at("2026-12-07T08:00")
    g, until = cap(v, "work only on paper X today", "--now", "--until", "2026-12-07")
    assert until == "2026-12-07 23:59"
    at("2026-12-07T08:05")
    assert g in start(v, monkeypatch, "S1")[1]
    at("2026-12-07T20:00")
    assert prompt(v, monkeypatch, "S1") == (0, "", "") and g in start(v, monkeypatch, "S2")[1]
    # after midnight: the old session is told, a new one hears nothing
    at("2026-12-08T00:10")
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([g], [])
    assert "present until" not in start(v, monkeypatch, "S3")[1]
    # in the morning: "still only paper X": the same line, made present again
    at("2026-12-08T08:00")
    code, out, _ = sb(v, "now", g, "--until", "2026-12-08")
    assert out == f"{g}: present until 2026-12-08 23:59\n"
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([], [g])
    assert g in start(v, monkeypatch, "S4")[1] and told(prompt(v, monkeypatch, "S3")[1]) == ([], [g])
    # Wednesday after midnight: over for good; the sleep sees an ordinary line of age 2 days
    at("2026-12-09T00:30")
    for sid in ("S1", "S3", "S4"):
        assert told(prompt(v, monkeypatch, sid)[1]) == ([g], []), sid
    text, _ = sleep_once(v, resolve=[(g, "--drop")], summary="Wednesday")
    ln = [x for x in text.splitlines() if x.startswith(f"- `{g}`")][0]
    assert " 2d " in ln and "(was present until 2026-12-08 23:59)" in ln


def test_the_user_extends_and_in_the_end_shortens(tmp_path, monkeypatch, at):
    v = make_vault(tmp_path)
    at("2026-12-08T09:00")
    g, _ = cap(v, TEXT, "--now", "--until", "2026-12-10 18:00")
    start(v, monkeypatch, "S1"), start(v, monkeypatch, "S2")
    # Wednesday: "no, until Monday"
    at("2026-12-09T10:00")
    sb(v, "now", g, "--until", "2026-12-14 09:00")
    for sid in ("S1", "S2"):
        gone, new = parse(prompt(v, monkeypatch, sid)[1])
        assert gone == [] and new == [(g, "2026-12-14 09:00", TEXT)], sid
    assert listing(v) == [f"{g}  until 2026-12-14 09:00  _unsorted  {TEXT}"]
    # the original deadline passes unnoticed
    at("2026-12-10T18:01")
    assert prompt(v, monkeypatch, "S1") == (0, "", "") and g in start(v, monkeypatch, "S3")[1]
    # a wish for something permanent is refused, with the pointer to a rule
    err = refused(v, "now", g, "--until", "2027-02-01")
    assert "CLAUDE.md" in err
    # Friday: "gamma is free after all"
    at("2026-12-11T15:00")
    assert sb(v, "now", g, "--end")[1] == f"{g}: no longer present\n"
    for sid in ("S1", "S2", "S3"):
        assert told(prompt(v, monkeypatch, sid)[1]) == ([g], []), sid
    assert listing(v) == [] and g in sb(v, "inbox")[1] and "[present" not in sb(v, "inbox")[1]
    # the next sleep names the end of the presence by the moment it was ended
    at("2026-12-12T09:00")
    text, _ = sleep_once(v, resolve=[(g, "--drop")], summary="Saturday")
    assert "(was present until 2026-12-11 15:00)" in text


def test_the_user_is_away_over_the_new_year(tmp_path, monkeypatch, at):
    v = make_vault(tmp_path)
    at("2026-12-22T17:00")
    g, until = cap(v, "The user is away until 2027-01-04; do not wait for replies", "--now", "--until", "2027-01-04")
    assert until == "2027-01-04 23:59"
    refused(v, "capture", "The user is away for good", "--now", "--until", "2027-02-15")  # 55 days: a rule, not a presence
    assert present_ids(v) == [g]
    at("2026-12-31T23:50")
    assert f"- {g} until 2027-01-04 23:59:" in start(v, monkeypatch, "NYE")[1]
    # the new year changes nothing for the line
    at("2027-01-01T00:10")
    assert prompt(v, monkeypatch, "NYE") == (0, "", "")
    assert present_ids(v) == [g]
    # a sleep on the 2nd leaves it alone
    at("2027-01-02T10:00")
    text, _ = sleep_once(v, resolve=[("d51838", "--drop"), ("c0e92f", "--drop"), ("5c4c87", "--drop")], summary="January")
    assert g not in text and present_ids(v) == [g]
    at("2027-01-04T23:58")
    assert prompt(v, monkeypatch, "NYE") == (0, "", "")
    at("2027-01-05T00:05")
    gone, _ = parse(prompt(v, monkeypatch, "NYE")[1])
    assert gone == [(g, "2027-01-04 23:59", "The user is away until 2027-01-04; do not wait for replies")]
    assert "present until" not in start(v, monkeypatch, "BACK")[1]
    text, _ = sleep_once(v, resolve=[(g, "--drop")], summary="back")
    ln = [x for x in text.splitlines() if x.startswith(f"- `{g}`")][0]
    assert " 14d " in ln and "(was present until 2027-01-04 23:59)" in ln


def test_a_remark_becomes_urgent_and_then_not(tmp_path, monkeypatch, at):
    v = make_vault(tmp_path)
    at("2026-12-07T10:00")
    i, until = cap(v, "the mesh generator crashes above 2M cells on alpha")
    assert until is None
    start(v, monkeypatch, "S1")
    assert prompt(v, monkeypatch, "S1") == (0, "", "")  # an ordinary remark is nobody's business
    at("2026-12-07T10:30")
    sb(v, "now", i, "--until", "2026-12-07 18:00")  # "this one matters for today"
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([], [i])
    at("2026-12-07T11:00")
    sb(v, "now", i, "--end")  # "never mind"
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([i], [])
    assert i in sb(v, "inbox")[1] and "[present" not in sb(v, "inbox")[1]
    at("2026-12-08T09:00")
    text, _ = sleep_once(v, resolve=[(i, "--drop")], summary="next day")
    assert "(was present until 2026-12-07 11:00)" in [x for x in text.splitlines() if x.startswith(f"- `{i}`")][0]


def test_two_machines_busy_and_freed_one_after_the_other(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    at("2026-12-07T08:00")
    g, _ = cap(v, "gamma is busy until noon", "--now", "--until", "2026-12-07 12:00")
    a, _ = cap(v, "alpha is down for maintenance", "--now", "--until", "2026-12-08")
    out = start(v, monkeypatch, "S1")[1]
    assert out.splitlines()[1:] == [f"- {g} until 2026-12-07 12:00: gamma is busy until noon",
                                    f"- {a} until 2026-12-08 23:59: alpha is down for maintenance"]
    at("2026-12-07T12:00")
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([g], [])
    assert present_ids(v) == [a]
    assert start(v, monkeypatch, "S2")[1].splitlines()[1:] == [f"- {a} until 2026-12-08 23:59: alpha is down for maintenance"]
    at("2026-12-09T00:00")
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([a], []) and told(prompt(v, monkeypatch, "S2")[1]) == ([a], [])
    assert listing(v) == []


def test_a_sleep_between_capture_and_expiry_changes_nothing_for_the_sessions(tmp_path, monkeypatch, at):
    v = make_vault(tmp_path)
    at("2026-12-07T08:00")
    g, _ = cap(v, TEXT, "--now", "--until", "2026-12-07 20:00")
    start(v, monkeypatch, "S1")
    at("2026-12-07T12:00")
    sleep_once(v, resolve=[("d51838", "--drop")], summary="noon")
    assert prompt(v, monkeypatch, "S1") == (0, "", "")
    assert start(v, monkeypatch, "S2")[1].count(g) == 1
    at("2026-12-07T20:00")
    assert told(prompt(v, monkeypatch, "S1")[1]) == ([g], [])
