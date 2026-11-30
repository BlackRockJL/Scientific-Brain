"""Forgetting over months: vetoes that hold nothing for ever, a pause over the stability of the notes, an import with the
history of its use, condense beside a wave, inbox lines that nobody took.

The goals are the user's, with fixed limits (never sb's own numbers):
- Z8: a veto is a bet that the note is still needed. A sleeper who vetoes everything (a reason naming each note) does not
  keep a note that nobody uses for longer than a year: it is archived within 365 days, and listed at most twice without
  use between; notes in use are never offered;
- Z5, Z8: a wave of forgetting candidates (a pause of four months, an import with the history of its use) makes no sleep
  due: in the days after it the sleeps come as often as without the wave (at most 1.25 times), and in every plan inbox,
  verify and forgetting keep a place (Z3), new notes are checked in time (Z2);
- Z3: condense keeps a place in every plan beside forgetting: every planted near-duplicate pair is listed;
- Z2, Z7: an inbox line is never lost because the sleeper went past it: no line expires that the sleeper did not decide.
Lives run once at the same time in forked processes (`sim.in_parallel`); the tests read their records.
"""
import random
import re
from datetime import date, datetime, timedelta

import pytest
import sim
from helpers import write_log
from sim import Sleeper, sleeps
from test_alltag import deadline_kept, table

from scientific_brain import inbox, usage
from scientific_brain.vault import Vault

COST = {"derivation": 5, "source": 5}
QUIET = dict(captures=3, news=1, edits=1, recalls=2)  # a quiet week: so few items that a sleep comes every few days, not at every session
SESS = ["09:00", "14:00", "19:00", "22:00"]
RATIO = 1.25
YEAR = 365


# ---- a year of vetoes ----------------------------------------------------------------------------------------------

N_UNUSED, N_USED, CYCLE = 20, 4, 14  # notes nobody uses, notes in use, days between two sleeps


def veto_year(root):
    """Weekly-ish sleeps for 400 days on 24 notes, 20 of them unused for 100 to 130 days at the start; the sleeper vetoes every
    candidate (a reason with the title words of the note) and archives a note where sb refuses the veto. The 4 notes in use are
    shown at every sleep. Returns the days each note was listed, the day it was archived, who is unused."""
    with pytest.MonkeyPatch.context() as mp:
        day0, rng = date(2026, 11, 1), random.Random(7)
        mp.setenv("SB_TODAY", f"{day0}T10:00")
        root, vocab, slugs = sim.init_vault(root), sim.Vocab(rng), []
        for i in range(N_UNUSED + N_USED):
            t, c, g = (" ".join(vocab.pick(rng, k)) for k in (4, 3, 12))
            slugs.append(f"n-{i:02d}")
            sim.write_note(root, slugs[-1], "heat", "finding", f"{t} zq{i}", c, g, (day0 - timedelta(days=rng.randint(100, 130))).isoformat())
        unused, used = slugs[:N_UNUSED], slugs[N_UNUSED:]
        sim.run(root, "sleep", "baseline")
        listed, archived_on = {s: [] for s in slugs}, {}
        for k in range(0, YEAR + 35, CYCLE):
            mp.setenv("SB_TODAY", f"{day0 + timedelta(days=k)}T10:00")
            for s in used:
                sim.run(root, "show", s)
            sim.run(root, "sleep", "begin")
            plan = sim.run(root, "sleep", "plan")
            for s in (m[1] for ln in sim.sections(plan)[3] if (m := re.match(r"^- (\S+) \[", ln))):
                listed[s].append(k)
                code, _, _ = sim.sb(root, "sleep", "veto", s, f"{' '.join(sim.title_words(root, s))} is needed for the next measurement")
                if code != 0:  # a veto sb refuses: the sleeper archives the note
                    sim.run(root, "archive", s, "--why", "faded")
                    archived_on[s] = k
            sim.run(root, "sleep", "done", f"veto sleep of day {k}")
        return dict(listed=listed, archived_on=archived_on, unused=unused, used=used, archived=sorted(sim.archived(root)))


# ---- an import in a weak week (E2 N2, FB 7) -----------------------------------------------------------------------------

