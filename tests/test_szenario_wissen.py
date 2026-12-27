"""Knowledge is not lost or outdated in silence: goals of the user that no test asked for until December 2026.

Every simulated note named a source, every check succeeded, and a booking was only looked at as a booking. So the suite was green while
in a real vault lines were booked into notes that did not hold them, notes many others link to went on stating what newer
notes had replaced, and a single common word passed as a check.

Goals:
- W1: an inbox line booked into a note is known afterwards: the note holds it, or sb says that it does not.
- W2: a core note (many links to it) that newer notes may have overtaken is put before the sleeper beside them.
- W3: a check shows a comparison: a neighbour is quoted with a phrase, one word or a bare number is none; the quote is kept.
- W4: every listed note can be settled: what no quote of its source can show is parked, and comes back when the source changes.
- W5: a full note still meets new notes in the dream.
- W6: the answer an archived question points to does not fade with it.
- W7: the log of a sleep counts every note the sleep archived.
- W8: a command reads each log once, so old logs do not multiply its time.
"""
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest
from helpers import add_note, init_vault, sb, write_log
from test_sleep_parts import last_row, listed_hot, plan, world

from scientific_brain import sleep, usage
from scientific_brain.vault import Vault

TODAY = date(2026, 11, 8)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", f"{TODAY}T10:00")


def ok(root, *args):
    code, out, err = sb(root, *args)
    assert code == 0, f"sb {' '.join(args)}: {out}{err}"
    return out


def note(root, slug, day=TODAY - timedelta(days=1), verified=None, body="", sources="", **kw):
    extra = {"created": day, "updated": day, **({"verified": verified} if verified else {}), **({"sources": sources} if sources else {})}
    return add_note(root, slug, extra=extra, body=body, drop=() if sources else ("sources",), type=kw.pop("type", "concept"), **kw)


def accept(root):
    v = Vault(root)
    sleep.save_snapshot(v, {s: sleep.digest(n) for s, n in sleep.load(v).items()})


# ---- W1: booked lines --------------------------------------------------------------------------------------------------------

FACT = "Relaxation parameter omega 1.73 halves the 48 sweeps of the multigrid smoother on the fine mesh"


@pytest.fixture
def booked(tmp_path):
    root = init_vault(tmp_path)
    note(root, "copper", title="Copper conductivity falls with temperature", cue="metal properties",
         gist="Between 300 K and 600 K the conductivity drops by five percent.")
    accept(root)
    return root, ok(root, "capture", "-p", "heat", "-s", "notes.txt", FACT).split()[0]


def test_a_line_is_not_booked_into_a_note_that_does_not_say_it(booked):
    root, line = booked
    code, _, err = sb(root, "inbox", "resolve", line, "--note", "copper")
    assert code == 2 and "1.73" in err and "multigrid" in err, err
    assert line in ok(root, "inbox"), "the refused line must stay open"


@pytest.mark.parametrize("text", [
    FACT + ".",
    "The smoother of the multigrid method needs half the sweeps when the relaxation parameter omega is 1,73.",  # reworded, decimal comma
    "Mit omega = 1,73 halbieren sich die 48 Durchläufe."])  # another language: the numbers carry it
def test_a_line_is_booked_once_the_note_says_it_in_its_own_words(booked, text):
    root, line = booked
    path = root / "notes" / "heat" / "copper.md"
    path.write_text(path.read_text(encoding="utf-8") + f"\n{text}\n", encoding="utf-8")
    ok(root, "inbox", "resolve", line, "--note", "copper")
    assert line not in ok(root, "inbox")


def test_the_sleeper_can_insist(booked):
    root, line = booked
    ok(root, "inbox", "resolve", line, "--note", "copper", "--anyway")
    assert line not in ok(root, "inbox")


# ---- W2: core notes ----------------------------------------------------------------------------------------------------------

OLD = TODAY - timedelta(days=60)


