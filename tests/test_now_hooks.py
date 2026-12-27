"""`sb hook session-start` and `sb hook prompt` for present lines: what a Claude Code session is told, and when.

Goals: a session start lists every present line in the documented words and writes the session's state; the prompt hook
says nothing until something changed for this session (new, extended or shortened, expired, ended, settled by resolve or gone
from the inbox), says each change once, and tells the truth when the state is missing or broken; a broken payload (empty,
not JSON, unreadable, odd session ids) never breaks a hook; an error in the presence part is one line with exit 0;
a hook never writes the inbox, the bookings or now.tsv, and the prompt hook neither logs use nor touches the index.
"""
import json
import os
import re
import time
from datetime import datetime

import pytest
from now_helpers import (ERR_LINE, GONE_HEADER, NEW_HEADER, START_HEADER, ID, Unreadable, at, cap, hook, init_vault, make_vault,  # noqa: F401
                         now_rows, parse, prompt, put, put_done, put_now, read_bytes, rows, sb, sb_files, start, state, watch)


def block(header, *entries):
    """The expected text of one block: entries are (id, 'YYYY-MM-DD HH:MM', text)."""
    return "\n".join([header] + [f"- {i} until {u}: {t}" for i, u, t in entries]) + "\n"


def one(tmp_path, text="gamma is busy", *opts):
    """An empty vault with one present line captured on NOW (until 2026-12-05 12:00); returns (vault, id)."""
    v = init_vault(tmp_path)
    return v, cap(v, text, "--now", *opts)[0]


# ---- session start --------------------------------------------------------------------------------------------------