def import_fade_end(root, rows):
    """Days until the last of 150 never used notes fades, after a plain `sleep baseline` on top of the sleep log `rows`."""
    with pytest.MonkeyPatch.context() as mp:
        today = date(2026, 11, 8)
        mp.setenv("SB_TODAY", f"{today}T10:00")
        root, vocab, rng = sim.init_vault(root), sim.Vocab(random.Random(3)), random.Random(4)
        for i in range(150):
            t, c, g = (" ".join(vocab.pick(rng, k)) for k in (4, 3, 12))
            sim.write_note(root, f"n-{i:03d}", "heat", "finding", f"{t} zq{i}", c, g, (today - timedelta(days=rng.randint(200, 300))).isoformat())
        write_log(root, "sleep.tsv", *rows)
        sim.run(root, "sleep", "baseline")
        v = Vault(root)
        return max((usage.fade_day(x[4], x[5], today) - today).days for x in usage.scores(v, today))


def test_an_import_in_a_weak_week_fades_as_fast_as_after_a_strong_one(tmp_path):
    """The pace an import fades at follows what the sleeper has shown it can clear, not the plan size of the import day: after
    plans of 40 to 77 done in full, a weak week (two days that left most of 77 undone) shrinks the plan to 17; the 150 notes
    still fade within a quarter more days than after the strong weeks alone (old rule: the pace was the 17 of that week)."""
    def row(planned, left, ago):
        return [(datetime(2026, 11, 8, 12) - timedelta(days=ago)).isoformat(timespec="minutes"), 0, 0, 0, 0, 0, 0, "s", planned, left]
    strong = [row(40, 0, 40), row(50, 0, 35), row(62, 0, 30), row(77, 0, 24)]
    weak = strong + [row(77, 60, 3), row(77, 65, 2)]
    ref, mine = import_fade_end(tmp_path / "strong", strong), import_fade_end(tmp_path / "weak", weak)
    assert mine <= 1.25 * ref, f"the import fades out in {mine} days after a weak week, in {ref} after the strong weeks"


# ---- lives with a wave ------------------------------------------------------------------------------------------------

def history(life, n, days_ago):
    """n notes imported with the history of their use: all used on the same day, `days_ago` before the start."""
    for _ in range(n):
        slug = life.note(day=life.start - timedelta(days=days_ago + 5))
        life.fading.add(slug)
        Vault(life.root).append("usage.tsv", (life.start - timedelta(days=days_ago)).isoformat(), "work", "show", slug)


def pairs_of(n):
    return [(f"pair-{k:02d}a", f"pair-{k:02d}b") for k in range(n)]


def plant_pairs(life, n):
    """n near-duplicate pairs, all new at once (an import): same title and cue words, one unique tag each."""
    for k, (a, b) in enumerate(pairs_of(n)):
        t, c, g = (" ".join(life.vocab.pick(life.rng, m)) for m in (4, 3, 12))
        for slug, x in ((a, "a"), (b, "b")):
            sim.write_note(life.root, slug, "heat", "finding", f"{t} zq{k}{x}", c, g, (life.start - timedelta(days=1)).isoformat())


PAIRS = 15


def import_wave(life):
    """Two clusters of notes used 100 and 90 days before the start: 80 are forgetting candidates on day 0, 80 more from day 6.
    The vault accepts them (`sleep baseline`), then 15 near-duplicate pairs arrive unchecked."""
    history(life, 80, 100)
    history(life, 80, 90)
    sim.run(life.root, "sleep", "baseline")
    plant_pairs(life, PAIRS)


def calm_pairs(life):
    plant_pairs(life, PAIRS)


def pause_life(base):
    return sim.lived(base / "pause", [(18, QUIET, real(25)), ("pause", 120), (14, QUIET, real(25))], notes=60, sessions=SESS)


def real(cap=12):
    """A sleeper of `cap` units a sleep (the real median does 15 items; derivations and sources cost 5 units)."""
    return Sleeper("real", cap=cap, cost=COST)


def open_lines(life):
    return len(inbox.undecided(Vault(life.root), life.at().date()))