def with_core(tmp_path, checked=OLD):
    """A rule ten notes link to, itself full of links, and a new note that replaces it without naming it."""
    root = init_vault(tmp_path)
    links = "\n## Links\n\n" + "".join(f"- [[user-{i}]] uses the rule\n" for i in range(8))
    note(root, "threshold-rule", OLD, checked, links, title="Threshold rule of the switching solver", cue="threshold margin solver",
         gist="The margin of the threshold is 0.01 and stays there.")
    for i in range(10):
        note(root, f"user-{i}", OLD, OLD, "\n## Links\n\n- [[threshold-rule]] the rule it uses\n", title=f"Case number{i} of material{i}",
             cue=f"case{i}", gist=f"Result{i} of sample{i}.")
    for i in range(12):  # other notes, so that words are neither everywhere nor unique
        note(root, f"other-{i}", OLD, OLD, title=f"Topic{i} on subject{i}", cue=f"thing{i}", gist=f"Fact{i} about object{i}.")
    accept(root)
    note(root, "new-threshold", title="The switching solver needs no threshold margin", cue="margin zero",
         gist="Since today the margin of the threshold is 0.00001 in the solver.")
    return root


def core_lines(text) -> dict:
    return {m[1]: m[2].split("; ") for m in re.finditer(r"^- (\S+) \(core, checked [^)]*\).* newer: (.*)$", text, re.M)}


def test_a_core_note_a_new_note_may_have_overtaken_is_shown_beside_it(tmp_path):
    root = with_core(tmp_path)
    assert core_lines(plan(root)) == {"threshold-rule": ["new-threshold"]}


def test_a_core_note_checked_against_the_new_one_rests(tmp_path, monkeypatch):
    root = with_core(tmp_path)
    ok(root, "sleep", "begin")
    text = plan(root)
    ok(root, "sleep", "verified", "threshold-rule", "--via", "new-threshold", "--quote", "margin of the threshold")
    assert "threshold-rule" in core_lines(text) and "threshold-rule" not in core_lines(plan(root))
    ok(root, "sleep", "done", "checked the rule")
    monkeypatch.setenv("SB_TODAY", f"{TODAY + timedelta(days=3)}T10:00")
    assert "threshold-rule" not in core_lines(plan(root))


def test_a_later_plan_shows_no_further_core_notes(tmp_path):
    root = with_core(tmp_path)
    (root / "notes" / "heat" / "new-threshold.md").rename(tmp_path / "new.md")
    ok(root, "sleep", "begin")
    assert core_lines(plan(root)) == {}
    (tmp_path / "new.md").rename(root / "notes" / "heat" / "new-threshold.md")  # the sleeper writes the note
    assert core_lines(plan(root)) == {}, "the next sleep shows it; this one must come to its end"


def test_core_notes_left_open_make_no_plan_unfinished(tmp_path):
    root = with_core(tmp_path)
    ok(root, "sleep", "begin")
    text = plan(root)
    assert core_lines(text)
    size = int(re.search(r"touched: (\d+)", text)[1])
    ok(root, "sleep", "done", "nothing done")
    assert last_row(root)[8] == str(size)


def test_core_notes_a_sleeper_leaves_make_room_for_the_others(tmp_path, monkeypatch):
    """Seven core notes, each with a newer note, five places, and a sleeper that reads none: each is shown within three sleeps."""
    root = init_vault(tmp_path)
    for c in range(7):
        links = "\n## Links\n\n" + "".join(f"- [[rule{c}-u{i}]] x\n" for i in range(8))
        note(root, f"rule{c}", OLD, OLD, links, title=f"Threshold{c}x rule{c}y switching{c}z", cue=f"cue{c}", gist=f"Margin{c}m is fixed{c}f.")
        for i in range(10):
            note(root, f"rule{c}-u{i}", OLD, OLD, f"\n## Links\n\n- [[rule{c}]] r\n", title=f"Case{c}n{i}", cue=f"case{c}c{i}", gist=f"Res{c}r{i}.")
    accept(root)
    for c in range(7):
        note(root, f"new{c}", title=f"Threshold{c}x switching{c}z now", cue=f"nc{c}", gist=f"Margin{c}m is not fixed{c}f.")
    seen = set()
    for d in range(3):
        monkeypatch.setenv("SB_TODAY", f"{TODAY + timedelta(days=d)}T10:00")
        ok(root, "sleep", "begin")
        seen |= set(core_lines(plan(root)))
        ok(root, "sleep", "done", "left the core notes")
    assert seen == {f"rule{c}" for c in range(7)}


