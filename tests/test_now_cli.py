"""`sb now`, `sb now <id> --until|--end`, and the present-line additions to `sb inbox` and `sb stats`.

Goals: `sb now` lists exactly the present lines, earliest deadline first (then id), in the documented format, or
`(nothing present)`; a line is present only while its last now.tsv row ends after now, the inbox line exists and is open
(never booked, or booked as wait); `sb now <id> --until` extends, shortens and revives (append only), `--end` ends at once;
every misuse fails with exit 2 and writes nothing; settling a line with `sb inbox resolve` (drop, note) ends its presence,
`--wait` does not; `sb inbox` marks present lines and `sb stats` counts them only when there are some.
"""
import pytest
from now_helpers import (at, cap, init_vault, iso, listing, make_vault, now_rows, present_ids, put, put_done, put_now, read_bytes,  # noqa: F401
                         refused, rows, sb, sbp, watch)


def world(tmp_path):
    """An empty vault with four present lines of different deadlines (b and c share one)."""
    v = init_vault(tmp_path)
    put(v, "aaaaaa", project="heat", text="line a", source="runs/a")
    put(v, "bbbbbb", text="line b")
    put(v, "cccccc", project="heat", text="line c", source="runs/c")
    put(v, "dddddd", text="line d")
    put_now(v, "aaaaaa", "2026-12-06T08:00")
    put_now(v, "bbbbbb", "2026-12-05T12:00")
    put_now(v, "cccccc", "2026-12-05T12:00")
    put_now(v, "dddddd", "2026-12-05T11:59")
    return v


# ---- listing --------------------------------------------------------------------------------------------------------

def test_listing_format_and_order(tmp_path):
    v = world(tmp_path)
    code, out, err = sb(v, "now")
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "dddddd  until 2026-12-05 11:59  _unsorted  line d",
        "bbbbbb  until 2026-12-05 12:00  _unsorted  line b",
        "cccccc  until 2026-12-05 12:00  heat  line c  (runs/c)",
        "aaaaaa  until 2026-12-06 08:00  heat  line a  (runs/a)"]


@pytest.mark.parametrize("setup", ["no-inbox-file", "plain-lines-only", "only-expired", "only-orphans"])
def test_listing_without_present_lines(tmp_path, setup):
    v = init_vault(tmp_path)
    if setup == "plain-lines-only":
        put(v, "aaaaaa"), put(v, "bbbbbb")
    if setup == "only-expired":
        put(v, "aaaaaa"), put_now(v, "aaaaaa", "2026-12-03T12:00")
    if setup == "only-orphans":
        put_now(v, "aaaaaa", "2026-12-09T12:00")
    assert sb(v, "now") == (0, "(nothing present)\n", "")


def test_listing_sorts_by_deadline_across_days_months_and_years_then_by_id(tmp_path, at):
    at("2026-12-04T12:00")
    v = init_vault(tmp_path)
    spec = [("a1", "2027-01-02T00:00"), ("b2", "2026-12-31T23:59"), ("c3", "2026-12-05T00:00"), ("d4", "2026-12-04T12:01"),
            ("e5", "2026-12-31T23:59"), ("f6", "2027-01-02T00:00"), ("g7", "2026-12-20T10:00"), ("h8", "2026-12-05T00:00"),
            ("0a", "2026-12-31T23:59")]
    for i, u in spec:
        put(v, i + "xxxx", text=f"text {i}")
        put_now(v, i + "xxxx", u)
    want = [i + "xxxx" for i, u in sorted(spec, key=lambda x: (x[1], x[0] + "xxxx"))]
    assert present_ids(v) == want


