"""`sb capture --now [--until WHEN]`: what a user can write into the presence deadline and what comes out.

Goals: without --until a line is present for 24 hours on the wall clock (over midnight, month and year ends, leap days);
a date alone means the end of that day; both blank and T separators work; exactly 30 days ahead is allowed, a minute more is
not; a time that is not after now, an unreadable one, --until without --now and an unusable text or project all fail with
exit 2 and write neither an inbox line nor a now.tsv row; the capture itself (id, project, source, cleaned text) is the
ordinary capture, and the output has the id on the first line and `present until YYYY-MM-DD HH:MM` on the second.
"""
import pytest
from now_helpers import at, cap, init_vault, iso, listing, make_vault, now_rows, refused, rows, sb, sbp, watch  # noqa: F401

from scientific_brain.vault import Vault


def stamp_of(start):
    return start if "T" in start else start + "T12:00"


# ---- the default: 24 hours --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("start,until", [
    ("2026-12-04T12:00", "2026-12-05 12:00"),
    ("2026-12-04T23:59", "2026-12-05 23:59"),
    ("2026-12-04T00:00", "2026-12-05 00:00"),
    ("2026-12-04T00:01", "2026-12-05 00:01"),
    ("2026-12-31T23:30", "2027-01-01 23:30"),  # over the year end
    ("2026-01-31T10:00", "2026-02-01 10:00"),  # over a month end
    ("2026-11-30T18:45", "2026-12-01 18:45"),
    ("2028-02-28T12:00", "2028-02-29 12:00"),  # leap year: the 29th exists
    ("2028-02-29T12:00", "2028-03-01 12:00"),
    ("2027-02-28T12:00", "2027-03-01 12:00"),  # no leap year
    ("2100-02-28T12:00", "2100-03-01 12:00"),  # a century is no leap year
    ("2000-02-28T09:00", "2000-02-29 09:00"),
    ("2026-03-29T01:30", "2026-03-30 01:30"),  # a clock change in Europe: wall clock, not elapsed time
    ("2026-10-25T01:30", "2026-10-26 01:30"),
    ("2026-12-04", "2026-12-05 12:00"),  # SB_TODAY with a date only is noon
    ("2026-12-31", "2027-01-01 12:00"),
])
def test_default_presence_is_24_hours(tmp_path, at, start, until):
    v = init_vault(tmp_path)
    at(start)
    code, out, err = sb(v, "capture", "gamma is busy", "--now")
    lines = out.splitlines()
    assert code == 0 and err == "" and len(lines) == 2, (out, err)
    assert lines[1] == f"present until {until}"
    assert now_rows(v) == [[lines[0], iso(until), stamp_of(start)]]


def test_output_has_the_id_first_and_the_deadline_second(tmp_path):
    v = init_vault(tmp_path)
    code, out, _ = sb(v, "capture", "gamma is busy", "--now")
    i, line2 = out.split("\n")[:2]
    assert out.endswith("\n") and out.count("\n") == 2
    assert i == rows(v, "inbox.tsv")[0][0] == now_rows(v)[0][0]
    assert line2 == "present until 2026-12-05 12:00"


# ---- until: a date alone, with blank, with T ---------------------------------------------------------------------------

@pytest.mark.parametrize("clock,arg,shown", [
    ("2026-12-04T12:00", "2026-12-04", "2026-12-04 23:59"),  # today: the rest of the day
    ("2026-12-04T12:00", "2026-12-05", "2026-12-05 23:59"),
    ("2026-12-04T12:00", "2026-12-31", "2026-12-31 23:59"),
    ("2026-12-04T12:00", "2027-01-02", "2027-01-02 23:59"),  # the last date-only day inside 30 days
    ("2026-12-04T00:00", "2026-12-04", "2026-12-04 23:59"),
    ("2026-12-04T23:58", "2026-12-04", "2026-12-04 23:59"),  # one minute ahead
    ("2028-02-20T12:00", "2028-02-29", "2028-02-29 23:59"),  # a leap day is a date
    ("2026-12-28T12:00", "2027-01-01", "2027-01-01 23:59"),
    ("2026-12-04", "2026-12-04", "2026-12-04 23:59"),  # the clock has a date only
])
def test_until_with_a_date_alone_ends_that_day_at_2359(tmp_path, at, clock, arg, shown):
    v = init_vault(tmp_path)
    at(clock)
    i, line2 = cap(v, "only paper X today", "--now", "--until", arg)
    assert line2 == shown
    assert now_rows(v) == [[i, iso(shown), stamp_of(clock)]]