def test_a_core_note_without_newer_neighbours_is_not_shown(tmp_path):
    root = with_core(tmp_path)
    (root / "notes" / "heat" / "new-threshold.md").unlink()
    assert core_lines(plan(root)) == {}
    recent = with_core(tmp_path / "b", checked=TODAY - timedelta(days=2))
    assert core_lines(plan(recent)) == {}  # checked two days ago


# ---- W3: what a check shows ----------------------------------------------------------------------------------------------------

def neighbours(tmp_path):
    root = init_vault(tmp_path)
    note(root, "mesh-a", title="Mesh width of the plate run", cue="mesh plate", gist="The plate run takes 128 cells and a mesh width of 0.25 mm.")
    note(root, "mesh-b", title="Mesh study of the plate", cue="mesh plate study", gist="A mesh width of 0.25 mm is fine enough; 128 cells suffice.")
    ok(root, "sleep", "begin")
    assert "mesh-b" in plan(root)
    return root


@pytest.mark.parametrize("quote", ["mesh", "plate", "128", "0.25", "the plate"])
def test_one_word_or_a_bare_number_is_no_check_against_a_neighbour(tmp_path, quote):
    root = neighbours(tmp_path)
    code, _, err = sb(root, "sleep", "verified", "mesh-a", "--via", "mesh-b", "--quote", quote)
    assert code == 2 and "phrase" in err, err


@pytest.mark.parametrize("quote", ["mesh width", "128 cells", "mesh width of 0,25 mm"])
def test_a_phrase_both_state_is_a_check_and_is_kept(tmp_path, quote):
    root = neighbours(tmp_path)
    ok(root, "sleep", "verified", "mesh-a", "--via", "mesh-b", "--quote", quote)
    assert (root / ".sb" / "verified.tsv").read_text(encoding="utf-8").rstrip("\n").split("\t")[4] == quote


def with_script(tmp_path, gist, script="dt = 0.25\nfor k in range(400):\n    u = step_explicit(u, dt)  # stable\n"):
    root = init_vault(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "run.py").write_text(script, encoding="utf-8")
    note(root, "schritt", title="Schrittweite des Laufs", cue="Zeitschritt gesucht", gist=gist, sources="[src/run.py]")
    ok(root, "sleep", "begin")
    plan(root)
    return root


@pytest.mark.parametrize("quote,fine", [("0,25", True), ("step_explicit", True), ("400", True), ("stable", False), ("range", False)])
def test_a_file_is_quoted_with_a_number_a_name_or_a_phrase(tmp_path, quote, fine):
    root = with_script(tmp_path, "Der Lauf ist stable mit 0,25 als Schritt, step_explicit und range läuft 400 mal.")
    code, _, err = sb(root, "sleep", "verified", "schritt", "--via", "src/run.py", "--quote", quote)
    assert (code == 0) == fine, err


TEX = "Der Sprung ist $\\alpha = 1{,}713$ bei $\\approx1750$ Schritten und $-0{,}00922$ Fehler; Länge 2000 nm, Klasse HeatEquationMaterial, seit 2026."


@pytest.mark.parametrize("quote,fine", [("1,713", True), ("1.713", True), ("1750", True), ("-0,00922", True), ("0.00922", True), ("2000", True),
                                        ("HeatEquationMaterial", True), ("2026", False), ("Klasse", False)])
def test_numbers_and_names_are_found_as_notes_write_them(tmp_path, quote, fine):
    """What a real sleeper quoted and sb refused: a decimal comma in TeX braces, a number behind a macro, a minus in front, a length
    that looks like a year, a class name."""
    root = with_script(tmp_path, TEX, "alpha=1.713; n = 1750; err = -0.00922; L = 2000\nclass HeatEquationMaterial: pass  # Klasse 2026\n")
    code, _, err = sb(root, "sleep", "verified", "schritt", "--via", "src/run.py", "--quote", quote)
    assert (code == 0) == fine, err


# ---- W4: no dead end ------------------------------------------------------------------------------------------------------------

