"""A sleeper reads notes during its sleep (`sb show`, `sb recall`): that is no use of the note (FB 1).

The user wants unused notes forgotten and used ones kept (Z8). The sleeper reads the notes of its plan, so a read inside a
sleep must not keep a forgetting candidate alive nor reopen the once-only veto; a note nobody names in a plan and that a
second session reads meanwhile is used (E3). Lives are small vaults of notes unused for 100 days and more, a sleep every
14 days; the sleeper is a loop here (a real one is a language model that reads what it is asked about).
"""
import random
import re
from datetime import date, timedelta

import pytest
import sim

from scientific_brain import usage
from scientific_brain.vault import Vault

N, CYCLE, YEAR = 6, 14, 365
REASON = "{} is needed for the next measurement"


def vault(root, mp, n=N):
    """n notes unused for 100 to 130 days (all forgetting candidates), baseline taken."""
    day0, rng = date(2026, 11, 1), random.Random(7)
    mp.setenv("SB_TODAY", f"{day0}T10:00")
    root, vocab, slugs = sim.init_vault(root), sim.Vocab(rng), []
    for i in range(n):
        t, c, g = (" ".join(vocab.pick(rng, k)) for k in (4, 3, 12))
        slugs.append(f"n-{i:02d}")
        sim.write_note(root, slugs[-1], "heat", "finding", f"{t} zq{i}", c, g, (day0 - timedelta(days=rng.randint(100, 130))).isoformat())
    sim.run(root, "sleep", "baseline")
    return root, day0, slugs


def listed(plan):
    return [m[1] for ln in sim.sections(plan)[3] if (m := re.match(r"^- (\S+) \[", ln))]


def read(root, how, slug):
    """The sleeper reads a note the way `how` says: `sb show` or a `sb recall` whose first hit it is (its own title words)."""
    if how == "show":
        sim.run(root, "show", slug)
    else:
        sim.run(root, "recall", *sim.title_words(root, slug))


@pytest.mark.parametrize("how", ["show", "recall"])
def test_a_sleeper_that_reads_the_candidates_and_leaves_them_does_not_keep_them(tmp_path, monkeypatch, how):
    """Three sleeps, the sleeper reads every forgetting candidate of its plan and does nothing with it: the candidates of the
    first plan are listed again in the third (reading in a sleep is no use; the old rule gave it back as full use, so the
    notes dropped out of the candidates after the first sleep)."""
    root, day0, _ = vault(tmp_path, monkeypatch)
    plans = []
    for k in range(3):
        monkeypatch.setenv("SB_TODAY", f"{day0 + timedelta(days=k * CYCLE)}T10:00")
        sim.run(root, "sleep", "begin")
        plans.append(listed(sim.run(root, "sleep", "plan")))
        for s in plans[-1]:
            read(root, how, s)
        sim.run(root, "sleep", "done", f"read sleep {k}")
    assert len(plans[0]) >= 3, f"the scenario offers {plans[0]}: too few candidates"
    assert set(plans[0]) <= set(plans[2]), f"candidates read in a sleep dropped out: plan 1 {plans[0]}, plan 3 {plans[2]}"


@pytest.mark.parametrize("how", ["show", "recall"])
def test_a_note_nobody_uses_is_archived_within_a_year_although_the_sleeper_reads_it_before_each_veto(tmp_path, monkeypatch, how):
    """A sleeper that reads each candidate and vetoes it with a reason naming it (archiving it where sb refuses): every note
    nobody uses is archived within a year and offered at most twice (the old rule: the read counted as use and so reopened
    the veto, a note was kept for good)."""
    root, day0, slugs = vault(tmp_path, monkeypatch)
    seen, gone = {s: [] for s in slugs}, {}
    for k in range(0, YEAR + 35, CYCLE):
        monkeypatch.setenv("SB_TODAY", f"{day0 + timedelta(days=k)}T10:00")
        sim.run(root, "sleep", "begin")
        for s in listed(sim.run(root, "sleep", "plan")):
            seen[s].append(k)
            read(root, how, s)
            code, _, _ = sim.sb(root, "sleep", "veto", s, REASON.format(" ".join(sim.title_words(root, s))))
            if code != 0:
                sim.run(root, "archive", s, "--why", "faded")
                gone[s] = k
        sim.run(root, "sleep", "done", f"day {k}")
    late = {s: (gone.get(s), seen[s]) for s in slugs if gone.get(s, YEAR + 1) > YEAR}
    more = {s: seen[s] for s in slugs if len(seen[s]) > 3}  # vetoed while the first veto's bet runs, then archived
    assert not late, f"{len(late)} of {N} notes are still there after {YEAR} days (day archived, days offered): {late}"
    assert not more, f"notes offered more than three times (days offered): {more}"


def test_a_read_of_a_candidate_before_the_plan_is_no_use_either(tmp_path, monkeypatch):
    """The sleeper reads a candidate between `sleep begin` and `sleep plan`, so no plan names it yet: still no use; only what
    work outside a sleep reads counts."""
    root, day0, slugs = vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    before = [x[0] for x in usage.forget_candidates(Vault(root), usage.today())]
    sim.run(root, "show", before[0])
    sim.run(root, "sleep", "done", "read before the plan")
    after = [x[0] for x in usage.forget_candidates(Vault(root), usage.today())]
    assert before[0] in after, f"{before[0]} left the candidates after a read in a sleep: {before} -> {after}"


def test_a_note_a_second_session_reads_during_a_sleep_is_used(tmp_path, monkeypatch):
    """E3: a note that no plan names, that is no candidate and that no sleep claims (one a second session wrote meanwhile),
    read during a sleep, is use of the user's work."""
    root, day0, slugs = vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    plan = sim.run(root, "sleep", "plan")
    sim.write_note(root, "other-note", "heat", "finding", "alpha beta gamma", "delta", "epsilon zeta eta theta", day0.isoformat())
    assert "other-note" not in plan
    sim.run(root, "show", "other-note")
    sim.run(root, "sleep", "done", "a session reads another note")
    rows = Vault(root).rows("usage.tsv", 4)
    assert any(r[1:] == ["work", "show", "other-note"] for r in rows), [r for r in rows if r[3] == "other-note"]

def test_a_read_before_the_plan_does_not_reopen_the_once_only_veto(tmp_path, monkeypatch):
    """The sleeper reads a candidate before any plan names it and vetoes it in the same sleep: the read is no use, so the veto
    stays unused. Once the veto's full rest ran out, a further veto of that note is refused (the read had counted as use
    after the veto and reopened it)."""
    root, day0, slugs = vault(tmp_path, monkeypatch)
    sim.run(root, "sleep", "begin")
    y = [x[0] for x in usage.forget_candidates(Vault(root), usage.today())][0]
    sim.run(root, "show", y)
    reason = REASON.format(" ".join(sim.title_words(root, y)))
    sim.run(root, "sleep", "veto", y, reason)
    sim.run(root, "sleep", "done", "read and vetoed")
    monkeypatch.setenv("SB_TODAY", f"{day0 + timedelta(days=365)}T10:00")  # past the full rest of the veto
    sim.run(root, "sleep", "begin")
    code, _, err = sim.sb(root, "sleep", "veto", y, reason + " still")
    assert code != 0 and "spent" in err, f"a second veto of {y} was taken after a read in the sleep of the first: {code} {err}"