@pytest.mark.parametrize("arg,shown", [
    ("2026-12-06 18:30", "2026-12-06 18:30"),
    ("2026-12-06T18:30", "2026-12-06 18:30"),
    ("2026-12-05 12:01", "2026-12-05 12:01"),
    ("2026-12-04 12:01", "2026-12-04 12:01"),  # a minute from now is allowed
    ("2026-12-06 00:00", "2026-12-06 00:00"),
    ("2026-12-06T23:59", "2026-12-06 23:59"),
    ("2026-12-24 08:05", "2026-12-24 08:05"),  # leading zeros survive
])
def test_until_with_a_time_keeps_it(tmp_path, arg, shown):
    v = init_vault(tmp_path)
    i, line2 = cap(v, "a connection is down", "--now", "--until", arg)
    assert line2 == shown and now_rows(v)[0][:2] == [i, iso(shown)]


def test_until_can_be_attached_with_an_equals_sign_and_stand_anywhere(tmp_path):
    v = init_vault(tmp_path)
    assert cap(v, "--until=2026-12-06T09:15", "--now", "first")[1] == "2026-12-06 09:15"
    assert cap(v, "second", "--until", "2026-12-06 09:16", "--now")[1] == "2026-12-06 09:16"
    assert cap(v, "--now", "third", "--until", "2026-12-07")[1] == "2026-12-07 23:59"
    assert [r[1] for r in now_rows(v)] == ["2026-12-06T09:15", "2026-12-06T09:16", "2026-12-07T23:59"]


# ---- the limit of 30 days ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg,shown", [
    ("2027-01-03T12:00", "2027-01-03 12:00"),  # exactly 30 days
    ("2027-01-03 12:00", "2027-01-03 12:00"),
    ("2027-01-03T11:59", "2027-01-03 11:59"),
    ("2027-01-02", "2027-01-02 23:59"),  # a date alone: 29 days and 11 h 59 min
    ("2026-12-04T12:01", "2026-12-04 12:01"),  # the least that is allowed
])
def test_up_to_exactly_30_days_is_allowed(tmp_path, arg, shown):
    v = init_vault(tmp_path)
    assert cap(v, "a long wait", "--now", "--until", arg)[1] == shown


@pytest.mark.parametrize("arg", [
    "2027-01-03T12:01",  # 30 days and one minute
    "2027-01-03 12:01",
    "2027-01-03",  # 23:59 of that day is 30 days and almost 12 h away
    "2027-01-04",
    "2027-02-01",
    "2027-12-04T12:00",
    "2028-01-01",
    "2099-12-31",
])
def test_more_than_30_days_is_refused_and_names_the_rule(tmp_path, arg):
    v = init_vault(tmp_path)
    err = refused(v, "capture", "a very long wait", "--now", "--until", arg)
    assert "CLAUDE.md" in err and "memory" in err.lower(), err  # what lasts belongs in a rule
    assert rows(v, "inbox.tsv") == [] and now_rows(v) == []


def test_the_limit_counts_from_the_clock_not_from_a_fixed_day(tmp_path, at):
    v = init_vault(tmp_path)
    at("2026-12-20T08:00")
    assert cap(v, "over the year end", "--now", "--until", "2027-01-19T08:00")[1] == "2027-01-19 08:00"  # exactly 30 days
    refused(v, "capture", "one minute more", "--now", "--until", "2027-01-19T08:01")
    at("2028-02-01T08:00")
    assert cap(v, "leap year", "--now", "--until", "2028-03-02T08:00")[1] == "2028-03-02 08:00"  # 30 days incl. Feb 29
    refused(v, "capture", "leap year too far", "--now", "--until", "2028-03-02T08:01")


