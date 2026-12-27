"""Present lines and the sleep: a present line is none of the sleep's business, an expired one is an ordinary line.

Goals: while a line is present the sleep neither plans nor expires nor counts it (plan text, `sleep due`, the waiting work in
`sb stats`, `inbox.undecided`, `inbox.expire_inbox`, `sleep.backlog`), even when it was captured more than 30 days ago;
a presence that ends (by the clock or by `sb now --end`) makes the line count again, with its age from the day of capture,
and the plan names it with `(was present until YYYY-MM-DD HH:MM)`; apart from that suffix an expired line is planned, due
and expired exactly like a line captured without --now; a sleep that runs while a line expires neither loses nor expires it.
"""
import re
from datetime import date

import pytest
from now_helpers import at, cap, init_vault, listing, make_vault, now_rows, present_ids, put, put_done, put_now, rows, sb, sleep_once, start, state  # noqa: F401

from scientific_brain import inbox, sleep, usage
from scientific_brain.vault import Vault

DAY = date(2026, 12, 4)
WAS = re.compile(r"\s*\(was present until [^)]*\)")
OLD = "2026-10-20"  # 45 days before DAY


def plan(v):
    code, out, err = sb(v, "sleep", "plan")
    assert code == 0, err
    return out


def entry(text, i):
    """The plan's line for inbox line i."""
    hits = [ln for ln in text.splitlines() if ln.startswith(f"- `{i}`")]
    assert len(hits) == 1, (i, hits)
    return hits[0]


def waiting_inbox(v):
    m = re.search(r"waiting for a sleep: \d+ \(inbox (\d+),", sb(v, "stats")[1])
    assert m, sb(v, "stats")[1]
    return int(m.group(1))


# ---- the plan --------------------------------------------------------------------------------------------------------

def head(text):
    """The summary lines and the inbox section of a plan (the neighbours listed under other sections may vary with the index)."""
    return "\n".join(ln for ln in text.split("## 2.")[0].splitlines() if not ln.startswith("  similar:"))


def test_a_present_line_leaves_the_plan_as_it_was(tmp_path):
    v = make_vault(tmp_path)
    before = plan(v)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    after = plan(v)
    assert head(after) == head(before) and i not in after and "## 1. Consolidate: 3 open inbox lines" in after


def test_a_present_line_is_not_planned_even_among_many_lines(tmp_path):
    v = init_vault(tmp_path)
    plain = [cap(v, f"remark number {k} about quantum tunnelling {k * 7}")[0] for k in range(5)]
    gone = [cap(v, f"instruction {k} for today only {k * 11}", "--now")[0] for k in range(3)]
    text = plan(v)
    assert "## 1. Consolidate: 5 open inbox lines" in text
    assert all(f"`{i}`" in text for i in plain) and not any(f"`{i}`" in text for i in gone)


