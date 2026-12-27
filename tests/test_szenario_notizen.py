"""Everyday scenarios of the inbox and of single notes: floods, imports, waiting lines, the life of a note, edits from
outside, failed writes, damaged notes and the count of use. Goals are the user's (nothing lost, nothing piles up,
sb keeps running), not sb's own numbers; a red test names the measured figures."""
from __future__ import annotations

import builtins
import errno
import io
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
import sim
from helpers import add_note, init_vault, sb, write_log, via, vargs
from sim import Sleeper

from scientific_brain import inbox, usage
from scientific_brain.sleep import backlog
from scientific_brain.vault import Vault

START = date(2026, 11, 2)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-02T09:00")


def at(monkeypatch, day: date, hhmm="09:00"):
    monkeypatch.setenv("SB_TODAY", f"{day.isoformat()}T{hhmm}")


def calm_vault(tmp_path, n=30, day="2026-10-01", base=True, seed=5):
    """A vault of n valid concept notes dated `day`, accepted as checked (baseline). Returns (root, slugs, rng, vocab)."""
    v, rng = init_vault(tmp_path), random.Random(seed)
    vocab, slugs = sim.Vocab(rng), []
    for i in range(n):
        t, c, g = " ".join(vocab.pick(rng, 4)), " ".join(vocab.pick(rng, 3)), " ".join(vocab.pick(rng, 12)) + "."
        sim.write_note(v, f"note-{i:03d}", sim.PROJECTS[i % 3], "concept", f"{t} zq{i}", c, g, day)
        slugs.append(f"note-{i:03d}")
    if base:
        sim.run(v, "sleep", "baseline")
    return v, slugs, rng, vocab


def cap(v, text, project=None, source="tests") -> str:
    """`sb capture`; returns the id it prints."""
    args = ("capture", *(("-p", project) if project else ()), "-s", source, text)
    return sim.run(v, *args).strip()


def plan_ids(plan: str) -> list:
    return [m["id"] for ln in sim.sections(plan)[1] if (m := sim.LINE.match(ln))]


def open_n(v) -> int:
    return len(inbox.open_lines(Vault(Path(v))))


def hook(v, path):
    """The after-edit hook for a file, as Claude Code calls it; returns (exit code, stderr)."""
    old, sys.stdin = sys.stdin, io.StringIO(json.dumps({"tool_input": {"file_path": str(path)}}))
    try:
        code, _, err = sb(v, "hook", "after-edit")
    finally:
        sys.stdin = old
    return code, err


def tree(v) -> dict:
    """rel path -> bytes of every note and of the logs (the index and the lock are caches)."""
    root, out = Path(v), {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith(".sb/index.sqlite") and rel != ".sb/lock":
            out[rel] = p.read_bytes()
    return out


def temps(v) -> list:
    return Vault(Path(v)).temp_files()


def use_days(v) -> dict:
    return usage.use_days(Vault(Path(v)))


def verify_queue(v) -> int:
    return backlog(Vault(Path(v)), usage.today())["verify"]


class FullDisk:
    """A file whose write puts the first `keep` bytes down and then fails as a full disk does."""

    def __init__(self, real, keep):
        self.real, self.keep = real, keep

    def __enter__(self):
        self.real.__enter__()
        return self

    def __exit__(self, *a):
        return self.real.__exit__(*a)

    def write(self, data):
        self.real.write(data[:self.keep])
        self.real.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    def __getattr__(self, name):
        return getattr(self.real, name)


def full_disk(monkeypatch, suffix, keep, mode_has):
    """From now on the first write to a file named *suffix opened with mode_has in its mode runs out of space."""
    real, hit = builtins.open, []

    def fake(file, mode="r", *a, **k):
        f = real(file, mode, *a, **k)
        if str(file).endswith(suffix) and mode_has in mode and not hit:
            hit.append(1)
            return FullDisk(f, keep)
        return f
    monkeypatch.setattr(builtins, "open", fake)


def fsync_fails_at(monkeypatch, n):
    """The n-th atomic file write from now on fails (fsync of its temporary file: no space left)."""
    real, calls = os.fsync, [0]

    def fsync(fd):
        calls[0] += 1
        if calls[0] == n:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd)
    monkeypatch.setattr(os, "fsync", fsync)


def const(**kw):
    return lambda d, day: dict(kw)


# ---- inbox: floods, imports, doubles, waiting lines ---------------------------------------------------------------

def test_a_flood_of_51_lines_in_a_day_is_worked_off_within_five_days_and_none_expires(tmp_path):
    """The busiest day (51 captures) must not leave a backlog: five days later the inbox is below two days of normal inflow."""
    life = sim.make_life(tmp_path, notes=30)
    sl = Sleeper("real", cap=27, skip=("condense", "forget", "verify"))
    life.live(6, lambda d, day: dict(captures=51 if d == 0 else 16), sl)
    q = [d["q_inbox"] for d in life.days]
    rows = Vault(life.root).rows("sleep.tsv", usage.SLEEP_FIELDS)
    assert sum(int(r[6]) for r in rows) == 0, f"lines expired: {[r[6] for r in rows]}"
    assert q[-1] < 2 * 16, f"inbox at the end of each day: {q}; sleeps per day {[d['sleeps'] for d in life.days]}"