# ---- not after now ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg", [
    "2026-12-04T12:00",  # exactly now
    "2026-12-04 12:00",
    "2026-12-04T11:59",
    "2026-12-04 00:00",
    "2026-12-03",
    "2026-12-03 23:59",
    "2026-01-01",
    "2020-02-29",
])
def test_a_time_that_is_not_after_now_is_refused(tmp_path, arg):
    v = init_vault(tmp_path)
    refused(v, "capture", "too late", "--now", "--until", arg)
    assert rows(v, "inbox.tsv") == []


@pytest.mark.parametrize("clock,ok", [("2026-12-04T23:59", False), ("2026-12-04T23:58", True), ("2026-12-04T00:00", True)])
def test_a_date_alone_at_the_last_minute_of_the_day(tmp_path, at, clock, ok):
    """`--until <today>` means 23:59 today, so at 23:59 it is exactly now and refused."""
    v = init_vault(tmp_path)
    at(clock)
    if ok:
        assert cap(v, "today", "--now", "--until", "2026-12-04")[1] == "2026-12-04 23:59"
    else:
        refused(v, "capture", "today", "--now", "--until", "2026-12-04")


# ---- unreadable ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg", [
    "Freitag", "friday", "tomorrow", "next week", "in 3 days", "soon",
    "2026-13-01", "2026-00-10", "2026-12-32", "2026-12-00", "2026-02-30", "2027-02-29", "2026-04-31",
    "2026-12-05 25:00", "2026-12-05 24:00", "2026-12-05 12:60", "2026-12-05T99:99", "2026-12-05 -1:00",
    "", " ", "2026-12", "2026", "12:00", "2026-12-05T", "2026-12-05 12", "2026-12-05 12:", "2026/12/05", "20261205",
    "05.12.2026", "2026-12-05 12:00 CET", "2026-12-0x", "2026-W49-5", "1e9", "0", "-1",
])
def test_an_unreadable_time_is_refused(tmp_path, arg):
    v = init_vault(tmp_path)
    refused(v, "capture", "bad time", "--now", "--until", arg)
    assert rows(v, "inbox.tsv") == [] and now_rows(v) == []


def test_a_failed_capture_does_not_use_up_the_id_or_leave_a_half_line(tmp_path):
    v = init_vault(tmp_path)
    refused(v, "capture", "same text", "--now", "--until", "Freitag")
    i, _ = cap(v, "same text", "--now")
    assert [r[0] for r in rows(v, "inbox.tsv")] == [i] == [r[0] for r in now_rows(v)]


# ---- --until without --now --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg", ["2026-12-05", "2026-12-05 12:00", "2026-12-05T12:00", "Freitag", "2020-01-01"])
def test_until_without_now_is_an_error_and_writes_nothing(tmp_path, arg):
    v = init_vault(tmp_path)
    refused(v, "capture", "no now flag", "--until", arg, prefix=False)
    assert rows(v, "inbox.tsv") == [] and now_rows(v) == []


# ---- project, source, option order ------------------------------------------------------------------------------------