def build_all(factory):
    base = factory.mktemp("vergessen")
    own = dict(notes=15, sessions=SESS)
    return sim.in_parallel({
        "veto": lambda: veto_year(base / "veto"),
        "pause": lambda: pause_life(base),
        "wave": lambda: sim.lived(base / "wave", [(11, QUIET, real())], prep=import_wave, **own),
        "calm": lambda: sim.lived(base / "calm", [(11, QUIET, real())], prep=calm_pairs, **own),
        "inbox": lambda: sim.lived(base / "inbox", [(8, dict(captures=5, news=1, edits=0, recalls=0), Sleeper("never touches the inbox", skip=("inbox",)))],
                                   notes=30, inbox=8, inbox_age=(31, 32), fade=[2] * 8, sessions=SESS[:3], measure=dict(open=open_lines)),
    })


@pytest.fixture
def world(tmp_path_factory):
    return sim.shared_run(tmp_path_factory, "vergessen", lambda: build_all(tmp_path_factory))


# ---- the veto over a year -------------------------------------------------------------------------------------------

def test_a_note_nobody_uses_is_archived_within_a_year_whatever_the_sleeper_vetoes(world):
    """Z8: 20 notes unused for 100 days and more, a sleeper that vetoes each of them with a reason naming it: each is archived
    within 365 days (old case: a veto lengthened the rest by half, so a note was kept for 140, 350 and 665 days)."""
    w = world["veto"]
    late = {s: (w["archived_on"].get(s), w["listed"][s]) for s in w["unused"] if w["archived_on"].get(s, YEAR + 1) > YEAR}
    assert not late, f"{len(late)} of {N_UNUSED} unused notes are still there after {YEAR} days (day archived, days listed): {dict(list(late.items())[:6])}"


def test_a_note_nobody_uses_is_offered_at_most_three_times(world):
    """Z8: a veto holds a note for the full rest a review would give; offered again unused after that it goes (vetoed while
    the bet runs, listed at most three times)."""
    w = world["veto"]
    more = {s: w["listed"][s] for s in w["unused"] if len(w["listed"][s]) > 3}
    assert not more, f"{len(more)} notes were offered more than three times (days offered): {dict(list(more.items())[:6])}"


def test_notes_in_use_are_never_offered_for_forgetting_in_a_year(world):
    w = world["veto"]
    hit = {s: w["listed"][s] for s in w["used"] if w["listed"][s] or s in w["archived"]}
    assert not hit, f"notes in use were offered or archived: {hit}"


# ---- the pause over the stability of the notes ------------------------------------------------------------------------

BACK = 18 + 120  # the day index of the first day after the pause


def test_after_four_months_without_a_session_the_forgetting_wave_causes_no_extra_sleeps(world):
    """120 days without a session: every note has fallen below one half (a wave of candidates). In the 14 days back there are
    at most a quarter more sleeps than in the 14 days before the pause, and one (the sleep the pause itself makes due):
    forgetting is done in the sleeps that come anyway."""
    r = world["pause"]
    first = next(x for x in r.recs if (x["day"] - r.start).days >= BACK)
    assert first["before"]["forget"] >= 30, f"only {first['before']['forget']} candidates after the pause, the scenario is void\n{table(r)}"
    mine, ref = sleeps(r, BACK, BACK + 14), sleeps(r, 4, 18)
    assert mine <= RATIO * ref + 1, f"{mine} sleeps in the 14 days after the pause, {ref} in the 14 days before it (limit {RATIO * ref + 1:.1f})\n{table(r)}"


def test_after_the_pause_inbox_verify_and_forgetting_have_a_place_in_every_plan(world):
    """Z3: with 60 candidates waiting, every plan lists inbox lines and notes to check when they wait, and forgetting candidates."""
    r = world["pause"]
    for x in r.recs:
        if (x["day"] - r.start).days >= BACK and not x["abandoned"]:
            for part in ("inbox", "verify", "forget"):
                if x["before"][part] > 0:
                    assert x["listed"][part] >= 1, f"sleep {x['i']}: {x['before'][part]} {part} items wait, the plan lists none\n{table(r)}"


def test_after_the_pause_new_notes_are_checked_in_time_and_no_inbox_line_expires(world):
    """Z2: from the fifth day back on no note is unchecked for more than 14 days, and no inbox line expires undecided."""
    r = world["pause"]
    deadline_kept(r, BACK + 5)
    assert sum(x["expired"] for x in r.recs if not x["abandoned"]) == 0, f"inbox lines expired undecided\n{table(r)}"