def test_an_expired_line_is_planned_with_the_suffix_and_its_age_from_capture(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    at("2026-12-06T13:00")
    text = plan(v)
    assert "## 1. Consolidate: 4 open inbox lines" in text
    ln = entry(text, i)
    assert ln.startswith(f"- `{i}` 2d _unsorted: gamma is busy with the zeolite run")  # 2 days since the capture on the 4th
    assert "(was present until 2026-12-05 12:00)" in ln
    assert text.count("was present until") == 1  # the demo's own lines never were present


def test_an_ended_line_is_planned_with_the_moment_it_ended(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now", "--until", "2026-12-09")
    at("2026-12-04T14:30")
    sb(v, "now", i, "--end")
    at("2026-12-04T18:00")
    assert "(was present until 2026-12-04 14:30)" in entry(plan(v), i)


def test_a_line_extended_after_it_expired_leaves_the_plan_again(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    at("2026-12-06T13:00")
    assert f"`{i}`" in plan(v)
    sb(v, "now", i, "--until", "2026-12-08")
    assert f"`{i}`" not in plan(v)
    at("2026-12-09T00:00")
    assert "(was present until 2026-12-08 23:59)" in entry(plan(v), i)


def test_a_line_that_was_never_present_has_no_suffix(tmp_path):
    v = make_vault(tmp_path)
    cap(v, "gamma is busy with the zeolite run")
    assert "was present" not in plan(v)


def test_a_settled_present_line_is_not_planned_and_has_no_suffix_anywhere(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    sb(v, "inbox", "resolve", i, "--drop")
    at("2026-12-07T00:00")
    text = plan(v)
    assert f"`{i}`" not in text and "was present" not in text and "## 1. Consolidate: 3 open" in text


def test_apart_from_the_suffix_an_expired_line_is_planned_like_a_plain_one(tmp_path, at):
    a, b = make_vault(tmp_path / "a"), make_vault(tmp_path / "b")
    cap(a, "gamma is busy with the zeolite run", "-s", "alpha:wsq", "--now")
    cap(b, "gamma is busy with the zeolite run", "-s", "alpha:wsq")
    at("2026-12-05T13:00")
    pa, pb = plan(a), plan(b)
    assert "was present until 2026-12-05 12:00" in pa
    assert WAS.sub("", pa) == pb


def test_a_line_with_several_presences_is_named_by_its_last_deadline(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    sb(v, "now", i, "--until", "2026-12-06 08:00")
    sb(v, "now", i, "--until", "2026-12-05 09:00")
    at("2026-12-07T00:00")
    ln = entry(plan(v), i)
    assert "(was present until 2026-12-05 09:00)" in ln and ln.count("was present") == 1


# ---- the waiting work and `sleep due` --------------------------------------------------------------------------------

def test_stats_does_not_count_present_lines_as_waiting_work(tmp_path, at):
    v = make_vault(tmp_path)
    assert waiting_inbox(v) == 3
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    assert waiting_inbox(v) == 3
    at("2026-12-05T12:00")
    assert waiting_inbox(v) == 4
    sb(v, "now", i, "--until", "2026-12-08")
    assert waiting_inbox(v) == 3


def test_backlog_and_undecided_skip_present_lines(tmp_path):
    v = make_vault(tmp_path)
    cap(v, "gamma is busy with the zeolite run", "--now")
    vault = Vault(v)
    assert len(inbox.undecided(vault, DAY)) == 3 and sleep.backlog(vault, DAY)["inbox"] == 3
    assert all(r[4] != "gamma is busy with the zeolite run" for r in inbox.undecided(vault, DAY))


def fill(v, n, prefix=""):
    ids = [f"{prefix}{k + 1:06x}" for k in range(n)]
    for i in ids:
        put(v, i, text=f"remark {i}")
    return ids


def test_a_sleep_is_due_with_enough_plain_lines_and_present_ones_do_not_count(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    ids = fill(v, 40)
    assert "sleep due" in sb(v, "stats")[1]
    assert "sleep due" in start(v, monkeypatch)[1]
    assert sb(v, "now", ids[0], "--until", "2026-12-05")[0] == 0  # 39 plain lines wait
    assert "sleep due" not in sb(v, "stats")[1]
    out = start(v, monkeypatch)[1]
    assert "sleep due" not in out and ids[0] in out  # the session start names only the present line
    at("2026-12-06T00:00")  # the presence is over: 40 lines wait again
    assert "sleep due" in sb(v, "stats")[1]


def test_many_present_lines_alone_never_make_a_sleep_due(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    ids = fill(v, 45)
    for i in ids:
        assert sb(v, "now", i, "--until", "2026-12-05")[0] == 0
    assert "sleep due" not in sb(v, "stats")[1] and "sleep due" not in start(v, monkeypatch)[1]


def test_ending_the_presence_makes_the_lines_count_at_once(tmp_path):
    v = init_vault(tmp_path)
    ids = fill(v, 40)
    for i in ids[:2]:
        sb(v, "now", i, "--until", "2026-12-06")
    assert "sleep due" not in sb(v, "stats")[1]
    sb(v, "now", ids[0], "--end")
    assert "sleep due" not in sb(v, "stats")[1]  # 39
    sb(v, "now", ids[1], "--end")
    assert "sleep due" in sb(v, "stats")[1]  # 40


# ---- a sleep never touches a present line ----------------------------------------------------------------------------

def old_world(tmp_path):
    """An empty vault: 'oldold' (45 days old, made present until the 10th), 'dueone' (just as old, plain), 'fresh1' (today)."""
    v = init_vault(tmp_path)
    put(v, "oldold", day=OLD, text="gamma is busy: an old instruction that is still in force")
    put(v, "dueone", day=OLD, text="an old plain remark about the mesh")
    put(v, "fresh1", day="2026-12-04", text="a fresh plain remark about the schedule")
    assert sb(v, "now", "oldold", "--until", "2026-12-10")[0] == 0
    return v


def test_a_present_line_older_than_30_days_is_neither_planned_nor_expired(tmp_path):
    v = old_world(tmp_path)
    text, out = sleep_once(v, resolve=[("fresh1", "--drop")])  # settling a line listed after the due one lets it expire
    assert "`oldold`" not in text and "`dueone`" in text and "## 1. Consolidate: 2 open inbox lines" in text
    assert "expired dueone" in out and "oldold" not in out and ", 1 expired" in out
    assert [(r[0], r[2]) for r in rows(v, "inbox-done.tsv")] == [("fresh1", "dropped"), ("dueone", "expired")]
    assert present_ids(v) == ["oldold"] and "oldold" in sb(v, "inbox")[1]


def test_library_calls_leave_a_present_old_line_alone(tmp_path):
    v = old_world(tmp_path)
    vault = Vault(v)
    assert sorted(r[0] for r in inbox.undecided(vault, DAY)) == ["dueone", "fresh1"]
    assert inbox.expire_inbox(vault, DAY) == ["dueone"]
    assert "oldold" in [r[0] for r in inbox.open_lines(vault)]
    assert inbox.expire_inbox(vault, DAY) == []


def test_the_old_line_is_planned_due_and_expired_once_its_presence_is_over(tmp_path, at):
    v = old_world(tmp_path)
    sleep_once(v, resolve=[("fresh1", "--drop")])
    at("2026-12-11T00:00")
    late, _ = cap(v, "a late plain remark about the output format")
    text, out = sleep_once(v, resolve=[(late, "--drop")], summary="second")
    ln = entry(text, "oldold")
    assert " 52d " in ln and " DUE" in ln and "(was present until 2026-12-10 23:59)" in ln
    assert "expired oldold" in out
    assert [(r[0], r[2]) for r in rows(v, "inbox-done.tsv")] == [("fresh1", "dropped"), ("dueone", "expired"), (late, "dropped"),
                                                                    ("oldold", "expired")]
    assert listing(v) == []


def test_library_calls_take_the_old_line_after_the_presence(tmp_path, at):
    v = old_world(tmp_path)
    vault = Vault(v)
    at("2026-12-11T00:00")
    later = date(2026, 12, 11)
    assert "oldold" in [r[0] for r in inbox.undecided(vault, later)]
    assert "oldold" in inbox.expire_inbox(vault, later)


def test_a_sleep_over_midnight_does_not_expire_a_line_that_ran_out_meanwhile(tmp_path, at):
    v = init_vault(tmp_path)
    put(v, "oldold", day=OLD, text="gamma is busy: an old instruction that is still in force")
    assert sb(v, "now", "oldold", "--until", "2026-12-04")[0] == 0  # until 23:59
    at("2026-12-04T23:50")
    assert sb(v, "sleep", "begin")[0] == 0
    assert "`oldold`" not in sb(v, "sleep", "plan")[1]
    at("2026-12-05T00:10")
    assert present_ids(v) == []  # the presence ended during the sleep
    assert sb(v, "sleep", "done", "slept over midnight")[0] == 0
    assert rows(v, "inbox-done.tsv") == []  # the plan never showed it: nothing to expire
    text = plan(v)
    assert " DUE" in entry(text, "oldold") and "(was present until 2026-12-04 23:59)" in entry(text, "oldold")


def test_a_line_made_present_during_a_sleep_is_left_alone_by_it(tmp_path, at):
    v = make_vault(tmp_path)
    assert sb(v, "sleep", "begin")[0] == 0
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    text = sb(v, "sleep", "plan")[1]
    assert i not in text
    for r in ("d51838", "c0e92f", "5c4c87"):
        sb(v, "inbox", "resolve", r, "--drop")
    assert sb(v, "sleep", "done", "s")[0] == 0
    assert present_ids(v) == [i] and [r[2] for r in rows(v, "inbox-done.tsv")] == ["dropped"] * 3


def test_a_planned_line_made_present_during_the_sleep_is_not_left_undone(tmp_path):
    v = init_vault(tmp_path)
    ids = [cap(v, f"plain line {k} about alpha {k * 13}")[0] for k in range(3)]
    assert sb(v, "sleep", "begin")[0] == 0
    text = plan(v)
    assert all(f"`{i}`" in text for i in ids)
    assert sb(v, "now", ids[0], "--until", "2026-12-05 12:00")[0] == 0
    for i in ids[1:]:
        assert sb(v, "inbox", "resolve", i, "--drop")[0] == 0
    code, out, err = sb(v, "sleep", "done", "s")
    assert code == 0 and "left undone" not in out + err and "undone" not in out + err, (out, err)
    assert present_ids(v) == [ids[0]]


def test_resolving_a_present_line_while_a_sleep_runs_is_refused(tmp_path):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    assert sb(v, "sleep", "begin")[0] == 0
    before = rows(v, "inbox-done.tsv")
    for arg in (["--drop"], ["--wait"], ["--note", "scheme-choice", "--anyway"]):
        code, out, err = sb(v, "inbox", "resolve", i, *arg)
        assert code == 2 and out == "" and f"{i} is present until 2026-12-05 12:00; it belongs to no sleep" in err and err.startswith("sb: error:")
    assert rows(v, "inbox-done.tsv") == before == [] and present_ids(v) == [i]
    assert sb(v, "inbox", "resolve", "d51838", "--drop")[0] == 0  # an ordinary line is still settled


def test_resolving_a_present_line_after_the_sleep_is_allowed_again(tmp_path):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    assert sb(v, "sleep", "begin")[0] == 0
    for r in ("d51838", "c0e92f", "5c4c87"):
        sb(v, "inbox", "resolve", r, "--drop")
    assert sb(v, "sleep", "done", "s")[0] == 0
    assert sb(v, "inbox", "resolve", i, "--drop")[0] == 0 and present_ids(v) == []


def test_the_sleep_that_follows_the_expiry_decides_and_may_drop_the_instruction(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    at("2026-12-06T09:00")
    text, out = sleep_once(v, resolve=[(i, "--drop")])
    assert "(was present until 2026-12-05 12:00)" in entry(text, i)
    assert rows(v, "inbox-done.tsv")[0][:1] == [i] and rows(v, "inbox-done.tsv")[0][2] == "dropped"
    assert "[present" not in sb(v, "inbox")[1] and i not in sb(v, "inbox")[1]
    assert listing(v) == []


def test_the_sleep_may_promote_what_an_instruction_taught(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "the cluster needs module foo loaded before mpirun", "--now")
    at("2026-12-06T09:00")
    sleep_once(v, resolve=[(i, "--note", "scheme-choice", "--anyway")])
    assert [r[2] for r in rows(v, "inbox-done.tsv") if r[0] == i] == ["note:scheme-choice"]
    assert "promotion rate: 100% (1 of 1 settled)" in sb(v, "stats")[1]


def test_resolving_a_present_line_in_the_middle_of_its_presence_is_allowed(tmp_path):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    assert sb(v, "inbox", "resolve", i, "--note", "scheme-choice", "--anyway")[0] == 0
    assert listing(v) == [] and f"`{i}`" not in plan(v)
    assert rows(v, "inbox-done.tsv") == [[i, "2026-12-04", "note:scheme-choice"]]


def test_a_waiting_present_line_stays_out_of_the_plan_and_returns_when_due(tmp_path, at):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    sb(v, "inbox", "resolve", i, "--wait")
    assert f"`{i}`" not in plan(v)
    at("2026-12-06T00:00")  # presence over; a waiting line is out of the plans until it is due (more than 30 days)
    assert f"`{i}`" not in plan(v)
    at("2027-01-04T00:00")
    assert " DUE" in entry(plan(v), i)


# ---- a running sleep ----------------------------------------------------------------------------------------------------

def test_a_running_sleep_does_not_hide_the_present_lines_from_a_session_start(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    assert sb(v, "sleep", "begin")[0] == 0
    out = start(v, monkeypatch)[1]
    assert f"- {i} until 2026-12-05 12:00: gamma is busy with the zeolite run" in out and "sleep due" not in out  # none while one runs


def test_ending_a_line_during_a_sleep_makes_it_a_line_for_the_next_plan_not_this_one(tmp_path, at):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the zeolite run", "--now")
    assert sb(v, "sleep", "begin")[0] == 0
    first = sb(v, "sleep", "plan")[1]
    assert i not in first
    assert sb(v, "now", i, "--end")[0] == 0
    for r in ("d51838", "c0e92f", "5c4c87"):
        sb(v, "inbox", "resolve", r, "--drop")
    assert sb(v, "sleep", "done", "s")[0] == 0
    assert rows(v, "inbox-done.tsv") and all(r[0] != i for r in rows(v, "inbox-done.tsv"))  # not expired, not booked
    assert f"`{i}`" in plan(v)
