"""Fixes after the review of present lines: a bare date with an unquoted time, the state file's age and name, review's due count,
the texts the hooks and rules print, and the clock without SB_TODAY.

Goals: `capture --now --until DATE <text ending in H:MM>` is refused and writes nothing; a prompt that changes nothing still
renews the state file's mtime; a 300-character session id makes a state; `sb review` does not count a present old line as due;
the rules show no form with a blank and name the limit as days ahead; `usage.now()` is the clock to the minute.
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta

import pytest
from now_helpers import GONE_HEADER, at, cap, init_vault, make_vault, prompt, put, put_now, refused, rows, sb, start  # noqa: F401

from scientific_brain import review, usage
from scientific_brain.vault import Vault


# ---- R2 ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["call at 9:30", "meeting 14:05", "ends 09:30"])
def test_a_bare_date_with_an_unquoted_time_in_the_text_is_refused(tmp_path, text):
    v = init_vault(tmp_path)
    words = text.split()
    err = refused(v, "capture", *words, "--now", "--until", "2026-12-06")
    assert 'YYYY-MM-DD HH:MM' in err and "YYYY-MM-DDTHH:MM" in err
    assert rows(v, "inbox.tsv") == [] and rows(v, "now.tsv") == []


def test_a_time_inside_the_text_or_a_full_until_is_fine(tmp_path):
    v = init_vault(tmp_path)
    cap(v, "call at 9:30 sharp", "--now", "--until", "2026-12-06")
    cap(v, "call at 9:30", "--now", "--until", "2026-12-06 12:00")
    cap(v, "call at 9:30")  # no --until: the default 24 h
    assert len(rows(v, "now.tsv")) == 2


# ---- K1, K2 -----------------------------------------------------------------------------------------------------------

def test_a_prompt_without_news_renews_the_state_file(tmp_path, monkeypatch, at):
    at(datetime.now().strftime("%Y-%m-%dT%H:%M"))
    v = make_vault(tmp_path)
    cap(v, "gamma is busy with the zeolite run", "--now")
    start(v, monkeypatch, "S1")
    p = v / ".sb" / "now-seen" / "S1.json"
    old = time.time() - 6 * 86400
    os.utime(p, (old, old))
    before = p.read_bytes()
    assert prompt(v, monkeypatch, "S1") == (0, "", "")
    assert p.read_bytes() == before and p.stat().st_mtime > time.time() - 600


def test_a_session_id_of_300_characters_makes_a_state(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    cap(v, "gamma is busy with the zeolite run", "--now")
    sid = "s" * 300
    code, out, err = start(v, monkeypatch, sid)
    assert code == 0 and "Traceback" not in out + err and "Scientific Brain: sb now" not in out
    files = [p.name for p in (v / ".sb" / "now-seen").iterdir() if p.name != ".gitignore"]
    assert files == ["s" * 100 + ".json"]
    assert prompt(v, monkeypatch, sid) == (0, "", "")


# ---- K5 ---------------------------------------------------------------------------------------------------------------

def test_review_does_not_count_a_present_old_line_as_due(tmp_path):
    v = init_vault(tmp_path)
    put(v, "oldold", day="2026-10-20", text="an old instruction")
    put(v, "dueone", day="2026-10-20", text="an old plain remark")
    assert review.collect(Vault(v), date(2026, 12, 4))["inbox_due"] == 2
    put_now(v, "oldold", "2026-12-10T12:00")
    inv = review.collect(Vault(v), date(2026, 12, 4))
    assert inv["inbox_due"] == 1 and inv["inbox_open"] == 2


# ---- K3, K4 -----------------------------------------------------------------------------------------------------------

def test_the_prompt_header_for_lines_that_are_gone_names_settled_ones_too():
    assert GONE_HEADER == "Scientific Brain, no longer present (expired, ended or settled):"


def test_the_rules_show_no_time_form_with_a_blank_and_the_limit_as_days_ahead(tmp_path):
    text = sb(make_vault(tmp_path), "rules")[1]
    m = re.search(r"## Present.*?\n\n## ", text, re.S)
    assert m
    present = " ".join(m[0].split())
    assert "YYYY-MM-DDTHH:MM" in present and "HH:MM`" in present and "YYYY-MM-DD HH:MM" not in present
    assert re.search(r"at most \d+ days ahead", present)
    assert "belong to no sleep" in " ".join(text.split())


# ---- usage.now ------------------------------------------------------------------------------------------------------

def test_now_without_sb_today_is_the_clock_to_the_minute(monkeypatch):
    monkeypatch.delenv("SB_TODAY", raising=False)
    before = datetime.now()
    got = usage.now()
    assert got.second == 0 and got.microsecond == 0
    assert timedelta(minutes=-1) <= got - before.replace(second=0, microsecond=0) <= timedelta(minutes=2)