def test_a_note_its_source_shows_nothing_of_is_parked_and_returns_with_a_new_source(tmp_path, monkeypatch):
    root = with_script(tmp_path, "Der Lauf rechnet explizit mit fester Schrittweite.")
    code, _, err = sb(root, "sleep", "verified", "schritt", "--via", "src/run.py", "--quote", "fester Schrittweite")
    assert code == 2 and "unverifiable" in err
    ok(root, "sleep", "unverifiable", "schritt", "the script says it in code only")
    ok(root, "sleep", "done", "parked one")
    monkeypatch.setenv("SB_TODAY", f"{TODAY + timedelta(days=1)}T10:00")
    assert "- schritt (" not in plan(root)
    (root / "src" / "run.py").write_text("# Der Lauf rechnet explizit mit fester Schrittweite\ndt = 0.25\n", encoding="utf-8")
    assert "- schritt (new)" in plan(root)


def test_a_parked_note_stays_parked_while_its_source_changes_without_saying_more(tmp_path, monkeypatch):
    """A state file written every day brings the note back only once it says something of it."""
    root = with_script(tmp_path, "Der Lauf rechnet explizit mit fester Schrittweite.")
    ok(root, "sleep", "unverifiable", "schritt", "the script says it in code only")
    ok(root, "sleep", "done", "parked one")
    for d in range(1, 4):
        monkeypatch.setenv("SB_TODAY", f"{TODAY + timedelta(days=d)}T10:00")
        (root / "src" / "run.py").write_text(f"state = {d}\n", encoding="utf-8")
        assert "- schritt (" not in plan(root)


@pytest.mark.parametrize("script", ["# Lauf\n\n# rechnet\n", "Zeitschritt\n\ngesucht\n", "x,30 Tage\n"])
def test_what_sb_refuses_as_a_quote_does_not_block_parking(tmp_path, script):
    """One rule for both: a listed note is either checked with some phrase or parked."""
    root = with_script(tmp_path, "Der Lauf rechnet 30 Tage.", script)
    quotes = ["zeitschritt gesucht", "30 Tage", "Lauf rechnet"]
    checked = any(sb(root, "sleep", "verified", "schritt", "--via", "src/run.py", "--quote", q)[0] == 0 for q in quotes)
    assert checked or sb(root, "sleep", "unverifiable", "schritt", "the file does not say it")[0] == 0


def test_a_note_its_source_can_show_is_not_parked(tmp_path):
    root = with_script(tmp_path, "Der Lauf nimmt 0,25 als Schrittweite.")
    code, _, err = sb(root, "sleep", "unverifiable", "schritt", "no time")
    assert code == 2 and "has a source" in err


# ---- W5: full notes in the dream --------------------------------------------------------------------------------------------------

def dreamers(tmp_path, a_full, b_full):
    root = init_vault(tmp_path)
    words = "quasar nebula photon scaling plasma"
    for slug, proj, full, own in (("core-a", "pa", a_full, "alpha"), ("new-b", "pb", b_full, "beta")):
        links = "\n## Links\n\n" + "".join(f"- [[fill-{i}]] why\n" for i in range(8)) if full else ""
        note(root, slug, project=proj, title=f"Title {own} {own}x {own}y", cue=f"{own}z", gist=f"Gist: {words} {own}v {own}w.", body=links)
    for i in range(20):
        note(root, f"fill-{i}", project="pc", title=f"Filler{i} number{i}", cue=f"fill{i}", gist=f"Gist{i} of filler{i}.")
    accept(root)
    return root


@pytest.mark.parametrize("a_full,b_full,met", [(True, False, True), (False, False, True), (True, True, False)])
def test_a_full_note_meets_one_that_has_room_for_the_link(tmp_path, a_full, b_full, met):
    root = dreamers(tmp_path, a_full, b_full)
    assert ("- core-a ~ new-b" in plan(root)) == met


def test_a_link_in_the_note_with_room_settles_the_pair(tmp_path):
    root = dreamers(tmp_path, True, False)
    ok(root, "sleep", "begin")
    plan(root)
    path = root / "notes" / "pb" / "new-b.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n## Links\n\n- [[core-a]] same scaling\n", encoding="utf-8")
    assert "1 linked" in ok(root, "sleep", "done", "linked one")


# ---- W6: the answer of an archived question -------------------------------------------------------------------------------------------