def test_after_a_flood_the_hook_says_sleep_due_the_same_evening(tmp_path, monkeypatch):
    """51 lines waiting must call a sleep at the next session start, not after a week."""
    v, *_ = calm_vault(tmp_path)
    write_log(v, "sleep.tsv", ("2026-11-02T01:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0))
    for k in range(51):
        cap(v, f"flood line {k} measured {k * 7} at tolerance 1e-{k % 9 + 3}")
    at(monkeypatch, START, "17:00")
    out = sim.run(v, "hook", "session-start")
    assert "sleep due" in out, f"hook after 51 captures and 16 h without a sleep: {out!r}; queues {backlog(Vault(Path(v)), START)}"


def test_a_chat_import_of_150_lines_is_worked_off_within_four_days(tmp_path):
    """An import of 150 lines in one go (three sleeps a day, as many as allowed) must be gone, with the daily inflow, within four days."""
    life = sim.make_life(tmp_path, notes=20, inbox=150, inbox_age=(0, 0), sessions=["08:00", "13:30", "19:00"])
    sl = Sleeper("real", cap=27, skip=("condense", "forget", "verify"))
    life.live(4, const(captures=16), sl)
    q = [d["q_inbox"] for d in life.days]
    assert q[-1] < 2 * 16, f"inbox after the import at the end of each day: {q}; sleeps {[d['sleeps'] for d in life.days]}; settled per sleep {[r['did']['inbox'] for r in life.recs]}"


def test_import_lines_with_tabs_newlines_umlauts_and_length_arrive_with_all_their_words(tmp_path):
    """Chat text as pasted (tabs, line breaks, umlauts, a 1300-character line, a leading dash) is stored whole in one line."""
    v, *_ = calm_vault(tmp_path, n=3)
    texts = ["Messung\tmit Tab\nund Zeile zwei", "Größe äöü ß 日本語 measured 3.5e-8", "-3 dB at the corner " + "wort " * 260,
             "  spaced   out  "]
    ids = [cap(v, t) for t in texts]
    got = {r[0]: r[4] for r in inbox.lines(Vault(Path(v)))}
    assert len(set(ids)) == 4 and all(i in got for i in ids), f"ids {ids}, stored {len(got)}"
    for i, t in zip(ids, texts):
        assert got[i].split() == t.split(), f"line {i}: {got[i][:60]!r}"
    assert len(sim.run(v, "inbox").strip().splitlines()) == 4  # one output line per capture: a newline did not split any


def test_the_same_line_captured_twice_stays_two_lines_and_is_offered_as_a_pair(tmp_path, monkeypatch):
    """Capturing a thought twice loses neither copy; the plan marks the pair so one note settles both."""
    v, slugs, *_ = calm_vault(tmp_path, n=5)
    text = "ringing artefact above the cutoff frequency of the lowpass at kappa-seven"
    a, b = cap(v, text, "heat"), cap(v, text, "heat")
    at(monkeypatch, START + timedelta(days=1))
    c = cap(v, text, "heat")
    assert len({a, b, c}) == 3 and open_n(v) == 3
    sim.run(v, "sleep", "begin")
    plan = sim.run(v, "sleep", "plan")
    pairs = [set(re.findall(r"`(\w+)`", ln)) for ln in plan.split("\n") if ln.startswith("- captured twice")]
    assert {a, b} in pairs or {a, c} in pairs or {b, c} in pairs, f"pairs offered: {pairs}; ids {a, b, c}"
    for i in (a, b, c):
        sim.run(v, "inbox", "resolve", i, "--note", slugs[0], "--anyway")
    sim.run(v, "sleep", "done", "pair settled")
    assert open_n(v) == 0 and all(inbox.done(Vault(Path(v)))[i][1] == f"note:{slugs[0]}" for i in (a, b, c))


def test_a_waiting_line_returns_due_after_30_days_and_expires_only_when_a_plan_showed_it(tmp_path, monkeypatch):
    """--wait is a delay, not parking: the line stays quiet, comes back DUE once, cannot wait again, and is findable after it expired."""
    v, *_ = calm_vault(tmp_path, n=4, day="2026-08-01")
    d0 = date(2026, 10, 1)
    at(monkeypatch, d0)
    a, b = cap(v, "waiting thought about the ghost mode of the preconditioner"), cap(v, "second thought about the chunk size")
    at(monkeypatch, d0 + timedelta(days=1))
    sim.run(v, "inbox", "resolve", a, "--wait")
    at(monkeypatch, d0 + timedelta(days=10))
    sim.run(v, "sleep", "begin")
    shown = plan_ids(sim.run(v, "sleep", "plan"))
    sim.run(v, "sleep", "done", "early")
    assert shown == [b], f"day 10 plan lists {shown}; waiting line {a}"
    at(monkeypatch, d0 + timedelta(days=32))
    sim.run(v, "inbox", "resolve", b, "--drop")
    sim.run(v, "sleep", "begin")
    plan = sim.run(v, "sleep", "plan")
    assert plan_ids(plan) == [a] and re.search(rf"`{a}` 32d \S+ DUE: ", plan), plan
    code, _, err = sb(v, "inbox", "resolve", a, "--wait")
    assert code == 2 and "due" in err
    out = sim.run(v, "sleep", "done", "due line left open")
    assert ", 0 expired" in out and open_n(v) == 1  # F8: the sleeper did not go past it, so it waits; no line is lost (Z7)
    c = cap(v, "third thought about the restart length")
    sim.run(v, "sleep", "begin")
    assert plan_ids(sim.run(v, "sleep", "plan")) == [a, c]
    sim.run(v, "inbox", "resolve", c, "--drop")  # the sleeper went past the due line: now it expires
    out = sim.run(v, "sleep", "done", "due line passed over")
    assert f"expired {a}" in out and open_n(v) == 0
    assert a in sim.run(v, "inbox", "--expired") and "expired" in sim.run(v, "recall", "--inbox", "ghost", "preconditioner")


def test_no_inbox_line_expires_unless_a_plan_listed_it(tmp_path, monkeypatch):
    """60 overdue lines do not fit one plan: only the listed ones may expire; a sleep that never planned expires nothing."""
    v, *_ = calm_vault(tmp_path, n=4, day="2026-08-01")
    d0 = date(2026, 9, 1)
    at(monkeypatch, d0)
    ids = [cap(v, f"old thought number {k} about solver stagnation at iteration {k * 13}") for k in range(60)]
    at(monkeypatch, START)
    sim.run(v, "sleep", "begin")
    out = sim.run(v, "sleep", "done", "never planned")
    assert "expired" not in out.replace("0 expired", "") and open_n(v) == 60, out
    seen = set()
    for k in range(3):
        at(monkeypatch, START + timedelta(days=k + 1))
        sim.run(v, "sleep", "begin")
        shown = plan_ids(sim.run(v, "sleep", "plan"))
        if shown:  # the sleeper settles the last line listed and so went past the lines before it (F8: only those expire)
            sim.run(v, "inbox", "resolve", shown[-1], "--drop")
        sim.run(v, "sleep", "done", "settled the last listed line")
        gone = {r[0] for r in inbox.expired(Vault(Path(v)))}
        assert gone <= seen | set(shown), f"sleep {k}: expired without being listed: {sorted(gone - seen - set(shown))[:5]}"
        seen |= set(shown)
    assert seen == set(ids), f"{len(seen)} of 60 lines were listed in three plans"


def test_waiting_lines_do_not_call_a_sleep_while_they_wait(tmp_path, monkeypatch):
    """Fifty lines put on wait are no work: no 'sleep due' at any session while they rest."""
    v, *_ = calm_vault(tmp_path, n=4)
    d0 = START - timedelta(days=3)
    at(monkeypatch, d0)
    ids = [cap(v, f"parked thought {k} about boundary layer {k * 3}") for k in range(50)]
    for i in ids:
        sim.run(v, "inbox", "resolve", i, "--wait")
    write_log(v, "sleep.tsv", ((START - timedelta(days=1)).isoformat() + "T21:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0))
    for hh in ("09:00", "14:00", "21:00"):
        at(monkeypatch, START, hh)
        out = sim.run(v, "hook", "session-start")
        assert "sleep due" not in out, f"{hh}: {out!r}; queues {backlog(Vault(Path(v)), START)}"


def test_lines_from_unmapped_folders_are_unsorted_and_get_their_project_when_promoted(tmp_path, monkeypatch):
    """Most captures come from the workspace root and carry no project; a sleep gives each promoted one a real project."""
    v, *_ = calm_vault(tmp_path, n=3)
    toml = (v / "sb.toml").read_text(encoding="utf-8")
    (v / "sb.toml").write_text('projects = ["alpha", "beta", "heat", "fft", "mag", "_general"]\nfolder_map = { "code/alpha" = "alpha" }\n' + toml, encoding="utf-8")
    (v / "code" / "alpha").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    ids = [cap(v, f"root line {k} about the residual of the coarse grid solve {k * 11}") for k in range(17)]
    monkeypatch.chdir(v / "code" / "alpha")
    mapped = [cap(v, f"alpha line {k} about the smoother damping {k * 5}") for k in range(3)]
    monkeypatch.chdir(tmp_path)
    code, _, err = sb(v, "capture", "-p", "nonsense", "lost text")
    assert code == 2 and "nonsense" in err and open_n(v) == 20
    projs = {r[0]: r[2] for r in inbox.lines(Vault(Path(v)))}
    assert [projs[i] for i in ids] == ["_unsorted"] * 17 and [projs[i] for i in mapped] == ["alpha"] * 3
    code, _, err = sb(v, "new", "finding", "sorted-by-sleep", "-p", "_unsorted", "--why", "a measured result")
    assert code == 2 and "_unsorted" in err
    sim.run(v, "sleep", "begin")
    plan = sim.run(v, "sleep", "plan")
    assert sum(" _unsorted" in ln for ln in sim.sections(plan)[1] if sim.LINE.match(ln)) > 0
    rng, vocab = random.Random(3), sim.Vocab(random.Random(4))
    for k, i in enumerate(ids):
        slug = sim.new_note(v, rng, vocab, "beta" if k % 2 else "alpha", "finding")
        sim.run(v, "inbox", "resolve", i, "--note", slug, "--anyway")
    for i in mapped:
        sim.run(v, "inbox", "resolve", i, "--drop")
    sim.run(v, "sleep", "done", "sorted")
    assert open_n(v) == 0 and "(no open inbox lines)" in sim.run(v, "inbox", "-p", "_unsorted")
    assert " 0 errors" in sim.run(v, "check")


def test_the_promotion_warning_is_quiet_at_a_normal_promotion_rate(tmp_path, monkeypatch):
    """Seven of ten lines becoming notes is the normal rate (67 to 71 % in operation); a warning in every sleep is noise nobody acts on."""
    v, slugs, *_ = calm_vault(tmp_path, n=3)
    warned = []
    for k in range(8):
        at(monkeypatch, START + timedelta(days=k))
        ids = [cap(v, f"day {k} line {j} about the eigenvalue spread {j * 17 + k}") for j in range(10)]
        sim.run(v, "sleep", "begin")
        for j, i in enumerate(ids):
            sim.run(v, "inbox", "resolve", i, *(("--note", slugs[0], "--anyway") if j < 7 else ("--drop",)))
        warned.append("warning" in sim.run(v, "sleep", "done", f"sleep {k}"))
    assert sum(warned) <= 2, f"the promotion warning fired in {sum(warned)} of 8 sleeps at 70 % promotion ({warned})"


# ---- notes: the life of one note ----------------------------------------------------------------------------------

def test_a_note_lives_from_new_to_restore_with_links_use_and_check_intact(tmp_path, monkeypatch):
    """new, hook, edit, rename, verify, archive with successor, restore: links stay whole, every use is kept, check never fails."""
    v, slugs, *_ = calm_vault(tmp_path, n=6)
    other = slugs[1]
    sim.run(v, "check")  # the six notes written by the fixture count as checked
    code, out, err = sb(v, "new", "finding", "rate-law", "-p", "heat", "--why", "a measured rate with its condition")
    assert code == 0, err
    path = v / "notes" / "heat" / "rate-law.md"
    code, err = hook(v, path)
    assert code == 2 and "rate-law.md" in err and "TODO" in err, f"hook on the skeleton: {code} {err!r}"
    (v / "tests").mkdir()
    (v / "tests" / "sim.py").write_text("# fitted rate of run seven\n", encoding="utf-8")  # the source it names
    sim.write_note(v, "rate-law", "heat", "finding", "Rate law fitted to run seven", "when the rate of run seven matters",
                   "The fitted rate of run seven is 3.5e-8 per step at tolerance 1e-6.", "2026-11-02", extra={"sources": "[tests/sim.py]"})
    assert hook(v, path)[0] == 0 and sim.run(v, "check", "--changed").startswith("checked 0 notes")
    for s in ("linker-one", "linker-two"):
        add_note(v, s, project="heat", type="concept", extra={"created": "2026-10-01", "updated": "2026-10-01"},
                 body="\nSee [[rate-law]] for the rate.\n")
        assert hook(v, v / "notes" / "heat" / f"{s}.md")[0] == 0
    sim.run(v, "sleep", "baseline")
    at(monkeypatch, START + timedelta(days=1))
    sim.run(v, "show", "rate-law")
    at(monkeypatch, START + timedelta(days=2))
    sim.edit_note(v, "notes/heat/rate-law.md", "Rerun gave 3.6e-8.", "2026-11-04")
    assert hook(v, path)[0] == 0 and verify_queue(v) == 1
    sim.run(v, "rename", "rate-law", "rate-law-fit")
    for s in ("linker-one", "linker-two"):
        assert "[[rate-law-fit]]" in (v / "notes" / "heat" / f"{s}.md").read_text(encoding="utf-8")
    assert " 0 errors" in sim.run(v, "check") and verify_queue(v) == 1, f"queue after rename {verify_queue(v)}"
    days = use_days(v).get("rate-law-fit", set())
    assert {START, START + timedelta(days=1), START + timedelta(days=2)} <= days, f"use of the renamed note: {sorted(days)}"
    sim.run(v, "sleep", "begin")
    sim.run(v, "sleep", "plan")
    sim.run(v, "sleep", "verified", "rate-law-fit", *sim.vargs(v, "rate-law-fit"))
    sim.run(v, "sleep", "done", "verified the rate")
    assert verify_queue(v) == 0
    at(monkeypatch, START + timedelta(days=3))
    sim.run(v, "archive", "rate-law-fit", "--why", "superseded", "--superseded-by", other, "--fix-links")
    assert (v / "archive" / "heat" / "rate-law-fit.md").is_file() and not list((v / "notes").rglob("rate-law-fit.md"))
    assert f"[[{other}]]" in (v / "notes" / "heat" / "linker-one.md").read_text(encoding="utf-8")
    assert " 0 errors" in sim.run(v, "check") and verify_queue(v) == 0, f"queue after archive {verify_queue(v)}"
    at(monkeypatch, START + timedelta(days=4))
    sim.run(v, "restore", "rate-law-fit")
    text = (v / "notes" / "heat" / "rate-law-fit.md").read_text(encoding="utf-8")
    assert "archived" not in text and "superseded_by" not in text
    assert START + timedelta(days=4) in use_days(v)["rate-law-fit"] and " 0 errors" in sim.run(v, "check")
    assert not temps(v) and {s for s in sim.notes_dir(v)} >= {"rate-law-fit", "linker-one", "linker-two", other}
    assert not any(" linker" in ln for ln in sim.run(v, "check").split("\n") if "warning" in ln), "links left dangling"


def test_rename_archive_and_dream_links_put_no_note_back_into_verify(tmp_path):
    """Renaming a hub that 30 notes link to, archiving a note and adding links must not set a single note back to unchecked."""
    v, slugs, *_ = calm_vault(tmp_path, n=40)
    for s in slugs[1:31]:
        sim.add_link(v, sim.notes_dir(v)[s], slugs[0], "builds on it")
    sim.run(v, "sleep", "baseline")
    assert verify_queue(v) == 0
    sim.run(v, "rename", slugs[0], "hub-renamed")
    q1 = verify_queue(v)
    sim.run(v, "archive", slugs[39], "--why", "superseded", "--superseded-by", slugs[38], "--fix-links")
    q2 = verify_queue(v)
    for s in slugs[31:36]:
        sim.add_link(v, sim.notes_dir(v)[s], slugs[37], "shares the quantity")
    q3 = verify_queue(v)
    sim.run(v, "sleep", "begin")
    plan = sim.run(v, "sleep", "plan")
    assert (q1, q2, q3) == (0, 0, 0), f"unchecked after rename {q1}, after archive {q2}, after new links {q3}"
    assert "## 4. Verify: 0 new or changed" in plan, plan.split("## 4.")[1].split("\n")[0]


# ---- revision: edits of old notes, changes from outside ------------------------------------------------------------

def test_fifty_edits_of_old_notes_in_a_day_are_all_seen_credited_once_and_worked_off(tmp_path):
    """Revising 50 old notes in one day (hook after each edit): all 50 await a check, each counts as used that day, the queue shrinks to two days of inflow within five days."""
    life = sim.make_life(tmp_path, notes=60)
    pool = life.pool[:50]
    for slug, path, _ in pool:
        sim.edit_note(life.root, path, "Revised against the new run.", "2026-11-02")
        assert hook(life.root, path)[0] == 0
    assert life.queues()["verify"] == 50, f"queue after 50 edits: {life.queues()}"
    sim.run(life.root, "stats")
    days = use_days(life.root)
    assert sum(START in days.get(s, ()) for s, *_ in pool) == 50, "edits not credited as use on the day"
    life.live(6, lambda d, day: dict(edits=2, news=1, captures=2), Sleeper("real", cap=15))
    q = [d["q_verify"] for d in life.days]
    assert q[-1] <= 2 * 3, f"verify queue at the end of each day after the revision: {q}; sleeps {[d['sleeps'] for d in life.days]}"


def test_a_search_and_replace_over_60_notes_is_seen_once_per_note_and_worked_off_within_five_days(tmp_path):
    """A mass change from outside (an editor, a script) puts each changed note into verify exactly once; five days later the queue is within two days of inflow."""
    life = sim.make_life(tmp_path, notes=60)
    for slug, path, _ in life.pool:
        p = Path(path)
        p.write_text(p.read_text(encoding="utf-8").replace("Gist:", "Gist:", 1).rstrip("\n") + "\n\nUnits now written with SI prefixes.\n", encoding="utf-8")
        os.utime(p, ns=(2_000_000_000_000_000_000, 2_000_000_000_000_000_000 + life.pool.index((slug, path, _)) * 1_000_000_000))
    sim.run(life.root, "stats")
    assert life.queues()["verify"] == 60, f"queue after the change: {life.queues()}"
    assert " 0 errors" in sim.run(life.root, "check")
    life.live(6, lambda d, day: dict(edits=2, news=1, captures=2), Sleeper("real", cap=15))
    q = [d["q_verify"] for d in life.days]
    assert q[-1] <= 2 * 3, f"verify queue after the mass change: {q}; sleeps {[d['sleeps'] for d in life.days]}; oldest unchecked {[d['oldest'] for d in life.days]}"


def test_touching_all_notes_from_outside_is_neither_work_nor_use(tmp_path, monkeypatch):
    """A git checkout or a copy changes the times of every file, not a word: no note needs a check and no forgotten note is saved by it."""
    v, slugs, *_ = calm_vault(tmp_path, n=20, day="2026-04-01")
    sim.run(v, "stats")
    before = len(usage.forget_candidates(Vault(Path(v)), usage.today()))
    for p in (v / "notes").rglob("*.md"):
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 90_000_000_000))
    sim.run(v, "stats")
    after = len(usage.forget_candidates(Vault(Path(v)), usage.today()))
    edits = [r for r in Vault(Path(v)).rows("usage.tsv", 4) if r[2] == "edit"]
    assert verify_queue(v) == 0, f"touched notes in verify: {verify_queue(v)}"
    assert (before, after) == (20, 20), f"forget candidates before/after touching 20 unread notes: {before}/{after}; edit uses logged: {len(edits)}"


# ---- write errors: nothing half --------------------------------------------------------------------------------------

def test_a_full_disk_in_the_middle_of_new_leaves_no_half_note(tmp_path, monkeypatch):
    """A failed `sb new` leaves no 20-byte file: the slug is free again and the retry works."""
    v, *_ = calm_vault(tmp_path, n=2)
    with monkeypatch.context() as m:
        full_disk(m, ".tmp", 20, "x")  # `sb new` writes a temporary file and links it to the name (was: the name itself)
        code, _, err = sb(v, "new", "finding", "half-note", "-p", "heat", "--why", "a measured result")
    p = v / "notes" / "heat" / "half-note.md"
    assert code == 2 and err.startswith("sb: error:") and "Traceback" not in err, (code, err)
    assert not p.exists(), f"half note of {p.stat().st_size} bytes left behind"
    assert not [x.name for x in p.parent.iterdir() if "half-note" in x.name], f"half file left behind: {list(p.parent.iterdir())}"
    assert sb(v, "new", "finding", "half-note", "-p", "heat", "--why", "a measured result")[0] == 0
    creates = [r for r in Vault(Path(v)).rows("usage.tsv", 4) if r[2:] == ["create", "half-note"]]
    assert len(creates) == 1, f"create rows for a note written once: {len(creates)}"


@pytest.mark.parametrize("keep", [10, 60])
def test_a_full_disk_in_the_middle_of_capture_leaves_no_half_line(tmp_path, monkeypatch, keep):
    """A failed `sb capture` says so and leaves nothing in the inbox, not even the first words; the retry gives exactly one full line."""
    v, *_ = calm_vault(tmp_path, n=2)
    text = "a long thought about the stagnation of the outer iteration at tolerance 1e-8"
    with monkeypatch.context() as m:
        full_disk(m, "inbox.tsv", keep, "a")
        code, _, err = sb(v, "capture", "-p", "heat", "-s", "tests", text)
    left = [r[4] for r in inbox.lines(Vault(Path(v)))]
    assert code == 2 and "Traceback" not in err and left == [], f"after the failed capture the inbox holds {left}"
    cap(v, text, "heat")
    assert [r[4] for r in inbox.lines(Vault(Path(v)))] == [text]


@pytest.mark.parametrize("cut", [5, 12, 14])
def test_a_full_disk_while_settling_a_line_leaves_it_open(tmp_path, monkeypatch, cut):
    """A failed `sb inbox resolve` must not make the line vanish (a booking cut after the date reads as settled): it stays open and can be settled again."""
    v, slugs, *_ = calm_vault(tmp_path, n=2)
    i = cap(v, "thought that a sleep must settle exactly once", "heat")
    sim.run(v, "sleep", "begin")
    with monkeypatch.context() as m:
        full_disk(m, "inbox-done.tsv", len(i) + cut, "a")
        code, _, err = sb(v, "inbox", "resolve", i, "--drop")
    assert code == 2 and "Traceback" not in err
    assert open_n(v) == 1, f"open lines after the failed booking: {open_n(v)}; booking row {inbox.done(Vault(Path(v)))}"
    sim.run(v, "inbox", "resolve", i, "--drop")
    assert open_n(v) == 0 and inbox.done(Vault(Path(v)))[i][1] == "dropped"


def test_a_failed_write_in_the_middle_of_rename_leaves_every_note_as_it_was(tmp_path, monkeypatch):
    """Twelve notes link to the one renamed; the seventh write fails: all twelve and the hub are byte for byte as before, the retry renames everything."""
    v, slugs, *_ = calm_vault(tmp_path, n=14)
    for s in slugs[1:13]:
        sim.add_link(v, sim.notes_dir(v)[s], slugs[0], "builds on it")
    sim.run(v, "sleep", "baseline")
    before = tree(v)
    with monkeypatch.context() as m:
        fsync_fails_at(m, 7)
        code, _, err = sb(v, "rename", slugs[0], "renamed-hub")
    assert code == 2 and "Traceback" not in err, (code, err)
    after = tree(v)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert not changed and not temps(v), f"changed after the failed rename: {changed[:5]}; temp files {temps(v)}"
    assert " 0 errors" in sim.run(v, "check") and verify_queue(v) == 0
    sim.run(v, "rename", slugs[0], "renamed-hub")
    assert sum("[[renamed-hub]]" in (v / sim.notes_dir(v)[s]).read_text(encoding="utf-8") for s in slugs[1:13]) == 12


def test_a_failed_write_in_the_middle_of_archive_with_fix_links_leaves_everything_in_place(tmp_path, monkeypatch):
    """The third of five repaired notes cannot be written: the note is still in notes/, nothing in archive/, no usage row, the retry works."""
    v, slugs, *_ = calm_vault(tmp_path, n=8)
    for s in slugs[1:6]:
        sim.add_link(v, sim.notes_dir(v)[s], slugs[0], "builds on it")
    sim.run(v, "sleep", "baseline")
    before = tree(v)
    with monkeypatch.context() as m:
        fsync_fails_at(m, 3)
        code, _, err = sb(v, "archive", slugs[0], "--why", "superseded", "--superseded-by", slugs[7], "--fix-links")
    assert code == 2 and "Traceback" not in err, (code, err)
    after = tree(v)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert not changed and not temps(v), f"changed after the failed archive: {changed[:5]}; temp files {temps(v)}"
    sim.run(v, "archive", slugs[0], "--why", "superseded", "--superseded-by", slugs[7], "--fix-links")
    assert (v / "archive").rglob("*") and slugs[0] not in sim.notes_dir(v) and slugs[0] in sim.archived(v)


def test_archive_and_restore_never_overwrite_a_note_with_the_same_slug(tmp_path):
    """A copy of an archived note came back into notes/ by hand: archiving it or restoring the other refuses, and neither file changes."""
    v, slugs, *_ = calm_vault(tmp_path, n=3)
    old = add_note(v, "twin", loc="archive", project="heat", type="concept", gist="Gist: the old archived text.")
    new = add_note(v, "twin", loc="notes", project="heat", type="concept", gist="Gist: the new text in notes.")
    b_old, b_new = old.read_bytes(), new.read_bytes()
    c1, _, e1 = sb(v, "archive", "twin", "--why", "faded")
    c2, _, e2 = sb(v, "restore", "twin")
    assert c1 == 2 and c2 == 2 and "Traceback" not in e1 + e2, (c1, e1, c2, e2)
    assert old.read_bytes() == b_old and new.read_bytes() == b_new and not temps(v)
    assert sim.run(v, "check", ok=(0, 1)).count("twin") >= 1  # check names the double slug


def test_a_failed_write_while_verifying_can_be_repeated_and_loses_no_verification(tmp_path, monkeypatch):
    """Marking three notes verified fails at the second: nothing broken or left over, the same command later marks all three."""
    v, slugs, rng, vocab = calm_vault(tmp_path, n=4)
    slugs = slugs[:3]
    for s in slugs:
        sim.edit_note(v, sim.notes_dir(v)[s], "Changed after the check.", "2026-11-02")
    sim.run(v, "sleep", "begin")
    sim.run(v, "sleep", "plan")
    other = vargs(v, *slugs)  # what all three may name: their common source (F7: not any note), with a quote for each
    with monkeypatch.context() as m:
        fsync_fails_at(m, 2)
        code, _, err = sb(v, "sleep", "verified", *slugs, *other)
    assert code == 2 and "--via" not in err and "Traceback" not in err and not temps(v), (code, err, temps(v))
    assert " 0 errors" in sim.run(v, "check")
    sim.run(v, "sleep", "verified", *slugs, *other)
    sim.run(v, "sleep", "done", "after the retry")
    assert verify_queue(v) == 0, f"unchecked after the retry: {verify_queue(v)}"


# ---- damaged vault: sb keeps running and says what is wrong -------------------------------------------------------------

def test_a_note_deleted_from_outside_does_not_stop_sb_and_check_names_the_dangling_links(tmp_path):
    """Deleting a file by hand (also one the running sleep planned) leaves sb working; links to it are reported by name."""
    v, slugs, *_ = calm_vault(tmp_path, n=6)
    for s in slugs[1:3]:
        sim.add_link(v, sim.notes_dir(v)[s], slugs[0], "builds on it")
    sim.edit_note(v, sim.notes_dir(v)[slugs[4]], "Changed.", "2026-11-02")
    sim.run(v, "sleep", "begin")
    sim.run(v, "sleep", "plan")
    (v / sim.notes_dir(v)[slugs[0]]).unlink()
    (v / sim.notes_dir(v)[slugs[4]]).unlink()
    for args in (("stats",), ("map",), ("recall", "zq1"), ("sleep", "plan")):
        sim.run(v, *args)
    out = sim.run(v, "check", ok=(0, 1))
    assert slugs[0] in out, f"check does not name the deleted note a link points to:\n{out}"
    code, _, err = sb(v, "show", slugs[0])
    code2, _, err2 = sb(v, "sleep", "verified", slugs[4], *vargs(v, slugs[4]))
    assert code == 2 and code2 == 2 and "Traceback" not in err + err2
    sim.run(v, "sleep", "done", "after a deletion")
    sim.run(v, "hook", "session-start")


DAMAGE = {"unclosed": "---\ntitle: broken\ntype: concept\n", "empty": "", "binary": b"\x00\x01\x02\xff\xfe" * 40,
          "latin1": b"---\ntitle: caf\xe9\n---\n\nGist.\n", "bom": "﻿---\ntitle: x\ntype: concept\n---\n\nGist.\n",
          "no-frontmatter": "just some text pasted in by hand\n"}


@pytest.mark.parametrize("kind", sorted(DAMAGE))
def test_a_damaged_note_file_does_not_stop_sb_and_check_names_it(tmp_path, kind):
    """A file damaged from outside must not stop recall, stats, plan, hook or the rename of another note, and `check` names it."""
    v, slugs, *_ = calm_vault(tmp_path, n=6)
    p = v / "notes" / "heat" / "broken-note.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    data = DAMAGE[kind]
    p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    sim.run(v, "stats")
    sim.run(v, "map")
    assert slugs[2] in sim.run(v, "recall", *sim.title_words(v, slugs[2])[:2])
    sim.run(v, "sleep", "begin")
    sim.run(v, "sleep", "plan")
    sim.run(v, "sleep", "done", "with a damaged note")
    code, err = hook(v, p)
    assert code in (0, 2)
    out = sim.run(v, "check", ok=(1,))
    assert "broken-note.md" in out, f"check does not name the damaged file:\n{out}"
    code, _, err = sb(v, "rename", slugs[3], "renamed-three")
    assert code in (0, 2) and "Traceback" not in err
    assert code == 0 or "broken-note.md" in err, f"rename refused without naming the damaged file: {err!r}"


def test_a_huge_note_is_reported_by_name_and_sb_stays_fast(tmp_path):
    """A note of 60000 words (a pasted log) is an error naming the limit; recall, show, plan and hook stay under a few seconds."""
    v, slugs, rng, vocab = calm_vault(tmp_path, n=6)
    big = add_note(v, "huge-log", project="heat", type="concept", title="A pasted log of the whole run",
                   body="\n" + " ".join(vocab.pick(rng, 20)) * 3000 + "\n")
    big.write_text(big.read_text(encoding="utf-8") + " ".join(f"w{k}" for k in range(60000)) + "\n", encoding="utf-8")
    t0 = time.perf_counter()
    code, err = hook(v, big)
    out = sim.run(v, "check", ok=(1,))
    sim.run(v, "recall", "pasted", "whole", "run")
    sim.run(v, "show", "huge-log")
    sim.run(v, "sleep", "begin")
    sim.run(v, "sleep", "plan")
    wall = time.perf_counter() - t0
    assert code == 2 and "huge-log.md" in err and "words" in err, (code, err)
    assert "huge-log.md" in out and wall < 8, f"hook, check, recall, show, plan on a 60000-word note: {wall:.1f} s"


def test_notes_with_the_same_title_are_both_found_and_offered_for_condensing(tmp_path, monkeypatch):
    """Two notes with one title (also in two projects) are no error; recall finds both and the next plan lists them as a pair."""
    v, slugs, rng, vocab = calm_vault(tmp_path, n=6)
    for slug, proj in (("scheme-a", "heat"), ("scheme-b", "heat"), ("scheme-c", "fft")):
        sim.write_note(v, slug, proj, "concept", "Upwind scheme damps the front", "when the front is smeared", "The upwind scheme damps the front.",
                       "2026-11-02")
    out = sim.run(v, "recall", "upwind", "scheme", "damps", "front")
    assert all(s in out for s in ("scheme-a", "scheme-b", "scheme-c")), out
    assert " 0 errors" in sim.run(v, "check")
    sim.run(v, "sleep", "begin")
    plan = sim.run(v, "sleep", "plan")
    pairs = re.findall(r"^- (scheme-\w) ~ (scheme-\w) ", plan, flags=re.M)
    assert len(pairs) >= 1, f"plan lists no near-duplicate pair for three notes with one title:\n{plan.split('## 3.')[0].split('## 2.')[1]}"


def test_one_slug_in_two_projects_is_an_error_and_nothing_acts_on_a_guess(tmp_path):
    """A copy of a note into another project folder: check says so, rename and archive refuse and change nothing."""
    v, slugs, *_ = calm_vault(tmp_path, n=4)
    src = v / sim.notes_dir(v)[slugs[0]]
    dup = v / "notes" / "other" / src.name
    dup.parent.mkdir(parents=True)
    dup.write_bytes(src.read_bytes().replace(b"project: " + src.parent.name.encode(), b"project: other"))
    before = tree(v)
    out = sim.run(v, "check", ok=(1,))
    c1, _, e1 = sb(v, "rename", slugs[0], "renamed-copy")
    c2, _, e2 = sb(v, "archive", slugs[0], "--why", "faded")
    assert slugs[0] in out and c1 == 2 and c2 == 2 and "Traceback" not in e1 + e2, (out, e1, e2)
    after = tree(v)
    assert {k for k in set(before) | set(after) if before.get(k) != after.get(k) and k.startswith(("notes", "archive"))} == set()


# ---- use: recall, show, parallel sessions --------------------------------------------------------------------------------

def sleep_with_plan(tmp_path, monkeypatch, changed):
    """40 notes, `changed` of them edited, a sleep begun and planned; returns (vault, slugs, plan text)."""
    v, slugs, *_ = calm_vault(tmp_path, n=40, day="2026-10-20")
    for s in changed:
        sim.edit_note(v, sim.notes_dir(v)[slugs[s]], "Changed before the sleep.", "2026-11-01")
    at(monkeypatch, START - timedelta(days=1))
    sim.run(v, "stats")
    at(monkeypatch, START)
    sim.run(v, "sleep", "begin")
    return v, slugs, sim.run(v, "sleep", "plan")


def test_use_of_the_main_session_counts_during_a_sleep_and_the_sleepers_own_work_does_not(tmp_path, monkeypatch):
    """While a sleep runs, recall, show and a hand edit of the user count after it ends; checking a planned note does not."""
    monkeypatch.setattr(usage, "B0", 3)  # a short plan: notes to check again (F7) do not name the whole vault
    v, slugs, plan = sleep_with_plan(tmp_path, monkeypatch, changed=[3])
    free = [s for s in slugs if s not in plan][:3]  # notes the plan does not name
    assert slugs[3] in plan and len(free) == 3, plan
    words = sim.title_words(v, free[0])
    assert sim.run(v, "recall", words[-1], words[0]).startswith(free[0])  # the first hit counts
    sim.run(v, "show", free[1])
    sim.edit_note(v, sim.notes_dir(v)[free[2]], "Hand edit during the sleep.", "2026-11-02")
    sim.run(v, "stats")
    sim.run(v, "sleep", "verified", slugs[3], *sim.vargs(v, slugs[3]))
    sim.run(v, "sleep", "done", "slept")
    got = {s: START in use_days(v).get(s, ()) for s in [*free, slugs[3]]}
    assert all(got[s] for s in free), f"use of the main session lost: {got}"
    assert not got[slugs[3]], f"the sleeper's check counted as use: {got}"


def test_a_hand_edit_during_a_sleep_counts_also_for_a_note_the_plan_only_names_as_neighbour(tmp_path, monkeypatch):
    """The plan names about three neighbours per checked note; a note that is only named is not the sleeper's, so the user's edit of it must count."""
    v, slugs, plan = sleep_with_plan(tmp_path, monkeypatch, changed=[3])
    neighbours = [x for ln in plan.split("\n") if ln.startswith("  compare with: ") for x in re.findall(r"(note-\d+) \(", ln)]
    named = [s for s in dict.fromkeys(neighbours) if s != slugs[3]]
    assert named, plan
    sim.edit_note(v, sim.notes_dir(v)[named[0]], "Hand edit during the sleep.", "2026-11-02")
    sim.run(v, "stats")
    sim.run(v, "sleep", "done", "slept")
    assert START in use_days(v).get(named[0], ()), f"hand edit of {named[0]}, only named as a neighbour in the plan, is not use"


def test_one_recall_counts_its_first_hit_only_and_show_counts_every_note(tmp_path, monkeypatch):
    """A recall with five hits is one use of the best note; opening notes with show is one use each; twice on a day is still one day of use."""
    v, slugs, *_ = calm_vault(tmp_path, n=3)
    for k in range(5):
        sim.write_note(v, f"echo-{k}", "heat", "concept", f"Echo chamber mode {k} of the tube", "when the echo of the tube matters",
                       f"The echo chamber mode {k} of the tube rings.", "2026-10-01")
    sim.run(v, "stats")
    n0 = len(Vault(Path(v)).rows("usage.tsv", 4))
    out = sim.run(v, "recall", "echo", "chamber", "tube", "-n", "5")
    assert len(re.findall(r"^echo-\d  \[", out, flags=re.M)) == 5
    sim.run(v, "recall", "echo", "chamber", "tube")
    sim.run(v, "show", "echo-1")
    sim.run(v, "show", "echo-2")
    sim.run(v, "show", "echo-2")
    new = Vault(Path(v)).rows("usage.tsv", 4)[n0:]
    kinds = [(r[2], r[3]) for r in new]
    assert [k for k, _ in kinds].count("recall") == 2 and [k for k, _ in kinds].count("show") == 3, kinds
    hit = {s for k, s in kinds if k == "recall"}
    assert len(hit) == 1 and next(iter(hit)).startswith("echo-"), f"recall logged {hit} for five hits"
    assert len(use_days(v)[next(iter(hit))]) == 1 and len(use_days(v)["echo-2"]) == 1


def test_notes_used_once_a_month_never_become_forget_candidates(tmp_path, monkeypatch):
    """Ten notes are 200 days old; five are opened once a month. Only the five unused ones may be offered for forgetting."""
    v, slugs, *_ = calm_vault(tmp_path, n=10, day="2026-04-15")
    used = slugs[:5]
    for k in range(1, 8):
        at(monkeypatch, date(2026, 4, 15) + timedelta(days=30 * k))
        for s in used:
            sim.run(v, "show", s)
    at(monkeypatch, date(2026, 4, 15) + timedelta(days=210))
    cands = {c[0] for c in usage.forget_candidates(Vault(Path(v)), usage.today())}
    assert not cands & set(used) and cands == set(slugs[5:]), f"candidates after 210 days with 5 notes used monthly: {sorted(cands)}"


def test_parallel_sessions_lose_no_use_and_no_capture(tmp_path):
    """Four sessions work at once (recall, show, capture): every use row and every line arrives whole."""
    v, slugs, rng, vocab = calm_vault(tmp_path, n=4)
    for k in range(4):
        sim.write_note(v, f"par-{k}", "heat", "concept", f"quokka{k} zebra{k} mirror{k}", f"cue{k} marker{k}", f"Gist about quokka{k}.", "2026-10-01")
    sim.run(v, "sleep", "baseline")
    sim.run(v, "stats")
    code = ("import sys, time\nfrom scientific_brain.cli import main\ntime.sleep(max(0.0, float(sys.argv[1]) - time.time()))\n"
            "k = sys.argv[2]\nfor j in range(5):\n    main(['recall', 'quokka' + k, 'zebra' + k])\n    main(['show', 'par-' + k])\n"
            "    main(['capture', '-p', 'heat', 'session ' + k + ' line ' + str(j) + ' measured ' + str(j * 31)])\n")
    env = {**os.environ, "SB_VAULT": str(v), "SB_NO_UPDATE": "1", "SB_TODAY": "2026-11-02T10:00",
           "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    start = str(time.time() + 1.5)
    procs = [subprocess.Popen([sys.executable, "-c", code, start, str(k)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for k in range(4)]
    res = [(p.wait(timeout=60), p.stderr.read()) for p in procs]
    assert all(c == 0 for c, _ in res), res
    rows = [r for r in Vault(Path(v)).rows("usage.tsv", 4) if r[3].startswith("par-")]
    texts = {r[4] for r in inbox.lines(Vault(Path(v)))}
    assert len(rows) == 40 and all(r[1] == "work" and r[0] == "2026-11-02" for r in rows), f"use rows of 4 sessions: {len(rows)} of 40"
    assert len(texts) == 20 and len(inbox.lines(Vault(Path(v)))) == 20, f"lines captured by 4 sessions: {len(inbox.lines(Vault(Path(v))))} of 20"
    assert "\x00" not in (v / ".sb" / "inbox.tsv").read_text(encoding="utf-8")