# ---- an import with the history of its use -------------------------------------------------------------------------------

def test_a_forgetting_wave_from_an_import_with_history_makes_no_extra_sleeps(world):
    """160 imported notes with the history of their use fade in two clusters (80 on day 0, 80 on day 6). Compared with the same
    vault without them, the sleeps of days 1 to 10 are at most a quarter more."""
    wave, calm = world["wave"], world["calm"]
    assert wave.recs[0]["before"]["forget"] >= 60, f"{wave.recs[0]['before']['forget']} candidates on day 0, the scenario is void\n{table(wave)}"
    mine, ref = sleeps(wave, 1, 11), sleeps(calm, 1, 11)
    assert mine <= RATIO * ref, f"{mine} sleeps in days 1 to 10 with the wave, {ref} without it (limit {RATIO * ref:.1f})\n{table(wave)}"


def test_condense_keeps_a_place_in_every_plan_beside_the_wave(world):
    """Z3: while planted near-duplicate pairs have not been offered, every plan after the first one that offers a pair lists at
    least one, though 160 forgetting candidates wait; at the end of 11 days every pair has been offered."""
    r = world["wave"]
    todo, seen = {frozenset(p) for p in pairs_of(PAIRS)}, set()
    started = False
    for x in r.recs:
        if x["abandoned"]:
            continue
        if started and todo - seen:
            assert x["listed"]["condense"] >= 1, f"sleep {x['i']} lists no pair, {len(todo - seen)} planted pairs were never offered\n{table(r)}"
        seen |= {frozenset(p) for p in x["pairs"]}
        started = started or bool(todo & seen)
    assert todo <= seen, f"{len(todo - seen)} of {PAIRS} planted pairs were never offered in {len(r.recs)} sleeps\n{table(r)}"


def test_a_wave_alone_makes_no_sleep_due(tmp_path, monkeypatch):
    """Z5: 120 imported notes whose use lies 100 days back, nothing else waiting, a sleep done: at no session in the next six days
    does the hook announce a sleep (the weekly one comes after seven days)."""
    day0 = date(2026, 11, 1)
    monkeypatch.setenv("SB_TODAY", f"{day0}T08:00")
    root = sim.init_vault(tmp_path)
    v = Vault(root)
    for i in range(120):
        slug = f"imp-{i:03d}"
        sim.write_note(root, slug, "heat", "finding", f"imported note {i} wx{i}", f"cue{i} qz{i}", f"Gist of {i} wy{i}.", (day0 - timedelta(days=105)).isoformat())
        v.append("usage.tsv", (day0 - timedelta(days=100)).isoformat(), "work", "show", slug)
    sim.run(root, "sleep", "baseline")
    sim.run(root, "sleep", "begin")
    sim.run(root, "sleep", "done", "the first sleep after the import")
    out = sim.run(root, "stats")
    waiting = int(re.search(r"forget candidates: (\d+)", out)[1])
    assert waiting >= 100, f"{waiting} forgetting candidates, the scenario is void:\n{out}"
    for hours in (6, 24, 48, 72, 96, 120, 143):
        monkeypatch.setenv("SB_TODAY", (datetime(day0.year, day0.month, day0.day, 8) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M"))
        out = sim.run(root, "hook", "session-start")
        assert "sleep due" not in out, f"{hours} h after a sleep, with {waiting} forgetting candidates and nothing else waiting, the hook says: {out.strip()}"


# ---- an inbox line the sleeper goes past ---------------------------------------------------------------------------------

def test_a_sleeper_who_never_touches_the_inbox_loses_no_line(world):
    """8 lines are older than 30 days (due) and more come every day; the sleeper does verify and forgetting and leaves the inbox
    alone for 8 days. Every line is still there at the end: nothing expires that nobody decided (Z2, Z7)."""
    r = world["inbox"]
    total = 8 + sum(x["captures"] for x in r.loads.values())
    assert max(x["listed"]["due"] for x in r.recs) >= 1, f"no due line was ever listed, the scenario is void\n{table(r)}"
    assert r.extra["open"] == total, f"{r.extra['open']} of {total} inbox lines are open after 8 days, the others expired undecided ({sum(x['expired'] for x in r.recs if not x['abandoned'])} by the log)\n{table(r)}"