def test_listing_shows_one_line_per_id_whatever_the_number_of_rows(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", text="only once")
    for u in ("2026-12-05T12:00", "2026-12-06T12:00", "2026-12-07T12:00", "2026-12-08T12:00", "2026-12-09T12:00"):
        put_now(v, "aaaaaa", u)
    assert listing(v) == ["aaaaaa  until 2026-12-09 12:00  _unsorted  only once"]


def test_listing_writes_nothing(tmp_path):
    v = world(tmp_path)
    before, files = watch(v), {p.name for p in (v / ".sb").iterdir()}
    sb(v, "now")
    sb(v, "now")
    assert watch(v) == before and {p.name for p in (v / ".sb").iterdir()} <= files | {"lock"}


def test_listing_has_no_vault_error_like_the_other_commands(tmp_path):
    code, out, err = sb(tmp_path / "nowhere", "now")
    assert code == 2 and out == "" and err.startswith("sb: error:")


# ---- what makes a line present ---------------------------------------------------------------------------------------

CASES = {  # name: (build the target 'tttttt', is it present at 2026-12-04T12:00)
    "open-and-future": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-05T12:00")), True),
    "one-minute-left": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-04T12:01")), True),
    "ends-now": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-04T12:00")), False),
    "ended-a-minute-ago": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-04T11:59")), False),
    "ended-yesterday": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-03T23:59")), False),
    "no-inbox-line": (lambda v: put_now(v, "tttttt", "2026-12-09T12:00"), False),
    "no-now-row": (lambda v: put(v, "tttttt"), False),
    "dropped": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-09T12:00"), put_done(v, "tttttt", "dropped")), False),
    "promoted": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-09T12:00"), put_done(v, "tttttt", "note:scheme-choice")), False),
    "expired-by-a-sleep": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-09T12:00"), put_done(v, "tttttt", "expired")), False),
    "waiting": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-09T12:00"), put_done(v, "tttttt", "wait")), True),
    "waited-then-dropped": (lambda v: (put(v, "tttttt"), put_now(v, "tttttt", "2026-12-09T12:00"), put_done(v, "tttttt", "wait"),
                                       put_done(v, "tttttt", "dropped")), False),
    "inbox-text-cut-off": (lambda v: (put(v, "tttttt", text=""), put_now(v, "tttttt", "2026-12-09T12:00")), False),
    "very-old-line": (lambda v: (put(v, "tttttt", day="2026-09-01"), put_now(v, "tttttt", "2026-12-09T12:00")), True),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_line_is_present_exactly_when_open_and_before_its_deadline(tmp_path, name):
    build, present = CASES[name]
    v = init_vault(tmp_path)
    put(v, "cccccc", text="control")
    put_now(v, "cccccc", "2026-12-05T12:00")
    build(v)
    assert sorted(present_ids(v)) == (["cccccc", "tttttt"] if present else ["cccccc"])


SEQUENCES = [  # untils in the order of the rows, the clock, the until shown (None: not present)
    (["2026-12-10T12:00"], "2026-12-04T12:00", "2026-12-10 12:00"),
    (["2026-12-10T12:00", "2026-12-05T12:00"], "2026-12-04T12:00", "2026-12-05 12:00"),  # the last row wins although it is earlier
    (["2026-12-10T12:00", "2026-12-05T12:00"], "2026-12-06T12:00", None),  # shortened: over although the first row would still run
    (["2026-12-05T12:00", "2026-12-10T12:00"], "2026-12-06T12:00", "2026-12-10 12:00"),  # extended after the first deadline passed
    (["2026-12-10T12:00", "2026-12-04T12:00"], "2026-12-04T12:00", None),  # ended
    (["2026-12-04T12:00", "2026-12-10T12:00"], "2026-12-04T12:00", "2026-12-10 12:00"),  # revived after an end
    (["2026-12-05T12:00", "2026-12-04T10:00", "2026-12-07T12:00"], "2026-12-04T12:00", "2026-12-07 12:00"),
    (["2026-12-07T12:00", "2026-12-06T12:00", "2026-12-05T12:00"], "2026-12-04T12:00", "2026-12-05 12:00"),
    (["2026-12-07T12:00"] * 3, "2026-12-07T11:59", "2026-12-07 12:00"),
    (["2026-12-07T12:00"] * 3, "2026-12-07T12:00", None),
]


@pytest.mark.parametrize("untils,clock,shown", SEQUENCES)
def test_the_last_row_of_an_id_decides(tmp_path, at, untils, clock, shown):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", text="a line")
    for u in untils:
        put_now(v, "aaaaaa", u)
    at(clock)
    assert listing(v) == ([f"aaaaaa  until {shown}  _unsorted  a line"] if shown else [])


def test_the_listing_follows_the_clock_minute_by_minute(tmp_path, at):
    v = init_vault(tmp_path)
    put(v, "aaaaaa"), put_now(v, "aaaaaa", "2026-12-04T12:30")
    for clock, present in (("2026-12-04T12:29", True), ("2026-12-04T12:30", False), ("2026-12-04T12:31", False), ("2026-12-04T12:00", True),
                           ("2026-12-04", True), ("2026-12-05", False)):
        at(clock)
        assert (present_ids(v) == ["aaaaaa"]) is present, clock


def test_a_date_only_clock_is_noon(tmp_path, at):
    v = init_vault(tmp_path)
    put(v, "aaaaaa"), put(v, "bbbbbb")
    put_now(v, "aaaaaa", "2026-12-04T12:00"), put_now(v, "bbbbbb", "2026-12-04T12:01")
    at("2026-12-04")
    assert present_ids(v) == ["bbbbbb"]


# ---- extend, shorten, revive ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg,shown", [
    ("2026-12-08", "2026-12-08 23:59"),
    ("2026-12-08 08:30", "2026-12-08 08:30"),
    ("2026-12-08T08:30", "2026-12-08 08:30"),
    ("2027-01-03T15:20", "2027-01-03 15:20"),  # exactly 30 days from the clock of the extension
    ("2026-12-04T15:21", "2026-12-04 15:21"),  # shortened to a minute from now
    ("2026-12-05 12:00", "2026-12-05 12:00"),  # unchanged
    ("2026-12-04", "2026-12-04 23:59"),  # shortened to the end of today
])
def test_until_sets_a_new_deadline_and_appends_a_row(tmp_path, at, arg, shown):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    old = read_bytes(v, "now.tsv")
    at("2026-12-04T15:20")
    code, out, err = sb(v, "now", i, "--until", arg)
    assert (code, out, err) == (0, f"{i}: present until {shown}\n", "")
    assert read_bytes(v, "now.tsv").startswith(old) and len(now_rows(v)) == 2  # appended, nothing rewritten
    assert now_rows(v)[-1] == [i, iso(shown), "2026-12-04T15:20"]
    assert listing(v) == [f"{i}  until {shown}  _unsorted  gamma is busy"]