def test_the_successor_of_an_archived_note_rests_before_it_can_fade(tmp_path):
    root = init_vault(tmp_path)
    old = TODAY - timedelta(days=120)
    note(root, "answer", old, old, title="The quotient cancels the scatter", cue="quotient")
    note(root, "question", old, old, type="question", title="Does the scatter mix the moments", cue="scatter moments")
    accept(root)
    fading = lambda: {x[0] for x in usage.forget_candidates(Vault(root), TODAY)}  # noqa: E731
    assert fading() == {"answer", "question"}
    ok(root, "sleep", "begin")
    plan(root)
    ok(root, "archive", "question", "--why", "superseded", "--superseded-by", "answer")
    assert fading() == set()
    code, _, err = sb(root, "archive", "answer", "--why", "faded")  # the plan of this sleep still lists it
    assert code == 2 and "question" in err, err
    ok(root, "sleep", "done", "one answered question archived")
    assert (root / "notes" / "heat" / "answer.md").exists()


def answered(tmp_path):
    root = init_vault(tmp_path)
    for s in ("question", "answer"):
        note(root, s, OLD, OLD, title=f"Title of {s}", cue=s)
    accept(root)
    ok(root, "sleep", "begin")
    plan(root)
    ok(root, "archive", "question", "--why", "superseded", "--superseded-by", "answer")
    return root


def test_a_renamed_successor_is_still_kept(tmp_path):
    root = answered(tmp_path)
    ok(root, "rename", "answer", "better-answer")
    assert sb(root, "archive", "better-answer", "--why", "faded")[0] == 2


def test_a_successor_is_free_again_once_the_archived_note_is_back(tmp_path):
    root = answered(tmp_path)
    ok(root, "restore", "question")
    ok(root, "archive", "answer", "--why", "faded")


# ---- W7: the count of archived notes ------------------------------------------------------------------------------------------------------

def test_the_log_counts_what_a_later_plan_and_a_second_check_archived(tmp_path):
    root = world(tmp_path, active=3)
    ok(root, "sleep", "begin")
    a, b, c = listed_hot(plan(root))
    ok(root, "archive", b, "--why", "superseded", "--superseded-by", a)
    note(root, "late", TODAY, project="p", title="Late note of the sleep", cue="late")
    assert "- late (new)" in plan(root)
    ok(root, "archive", "late", "--why", "wrong", "--reason", "it was a slip")
    ok(root, "sleep", "done", "archived two")
    assert last_row(root)[3] == "2", last_row(root)


# ---- W8: old logs ----------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("args", [("stats",), ("hook", "session-start"), ("sleep", "plan")], ids=" ".join)
def test_a_command_reads_each_log_once(tmp_path, monkeypatch, args):
    """Two years of use are a hundred thousand rows; the hook read the use log a dozen times, so its time doubled."""
    root = world(tmp_path, inbox=3, verify=3, forget=3, active=5)
    days = [(TODAY - timedelta(days=d)).isoformat() for d in range(60, 0, -1)]
    write_log(root, "usage.tsv", *[(d, "work", "show", f"a{i:02d}") for d in days for i in range(5)])
    ok(root, "stats")  # the index is up to date
    monkeypatch.setattr("sys.stdin", open("/dev/null"))
    reads, real = Counter(), Path.read_text

    def read_text(self, *a, **k):
        if self.suffix == ".tsv":
            reads[self.name] += 1
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)
    ok(root, *args)
    assert reads["usage.tsv"] and max(n for f, n in reads.items() if f != "snapshot.tsv") <= 2, reads


def test_rows_read_again_after_a_change(tmp_path):
    root = init_vault(tmp_path)
    write_log(root, "usage.tsv", ("2026-11-01", "work", "show", "a"))
    v = Vault(root)
    assert len(v.rows("usage.tsv", 4)) == 1
    v.append("usage.tsv", "2026-11-02", "work", "show", "b")
    assert [r[3] for r in v.rows("usage.tsv", 4)] == ["a", "b"]
    v.rows("usage.tsv", 4).clear()
    assert len(v.rows("usage.tsv", 4)) == 2, "a caller that empties its list must not empty the next one's"
