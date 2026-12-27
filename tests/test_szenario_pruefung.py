"""Checking with evidence and with fading: what `verified` means stays true over weeks.

The goals are the user's, with fixed limits (never sb's own numbers):
- a note counts as checked only against something it can be checked against: an entry of its `sources:` or a neighbour the
  plan of the sleep gave it (`sleep verified` works only during a sleep). A sleeper who names any other note (a
  copper figure "checked" against a note about mesh quality) is refused, and no note ends up checked against it (Z7);
- a check shows what it found (FB 5): where sb can read what `--via` names (a local source file, a neighbour note) it wants a
  number or phrase the note states, word for word in that source; naming the source alone checks nothing;
- a check fades like the note does: a note whose last check is older than its own stability comes back to a plan in quiet
  times, a freshly checked one does not;
- notes that were never checked (taken over by `sleep baseline`) are reached in quiet weeks: of 80 such notes at least half
  have been checked after 6 weeks of one small sleep a week, all after 12.
The lives run once at the same time in forked processes (`sim.in_parallel`); the direct tests need no life.
"""
import random
import re
from datetime import date, timedelta

import pytest
import sim
from sim import Sleeper
from test_alltag import table

from scientific_brain.vault import Vault

SRC = "src/ftcs.py"  # the source every note of these tests names
SESS = ["09:00", "14:00", "21:00"]


# ---- the vault of the direct tests ---------------------------------------------------------------------------------------

def make(root, slug, words, typ="finding", day="2026-11-01"):
    """A note whose title, cue and gist are made of `words` (a neighbour shares them; a foreign note has others)."""
    w = words.split()
    return sim.write_note(root, slug, "heat", typ, " ".join(w[:4]) + f" t{slug}", " ".join(w[4:7]), " ".join(w[7:]) + ".", day,
                          extra={"sources": f"[{SRC}]"})


def source(root, *lines):
    """The file the notes name, with these lines."""
    (root / "src").mkdir(exist_ok=True)
    (root / SRC).write_text("\n".join(lines) + "\n", encoding="utf-8")


HEAT = "heat flux boundary layer wall temperature profile measured against reference solution under refinement"
MESH = "mesh quality tetrahedra aspect ratio element distortion measured under coarsening with gmsh generator"


def checked_vault(tmp_path, monkeypatch, day="2026-11-08"):
    """Notes a-note and a-two (about heat flux), n-note (a neighbour about the same) and f-note (about the mesh), all checked
    by `sleep baseline`; then a-note and a-two change and wait for a check."""
    monkeypatch.setenv("SB_TODAY", day)
    root = sim.init_vault(tmp_path)
    for slug, words in (("a-note", HEAT), ("a-two", HEAT), ("n-note", HEAT), ("f-note", MESH)):
        make(root, slug, words)
    sim.run(root, "sleep", "baseline")
    for slug in ("a-note", "a-two"):
        p = root / "notes" / "heat" / f"{slug}.md"
        p.write_text(p.read_text(encoding="utf-8") + "\nRemeasured on 2026-11-08.\n", encoding="utf-8")
    return root


def neighbours(plan, slug) -> str:
    """The `compare with:` line the plan gives under a note to check ('' if none)."""
    lines = sim.sections(plan)[4]
    for k, ln in enumerate(lines):
        if ln.startswith(f"- {slug} ("):
            return next((x for x in lines[k + 1:k + 2] if x.startswith("  compare with:")), "")
    return ""


def verified_on(root, slug):
    return Vault(root).read(f"notes/heat/{slug}.md").get("verified")


def test_during_a_sleep_a_note_is_not_checked_against_one_that_is_neither_source_nor_neighbour(tmp_path, monkeypatch):
    """The real case (audit C): a figure for copper was checked 'via' a note on mesh quality and went through. Now sb refuses a
    note the plan did not give as a neighbour and the note names no source of; the source and the neighbour are taken."""
    root = checked_vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    plan = sim.run(root, "sleep", "plan")
    near = neighbours(plan, "a-note")
    assert "n-note" in near and "f-note" not in near, f"the plan gave a-note the neighbours {near!r}, the scenario is void\n{plan}"
    code, out, err = sim.sb(root, "sleep", "verified", "a-note", "--via", "f-note")
    assert code != 0, f"a-note was marked as checked against f-note (a note about the mesh): {out}"
    assert not verified_on(root, "a-note"), "a-note carries a check although sb refused it"
    assert sim.sb(root, "sleep", "verified", "a-note", "--via", "n-note", "--quote", "boundary layer")[0] == 0, "the neighbour of the plan is refused"
    source(root, "heat flux")
    assert sim.sb(root, "sleep", "verified", "a-two", "--via", SRC, "--quote", "heat flux")[0] == 0, "an entry of the sources is refused"
    assert verified_on(root, "a-note") and verified_on(root, "a-two")