def test_extending_twice_keeps_one_listing_line_and_every_row(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    for d in ("2026-12-06", "2026-12-09", "2026-12-07"):
        assert sb(v, "now", i, "--until", d)[0] == 0
    assert len(now_rows(v)) == 4 and listing(v) == [f"{i}  until 2026-12-07 23:59  _unsorted  gamma is busy"]


def test_an_expired_open_line_can_be_made_present_again(tmp_path, at):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    at("2026-12-06T09:00")
    assert listing(v) == []
    assert sb(v, "now", i, "--until", "2026-12-07")[1] == f"{i}: present until 2026-12-07 23:59\n"
    assert present_ids(v) == [i]


def test_a_line_that_never_was_present_can_be_made_present(tmp_path):
    v = init_vault(tmp_path)
    i, until = cap(v, "an ordinary remark")
    assert until is None and listing(v) == []
    assert sb(v, "now", i, "--until", "2026-12-05 18:00")[1] == f"{i}: present until 2026-12-05 18:00\n"
    assert listing(v) == [f"{i}  until 2026-12-05 18:00  _unsorted  an ordinary remark"]


def test_a_waiting_line_can_be_made_present(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa"), put_done(v, "aaaaaa", "wait")
    assert sb(v, "now", "aaaaaa", "--until", "2026-12-06")[0] == 0 and present_ids(v) == ["aaaaaa"]


def test_a_very_old_open_line_can_be_made_present(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", day="2026-09-01", text="an old instruction")
    assert sb(v, "now", "aaaaaa", "--until", "2026-12-10")[0] == 0 and present_ids(v) == ["aaaaaa"]


# ---- end -------------------------------------------------------------------------------------------------------------

def test_end_ends_the_presence_at_once_and_appends_the_moment(tmp_path, at):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    old = read_bytes(v, "now.tsv")
    at("2026-12-04T15:30")
    code, out, err = sb(v, "now", i, "--end")
    assert (code, out, err) == (0, f"{i}: no longer present\n", "")
    assert read_bytes(v, "now.tsv").startswith(old)
    assert now_rows(v)[-1] == [i, "2026-12-04T15:30", "2026-12-04T15:30"]
    assert listing(v) == []


def test_ending_twice_fails_the_second_time(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    assert sb(v, "now", i, "--end")[0] == 0
    assert "is not present" in refused(v, "now", i, "--end")


def test_end_of_one_line_leaves_the_others(tmp_path):
    v = world(tmp_path)
    assert sb(v, "now", "bbbbbb", "--end")[0] == 0
    assert present_ids(v) == ["dddddd", "cccccc", "aaaaaa"]


def test_end_of_a_line_that_is_not_present_says_so(tmp_path, at):
    v = init_vault(tmp_path)
    put(v, "plain1", text="never present")
    put(v, "gone01", text="expired presence"), put_now(v, "gone01", "2026-12-04T11:00")
    put_now(v, "orphan", "2026-12-09T12:00")
    for i in ("plain1", "gone01"):
        assert "is not present" in refused(v, "now", i, "--end"), i
    refused(v, "now", "orphan", "--end")  # no inbox line at all: an error, whatever its words


def test_end_of_an_unknown_or_settled_line_fails(tmp_path):
    v = init_vault(tmp_path)
    put(v, "dropped", text="d"), put_now(v, "dropped", "2026-12-09T12:00"), put_done(v, "dropped", "dropped")
    put(v, "noted1", text="n"), put_now(v, "noted1", "2026-12-09T12:00"), put_done(v, "noted1", "note:scheme-choice")
    put(v, "expire", text="e"), put_now(v, "expire", "2026-12-09T12:00"), put_done(v, "expire", "expired")
    for i in ("zzzzzz", "dropped", "noted1", "expire"):
        refused(v, "now", i, "--end", prefix=False)


# ---- misuse ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arg", ["Freitag", "2026-13-01", "2026-12-05 25:00", "", "tomorrow", "2026-12-04T12:00", "2026-12-04T11:00",
                                 "2026-12-01", "2027-01-03T12:01", "2027-01-03", "2028-01-01", "2026-02-30"])
def test_until_with_a_bad_time_fails_and_changes_nothing(tmp_path, arg):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    refused(v, "now", i, "--until", arg)
    assert listing(v) == [f"{i}  until 2026-12-05 12:00  _unsorted  gamma is busy"]


def test_the_long_wait_error_names_the_rule(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    err = refused(v, "now", i, "--until", "2027-06-01")
    assert "CLAUDE.md" in err and "memory" in err.lower()


def test_until_for_an_unknown_id_fails(tmp_path):
    v = world(tmp_path)
    refused(v, "now", "zzzzzz", "--until", "2026-12-06")
    refused(v, "now", "aaaaa", "--until", "2026-12-06")  # a prefix is no id


@pytest.mark.parametrize("outcome", ["dropped", "note:scheme-choice", "expired"])
def test_until_for_a_settled_line_fails(tmp_path, outcome):
    v = init_vault(tmp_path)
    put(v, "aaaaaa"), put_done(v, "aaaaaa", outcome)
    refused(v, "now", "aaaaaa", "--until", "2026-12-06")
    assert listing(v) == []


def test_until_for_a_line_settled_while_present_fails(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    assert sb(v, "inbox", "resolve", i, "--drop")[0] == 0
    refused(v, "now", i, "--until", "2026-12-06")
    refused(v, "now", i, "--end", prefix=False)
    assert listing(v) == []


def test_until_for_an_id_that_only_has_a_now_row_fails(tmp_path):
    v = init_vault(tmp_path)
    put_now(v, "orphan", "2026-12-09T12:00")
    refused(v, "now", "orphan", "--until", "2026-12-06")


def test_until_and_end_together_fail(tmp_path):
    v = world(tmp_path)
    before = watch(v)
    code, out, _ = sbp(v, "now", "aaaaaa", "--until", "2026-12-06", "--end")
    assert code == 2 and out == "" and watch(v) == before


def test_an_id_without_until_or_end_fails(tmp_path):
    v = world(tmp_path)
    before = watch(v)
    code, out, _ = sbp(v, "now", "aaaaaa")
    assert code == 2 and out == "" and watch(v) == before


@pytest.mark.parametrize("args", [("--end",), ("--until", "2026-12-06")])
def test_an_option_without_an_id_fails(tmp_path, args):
    v = world(tmp_path)
    before = watch(v)
    code, out, _ = sbp(v, "now", *args)
    assert code == 2 and out == "" and watch(v) == before


# ---- sb inbox resolve ------------------------------------------------------------------------------------------------

def test_dropping_a_present_line_ends_its_presence(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    j, _ = cap(v, "another present line", "--now")
    now_before = read_bytes(v, "now.tsv")
    assert sb(v, "inbox", "resolve", i, "--drop")[1] == f"{i}: dropped\n"
    assert present_ids(v) == [j] and read_bytes(v, "now.tsv") == now_before  # resolve does not touch now.tsv


def test_promoting_a_present_line_ends_its_presence(tmp_path):
    v = make_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    assert sb(v, "inbox", "resolve", i, "--note", "scheme-choice", "--anyway")[0] == 0
    assert listing(v) == []


def test_waiting_does_not_end_the_presence(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    assert sb(v, "inbox", "resolve", i, "--wait")[0] == 0
    assert listing(v) == [f"{i}  until 2026-12-05 12:00  _unsorted  gamma is busy"]


def test_a_line_waited_while_present_is_ordinary_afterwards(tmp_path, at):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    sb(v, "inbox", "resolve", i, "--wait")
    at("2026-12-05T12:00")
    assert listing(v) == [] and i in sb(v, "inbox")[1] and "[present" not in sb(v, "inbox")[1]


def test_settling_one_present_line_leaves_the_other_untouched(tmp_path):
    v = world(tmp_path)
    assert sb(v, "inbox", "resolve", "bbbbbb", "--drop")[0] == 0
    assert present_ids(v) == ["dddddd", "cccccc", "aaaaaa"]


def test_a_settled_present_line_cannot_be_settled_again_but_stays_findable(tmp_path):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy foam", "--now")
    sb(v, "inbox", "resolve", i, "--drop")
    code, _, err = sb(v, "inbox", "resolve", i, "--drop")
    assert code == 2 and "already settled" in err


# ---- sb inbox --------------------------------------------------------------------------------------------------------

def test_inbox_marks_present_lines_at_the_end(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", day="2026-11-29", project="heat", text="young line", source="src/x.py")
    put(v, "bbbbbb", day="2026-12-04", text="no source")
    put(v, "cccccc", day="2026-12-04", text="ordinary")
    put_now(v, "aaaaaa", "2026-12-05T12:00"), put_now(v, "bbbbbb", "2026-12-07T08:05")
    assert sb(v, "inbox")[1].splitlines() == [
        "aaaaaa  5d  heat  young line  (src/x.py)  [present until 2026-12-05 12:00]",
        "bbbbbb  0d  _unsorted  no source  [present until 2026-12-07 08:05]",
        "cccccc  0d  _unsorted  ordinary"]


def test_inbox_of_a_vault_without_present_lines_is_as_before(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", day="2026-11-29", project="heat", text="young line", source="src/x.py")
    assert sb(v, "inbox")[1] == "aaaaaa  5d  heat  young line  (src/x.py)\n"
    assert sb(v, "inbox", "-p", "nowhere")[1].strip() == "(no open inbox lines)"


@pytest.mark.parametrize("how", ["expired", "ended", "dropped", "clock-later"])
def test_inbox_drops_the_mark_when_the_presence_is_over(tmp_path, at, how):
    v = init_vault(tmp_path)
    i, _ = cap(v, "gamma is busy", "--now")
    if how == "expired":
        at("2026-12-05T12:00")
    elif how == "ended":
        sb(v, "now", i, "--end")
    elif how == "dropped":
        sb(v, "inbox", "resolve", i, "--drop")
    else:
        at("2026-12-06T12:00")
    out = sb(v, "inbox")[1]
    assert "[present" not in out
    assert (i in out) is (how != "dropped")


def test_inbox_shows_the_new_deadline_after_an_extension_and_for_an_old_line(tmp_path):
    v = init_vault(tmp_path)
    put(v, "aaaaaa", day="2026-10-20", text="an old instruction")
    sb(v, "now", "aaaaaa", "--until", "2026-12-10 06:00")
    assert sb(v, "inbox")[1].splitlines() == ["aaaaaa  45d  _unsorted  an old instruction  [present until 2026-12-10 06:00]"]


def test_inbox_project_filter_keeps_the_mark(tmp_path):
    v = world(tmp_path)
    out = sb(v, "inbox", "-p", "heat")[1].splitlines()
    assert out == ["aaaaaa  0d  heat  line a  (runs/a)  [present until 2026-12-06 08:00]",
                   "cccccc  0d  heat  line c  (runs/c)  [present until 2026-12-05 12:00]"]


# ---- sb stats --------------------------------------------------------------------------------------------------------

def present_line(v):
    return [ln for ln in sb(v, "stats")[1].splitlines() if ln.startswith("present:")]


def test_stats_has_no_present_line_without_present_lines(tmp_path):
    v = init_vault(tmp_path)
    assert present_line(v) == []
    put(v, "aaaaaa"), put_now(v, "aaaaaa", "2026-12-03T12:00")
    assert present_line(v) == []


@pytest.mark.parametrize("n", [1, 2, 7])
def test_stats_counts_the_present_lines(tmp_path, n):
    v = init_vault(tmp_path)
    for k in range(n):
        cap(v, f"present line {k}", "--now")
    cap(v, "an ordinary line")
    assert present_line(v) == [f"present: {n} (sb now)"]


def test_stats_count_follows_end_expiry_and_resolve(tmp_path, at):
    v = world(tmp_path)
    assert present_line(v) == ["present: 4 (sb now)"]
    sb(v, "now", "aaaaaa", "--end")
    assert present_line(v) == ["present: 3 (sb now)"]
    sb(v, "inbox", "resolve", "bbbbbb", "--drop")
    assert present_line(v) == ["present: 2 (sb now)"]
    at("2026-12-05T11:59")
    assert present_line(v) == ["present: 1 (sb now)"]  # only cccccc runs to 12:00
    at("2026-12-05T12:00")
    assert present_line(v) == []


def test_stats_on_the_demo_vault_stays_as_before_without_present_lines(tmp_path):
    v = make_vault(tmp_path)
    out = sb(v, "stats")[1]
    assert "present:" not in out and "inbox: 3 open" in out


def test_stats_still_counts_present_lines_among_the_open_ones(tmp_path):
    v = init_vault(tmp_path)
    cap(v, "present line", "--now")
    cap(v, "ordinary line")
    assert "inbox: 2 open" in sb(v, "stats")[1]
