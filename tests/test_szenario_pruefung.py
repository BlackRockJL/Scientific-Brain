"""Checking with evidence and with fading: what `verified` means stays true over weeks.

The goals are the user's, with fixed limits (never sb's own numbers):
- a note counts as checked only against something it can be checked against: an entry of its `sources:` or a neighbour the
  plan of the sleep gave it (`sleep verified` works only during a sleep). A sleeper who names any other note (a
  copper figure "checked" against a note about mesh quality) is refused, and no note ends up checked against it (Z7);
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

SRC = "src/ftcs.py"  # the source every note of the simulation names
SESS = ["09:00", "14:00", "21:00"]


# ---- the vault of the direct tests ---------------------------------------------------------------------------------------

def make(root, slug, words, typ="finding", day="2026-11-01"):
    """A note whose title, cue and gist are made of `words` (a neighbour shares them; a foreign note has others)."""
    w = words.split()
    return sim.write_note(root, slug, "heat", typ, " ".join(w[:4]) + f" t{slug}", " ".join(w[4:7]), " ".join(w[7:]) + ".", day)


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
    assert sim.sb(root, "sleep", "verified", "a-note", "--via", "n-note")[0] == 0, "the neighbour of the plan is refused"
    assert sim.sb(root, "sleep", "verified", "a-two", "--via", SRC)[0] == 0, "an entry of the sources is refused"
    assert verified_on(root, "a-note") and verified_on(root, "a-two")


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
    sim.run(root, "sleep", "verified", "x-note", "--via", SRC)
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
    bad = [(s, via) for s, via in r.extra["rows"] if via != SRC]
    accepted = sum(x["foreign_accepted"] for x in r.recs if not x["abandoned"])
    assert not bad, f"{len(bad)} of {len(r.extra['rows'])} checks name a note that is neither source nor neighbour, e.g. {bad[:3]}; sb took {accepted} notes on such a name\n{table(r)}"


def test_notes_never_checked_are_reached_in_quiet_weeks(world):
    """80 notes taken over unchecked, one small sleep a week: at least half are checked after 6 weeks, all after 12 (old case: 43 %
    of the real vault never checked and in no queue)."""
    w = world["quiet"]
    c = w["counts"]
    assert c[5] >= 40 and c[-1] >= w["left"], f"checked after each week (of {w['left']} left of 80): {c}"