# ---- a check that shows what it found (FB 5) ----------------------------------------------------------------------------

DATA = "# run 12\nwall temperature 3.2 K at 0.5 s\nheat flux 7.1 W per square metre\n"


def readable_vault(tmp_path, monkeypatch):
    """checked_vault with the source src/ftcs.py as a local text file (so sb can read it); a-note states 3.2 K, which the file
    holds, a-two states 9.9 W, which it does not, c-note a figure inside 13.25 that stands in the file only as 3.2."""
    root = checked_vault(tmp_path, monkeypatch)
    (root / "src").mkdir()
    (root / "src" / "ftcs.py").write_text(DATA, encoding="utf-8")
    make(root, "c-note", HEAT)
    for slug, text in (("a-note", "The wall temperature reached 3.2 K."), ("a-two", "The heat flux was 9.9 W."), ("c-note", "A rise of 13.25 K.")):
        p = root / "notes" / "heat" / f"{slug}.md"
        p.write_text(p.read_text(encoding="utf-8") + f"\n{text}\n", encoding="utf-8")
    return root


def test_naming_a_readable_source_checks_nothing_without_what_was_found_there(tmp_path, monkeypatch):
    """FB 5: a sleeper that marks without looking names the note's own source. Where sb can read that source it wants a number or
    phrase of the note that stands in it, word for word (case and spacing aside): no quote, a quote that is not in the note, one
    that is not in the source, one that is only part of a longer number, and one of stop words are refused and the note is not
    checked; a quote the note and the source both hold is taken."""
    root = readable_vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    sim.run(root, "sleep", "plan")
    refused = {"no quote": [], "not in the note": ["--quote", "0.5 s"], "not in the source": ["--quote", "9.9 W"],
               "a part of 13.25": ["--quote", "3.2"], "stop words only": ["--quote", "the of"]}
    for what, q in refused.items():
        slug = "c-note" if what == "a part of 13.25" else "a-two" if what == "not in the source" else "a-note"
        code, _, err = sim.sb(root, "sleep", "verified", slug, "--via", SRC, *q)
        assert code != 0, f"{what}: {slug} was checked against the source it named"
        assert not verified_on(root, slug) or verified_on(root, slug) < "2026-11-08", f"{what}: {slug} carries a check although sb refused it ({err.strip()})"
    assert sim.sb(root, "sleep", "verified", "a-note", "--via", SRC, "--quote", "Wall  TEMPERATURE")[0] == 0, \
        "a quote of the note that stands in the source (case and spacing differ) is refused"
    assert verified_on(root, "a-note") == "2026-11-08"


def test_a_group_needs_one_quote_per_note(tmp_path, monkeypatch):
    root = readable_vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    sim.run(root, "sleep", "plan")
    code, _, err = sim.sb(root, "sleep", "verified", "a-note", "a-two", "--via", SRC, "--quote", "3.2 K")
    assert code != 0 and "one per note" in err, (code, err)
    code, _, err = sim.sb(root, "sleep", "verified", "a-note", "a-two", "--via", SRC, "--quote", "3.2 K", "--quote", "heat flux")
    assert code == 0, err
    assert verified_on(root, "a-note") == verified_on(root, "a-two") == "2026-11-08"


def test_a_neighbour_is_a_check_only_with_a_phrase_both_notes_hold(tmp_path, monkeypatch):
    """The neighbour the plan gives is a note sb can read: the quote must stand in it and in the note checked."""
    root = checked_vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    sim.run(root, "sleep", "plan")
    assert sim.sb(root, "sleep", "verified", "a-note", "--via", "n-note")[0] != 0, "a neighbour was taken as a check without a quote"
    assert sim.sb(root, "sleep", "verified", "a-note", "--via", "n-note", "--quote", "quasar")[0] != 0, "a quote in neither note was taken"
    assert sim.sb(root, "sleep", "verified", "a-note", "--via", "n-note", "--quote", "wall temperature profile")[0] == 0
    assert verified_on(root, "a-note") == "2026-11-08"