@pytest.mark.parametrize("args,text,project,source,until", [
    (["gamma is busy", "--now"], "gamma is busy", "_unsorted", "", "2026-12-05 12:00"),
    (["--now", "gamma is busy"], "gamma is busy", "_unsorted", "", "2026-12-05 12:00"),
    (["gamma", "is", "busy", "--now"], "gamma is busy", "_unsorted", "", "2026-12-05 12:00"),
    (["--now", "gamma", "is", "busy"], "gamma is busy", "_unsorted", "", "2026-12-05 12:00"),
    (["gamma is busy", "--now", "-p", "heat", "-s", "runs/x"], "gamma is busy", "heat", "runs/x", "2026-12-05 12:00"),
    (["-p", "heat", "--now", "-s", "runs/x", "gamma is busy"], "gamma is busy", "heat", "runs/x", "2026-12-05 12:00"),
    (["gamma is busy", "--project", "heat", "--source", "runs/x", "--now"], "gamma is busy", "heat", "runs/x", "2026-12-05 12:00"),
    (["gamma is busy", "-s", "runs/x", "--now", "--until", "2026-12-08"], "gamma is busy", "_unsorted", "runs/x", "2026-12-08 23:59"),
    (["--until", "2026-12-08 07:00", "--now", "-p", "_general", "gamma is busy"], "gamma is busy", "_general", "", "2026-12-08 07:00"),
    (["--now", "--source=runs/y", "--project=heat", "gamma is busy"], "gamma is busy", "heat", "runs/y", "2026-12-05 12:00"),
])
def test_project_source_and_option_order(tmp_path, args, text, project, source, until):
    v = make_vault(tmp_path)
    (v / ".sb" / "inbox.tsv").write_text("", encoding="utf-8")
    i, line2 = cap(v, *args)
    assert line2 == until
    assert rows(v, "inbox.tsv") == [[i, "2026-12-04", project, source, text]]
    assert now_rows(v) == [[i, iso(until), "2026-12-04T12:00"]]
    assert listing(v) == [f"{i}  until {until}  {project}  {text}" + (f"  ({source})" if source else "")]


def test_a_project_that_is_not_allowed_writes_nothing(tmp_path):
    v = make_vault(tmp_path)
    before = watch(v)
    refused(v, "capture", "gamma is busy", "--now", "-p", "nowhere")
    assert watch(v) == before