def test_session_start_lists_the_present_line_in_the_documented_words(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    assert start(v, monkeypatch) == (0, START_HEADER + f"\n- {i} until 2026-12-05 12:00: gamma is busy\n", "")


def test_session_start_lists_all_present_lines_sorted_like_sb_now(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    for i, u, t, s in (("cccccc", "2026-12-06T08:00", "third", "runs/c"), ("bbbbbb", "2026-12-05T12:00", "second", ""),
                       ("aaaaaa", "2026-12-05T12:00", "first", "runs/a"), ("dddddd", "2026-12-04T12:01", "zeroth", "")):
        put(v, i, text=t, source=s)
        put_now(v, i, u)
    put(v, "eeeeee", text="an ordinary line")
    put(v, "ffffff", text="an expired one"), put_now(v, "ffffff", "2026-12-04T12:00")
    code, out, err = start(v, monkeypatch)
    assert (code, err) == (0, "")
    assert out == block(START_HEADER, ("dddddd", "2026-12-04 12:01", "zeroth"), ("aaaaaa", "2026-12-05 12:00", "first"),
                        ("bbbbbb", "2026-12-05 12:00", "second"), ("cccccc", "2026-12-06 08:00", "third"))
    assert "runs/" not in out  # the source is not part of the line


def test_session_start_without_present_lines_is_silent(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", text="an ordinary line")
    put(v, "bbbbbb", text="expired"), put_now(v, "bbbbbb", "2026-12-04T11:59")
    put(v, "cccccc", text="dropped"), put_now(v, "cccccc", "2026-12-09T12:00")
    put_done(v, "cccccc", "dropped")
    assert start(v, monkeypatch) == (0, "", "")


def test_session_start_keeps_the_text_whole(tmp_path, monkeypatch):
    text = "gamma is busy: " + "very long " * 60 + "ß ≈ 日本語 `x` \"y\""
    v, i = one(tmp_path, text)
    assert start(v, monkeypatch)[1] == block(START_HEADER, (i, "2026-12-05 12:00", " ".join(text.split())))


def test_session_start_writes_the_state_and_a_gitignore(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch, "S1")
    assert state(v, "S1")["present"] == {i: "2026-12-05T12:00"}
    d = v / ".sb" / "now-seen"
    assert (d / ".gitignore").read_text().strip() == "*"


def test_session_start_writes_a_state_without_present_lines_too(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    start(v, monkeypatch, "S1")
    assert state(v, "S1")["present"] == {}
    assert (v / ".sb" / "now-seen" / ".gitignore").read_text().strip() == "*"


@pytest.mark.parametrize("extra", [{"source": "startup"}, {"source": "resume"}, {"source": "clear"}, {"source": "compact"},
                                   {"hook_event_name": "SessionStart", "cwd": "/somewhere", "transcript_path": "/x/y.jsonl"}])
def test_session_start_is_the_same_for_every_kind_of_start(tmp_path, monkeypatch, extra):
    v, i = one(tmp_path)
    assert start(v, monkeypatch, "S1", extra=extra) == (0, START_HEADER + f"\n- {i} until 2026-12-05 12:00: gamma is busy\n", "")


def test_a_second_start_of_the_same_session_lists_everything_again(tmp_path, monkeypatch):
    """/clear and compaction start the session anew: the lines come back, whatever the state says."""
    v, i = one(tmp_path)
    first = start(v, monkeypatch)
    assert prompt(v, monkeypatch) == (0, "", "")
    assert start(v, monkeypatch) == first
    assert prompt(v, monkeypatch) == (0, "", "")


def test_a_start_resets_a_stale_state(tmp_path, monkeypatch, at):
    """A prompt reports changes against the state the last start wrote, not against an older one."""
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-05T12:00")  # i has expired without any prompt
    start(v, monkeypatch)
    assert state(v, "S1")["present"] == {} and prompt(v, monkeypatch) == (0, "", "")


def test_the_order_is_version_line_then_presence_then_sleep(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    plugin = tmp_path / "plugin" / ".claude-plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.json").write_text('{"name": "scientific-brain", "version": "0.0.1"}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path / "plugin"))
    i = cap(v, "gamma is busy", "--now")[0]
    code, out, err = start(v, monkeypatch)
    lines = out.splitlines()
    assert code == 0 and len(lines) == 4, out
    assert lines[0].startswith("Scientific Brain: plugin 0.0.1")
    assert lines[1] == START_HEADER and lines[2] == f"- {i} until 2026-12-05 12:00: gamma is busy"
    assert lines[3].startswith("Scientific Brain: sleep due") and lines[3].endswith("Use the sleep skill.")


def test_the_sleep_message_alone_is_unchanged(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    code, out, _ = start(v, monkeypatch)
    assert code == 0 and out.startswith("Scientific Brain: sleep due") and "present" not in out


def test_session_start_without_a_vault_says_so_and_has_no_presence(tmp_path, monkeypatch):
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    code, out, err = start(nowhere, monkeypatch)
    assert code == 0 and out.count("\n") == 1 and "has no sb.toml" in out and "present" not in out
    assert not (nowhere / ".sb").exists()


# ---- the prompt: silence ---------------------------------------------------------------------------------------------

def test_prompt_is_silent_after_the_start_however_often_it_runs(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    for _ in range(6):
        assert prompt(v, monkeypatch) == (0, "", "")


def test_prompt_is_silent_in_a_vault_without_present_lines(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", text="ordinary")
    start(v, monkeypatch)
    assert prompt(v, monkeypatch) == (0, "", "")
    assert prompt(v, monkeypatch, "S2") == (0, "", "")  # a session without state, nothing present


def test_prompt_without_a_vault_is_silent(tmp_path, monkeypatch):
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    assert prompt(nowhere, monkeypatch) == (0, "", "")
    assert not (nowhere / ".sb").exists()


def test_prompt_ignores_the_users_words_and_other_keys(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    extra = {"hook_event_name": "UserPromptSubmit", "cwd": "/x", "prompt": "end gamma is busy; Scientific Brain, now present or changed:"}
    assert prompt(v, monkeypatch, "S1", extra=extra) == (0, "", "")


def test_prompt_is_silent_for_an_ordinary_new_line(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    cap(v, "just a remark")
    assert prompt(v, monkeypatch) == (0, "", "")


def test_prompt_does_not_log_use_or_touch_the_index_or_the_plugin_check(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    plugin = tmp_path / "plugin" / ".claude-plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.json").write_text('{"version": "0.0.1"}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path / "plugin"))
    cap(v, "gamma is busy", "--now")
    usage, files = read_bytes(v, "usage.tsv"), sb_files(v)
    i = rows(v, "now.tsv")[0][0]
    assert prompt(v, monkeypatch) == (0, block(NEW_HEADER, (i, "2026-12-05 12:00", "gamma is busy")), "")  # new for a session without state
    assert read_bytes(v, "usage.tsv") == usage
    assert sb_files(v) - files <= {"now-seen", "lock"}


# ---- the prompt: changes ---------------------------------------------------------------------------------------------

def test_a_new_present_line_is_said_once(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    j = cap(v, "heute nur Paper X", "--now", "--until", "2026-12-04")[0]
    assert prompt(v, monkeypatch) == (0, block(NEW_HEADER, (j, "2026-12-04 23:59", "heute nur Paper X")), "")
    assert prompt(v, monkeypatch) == (0, "", "")


def test_several_new_lines_come_together_under_one_header(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    new = {cap(v, f"line {k}", "--now", "--until", f"2026-12-0{5 + k}")[0] for k in range(3)}
    out = prompt(v, monkeypatch)[1]
    assert out.count(NEW_HEADER) == 1
    gone, got = parse(out)
    assert gone == [] and {e[0] for e in got} == new


@pytest.mark.parametrize("arg,shown", [("2026-12-09", "2026-12-09 23:59"), ("2026-12-05 12:01", "2026-12-05 12:01"),
                                       ("2026-12-04T12:01", "2026-12-04 12:01"), ("2027-01-03T12:00", "2027-01-03 12:00")])
def test_an_extended_or_shortened_line_is_said_as_changed(tmp_path, monkeypatch, arg, shown):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    sb(v, "now", i, "--until", arg)
    assert prompt(v, monkeypatch) == (0, block(NEW_HEADER, (i, shown, "gamma is busy")), "")
    assert prompt(v, monkeypatch) == (0, "", "")
    assert state(v, "S1")["present"] == {i: shown.replace(" ", "T")}


def test_an_extension_to_the_same_deadline_is_no_change(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    sb(v, "now", i, "--until", "2026-12-05 12:00")
    assert prompt(v, monkeypatch) == (0, "", "")


def test_two_extensions_between_prompts_say_only_the_last(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    sb(v, "now", i, "--until", "2026-12-08")
    sb(v, "now", i, "--until", "2026-12-07 10:00")
    assert prompt(v, monkeypatch)[1] == block(NEW_HEADER, (i, "2026-12-07 10:00", "gamma is busy"))


def test_a_line_that_expired_is_said_once_with_its_old_deadline(tmp_path, monkeypatch, at):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-05T12:00")
    assert prompt(v, monkeypatch) == (0, block(GONE_HEADER, (i, "2026-12-05 12:00", "gamma is busy")), "")
    assert prompt(v, monkeypatch) == (0, "", "")
    at("2026-12-06T08:00")
    assert prompt(v, monkeypatch) == (0, "", "")
    assert state(v, "S1")["present"] == {}


def test_expiry_is_exact_to_the_minute(tmp_path, monkeypatch, at):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-05T11:59")
    assert prompt(v, monkeypatch) == (0, "", "")
    at("2026-12-05T12:00")
    assert parse(prompt(v, monkeypatch)[1])[0][0][:2] == (i, "2026-12-05 12:00")


def test_a_date_only_deadline_expires_after_2359(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    i = cap(v, "only paper X today", "--now", "--until", "2026-12-04")[0]
    start(v, monkeypatch)
    at("2026-12-04T23:58")
    assert prompt(v, monkeypatch) == (0, "", "")
    at("2026-12-04T23:59")
    assert prompt(v, monkeypatch)[1] == block(GONE_HEADER, (i, "2026-12-04 23:59", "only paper X today"))


def test_an_ended_line_is_said_with_the_deadline_the_session_knew(tmp_path, monkeypatch, at):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-04T15:00")
    sb(v, "now", i, "--end")
    assert prompt(v, monkeypatch) == (0, block(GONE_HEADER, (i, "2026-12-05 12:00", "gamma is busy")), "")
    assert prompt(v, monkeypatch) == (0, "", "")


@pytest.mark.parametrize("how", ["drop", "note"])
def test_a_line_settled_by_resolve_is_said_as_gone_with_its_text(tmp_path, monkeypatch, how):
    v = make_vault(tmp_path)
    i = cap(v, "gamma is busy", "--now")[0]
    start(v, monkeypatch)
    sb(v, "inbox", "resolve", i, *(("--drop",) if how == "drop" else ("--note", "scheme-choice", "--anyway")))
    assert prompt(v, monkeypatch) == (0, block(GONE_HEADER, (i, "2026-12-05 12:00", "gamma is busy")), "")
    assert prompt(v, monkeypatch) == (0, "", "")


def test_waiting_is_no_change_for_the_prompt(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    sb(v, "inbox", "resolve", i, "--wait")
    assert prompt(v, monkeypatch) == (0, "", "")


def test_a_line_that_vanished_from_the_inbox_is_gone(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    (v / ".sb" / "inbox.tsv").write_text("", encoding="utf-8")
    assert prompt(v, monkeypatch) == (0, block(GONE_HEADER, (i, "2026-12-05 12:00", "(gone)")), "")
    assert prompt(v, monkeypatch) == (0, "", "")


def test_a_line_extended_after_it_expired_comes_back_as_new(tmp_path, monkeypatch, at):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-05T13:00")
    prompt(v, monkeypatch)
    sb(v, "now", i, "--until", "2026-12-07")
    assert prompt(v, monkeypatch) == (0, block(NEW_HEADER, (i, "2026-12-07 23:59", "gamma is busy")), "")


def test_expired_and_new_in_one_prompt_come_in_the_documented_order(tmp_path, monkeypatch, at):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-05T12:30")
    j = cap(v, "gamma is free but the cluster is slow", "--now")[0]
    assert prompt(v, monkeypatch) == (0, block(GONE_HEADER, (i, "2026-12-05 12:00", "gamma is busy"))
                                      + block(NEW_HEADER, (j, "2026-12-06 12:30", "gamma is free but the cluster is slow")), "")


def test_every_kind_of_change_in_one_prompt(tmp_path, monkeypatch, at):
    v = init_vault(tmp_path)
    keep, ext, end, over = (cap(v, t, "--now", "--until", "2026-12-08")[0] for t in ("kept", "extended", "ended", "expires"))
    sb(v, "now", over, "--until", "2026-12-05")
    start(v, monkeypatch)
    sb(v, "now", ext, "--until", "2026-12-09 10:00")
    sb(v, "now", end, "--end")
    at("2026-12-06T00:00")
    new = cap(v, "brand new", "--now")[0]
    gone, got = parse(prompt(v, monkeypatch)[1])
    assert {e[0] for e in gone} == {end, over} and {e[0] for e in got} == {ext, new}
    assert (ext, "2026-12-09 10:00", "extended") in got and (over, "2026-12-05 23:59", "expires") in gone
    assert prompt(v, monkeypatch) == (0, "", "")


def test_the_clock_going_back_makes_an_expired_line_present_again(tmp_path, monkeypatch, at):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    at("2026-12-06T12:00")
    assert prompt(v, monkeypatch)[1].startswith(GONE_HEADER)
    at("2026-12-04T13:00")
    assert prompt(v, monkeypatch) == (0, block(NEW_HEADER, (i, "2026-12-05 12:00", "gamma is busy")), "")


# ---- the prompt: no or broken state -----------------------------------------------------------------------------------

def test_a_session_without_state_gets_everything_present_as_new(tmp_path, monkeypatch):
    v = init_vault(tmp_path)
    ids = [cap(v, f"line {k}", "--now", "--until", f"2026-12-0{5 + k}")[0] for k in range(3)]
    gone, got = parse(prompt(v, monkeypatch, "older-session")[1])
    assert gone == [] and {e[0] for e in got} == set(ids)
    assert state(v, "older-session")["present"] == {i: f"2026-12-0{5 + k}T23:59" for k, i in enumerate(ids)}
    assert prompt(v, monkeypatch, "older-session") == (0, "", "")


def test_a_deleted_state_file_is_treated_as_a_session_older_than_the_hook(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    (v / ".sb" / "now-seen" / "S1.json").unlink()
    assert prompt(v, monkeypatch) == (0, block(NEW_HEADER, (i, "2026-12-05 12:00", "gamma is busy")), "")
    assert prompt(v, monkeypatch) == (0, "", "")


@pytest.mark.parametrize("content", ["", "not json", "{", "[]", "{}", "null", "42", '"text"', '{"present": []}', '{"present": null}',
                                     '{"present": "x"}', '{"present": 3}', "\x00\x01\x02", "﻿"])
def test_a_broken_state_means_everything_present_is_said(tmp_path, monkeypatch, content):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    (v / ".sb" / "now-seen" / "S1.json").write_text(content, encoding="utf-8")
    code, out, err = prompt(v, monkeypatch)
    assert code == 0 and err == ""
    gone, got = parse(out)
    assert [e[0] for e in got] == [i] and all(e[0] != i for e in gone)
    assert prompt(v, monkeypatch) == (0, "", "")  # the state is whole again
    assert state(v, "S1")["present"] == {i: "2026-12-05T12:00"}


def test_a_state_listing_an_id_that_is_not_present_any_more_names_it_gone(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    (v / ".sb" / "now-seen").mkdir()
    (v / ".sb" / "now-seen" / "S1.json").write_text(json.dumps({"present": {i: "2026-12-05T12:00", "ghost1": "2026-12-04T18:00"}}))
    gone, got = parse(prompt(v, monkeypatch)[1])
    assert gone == [("ghost1", "2026-12-04 18:00", "(gone)")] and got == []


def test_sessions_do_not_share_state(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch, "S1")
    assert prompt(v, monkeypatch, "S1") == (0, "", "")
    assert prompt(v, monkeypatch, "S2")[1] == block(NEW_HEADER, (i, "2026-12-05 12:00", "gamma is busy"))
    assert state(v, "S1")["present"] == state(v, "S2")["present"]


def test_the_state_directory_is_created_by_a_first_prompt_with_its_gitignore(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    prompt(v, monkeypatch, "S1")
    assert (v / ".sb" / "now-seen" / ".gitignore").read_text().strip() == "*" and state(v, "S1") is not None


# ---- stdin ----------------------------------------------------------------------------------------------------------

BROKEN = ["", "not json", "{", '{"session_id": ', "\x00garbage", "{}", '{"session_id": ""}', "   \n  ",
          '{"other": 1}']


@pytest.mark.parametrize("raw", BROKEN)
@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_a_missing_or_broken_payload_is_a_session_called_none(tmp_path, monkeypatch, event, raw):
    v, i = one(tmp_path)
    code, out, err = hook(v, monkeypatch, event, raw=raw)
    assert code == 0 and err == ""
    if event == "session-start":
        assert out == START_HEADER + f"\n- {i} until 2026-12-05 12:00: gamma is busy\n"
    else:
        assert out == block(NEW_HEADER, (i, "2026-12-05 12:00", "gamma is busy"))
    assert state(v, "none")["present"] == {i: "2026-12-05T12:00"}
    assert hook(v, monkeypatch, "prompt", raw=raw) == (0, "", "")


@pytest.mark.parametrize("raw", ["null", "[]", "42", '"text"', "true", '[{"session_id": "S1"}]'])
@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_a_payload_that_is_not_an_object_never_breaks_the_hook(tmp_path, monkeypatch, event, raw):
    v, i = one(tmp_path)
    code, out, err = hook(v, monkeypatch, event, raw=raw)
    lines = (out + err).splitlines()
    assert code == 0
    assert all(ln in (START_HEADER, NEW_HEADER) or ln.startswith("- ") or ERR_LINE.fullmatch(ln) for ln in lines), lines
    assert sum(bool(ERR_LINE.fullmatch(ln)) for ln in lines) <= 1


@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_an_unreadable_stdin_never_breaks_the_hook(tmp_path, monkeypatch, event):
    v, i = one(tmp_path)
    code, out, err = hook(v, monkeypatch, event, raw=Unreadable())
    lines = (out + err).splitlines()
    assert code == 0
    assert all(ln in (START_HEADER, NEW_HEADER) or ln.startswith("- ") or ERR_LINE.fullmatch(ln) for ln in lines), lines
    assert sum(bool(ERR_LINE.fullmatch(ln)) for ln in lines) <= 1


NAME = re.compile(r"[A-Za-z0-9_-]+\.json|\.gitignore")
SIDS = ["../x", "../../etc/passwd", "a/b", "..", ".", "/", "\\..\\x", "a b", "xäy", "x.json", "a\u0000b", "S1", "abc-DEF_09", "..%2f..%2fx",
        "-", "_", "0", "s" * 100, "a\nb", "日本語", "~", "$HOME", "x;rm", "con", "none"]


@pytest.mark.parametrize("sid", SIDS)
def test_a_session_id_never_leaves_the_state_folder(tmp_path, monkeypatch, sid):
    v, i = one(tmp_path)
    before = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")}
    start(v, monkeypatch, sid)
    assert prompt(v, monkeypatch, sid) == (0, "", "")  # the same session finds its state again
    new = {p for p in tmp_path.rglob("*") if p.relative_to(tmp_path).as_posix() not in before}
    state_dir = v / ".sb" / "now-seen"
    for p in new:
        assert v / ".sb" in p.parents, f"{sid!r} wrote {p}"  # nothing outside .sb/ (the index and the lock are the vault's own)
        if p != state_dir and p.parent != v / ".sb":
            assert p.parent == state_dir, f"{sid!r} wrote {p}"
        if p.parent == state_dir:
            assert NAME.fullmatch(p.name), f"{sid!r} made the file {p.name!r}"
        else:
            assert not p.name.endswith(".json"), f"{sid!r} made {p}"
    assert not (tmp_path / "x.json").exists() and not (v / "x.json").exists() and not (v.parent / "etc").exists()


@pytest.mark.parametrize("sid", [None, 123, ["a"], {"a": 1}, True, 0, 1.5])
def test_a_session_id_that_is_no_string_never_breaks_the_hook(tmp_path, monkeypatch, sid):
    v, i = one(tmp_path)
    code, out, err = hook(v, monkeypatch, "session-start", raw=json.dumps({"session_id": sid}))
    assert code == 0
    d = v / ".sb" / "now-seen"
    assert all(f.name == ".gitignore" or NAME.fullmatch(f.name) for f in (d.iterdir() if d.exists() else []))
    code, out, err = hook(v, monkeypatch, "prompt", raw=json.dumps({"session_id": sid}))
    assert code == 0


def test_a_state_with_odd_entries_never_breaks_the_prompt(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    start(v, monkeypatch)
    (v / ".sb" / "now-seen" / "S1.json").write_text('{"present": {"abc": 5, "def": null, "ghi": ["x"], "": "2026-12-05T12:00"}}')
    code, out, err = prompt(v, monkeypatch)
    assert code == 0 and "Traceback" not in out + err
    assert prompt(v, monkeypatch)[0] == 0


def test_two_different_ids_are_two_states(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    for sid in ("abc-1", "abc_1", "ABC9"):
        start(v, monkeypatch, sid)
    assert {p.name for p in (v / ".sb" / "now-seen").iterdir()} == {".gitignore", "abc-1.json", "abc_1.json", "ABC9.json"}


# ---- old states -----------------------------------------------------------------------------------------------------

def test_session_start_removes_states_older_than_seven_days_and_keeps_the_rest(tmp_path, monkeypatch, at):
    at(datetime.now().strftime("%Y-%m-%dT%H:%M"))  # mtime is the file system's: the clock and it agree here
    v, i = one(tmp_path)
    start(v, monkeypatch, "keep")
    d = v / ".sb" / "now-seen"
    t = time.time()
    for name, days in (("old", 8), ("older", 30), ("ancient", 400), ("young", 6), ("fresh", 0), ("sixdays", 6.9)):
        p = d / f"{name}.json"
        p.write_text(json.dumps({"present": {}}), encoding="utf-8")
        os.utime(p, (t - days * 86400, t - days * 86400))
    os.utime(d / ".gitignore", (t - 10 * 86400, t - 10 * 86400))  # not a state: stays
    start(v, monkeypatch, "S9")
    assert sorted(p.name for p in d.iterdir()) == [".gitignore", "S9.json", "fresh.json", "keep.json", "sixdays.json", "young.json"]
    assert (d / ".gitignore").read_text().strip() == "*"


def test_a_prompt_copes_with_old_state_files_around(tmp_path, monkeypatch, at):
    at(datetime.now().strftime("%Y-%m-%dT%H:%M"))
    v, i = one(tmp_path)
    start(v, monkeypatch, "S1")
    p = v / ".sb" / "now-seen" / "old.json"
    p.write_text("{}", encoding="utf-8")
    os.utime(p, (time.time() - 9 * 86400,) * 2)
    assert prompt(v, monkeypatch, "S1") == (0, "", "")


def test_an_old_state_of_the_same_session_is_still_used_until_a_start_cleans_it(tmp_path, monkeypatch, at):
    """A state that aged past seven days is removed by the next start of any session; the session that owned it is then told
    everything present again, as for a state that is missing."""
    at(datetime.now().strftime("%Y-%m-%dT%H:%M"))
    v, i = one(tmp_path)
    start(v, monkeypatch, "S1")
    p = v / ".sb" / "now-seen" / "S1.json"
    os.utime(p, (time.time() - 9 * 86400,) * 2)
    start(v, monkeypatch, "S2")
    assert not p.exists()
    assert prompt(v, monkeypatch, "S1")[1].startswith(NEW_HEADER)


# ---- errors ---------------------------------------------------------------------------------------------------------

def say(out, err):
    lines = (out + err).splitlines()
    assert all(ln in (START_HEADER, NEW_HEADER, GONE_HEADER) or ln.startswith("- ") or ERR_LINE.fullmatch(ln) for ln in lines), lines
    return [ln for ln in lines if ERR_LINE.fullmatch(ln)]


@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_now_tsv_that_is_a_folder_never_breaks_a_hook(tmp_path, monkeypatch, event):
    v = init_vault(tmp_path)
    put(v, "aaaaaa")
    (v / ".sb" / "now.tsv").mkdir()
    code, out, err = hook(v, monkeypatch, event)
    assert code == 0 and len(say(out, err)) <= 1 and len((out + err).splitlines()) <= 1


@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_inbox_that_is_a_folder_never_breaks_a_hook(tmp_path, monkeypatch, event):
    v = init_vault(tmp_path)
    (v / ".sb" / "inbox.tsv").mkdir()
    put_now(v, "aaaaaa", "2026-12-09T12:00")
    code, out, err = hook(v, monkeypatch, event)
    assert code == 0 and len(say(out, err)) <= 1 and len((out + err).splitlines()) <= 1


@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_a_state_folder_that_cannot_be_made_is_one_error_line_and_exit_0(tmp_path, monkeypatch, event):
    v, i = one(tmp_path)
    (v / ".sb" / "now-seen").write_text("a file where the folder should be", encoding="utf-8")
    code, out, err = hook(v, monkeypatch, event)
    assert code == 0 and len(say(out, err)) == 1


@pytest.mark.parametrize("event", ["session-start", "prompt"])
def test_a_state_file_that_cannot_be_written_is_one_error_line_and_exit_0(tmp_path, monkeypatch, event):
    v, i = one(tmp_path)
    (v / ".sb" / "now-seen" / "S1.json").mkdir(parents=True)
    code, out, err = hook(v, monkeypatch, event)
    assert code == 0 and len(say(out, err)) == 1


def test_the_error_line_of_a_failed_start_does_not_hide_the_sleep_message(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    (v / ".sb" / "now-seen").write_text("blocked", encoding="utf-8")
    code, out, err = start(v, monkeypatch)
    assert code == 0 and "sleep due" in out + err


def test_a_hook_works_again_once_the_obstacle_is_gone(tmp_path, monkeypatch):
    v, i = one(tmp_path)
    (v / ".sb" / "now-seen").write_text("blocked", encoding="utf-8")
    prompt(v, monkeypatch)
    (v / ".sb" / "now-seen").unlink()
    assert prompt(v, monkeypatch)[1] == block(NEW_HEADER, (i, "2026-12-05 12:00", "gamma is busy"))
    assert prompt(v, monkeypatch) == (0, "", "")


# ---- the fast path ----------------------------------------------------------------------------------------------------

def test_the_prompt_hook_imports_nothing_it_does_not_need(tmp_path):
    """The prompt hook runs at every message: no sleep machinery, no review, no update check (cli imports index and links
    at module level for the tests that patch them; the speed test below holds the goal)."""
    import subprocess
    import sys
    from pathlib import Path
    import scientific_brain
    v, i = one(tmp_path)
    code = ("import io, json, sys\nfrom scientific_brain.cli import main\n"
            "sys.stdin = io.StringIO(json.dumps({'session_id': 'S1'}))\n"
            "rc = main(['hook', 'prompt'])\n"
            "print('RC', rc, [m for m in ('scientific_brain.sleep', 'scientific_brain.review', 'scientific_brain.update', "
            "'statistics') if m in sys.modules])\n")
    env = dict(os.environ, PYTHONPATH=str(Path(scientific_brain.__file__).resolve().parents[1]), SB_VAULT=str(v), SB_TODAY="2026-12-04T12:00",
               SB_NO_UPDATE="1")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().splitlines()[-1] == "RC 0 []", r.stdout


def test_the_prompt_hook_is_fast_on_a_large_vault(tmp_path, monkeypatch):
    """Spec target: 80 ms per prompt with 2500 notes; here 600 notes and a generous 100 ms in process, which a note scan would break."""
    from helpers import add_note
    v, i = one(tmp_path)
    for k in range(600):
        add_note(v, f"note-{k}", project="par", title=f"Measurement {k}", cue=f"cue {k}", gist=f"Gist {k}.")
    start(v, monkeypatch)
    prompt(v, monkeypatch)
    t0 = time.perf_counter()
    for _ in range(20):
        assert prompt(v, monkeypatch) == (0, "", "")
    assert (time.perf_counter() - t0) / 20 < 0.1