def test_a_source_file_that_is_gone_checks_nothing(tmp_path, monkeypatch):
    """Here src/ftcs.py is not there: until December 2026 its name alone, or with any quote, marked the note as checked."""
    root = checked_vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    sim.run(root, "sleep", "plan")
    for q in ([], ["--quote", "heat flux"]):
        code, _, err = sim.sb(root, "sleep", "verified", "a-two", "--via", SRC, *q)
        assert code == 2 and "is no file" in err, err
    assert verified_on(root, "a-two") != "2026-11-08"


def source_prep(life):
    """The notes' own words as the source file src/ftcs.py they name: a sleeper that looks finds them there."""
    notes = Vault(life.root)
    text = "\n".join(notes.read(rel).body for rel in notes.scan("notes"))
    (life.root / "src").mkdir(exist_ok=True)
    (life.root / "src" / "ftcs.py").write_text(text, encoding="utf-8")


@pytest.mark.parametrize("careless", [False, True])
def test_a_sleeper_that_names_the_source_without_looking_leaves_the_notes_unchecked(tmp_path, monkeypatch, careless):
    """45 new notes, each naming a source file sb can read, a sleep is due on day 0: a sleeper that quotes what it found checks
    a plan's worth of them (at least 40); one that names the source and shows nothing checks none of them, and sb refuses each."""
    monkeypatch.setenv("SB_TODAY", "2026-11-01T12:00")
    monkeypatch.setattr(sim, "default_sources", lambda v: f"[{SRC}]")  # the file `source_prep` writes
    life = sim.make_life(tmp_path, notes=6, unchecked=45, sessions=SESS)
    source_prep(life)
    life.live(3, lambda d, day: {}, Sleeper("careless" if careless else "diligent", quotes="none" if careless else "found"))
    v = Vault(life.root)
    checked = [s for s in (p[0] for p in life.pool) if v.read(v.find(s, ("notes",))).get("verified")]
    left = life.days[-1]["q_verify"]
    refused = sum(r.get("quote_refused", 0) for r in life.recs)
    assert life.recs, "no sleep ran: the scenario is void"
    if careless:
        assert not checked and left >= 45 and refused >= 40, f"{len(checked)} notes carry a check, {left} wait; refused {refused}"
    else:
        assert len(checked) >= 40 and left <= 5, f"{len(checked)} checked, {left} wait"


# ---- a check that fades ---------------------------------------------------------------------------------------------------

def quiet_plan(root):
    """The plan of a quiet sleep (begin, plan, done): nothing but old notes waits."""
    sim.run(root, "sleep", "begin")
    plan = sim.run(root, "sleep", "plan")
    sim.run(root, "sleep", "done", "a quiet sleep")
    return plan


def listed_for_check(plan) -> set:
    return {m[1] for ln in sim.sections(plan)[4] if (m := re.match(r"^- (\S+) ", ln))}


def test_a_check_fades_with_the_note_and_the_note_comes_back_to_a_plan_in_quiet_times(tmp_path, monkeypatch):
    """x-note is checked on day 0 and used on days 60 and 120 (its stability then lies near 190 days; the 12 notes beside it
    were never checked and are used too). On day 150 the check is fresh: no plan lists the note again. On day 250 it is older
    than the note's stability, and the note is no forgetting candidate (last use 130 days back): a quiet plan lists it for a
    check again, although never checked notes wait beside it."""
    day0 = date(2026, 11, 1)
    monkeypatch.setenv("SB_TODAY", f"{day0}T08:00")
    root = sim.init_vault(tmp_path)
    slugs = ["x-note"] + [f"o-{i:02d}" for i in range(12)]
    for i, s in enumerate(slugs):
        make(root, s, f"alpha{i}q beta{i}q gamma{i}q delta{i}q epsilon{i}q zeta{i}q eta{i}q theta{i}q iota{i}q kappa{i}q lambda{i}q", day=(day0 - timedelta(days=10)).isoformat())
    sim.run(root, "sleep", "baseline")
    p = root / "notes" / "heat" / "x-note.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nRemeasured on 2026-11-01.\n", encoding="utf-8")
    sim.run(root, "sleep", "begin")
    assert "x-note" in listed_for_check(sim.run(root, "sleep", "plan")), "x-note is not listed for its first check: the scenario is void"
    source(root, "alpha0q beta0q")
    sim.run(root, "sleep", "verified", "x-note", "--via", SRC, "--quote", "alpha0q beta0q")
    sim.run(root, "sleep", "done", "the first check")
    assert verified_on(root, "x-note") == day0.isoformat()
    plans = {}
    for day in (60, 120, 150, 250):
        monkeypatch.setenv("SB_TODAY", f"{day0 + timedelta(days=day)}T09:00")
        if day in (60, 120):
            for s in slugs:
                sim.run(root, "show", s)
        else:
            plans[day] = listed_for_check(quiet_plan(root))
    assert "x-note" not in plans[150], f"x-note, checked 150 days ago and used since, is listed again on day 150 (listed: {sorted(plans[150])})"
    assert "x-note" in plans[250], f"x-note, last checked 250 days ago, is not listed on day 250 (listed: {sorted(plans[250])})"