def test_the_project_comes_from_folder_map_like_in_a_plain_capture(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (v / "sb.toml").write_text(f'folder_map = {{ "{work.as_posix()}" = "heat" }}\n' + (v / "sb.toml").read_text(), encoding="utf-8")
    monkeypatch.chdir(work)
    i, _ = cap(v, "from the work folder", "--now")
    assert [r for r in rows(v, "inbox.tsv") if r[0] == i][0][2] == "heat"
    assert any(ln.split("  ")[0] == i and ln.split("  ")[2] == "heat" for ln in listing(v))


# ---- the text ---------------------------------------------------------------------------------------------------------

TEXTS = ["a\tb", "a\nb", "a\r\nb", "  padded   spaces  ", "tab\tand\nnewline\tand\n\nblank", "Größe über 3 µm — σ ≈ 1e-8 日本語",
         "emoji 🧪 test", "x" * 500, 'quote " and \' and `ticks`', "semi;colon | pipe & amp", "back\\slash \\t not a tab",
         "{braces} %s %d", "a b nbsp", "ends with colon:", "ratio 3: 1 until 2026-12-05: soon"]


@pytest.mark.parametrize("text", TEXTS)
def test_text_is_cleaned_to_one_line_and_the_rows_keep_their_columns(tmp_path, text):
    v = init_vault(tmp_path)
    i, until = cap(v, text, "--now")
    clean = " ".join(text.split())
    assert rows(v, "inbox.tsv") == [[i, "2026-12-04", "_unsorted", "", clean]]
    assert len(now_rows(v)) == 1 and len(now_rows(v)[0]) == 3
    assert listing(v) == [f"{i}  until {until}  _unsorted  {clean}"]


@pytest.mark.parametrize("text", ["-5 K offset", "---", "-1e-8 tolerance", "-minus", "-sigma is small"])
def test_a_text_starting_with_a_dash_is_a_text_not_an_option(tmp_path, text):
    v = init_vault(tmp_path)
    i, until = cap(v, text, "--now")
    assert rows(v, "inbox.tsv")[0][4] == text and now_rows(v)[0][0] == i and until == "2026-12-05 12:00"


def test_a_text_after_the_double_dash_is_never_an_option(tmp_path):
    v = init_vault(tmp_path)
    i, until = cap(v, "--now", "--", "--now")  # the flag first, then the text "--now"
    assert rows(v, "inbox.tsv")[0][4] == "--now" and until is not None
    j, until2 = cap(v, "--", "--now", "--until", "x")  # all of it is text: no deadline
    assert until2 is None and rows(v, "inbox.tsv")[1][4] == "--now --until x" and [r[0] for r in now_rows(v)] == [i]


def test_the_word_now_in_a_text_is_just_a_word(tmp_path):
    v = init_vault(tmp_path)
    i, until = cap(v, "now", "is", "the", "time", "--now")
    assert rows(v, "inbox.tsv")[0][4] == "now is the time" and until is not None
    j, until2 = cap(v, "until", "Friday", "gamma", "is", "busy")
    assert until2 is None and [r[0] for r in now_rows(v)] == [i]


@pytest.mark.parametrize("text", ["", "   ", "\t\n"])
def test_an_empty_text_with_now_writes_nothing(tmp_path, text):
    v = init_vault(tmp_path)
    refused(v, "capture", text, "--now")
    assert rows(v, "inbox.tsv") == [] and now_rows(v) == []


def test_the_same_text_captured_twice_with_now_makes_two_present_lines(tmp_path):
    v = init_vault(tmp_path)
    ids = [cap(v, "the same line", "--now")[0] for _ in range(3)]
    assert len(set(ids)) == 3
    assert [r[0] for r in now_rows(v)] == ids and sorted(ids) == sorted(i.split("  ")[0] for i in listing(v))


# ---- a capture without --now is the old capture ------------------------------------------------------------------------

def test_a_capture_without_now_has_one_output_line_and_no_deadline(tmp_path):
    v = init_vault(tmp_path)
    code, out, err = sb(v, "capture", "an ordinary remark")
    assert code == 0 and err == "" and len(out.splitlines()) == 1 and out.strip() == rows(v, "inbox.tsv")[0][0]
    assert now_rows(v) == [] and not (v / ".sb" / "now.tsv").exists() and listing(v) == []


def test_now_lines_and_plain_lines_live_side_by_side(tmp_path):
    v = init_vault(tmp_path)
    a, _ = cap(v, "plain one")
    b, _ = cap(v, "present one", "--now")
    c, _ = cap(v, "plain two")
    assert [r[0] for r in rows(v, "inbox.tsv")] == [a, b, c] and [r[0] for r in now_rows(v)] == [b]
    assert [ln.split("  ")[0] for ln in listing(v)] == [b]


def test_a_present_line_is_an_ordinary_inbox_line_for_recall(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy with the foam run", "--now")
    out = sb(v, "recall", "--inbox", "foam", "run")[1]
    assert f"inbox:{i}" in out


def test_capture_leaves_the_vault_alone_when_it_fails_late(tmp_path):
    """An unknown project fails before anything is written, with or without a deadline."""
    v = make_vault(tmp_path)
    before = (Vault(v).sb_dir / "inbox.tsv").read_bytes()
    for extra in ([], ["--now"], ["--now", "--until", "2026-12-06"]):
        assert sbp(v, "capture", "x", "-p", "nowhere", *extra)[0] == 2
    assert (Vault(v).sb_dir / "inbox.tsv").read_bytes() == before and not (v / ".sb" / "now.tsv").exists()


# ---- the same time in every form ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("a,b", [("2026-12-06 07:05", "2026-12-06T07:05"), ("2026-12-06 23:59", "2026-12-06"),
                                 ("2026-12-31 23:59", "2026-12-31"), ("2026-12-06 00:00", "2026-12-06T00:00")])
def test_the_forms_of_one_time_make_identical_rows(tmp_path, a, b):
    v = init_vault(tmp_path)
    cap(v, "form a", "--now", "--until", a)
    cap(v, "form b", "--now", "--until", b)
    (ra, rb) = now_rows(v)
    assert ra[1:] == rb[1:]


@pytest.mark.parametrize("arg", ["2026-12-04T12:01", "2026-12-05", "2026-12-06 07:05", "2027-01-02", "2026-12-24T18:30"])
def test_the_deadline_is_the_same_in_the_capture_the_listing_and_the_start(tmp_path, monkeypatch, arg):
    from now_helpers import start
    v = init_vault(tmp_path)
    i, shown = cap(v, "a line", "--now", "--until", arg)
    assert listing(v) == [f"{i}  until {shown}  _unsorted  a line"]
    assert f"- {i} until {shown}: a line" in start(v, monkeypatch)[1].splitlines()
    assert sb(v, "inbox")[1].strip().endswith(f"[present until {shown}]")
