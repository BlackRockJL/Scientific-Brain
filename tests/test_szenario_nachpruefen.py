"""The second check of old knowledge keeps up: goals of the user, over weeks of everyday life.

A check fades like the note it checked, and an import brings notes nobody ever checked. Both wait as `to check again`. The jam
of December 2026: a list of 8 with one note left open counted as too long for the sleeper, so the lists shrank from 17 to 8
while the plans had room, and every test was green, since none asked whether this stock shrinks. The sleeper here is the real
one: it leaves a note or two open for a reason, says it stopped with time left, meets notes whose source is gone and archives
questions that turn out answered.

Goals:
- N1: while old checks wait, they get fewer from week to week, whatever small rest a sleep leaves.
- N2: a plan with room lists the ten a sleep checks again (`sleep.RECHECKS`): no list shrinks because of a note or two left open.
- N3: a note nothing can check is parked and does not come back in every sleep.
- N4: a note archived while it was checked is work done, not work left.
- N5: notes never checked are reached although faded checks keep coming in.
- N6: a list that is really too long still gets shorter, and recovers once the sleeper gets through again.
- N7: notes a sleeper can neither check nor park do not hold the places of the others.
- N9: a sleep ends: what its first plan listed is its work; a later plan brings new notes, no further old ones.
- N8: a stock that does not shrink is seen: `sb stats` counts it, `sb review` warns.
"""
import re
from collections import Counter
from datetime import date, timedelta

import pytest
import sim
from helpers import init_vault, sb, vargs, write_log
from sim import Sleeper
from test_sleep_parts import ago, last_row, listed_hot, plan, row, world

from scientific_brain import sleep, usage
from scientific_brain.vault import Vault

DAY = dict(captures=5, news=1, edits=1, recalls=2)  # a usual day: a quarter of a plan is new work
WEEKS = 3
TEN = 10  # the decision of 2026-12-27, not sb's own constant: old notes a sleep checks again


@pytest.fixture
def no_limit(monkeypatch):
    """The length of the list is learned below the limit of ten as well; without the limit the learning shows over its whole range."""
    monkeypatch.setattr(sleep, "RECHECKS", 1000)


STOCK = 200  # half of it with faded checks, half never checked


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-08")  # `ago` of test_sleep_parts counts from this day; lives set the clock themselves