# ---- lives ---------------------------------------------------------------------------------------------------------------

def verified_rows(life) -> list:
    return [tuple(r.split("\t")[1:3]) for r in (life.root / ".sb" / "verified.tsv").read_text(encoding="utf-8").splitlines()]


WEEKS = 12


def quiet_weeks(root):
    """80 old notes taken over by `sleep baseline` (never checked) and used now and then, one small sleep a week for 12 weeks
    (one capture a week, a sleeper that checks everything a plan lists); returns how many of the 80 are checked after each week."""
    with pytest.MonkeyPatch.context() as mp:
        day0, rng = date(2026, 11, 1), random.Random(3)
        mp.setenv("SB_TODAY", f"{day0}T10:00")
        root, vocab, slugs = sim.init_vault(root), sim.Vocab(rng), []
        v = Vault(root)
        for i in range(80):
            t, c, g = (" ".join(vocab.pick(rng, k)) for k in (4, 3, 12))
            slugs.append(f"old-{i:02d}")
            sim.write_note(root, slugs[-1], "heat", "finding", f"{t} zq{i}", c, g, (day0 - timedelta(days=rng.randint(20, 60))).isoformat())
            v.append("usage.tsv", (day0 - timedelta(days=1)).isoformat(), "work", "show", slugs[-1])
        sim.run(root, "sleep", "baseline")
        counts = []
        for w in range(WEEKS):
            mp.setenv("SB_TODAY", f"{day0 + timedelta(days=7 * w)}T10:00")
            sim.run(root, "capture", "-p", "heat", "-s", "tests/sim.py", f"a quiet week {w}: " + " ".join(vocab.pick(rng, 5)))
            sim.sleeper(root, rng, vocab=vocab, veto_every=0, lazy_every=0, unverifiable_every=0, link_share=0, merge_share=0)
            where = sim.notes_dir(root)
            counts.append(sum(bool(v.read(where[s]).get("verified")) for s in slugs if s in where))
        return dict(counts=counts, left=sum(s in where for s in slugs))


def named_any_note(base):
    return sim.lived(base / "via", [(5, dict(captures=6, news=3, edits=2, recalls=0), Sleeper("names any note", via="foreign"))],
                     notes=30, sessions=SESS, measure=dict(rows=verified_rows))


@pytest.fixture
def world(tmp_path_factory):
    def build():
        base = tmp_path_factory.mktemp("pruefung")
        return sim.in_parallel({"quiet": lambda: quiet_weeks(base / "quiet"), "via": lambda: named_any_note(base)})
    return sim.shared_run(tmp_path_factory, "pruefung", build)


def test_a_sleeper_who_names_any_note_ends_with_checks_against_sources_only(world):
    """Five days of a sleeper who names a note that is neither source nor neighbour as `--via` first and the source if sb
    refuses: not one check in verified.tsv names such a note."""
    r = world["via"]
    tried = sum(x["foreign_accepted"] + x["foreign_refused"] for x in r.recs if not x["abandoned"])
    assert tried >= 3, f"the sleeper tried a foreign note only {tried} times, the scenario is void\n{table(r)}"
    bad = [(s, via) for s, via in r.extra["rows"] if via != "ftcs run of 2026"]  # the source of every simulated note
    accepted = sum(x["foreign_accepted"] for x in r.recs if not x["abandoned"])
    assert not bad, f"{len(bad)} of {len(r.extra['rows'])} checks name a note that is neither source nor neighbour, e.g. {bad[:3]}; sb took {accepted} notes on such a name\n{table(r)}"


def test_notes_never_checked_are_reached_in_quiet_weeks(world):
    """80 notes taken over unchecked, one small sleep a week: at least half are checked after 6 weeks, all after 12 (old case: 43 %
    of the real vault never checked and in no queue)."""
    w = world["quiet"]
    c = w["counts"]
    assert c[5] >= 40 and c[-1] >= w["left"], f"checked after each week (of {w['left']} left of 80): {c}"