def old_stock(gone=0, spread=1):
    """prep of a life: every second note was checked 121 days ago or, with spread, up to that many days later, so checks
    keep fading; every gone-th note names a source that is no file any more."""
    def prep(life):
        for k, (_, path, _) in enumerate(life.pool):
            text = path.read_text(encoding="utf-8")
            if k % 2 == 0:
                day = life.start - timedelta(days=121 - (k // 2) % spread)
                text = text.replace("\nupdated:", f"\nverified: {day}\nupdated:", 1)
            if gone and k % gone == 0:
                text = re.sub(r"(?m)^sources: .*$", "sources: [a run of last year]", text)
            path.write_text(text, encoding="utf-8")
        sim.run(life.root, "sleep", "baseline", ok=(0, 2))
        Vault(life.root)  # the digest leaves `verified:` out; the changed sources are taken over as they are
        accept(life.root)
    return prep


def accept(root):
    """Take the notes as they stand for checked, as `sleep baseline` does after an import."""
    v = Vault(root)
    sleep.save_snapshot(v, {s: sleep.digest(n) for s, n in sleep.load(v).items()})


CASES = {  # name -> (sleeper, options of the stock)
    "leaves two, silent": (Sleeper("leaves two", leave_again=2), {}),
    "archives answered": (Sleeper("archives", answered=6, says="always_choice"), {}),
    "sources gone": (Sleeper("parks", try_park=True, says="always_choice"), dict(gone=8)),
    "checks keep fading": (Sleeper("leaves one", cap=24, leave_again=1, says="honest"), dict(spread=60)),
    "more faded than it can check": (Sleeper("small", cap=14), dict(spread=14)),  # a hundred faded checks, a few places a day
}
ROOM = ("leaves two, silent", "archives answered", "sources gone")  # sleepers without a cap: only the plan bounds them


def build(factory):
    base = factory.mktemp("nachpruefen")
    return sim.in_parallel({
        name: lambda k=k, sl=sl, opt=opt: sim.lived(base / f"v{k}", [(7 * WEEKS, DAY, sl)], prep=old_stock(**opt), notes=STOCK,
                                                    sessions=["09:00"], old_stock=True)
        for k, (name, (sl, opt)) in enumerate(CASES.items())})


@pytest.fixture
def lives(tmp_path_factory):
    return sim.shared_run(tmp_path_factory, "nachpruefen", lambda: build(tmp_path_factory))


def table(r) -> str:
    days = {d["date"]: d for d in r.days}
    return "\n".join(f"{x['day']} plan {x['touched']} of {x['T']}, to check again {len(x['again'])}: done {x['again_done']}, parked "
                     f"{len(x['again_parked'])}, refused {len(x['again_refused'])}, archived {len(x['again_archived'])}; waiting "
                     f"faded {days[x['day']]['faded']} never {days[x['day']]['never']}" for x in r.recs)


def waiting(d) -> int:
    return d["faded"] + d["never"]


# ---- N1: the stock shrinks -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", [*ROOM, "checks keep fading"])
def test_the_old_checks_that_wait_get_fewer_every_week(lives, name):
    """N1: the plans have room for them, so at the end of each week fewer wait than a week before, until none is left."""
    r = lives[name]
    ends = [waiting(r.days[7 * w - 1]) for w in range(1, WEEKS + 1)]
    for a, b in zip(ends, ends[1:]):
        assert b < a or b == 0 or b <= 3, f"waiting at the end of the weeks: {ends}\n{table(r)}"


@pytest.mark.parametrize("name", ROOM)
def test_the_stock_falls_by_nearly_ten_a_sleep(lives, name):
    """N1: each sleep lists ten, and at most two of them stay open: at least 7 a sleep come off the 200 (at this pace of work a
    sleep is due every second or third day)."""
    r = lives[name]
    assert len(r.recs) >= 2 * WEEKS, f"{len(r.recs)} sleeps, the scenario is void"
    assert waiting(r.days[-1]) <= max(STOCK - 7 * len(r.recs), 0), f"{waiting(r.days[-1])} of {STOCK} still wait\n{table(r)}"


# ---- N2: no list shrinks for a note or two --------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ROOM)
def test_a_plan_with_room_lists_ten_old_checks(lives, name):
    """N2: while more old checks wait than a plan holds, each plan lists ten, or as many as its other work leaves places for; never more."""
    r = lives[name]
    days = {d["date"]: d for d in r.days}
    for x in r.recs:
        assert len(x["again"]) <= TEN, f"{x['day']}\n{table(r)}"
        if waiting(days[x["day"]]) > x["T"]:
            room = x["T"] - (x["touched"] - len(x["again"]))
            assert len(x["again"]) >= min(TEN, room), f"{x['day']}: {room} places\n{table(r)}"


def again_row(n, size, done, word="choice"):
    """A row n days ago: 10 inbox lines settled, then `size` notes to check again of which `done` were verified."""
    r = row(stamp=f"{ago(n)}T09:00", total=(10 + size, size - done), inbox=(46, 10, 0), verify=(46, 0, 0), upkeep=(46, 0, 0),
            queues=(0, 0, 0), held=(0, 0, 0)) + [size, size - done]
    return r + ([word] if word else [])


REAL = [(8, 5), (7, 4), (7, 7), (7, 7), (8, 8), (10, 9), (9, 9), (12, 11), (8, 7), (12, 10), (12, 10), (11, 6)]  # listed, verified


@pytest.mark.parametrize("word,least", [("choice", 20), ("", 12)])
def test_the_real_log_of_december_2026_does_not_starve_the_old_checks(tmp_path, no_limit, word, least):
    """N2: twelve sleeps in a row whose word was `time left`; ever shorter lists came of it (8 at the end) in plans of 46.
    Without the word the last list (5 of 11 open) is a lesson: never less than the longest list it got through."""
    root = world(tmp_path, inbox=5, active=60, log=[again_row(len(REAL) - k, n, d, word) for k, (n, d) in enumerate(REAL)])
    assert len(listed_hot(plan(root))) >= least


@pytest.mark.parametrize("size,left", [(5, 1), (8, 1), (8, 2), (12, 2), (15, 2)])
@pytest.mark.parametrize("word", ["choice", ""])
def test_a_note_or_two_left_open_shortens_no_later_list(tmp_path, size, left, word):
    """N2: the same small rest a week long."""
    root = world(tmp_path, inbox=5, active=60, log=[again_row(n, size, size - left, word) for n in range(7, 0, -1)])
    assert len(listed_hot(plan(root))) == TEN


# ---- N3: what nothing can check ---------------------------------------------------------------------------------------------

def test_a_note_nothing_can_check_does_not_come_back_in_every_sleep(lives):
    """N3: once a sleep found that no source or neighbour can check a note, no sleep of these weeks lists it again."""
    r = lives["sources gone"]
    seen = Counter(s for x in r.recs for s in x["again_parked"] + x["again_refused"])
    assert len(seen) >= 10, f"hardly any such note was met, the scenario is void\n{table(r)}"
    assert max(seen.values()) == 1, f"{seen.most_common(3)}\n{table(r)}"


def without_source(tmp_path, n=3):
    root = world(tmp_path, active=n)
    for p in (root / "notes").rglob("a*.md"):
        p.write_text(re.sub(r"(?m)^sources: .*$", "sources: [a run of last year]", p.read_text(encoding="utf-8")), encoding="utf-8")
    accept(root)
    return root


def test_an_old_note_nothing_can_check_can_be_parked_and_is_no_work_left(tmp_path):
    root = without_source(tmp_path)
    sb(root, "sleep", "begin")
    a, b, c = listed_hot(plan(root))
    code, _, err = sb(root, "sleep", "unverifiable", a, "its source is gone and no neighbour states its numbers")
    assert code == 0, err
    assert a not in listed_hot(plan(root))
    assert sb(root, "sleep", "verified", b, *vargs(root, b))[0] == 0
    out = sb(root, "sleep", "done", "one parked, one checked, one open")[1]
    assert last_row(root)[8:10] == ["2", "1"] and last_row(root)[26:28] == ["2", "1"], last_row(root)
    assert "1 parked as unverifiable" in out


def test_an_old_note_with_a_source_file_is_checked_not_parked(tmp_path):
    root = world(tmp_path, active=2)
    (root / "src").mkdir(exist_ok=True)
    for p in (root / "notes").rglob("a*.md"):
        p.write_text(re.sub(r"(?m)^sources: .*$", "sources: [src/ftcs.py]", p.read_text(encoding="utf-8")), encoding="utf-8")
    accept(root)
    v = Vault(root)
    (root / "src" / "ftcs.py").write_text("".join(f"# {v.read(r).get('title')}\n" for r in v.scan("notes")), encoding="utf-8")
    sb(root, "sleep", "begin")
    s = listed_hot(plan(root))[0]
    code, _, err = sb(root, "sleep", "unverifiable", s, "no time")
    assert code == 2 and "has a source" in err


def test_a_parked_old_note_returns_after_its_rest(tmp_path, monkeypatch):
    """Parked is not forgotten: once the rest is over, it is listed again (in use, so it does not fade)."""
    root = without_source(tmp_path)
    sb(root, "sleep", "begin")
    s = listed_hot(plan(root))[0]
    assert sb(root, "sleep", "unverifiable", s, "its source is gone and no neighbour states its numbers")[0] == 0
    sb(root, "sleep", "done", "parked one")
    monkeypatch.setenv("SB_TODAY", "2026-12-28")
    sb(root, "show", s)
    assert s not in listed_hot(plan(root))
    monkeypatch.setenv("SB_TODAY", "2027-02-20")
    assert s in listed_hot(plan(root))


# ---- N4: archived while checked -----------------------------------------------------------------------------------------------

def test_a_note_archived_in_its_second_check_is_no_work_left(tmp_path):
    root = world(tmp_path, active=3)
    sb(root, "sleep", "begin")
    a, b, c = listed_hot(plan(root))
    assert sb(root, "sleep", "verified", a, b, *vargs(root, a, b))[0] == 0
    assert sb(root, "archive", c, "--why", "superseded", "--superseded-by", a)[0] == 0
    out = sb(root, "sleep", "done", "two checked, one answered question archived")[1]
    assert last_row(root)[8:10] == ["3", "0"] and last_row(root)[26:28] == ["3", "0"], last_row(root)
    assert "left undone" not in out


# ---- N5: notes never checked --------------------------------------------------------------------------------------------------

def test_notes_never_checked_are_reached_while_checks_keep_fading(lives):
    """N5: more checks have faded than this small sleeper works off in three weeks; the notes nobody ever checked still get
    fewer every week, as many as the faded ones, not only after the last faded check."""
    r = lives["more faded than it can check"]
    assert r.days[-1]["faded"] > 20, f"the faded checks ran out, the scenario is void\n{table(r)}"
    ends = [r.days[0]["never"]] + [r.days[7 * w - 1]["never"] for w in range(1, WEEKS + 1)]
    for a, b in zip(ends, ends[1:]):
        assert b < a, f"never checked, at the start and at the end of the weeks: {ends}\n{table(r)}"
    done = sum(x["again_done"] for x in r.recs)
    assert ends[0] - ends[-1] >= done / 3, f"{ends[0] - ends[-1]} of {done} old checks went to notes never checked\n{table(r)}"


# ---- N6: a list really too long ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("word", ["choice", "time", ""])
def test_a_list_of_ten_left_mostly_undone_gets_shorter(tmp_path, word):
    """N6: the ten are a limit, no promise: 2 of 10 on two days, and the next list is shorter."""
    root = world(tmp_path, inbox=5, active=60, log=[again_row(2, 10, 2, word), again_row(1, 10, 2, word)])
    assert 0 < len(listed_hot(plan(root))) < TEN


def test_a_list_left_mostly_undone_gets_shorter_and_recovers(tmp_path, no_limit):
    """N6: 6 of 30 on two days, whatever its word: the next list is shorter. A week of lists worked through: longer again."""
    for word in ("choice", "time", ""):
        bad = [again_row(12, 30, 6, word), again_row(11, 30, 6, word)]
        root = world(tmp_path, inbox=5, active=60, log=bad, name=f"bad{word}")
        short = len(listed_hot(plan(root)))
        assert short < 30, word
        good = []
        for n in range(10, 0, -1):  # each list as long as sb offers it, one note left open
            write_log(root, "sleep.tsv", *bad, *good)
            size = len(listed_hot(plan(root)))
            good.append(again_row(n, size, size - 1))
        write_log(root, "sleep.tsv", *bad, *good)
        assert len(listed_hot(plan(root))) > short, word


def test_a_sleeper_out_of_time_gets_a_shorter_list(tmp_path, no_limit):
    """N6: it says it ran out of time with 8 of 20 open, on two days: that is a lesson, unlike a rest it left by choice."""
    lens = {}
    for word in ("choice", "time"):
        root = world(tmp_path, inbox=5, active=60, log=[again_row(2, 20, 12, word), again_row(1, 20, 12, word)], name=word)
        lens[word] = len(listed_hot(plan(root)))
        assert usage.plan_size(Vault(root)) >= usage.B0 // 2
    assert lens["time"] < 20 <= lens["choice"], lens


# ---- N7: notes nothing settles ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("stuck", [2, 12])
def test_notes_nothing_settles_do_not_hold_up_the_others(tmp_path, monkeypatch, stuck):
    """Ten places a day for old checks; the `stuck` most active notes stay open in every sleep. The 40 others need four days,
    and are checked within twelve even where the stuck ones would fill every place."""
    root = world(tmp_path, active=40 + stuck)
    start = date(2026, 11, 8)
    write_log(root, "usage.tsv", *[("2026-11-07", "work", "show", f"a{i:02d}") for i in range(stuck)])
    held = {f"a{i:02d}" for i in range(stuck)}
    listed = []
    for d in range(12):
        monkeypatch.setenv("SB_TODAY", f"{start + timedelta(days=d)}T10:00")
        ids = [sb(root, "capture", "-p", "p", "-s", "notes.txt", f"line {d} {k} w{d}x{k}")[1].split()[0] for k in range(30)]
        sb(root, "sleep", "begin")
        text = plan(root)
        for i in ids:
            sb(root, "inbox", "resolve", i, "--drop")
        listed.append(listed_hot(text))
        if ok := [s for s in listed[-1] if s not in held]:
            assert sb(root, "sleep", "verified", *ok, *vargs(root, *ok))[0] == 0
        assert sb(root, "sleep", "done", "left what nothing settles", "--no-out-of-time")[0] == 0
    left = [s for s in sim.notes_dir(root) if s not in held and not Vault(root).read(sim.notes_dir(root)[s]).get("verified")]
    assert not left, f"{len(left)} of 40 not checked; stuck per plan {[len(held & set(x)) for x in listed]}, listed {[len(x) for x in listed]}"


def test_the_list_of_a_sleep_that_died_comes_back(tmp_path, monkeypatch):
    """Listed is not left: the session of the first sleep dies with nothing done, and ten more notes a day come up. The three most
    active notes are listed again in the next sleep, not after all the others."""
    root = world(tmp_path, active=60)
    write_log(root, "usage.tsv", *[("2026-11-07", "work", "show", f"a{i:02d}") for i in range(3)])
    sb(root, "sleep", "begin")
    assert {"a00", "a01", "a02"} <= set(listed_hot(plan(root)))
    monkeypatch.setenv("SB_TODAY", "2026-11-09T10:00")
    assert sb(root, "sleep", "begin", "--force")[0] == 0
    assert {"a00", "a01", "a02"} <= set(listed_hot(plan(root)))


def test_a_later_plan_of_the_same_sleep_lists_the_same_old_notes(tmp_path):
    """Stepping back counts from one sleep to the next: within a sleep the list stands."""
    root = world(tmp_path, active=60)
    sb(root, "sleep", "begin")
    first = listed_hot(plan(root))
    assert len(first) == TEN and listed_hot(plan(root)) == first


# ---- N9: a sleep ends -----------------------------------------------------------------------------------------------------------

def test_a_later_plan_brings_no_further_old_notes(tmp_path, no_limit):
    """The sleeper checks the whole list and plans again for a note it wrote (real case, 2026-12-22: 26 old notes checked, the next plan
    listed 30 more, the third 46): only the new note and what is left of the first list stand there, so the sleep comes to its end."""
    root = world(tmp_path, active=90)
    sb(root, "sleep", "begin")
    first = listed_hot(plan(root))
    assert len(first) == 40
    assert sb(root, "sleep", "verified", *first[:38], *vargs(root, *first[:38]))[0] == 0
    p = root / "notes" / "p" / "late.md"
    p.write_text((root / "notes" / "p" / f"{first[0]}.md").read_text(encoding="utf-8").replace("title: ", "title: late ")
                 .replace("cue: ", "cue: late "), encoding="utf-8")
    p.write_text(re.sub(r"(?m)^verified: .*\n", "", p.read_text(encoding="utf-8")), encoding="utf-8")
    text = plan(root)
    assert listed_hot(text) == first[38:] and "- late (new)" in text


def test_a_first_plan_filled_by_new_work_leaves_the_old_notes_to_the_next_sleep(tmp_path, monkeypatch, no_limit):
    root = world(tmp_path, inbox=60, active=30)
    sb(root, "sleep", "begin")
    text = plan(root)
    assert listed_hot(text) == []
    for i in range(60):
        sb(root, "inbox", "resolve", f"{i:06x}", "--drop")
    assert listed_hot(plan(root)) == []
    assert sb(root, "sleep", "done", "the inbox")[0] == 0
    monkeypatch.setenv("SB_TODAY", "2026-11-09T10:00")
    assert len(listed_hot(plan(root))) == 30


# ---- N8: the stock is seen ----------------------------------------------------------------------------------------------------

def old_notes(root, n, ago_days):
    for i in range(n):
        p = root / "notes" / "p" / f"a{i:02d}.md"
        day = date(2026, 11, 8) - timedelta(days=ago_days)
        p.write_text(p.read_text(encoding="utf-8").replace("\nupdated:", f"\nverified: {day}\nupdated:", 1), encoding="utf-8")


@pytest.mark.parametrize("done,warned", [(0, True), (5, False)])
def test_stats_counts_the_old_checks_and_review_warns_where_they_do_not_shrink(tmp_path, done, warned):
    """57 checks have run out, three notes were never checked: stats says so. A week of sleeps that settled none of them: a warning; five a
    day settled and none coming: no warning."""
    root = world(tmp_path, active=60, log=[again_row(n, 5, done) for n in range(6, 0, -1)])
    old_notes(root, 57, 200)
    out = sb(root, "stats")[1]
    assert f"old checks: 60 notes to check again (57 checked too long ago, 3 never checked), {6 * done} settled in the last 7 days" in out, out
    code, text, err = sb(root, "review")
    assert code == 0, err
    assert ("57 notes were checked too long ago and the stock does not shrink" in text) == warned, text[:1500]


def test_a_vault_without_old_checks_says_nothing_of_them(tmp_path):
    root = world(tmp_path, inbox=3, verify=2)
    assert "old checks" not in sb(root, "stats")[1] and "does not shrink" not in sb(root, "review")[1]


def test_init_vault_without_old_notes_lists_none(tmp_path):
    root = init_vault(tmp_path)
    assert listed_hot(plan(root)) == []
