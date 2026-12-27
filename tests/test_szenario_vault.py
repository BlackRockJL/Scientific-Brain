"""Everyday scenarios of the vault itself: logs of every release side by side, junk in the logs, a damaged or stale index,
a self-update in the middle of a sleep, plugin and CLI of one release, a foreign vault, an import, real size, isolation.

Goals (everyday catalogue): Z6 everything heals without hand work, Z7 nothing is lost, Z8 an import brings no wave a
sleeper cannot clear in a week, Z9 hook < 1 s, `sleep plan` < 5 s, `stats` < 3 s at 2700 notes. Times are CPU seconds of
the process with a margin of 1.5 against noise. The big vault is built once per run and copied for each test.
"""
import contextlib
import difflib
import gc
import io
import json
import os
import random
import re
import shutil
import signal
import sqlite3
import string
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from itertools import accumulate
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import add_note, init_vault, make_vault, sb, write_log

from scientific_brain import __version__, update
from scientific_brain import index as ix
from scientific_brain.vault import SbError, Vault, find_vault

try:
    import fcntl
    import resource
except ImportError:  # not POSIX: the size tests are skipped
    fcntl = resource = None

ROOT = Path(__file__).resolve().parents[1]
PLUGIN, SRC = ROOT / "plugin", ROOT / "src"
DAY = date(2026, 11, 29)
NOW = "2026-11-29T12:00"
MARGIN = 1.5  # against noise on a loaded machine


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setenv("SB_TODAY", NOW)


@contextlib.contextmanager
def env(**kw):
    """Set environment variables for module fixtures, which run before the function fixtures of conftest."""
    old = {k: os.environ.get(k) for k in kw}
    os.environ.update({k: str(x) for k, x in kw.items()})
    try:
        yield
    finally:
        for k, x in old.items():
            os.environ.pop(k, None) if x is None else os.environ.__setitem__(k, x)


def build_env():
    return env(SB_TODAY=NOW, SB_NO_UPDATE="1")


def run_ok(v, *args):
    code, out, err = sb(v, *args)
    assert code == 0, f"sb {' '.join(args)} -> {code}\n{out}\n{err}"
    return out


def settle_index(root):
    """Close what is left open and fold the index log into its file, so that a copy of the vault is a clean copy."""
    gc.collect()
    f = Path(root) / ".sb" / "index.sqlite"
    if f.exists():
        db = sqlite3.connect(f)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.close()
    for ext in ("-wal", "-shm"):
        (f.parent / f"index.sqlite{ext}").unlink(missing_ok=True)


def clone(src, dst):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("index.sqlite-wal", "index.sqlite-shm"))


def due_at(out):
    return int(re.search(r"a sleep is due at (\d+)", out)[1])


def add_inbox(v, n, day=DAY - timedelta(days=1)):
    """n open inbox lines, as a flood of captures leaves them."""
    with open(Path(v) / ".sb" / "inbox.tsv", "a", encoding="utf-8") as f:
        f.writelines(f"f{i:05x}\t{day}\t_unsorted\tsrc\tcaptured line {i}\n" for i in range(n))


# ---------------------------------------------------------------- sleep.tsv of every release

GENS = ("g0", "g1", "g2", "g3", "g4", "g5", "cut")


def log_row(gen, at, **kw):
    """One sleep.tsv line as the release of that generation wrote it: g0 before 0.2.1 (date, counts, summary), g1 with
    the expired count, g2 with plan size and items left (0.2.1 to 0.3.5), g3 with parked notes (0.3.6), g4 with part
    columns and queues (0.3.7), g5 with held work (0.3.8); cut is a 0.3.8 row that ends after the left count."""
    f = dict(booked=8, prom=3, archive=0, create=1, veto=1, expired=0, size=20, left=2, park=0,
             summary="settled 8 lines (3 notes), 2 verified; x = 2, a;b, \"quoted\"", parts=((10, 10, 1), (10, 8, 0), (5, 2, 1)),
             queue=(3, 20, 0), held=(0, 0, 4))
    f.update(kw)
    head = [at, f["booked"], f["prom"], f["archive"], f["create"], f["veto"]]
    if gen == "g0":
        cols = head + [f["summary"]]
    else:
        cols = head + [f["expired"], f["summary"]]
        if gen != "g1":
            cols += [f["size"], f["left"]]
        if gen not in ("g1", "g2", "cut"):
            cols += [f["park"]]
        if gen in ("g4", "g5"):
            cols += [x for p in f["parts"] for x in p] + list(f["queue"])
        if gen == "g5":
            cols += list(f["held"])
        if gen == "cut":
            cols += [f["park"]] + [x for p in f["parts"] for x in p] + list(f["queue"]) + list(f["held"])
            cols = cols[:10]
    return "\t".join(map(str, cols))


def stamp(days_ago, hour=10, minute=30):
    return f"{DAY - timedelta(days=days_ago)}T{hour:02d}:{minute:02d}"


def mixed_log():
    """Two weeks of sleeps written by seven releases, then the odd rows a real file collects."""
    rows = []
    for i, gen in enumerate(["g0", "g0", "g1", "g1", "g2", "g2", "g2", "g3", "g3", "g4", "g4", "g5", "cut", "g5"]):
        days_ago = 14 - i
        rows.append(log_row(gen, str(DAY - timedelta(days=days_ago)) if gen in ("g0", "g1") else stamp(days_ago)))
    rows.insert(5, "")  # an empty line
    rows.insert(7, "garbage without tabs")
    rows.insert(9, "2026-11-20T10:00+01:00\t5\t2\t0\t0\t0\t0\ta row with a zone\t30\t3\t0")  # written on a machine with a zone
    return rows


def write_bytes_log(v, name, rows, tail=b""):
    (Path(v) / ".sb").mkdir(exist_ok=True)
    (Path(v) / ".sb" / name).write_bytes(b"\n".join(r.encode() for r in rows) + b"\n" + tail)


BATTERY = (("stats",), ("review",), ("sleep", "plan"), ("hook", "session-start"), ("recall", "heat"), ("check",), ("inbox",), ("map",))


def battery(v):
    """What a day's work calls; (exit code, stdout, stderr) per command."""
    return {args: sb(v, *args) for args in BATTERY}


def assert_same(want, got, label):
    """Every command of the battery answers alike; a failure lists only the lines that differ (-without, +with)."""
    report = []
    for args, (code, out, err) in got.items():
        if (code, out, err) != want[args]:
            diff = [x for x in difflib.unified_diff(want[args][1].splitlines(), out.splitlines(), lineterm="", n=0)
                    if x[:1] in "+-" and x[:3] not in ("+++", "---")]
            report.append(f"`sb {' '.join(args)}`: exit {want[args][0]} -> {code}; stderr {err[:100]!r}\n    " + "\n    ".join(d[:160] for d in diff[:6]))
    assert not report, f"{label}:\n" + "\n".join(report)


def test_every_command_reads_a_log_of_all_releases_and_the_next_sleep_heals_it(tmp_path, monkeypatch):
    """A sleep.tsv with rows of every release and the odd junk line: all commands run quietly, and one sleep later the rhythm is normal."""
    v = make_vault(tmp_path)
    write_bytes_log(v, "sleep.tsv", mixed_log(), tail=b"2026-11-2")
    for args, (code, out, err) in battery(v).items():
        assert code == 0 and "Traceback" not in out + err and err == "", (args, code, err)
    run_ok(v, "sleep", "begin")
    run_ok(v, "sleep", "plan")
    assert "slept" in run_ok(v, "sleep", "done", "mixed log, one sleep")
    last = (v / ".sb" / "sleep.tsv").read_text(encoding="utf-8").splitlines()[-1]
    assert last.count("\t") + 1 == 28, last  # the row of today has the full layout, whatever came before
    add_inbox(v, 250)
    assert "sleep due" not in run_ok(v, "hook", "session-start")  # an hour after a sleep nothing is due
    monkeypatch.setenv("SB_TODAY", f"{DAY}T18:30")
    assert "sleep due" in run_ok(v, "hook", "session-start")  # six hours later the flood is due


@pytest.mark.parametrize("gen", GENS)
@pytest.mark.parametrize("case", ["week-old", "hours-after", "next-day-flood", "next-day-quiet"])
def test_due_means_the_same_whatever_release_wrote_the_last_row(tmp_path, gen, case):
    """Whether a sleep is due depends on the clock and the waiting work, not on which release wrote the log."""
    if case == "hours-after" and gen in ("g0", "g1"):
        pytest.skip("rows before 0.2.1 carry a date only")
    v = make_vault(tmp_path)
    at = {"week-old": 9, "hours-after": 0, "next-day-flood": 1, "next-day-quiet": 1}[case]
    when = str(DAY - timedelta(days=at)) if gen in ("g0", "g1") else (f"{DAY}T10:00" if case == "hours-after" else stamp(at))
    write_log(v, "sleep.tsv", log_row(gen, when))
    if "flood" in case or case == "hours-after":
        add_inbox(v, 250)
    out = run_ok(v, "hook", "session-start")
    assert ("sleep due" in out) is (case in ("week-old", "next-day-flood")), (gen, case, out)


def test_the_same_history_gives_the_same_sleep_size_in_every_layout(tmp_path):
    """Three sleeps that left work, written in each release's layout, teach the same size: no column slips."""
    got = {}
    for gen in ("g2", "g3", "g4", "g5", "cut"):
        v = make_vault(tmp_path / gen)
        # the part columns of g4, g5 and cut carry the same history: size and left split over inbox and verify, both left
        # unfinished (time ran out), so they say what the total columns say (the default parts of log_row would not)
        write_log(v, "sleep.tsv", *(log_row(gen, stamp(d), size=s, left=left, parts=((s // 2, s // 2, left // 2),
                                                                                    (s - s // 2, s - s // 2, left - left // 2), (0, 0, 0)))
                                    for d, s, left in ((5, 40, 25), (4, 30, 12), (3, 25, 20))))
        got[gen] = due_at(run_ok(v, "stats"))
    assert len(set(got.values())) == 1, got


# ---------------------------------------------------------------- other logs: junk and columns of a later release

@pytest.fixture(scope="module")
def lived_src(tmp_path_factory):
    """A vault after three weeks: notes of every type, captures settled and waiting, a rename, vetoes, a sleep, a seed."""
    base = tmp_path_factory.mktemp("lived")
    with build_env():
        v = make_vault(base)
        kinds = ["finding", "concept", "derivation", "decision", "question", "source"]
        for i in range(14):
            created = (DAY - timedelta(days=10 + 9 * i)).isoformat()
            extra = {"created": created, "updated": created, **({"ref": f"10.1000/lived{i}"} if kinds[i % 6] == "source" else {})}
            add_note(v, f"lived-{i:02d}", project="heat", type=kinds[i % 6], title=f"Lived note {i} on heat", cue=f"cue {i} words",
                     gist=f"Gist: observation {i} about heat transfer.", extra=extra)
        os.environ["SB_TODAY"] = "2026-11-20T09:00"
        for k in range(4):
            run_ok(v, "capture", f"line {k} about a measured value under a condition", "-p", "heat", "-s", "src/ftcs.py")
        run_ok(v, "sleep", "baseline")
        os.environ["SB_TODAY"] = "2026-11-25T10:00"
        run_ok(v, "sleep", "begin")
        run_ok(v, "sleep", "plan")
        run_ok(v, "sleep", "veto", "lived-12", "the lived note 12 on heat is still needed for the paper")
        run_ok(v, "sleep", "unrelated", "lived-01", "lived-02", "share words only")
        run_ok(v, "rename", "lived-05", "lived-05b")
        line = next(r.split("\t")[0] for r in (v / ".sb" / "inbox.tsv").read_text(encoding="utf-8").splitlines() if "line 0" in r)
        run_ok(v, "inbox", "resolve", line, "--drop")
        run_ok(v, "sleep", "done", "dropped one line")
        os.environ["SB_TODAY"] = NOW
        sleeps = [log_row(g, str(DAY - timedelta(days=9 - i)) if g in ("g0", "g1") else stamp(9 - i)) for i, g in enumerate(GENS)]
        write_log(v, "sleep.tsv", *sleeps[:-1], log_row("g5", stamp(1), parts=((10, 10, 1), (10, 8, 0), (12, 12, 1)), held=(0, 0, 15), queue=(3, 20, 15)))
        d = (DAY - timedelta(days=3)).isoformat()
        write_log(v, "seeds.tsv", f"{d}\tlived-07\t0.8", f"{d}\tlived-08\t1.1")
        write_log(v, "listed.tsv", f"{d}\tlived-03\t1", f"{d}\tlived-04\t1")
        write_log(v, "again.tsv", f"{d}\tlived-06\t1", f"{d}\tlived-10\t1")
        write_log(v, "condense.tsv", f"{d}\tlived-09\t1")
        write_log(v, "unverifiable.tsv", f"{d}\tlived-03\tno sources\t1\t" + "0" * 40)
        for i in (2, 9):  # two notes edited after the baseline: unchecked work
            p = v / "notes" / "heat" / f"lived-{i:02d}.md"
            p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n\nA later sentence.\n", encoding="utf-8")
        for args in BATTERY:
            sb(v, *args)
        settle_index(v)
    return v


LOGS = ["inbox.tsv", "inbox-done.tsv", "usage.tsv", "vetoes.tsv", "unrelated.tsv", "unverifiable.tsv", "listed.tsv", "again.tsv", "condense.tsv",
        "renames.tsv", "seeds.tsv", "snapshot.tsv", "sleep.tsv"]
JUNK = [b"garbage", b"", b"\t\t\t", b"x\ty", b"2026-13-45\tbad\tbad", b"\xff\xfe\t\xc3\x28\t\x00", b"9" * 5000]


def spoil(path, how):
    """junk: broken lines in front, in the middle and behind; future: the newer half of the rows (the last one of sleep.tsv)
    carries two more columns, as the rows of a release that came after this one."""
    lines = path.read_bytes().split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    if how == "junk":
        mid = len(lines) // 2
        path.write_bytes(b"\n".join(JUNK + lines[:mid] + JUNK + lines[mid:] + JUNK + [b"2026-11-2"]))  # last line cut off, no newline
    else:
        n = 1 if path.name == "sleep.tsv" else (len(lines) + 1) // 2
        path.write_bytes(b"\n".join(lines[:-n] + [ln + b"\tFUTURE\tX2" for ln in lines[-n:]]) + b"\n")


@pytest.mark.parametrize("log", LOGS)
def test_junk_lines_in_a_log_change_nothing(tmp_path, lived_src, log):
    """Broken, foreign, binary and cut-off lines in any log: every command answers as without them, nothing is lost."""
    clean, dirty = tmp_path / "clean", tmp_path / "dirty"
    clone(lived_src, clean)
    clone(lived_src, dirty)
    assert (dirty / ".sb" / log).exists(), log
    spoil(dirty / ".sb" / log, "junk")
    assert_same(battery(clean), battery(dirty), f"junk lines in {log} change what sb answers")


@pytest.mark.parametrize("log", [x for x in LOGS if x != "inbox.tsv"])  # inbox.tsv ends in free text: a column behind it cannot be told apart
def test_a_column_added_by_a_later_release_is_not_glued_to_the_last_one(tmp_path, lived_src, log):
    """A later release appends columns to the rows; this release must read the old columns as before (0.3.6 read 0.3.7 rows wrong)."""
    clean, dirty = tmp_path / "clean", tmp_path / "dirty"
    clone(lived_src, clean)
    clone(lived_src, dirty)
    spoil(dirty / ".sb" / log, "future")
    assert_same(battery(clean), battery(dirty), f"two columns behind the newer rows of {log} change what sb answers")


# ---------------------------------------------------------------- first start

def test_a_new_empty_vault_works_from_the_first_call(tmp_path):
    """sb init, then every command on an empty vault, the first capture and the first sleep: no error, nothing due too early."""
    v = init_vault(tmp_path)
    for args in BATTERY:
        code, out, err = sb(v, *args)
        assert code == 0 and "Traceback" not in err, (args, code, err)
    assert run_ok(v, "hook", "session-start") == ""
    run_ok(v, "capture", "first measured value under its condition", "-s", "src/x.py")
    assert run_ok(v, "hook", "session-start") == ""  # one line is no reason for a sleep
    assert "inbox: 1 open" in run_ok(v, "stats")
    run_ok(v, "sleep", "begin")
    plan = run_ok(v, "sleep", "plan")
    line = re.search(r"`(\w+)`", plan)[1]
    run_ok(v, "inbox", "resolve", line, "--drop")
    assert "slept" in run_ok(v, "sleep", "done", "first sleep")
    assert "last sleep: 2026-11-29" in run_ok(v, "stats") and "inbox: 0 open" in run_ok(v, "stats")


def test_a_vault_without_its_sb_folder_starts_over_quietly(tmp_path, lived_src):
    """A fresh clone, or a deleted .sb: notes are found, the logs begin anew, no error."""
    v = tmp_path / "v"
    clone(lived_src, v)
    before = run_ok(v, "stats").splitlines()[:3]
    shutil.rmtree(v / ".sb")
    for args in BATTERY:
        code, out, err = sb(v, *args)
        assert code == 0 and err == "" and "Traceback" not in out, (args, err)
    assert run_ok(v, "stats").splitlines()[:3] == before
    assert "lived-03" in found(v, "observation")


# ---------------------------------------------------------------- index

def index_file(v):
    return Path(v) / ".sb" / "index.sqlite"


def found(v, term):
    return {ln.split()[0] for ln in run_ok(v, "recall", term, "-n", "20").splitlines() if ln and not ln.startswith(" ") and "[" in ln and "]" in ln}


@pytest.mark.parametrize("how", ["missing", "empty", "stray-wal"])
def test_a_missing_or_empty_index_comes_back_without_hand_work(tmp_path, lived_src, how):
    """The index is a cache: gone, empty or left with a stray log, the next call rebuilds it and finds every note."""
    v = tmp_path / "v"
    clone(lived_src, v)
    want, head = found(v, "observation"), run_ok(v, "stats").splitlines()[:3]
    for f in index_file(v).parent.glob("index.sqlite*"):
        f.unlink()
    if how == "empty":
        index_file(v).write_bytes(b"")
    if how == "stray-wal":
        (index_file(v).parent / "index.sqlite-wal").write_bytes(b"\x00" * 4096)
    code, out, err = sb(v, "recall", "observation", "-n", "20")
    assert code == 0 and "Traceback" not in err, err
    assert found(v, "observation") == want and len(want) >= 10
    assert sb(v, "recall", "observation")[2] == ""  # healthy again, quiet
    assert run_ok(v, "stats").splitlines()[:3] == head


def test_changes_made_outside_sb_are_found_by_the_next_call(tmp_path, lived_src):
    """An editor, git or a file manager adds, removes, moves and rewrites notes: search and stats follow, also when the old mtime comes back."""
    v = tmp_path / "v"
    clone(lived_src, v)
    assert "lived-00" in found(v, "observation")
    add_note(v, "from-outside", project="heat", gist="Gist: a zeppelin observed from outside.", extra={"created": "2026-11-28", "updated": "2026-11-28"})
    (v / "notes" / "heat" / "lived-01.md").unlink()
    shutil.move(v / "notes" / "heat" / "lived-02.md", v / "notes" / "_general" / "lived-02.md")
    p = v / "notes" / "heat" / "lived-03.md"
    st = p.stat()
    p.write_text(p.read_text(encoding="utf-8").replace("observation 3", "a pelican observation 3"), encoding="utf-8")
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns - 7 * 86400 * 10**9))  # rsync -t, git checkout: an older time than before
    assert "from-outside" in found(v, "zeppelin")
    assert "lived-01" not in found(v, "observation")
    assert "lived-03" in found(v, "pelican")
    rows = run_ok(v, "recall", "observation", "-n", "20")
    assert re.search(r"lived-02\s+\[\w+, _general\]", rows)
    assert "notes: 22," in run_ok(v, "stats") and "_general 2" in run_ok(v, "stats")
    assert "lived-02" in sb(v, "check")[1]  # the moved note no longer matches its folder, and check says so


def test_hooks_still_answer_while_another_process_holds_the_index(tmp_path, lived_src, monkeypatch):
    """A long index write in another session: session-start stays quiet and returns, after-edit still checks the edited note."""
    monkeypatch.setattr(ix, "LOCK_WAIT", 0.2)
    v = tmp_path / "v"
    clone(lived_src, v)
    run_ok(v, "stats")
    add_note(v, "late-note", project="heat", gist="Gist: late.", extra={"created": "2026-11-28", "updated": "2026-11-28"})
    lock = sqlite3.connect(index_file(v), isolation_level=None)
    lock.execute("PRAGMA journal_mode=WAL")
    lock.execute("BEGIN IMMEDIATE")
    try:
        t = time.perf_counter()
        code, out, err = sb(v, "hook", "session-start")
        assert code == 0 and "Traceback" not in err and time.perf_counter() - t < 5, (code, err)
        good = add_note(v, "edited-fine", project="heat", gist="Gist: fine.", extra={"created": "2026-11-28", "updated": "2026-11-28"})
        bad = add_note(v, "edited-bad", project="heat", drop=("cue",), extra={"created": "2026-11-28", "updated": "2026-11-28"})
        results = []
        for p in (good, bad):
            monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_input": {"file_path": str(p)}})))
            results.append(sb(v, "hook", "after-edit"))
    finally:
        lock.execute("ROLLBACK")
        lock.close()
    assert results[0][0] == 0 and results[0][1] == ""
    assert results[1][0] == 2 and "edited-bad" in results[1][2]


# ---------------------------------------------------------------- update and plugin

def fake_update(monkeypatch, case):
    """The outside world of `sleep begin`: a newer release, and the ways its installation goes wrong."""
    calls = []

    def run(args, timeout):
        calls.append(args)
        if case == "no-git":
            raise FileNotFoundError(args[0])
        if case == "denied":
            raise PermissionError(args[0])
        if args[0] == "git":
            return SimpleNamespace(stdout=f"{'a' * 40}\trefs/tags/v99.0.0\n", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=1 if case == "install-fails" else 0)
    monkeypatch.setattr(update, "_run", run)
    monkeypatch.setattr(update, "_direct_url", lambda: {"url": "https://example.org/x", "vcs_info": {"requested_revision": None}})
    monkeypatch.setattr(update.shutil, "which", lambda n: f"/bin/{n}")
    monkeypatch.setattr(update.sys, "prefix", "pipx/venvs/scientific-brain")
    monkeypatch.setattr(update.metadata, "version", lambda n: __version__)
    monkeypatch.delenv("SB_NO_UPDATE")
    return calls


@pytest.mark.parametrize("case", ["installed", "install-fails", "no-git", "denied"])
def test_an_update_at_the_start_of_a_sleep_never_stops_it(tmp_path, monkeypatch, case):
    """Whatever the self-update does or fails to do, the sleep begins, says so in a line, runs on and ends with a full row."""
    calls = fake_update(monkeypatch, case)
    v = make_vault(tmp_path)
    out = run_ok(v, "sleep", "begin")
    assert calls and "sleep started" in out
    assert re.search(r"sb updated|update|release", out.split("sleep started", 1)[1]), out  # a note, not silence
    assert (v / ".sb" / "sleeping").exists()
    run_ok(v, "sleep", "plan")
    assert "slept" in run_ok(v, "sleep", "done", f"update case {case}")
    assert not (v / ".sb" / "sleeping").exists()
    assert (v / ".sb" / "sleep.tsv").read_text(encoding="utf-8").splitlines()[-1].count("\t") + 1 == 28
    assert "last sleep: 2026-11-29" in run_ok(v, "stats")


@pytest.mark.parametrize("marker", ["day only", "lines without count", "lines with a later column"])
def test_a_sleep_begun_by_an_older_release_is_ended_by_the_newer_one(tmp_path, marker):
    """pipx replaces the CLI while the sleeper works: the marker of the old release must still end in a normal sleep row."""
    v = make_vault(tmp_path)
    run_ok(v, "sleep", "begin")
    run_ok(v, "sleep", "plan")
    first = f"{DAY}\n"
    body = {"day only": "", "lines without count": "work\tverify:scheme-choice\nplanned\tscheme-choice\nverified\tscheme-choice\n",
            "lines with a later column": "work\tverify:scheme-choice\t0\textra\nverified\tscheme-choice\t0\textra\n"}[marker]
    (v / ".sb" / "sleeping").write_text(first + body, encoding="utf-8")
    code, out, err = sb(v, "sleep", "done", "ended by the newer release")
    assert code == 0 and "slept" in out and "Traceback" not in err, (out, err)
    assert not (v / ".sb" / "sleeping").exists()
    code, out, err = sb(v, "stats")
    assert code == 0 and "last sleep: 2026-11-29" in out


def frontmatter(path):
    text = path.read_text(encoding="utf-8")
    block = text.split("---\n")[1]
    return {k.strip(): x.strip() for k, x in (ln.split(":", 1) for ln in block.splitlines() if ":" in ln)}, text.split("---\n", 2)[2]


def test_plugin_and_cli_are_one_release():
    """The plugin of the same tag as the CLI: plugin.json, its install hint and `sb --version` name one version."""
    meta = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert meta["version"] == __version__
    assert f"refs/tags/v{__version__}" in meta["description"], meta["description"]
    pin = re.findall(r"refs/tags/v(\d+\.\d+\.\d+)", meta["description"])
    assert pin == [__version__]
    r = subprocess.run([sys.executable, "-m", "scientific_brain.cli", "--version"], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(SRC)}, timeout=30)
    assert r.stdout.strip() == f"sb {meta['version']}"


@pytest.mark.parametrize("plugin_version,notice", [("0.3.1", True), ("9.9.9", True), (__version__, False)])
def test_a_plugin_of_another_release_than_the_cli_is_noticed_at_session_start(tmp_path, plugin_version, notice):
    """The plugin stayed 5 to 8 days behind the CLI unnoticed once: the hook, which knows both, says so, and only then."""
    plugin = tmp_path / "plugin"
    shutil.copytree(PLUGIN, plugin)
    meta = plugin / ".claude-plugin" / "plugin.json"
    meta.write_text(re.sub(r'"version": "[^"]+"', f'"version": "{plugin_version}"', meta.read_text(encoding="utf-8")), encoding="utf-8")
    v = make_vault(tmp_path)
    r = subprocess.run([sys.executable, "-m", "scientific_brain.cli", "hook", "session-start"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(SRC), "SB_VAULT": str(v), "SB_TODAY": NOW, "CLAUDE_PLUGIN_ROOT": str(plugin)})
    said = "plugin" in r.stdout.lower() and plugin_version in r.stdout and __version__ in r.stdout
    assert r.returncode == 0 and said is notice, (plugin_version, r.stdout, r.stderr)


def test_the_hook_events_of_the_plugin_and_the_cli_are_the_same():
    """Every event the plugin forwards is one `sb hook` knows, and every event `sb hook` knows is wired in the plugin."""
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    wired = {re.search(r"sb-hook\.sh (\S+)", h["command"])[1] for group in hooks.values() for g in group for h in g["hooks"]}
    r = subprocess.run([sys.executable, "-m", "scientific_brain.cli", "hook", "no-such-event"], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(SRC)}, timeout=30)
    known = set(re.findall(r"[a-z]+(?:-[a-z]+)*", r.stderr.split("choose from", 1)[1])) if "choose from" in r.stderr else set()
    assert wired == known, (wired, known, r.stderr)
    script = (PLUGIN / "scripts" / "sb-hook.sh").read_text(encoding="utf-8")
    assert 'sb hook "$1"' in script


def test_a_plugin_event_the_cli_does_not_know_is_named_not_swallowed():
    """A newer plugin calls an event this CLI lacks: the message names the event and the ones this CLI knows."""
    r = subprocess.run([sys.executable, "-m", "scientific_brain.cli", "hook", "future-event"], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(SRC), "SB_VAULT": str(SRC)}, timeout=30)
    assert r.returncode != 0 and "future-event" in r.stderr and "after-edit" in r.stderr and "Traceback" not in r.stderr


def test_the_sleeper_has_every_tool_its_instructions_ask_for():
    """sleeper.md says 'start one stronger subagent': its tools line must contain the tool that starts one (V12)."""
    meta, text = frontmatter(PLUGIN / "agents" / "sleeper.md")
    tools = {t.strip() for t in meta["tools"].split(",")}
    asks = {"Agent": r"sub-?agent", "WebSearch": r"web search|search the web", "WebFetch": r"fetch (a|the) (page|url)"}
    missing = [t for t, pat in asks.items() if re.search(pat, text, re.I) and not ({t} | ({"Task"} if t == "Agent" else set())) & tools]
    assert not missing, f"sleeper.md asks for {missing} but lists tools: {sorted(tools)}"
    assert {"Bash", "Read", "Edit", "Write"} <= tools  # the plan, the notes and the log


def test_skills_and_cli_texts_name_only_skills_and_agents_that_exist():
    """Each 'the <name> skill' in the CLI, the rules and the skills is a skill of the plugin, and the agent a skill starts exists."""
    skills = {p.name for p in (PLUGIN / "skills").iterdir()}
    for f in [*SRC.joinpath("scientific_brain").glob("*.py"), SRC / "scientific_brain" / "RULES.md", *PLUGIN.glob("skills/*/SKILL.md")]:
        for name in re.findall(r"\b[Tt]he `?(\w+)`? skill", f.read_text(encoding="utf-8")):
            assert name in skills, (f.name, name, sorted(skills))
    for f in PLUGIN.glob("skills/*/SKILL.md"):
        for plugin, agent in re.findall(r"`([\w-]+):([\w-]+)`", f.read_text(encoding="utf-8")):
            assert plugin == json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"], f
            assert frontmatter(PLUGIN / "agents" / f"{agent}.md")[0]["name"] == agent


def _walk(parser):
    import argparse
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            return act.choices
    return {}


def test_every_sb_command_in_the_readme_and_the_design_notes_exists():
    """What the user reads (README, docs) names only commands and options this CLI has."""
    import argparse
    from scientific_brain import cli

    class Got(Exception):
        pass

    def grab(self, *a, **k):
        raise Got(self)

    orig, bad, spans = argparse.ArgumentParser.parse_args, [], 0
    argparse.ArgumentParser.parse_args = grab
    try:
        cli.main([])
    except Got as g:
        top = g.args[0]
    finally:
        argparse.ArgumentParser.parse_args = orig
    for f in (ROOT / "README.md", *(ROOT / "docs").glob("*.md")):
        for span in re.findall(r"`(sb [^`\n]+)`", f.read_text(encoding="utf-8")):
            words, path, chain = span.split()[1:], top, [top]
            spans += 1
            for w in words:
                if w in _walk(path):
                    path = _walk(path)[w]
                    chain.append(path)
                else:
                    break
            if words and re.match(r"[a-z]", words[0]) and len(chain) == 1:
                bad.append((f.name, span, "unknown command"))
                continue
            known = {o for p in chain for a in p._actions for o in a.option_strings}
            bad += [(f.name, span, fl) for fl in re.findall(r"(?<![\w-])(--?[a-zA-Z][\w-]*)", " ".join(words)) if fl not in known]
    assert spans > 10 and not bad, bad


def test_the_worst_case_of_the_self_update_fits_the_timeout_the_sleeper_is_told_to_use():
    """The update at the start of a sleep waits at most the sum of its own time limits; the sleeper's Bash timeout must be above it."""
    import ast
    tree = ast.parse((SRC / "scientific_brain" / "update.py").read_text(encoding="utf-8"))
    limits = [c.args[1].value for c in ast.walk(tree) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "_run" and len(c.args) > 1
              and isinstance(c.args[1], ast.Constant)]
    told = int(re.search(r"timeout of (\d+) ms", (PLUGIN / "agents" / "sleeper.md").read_text(encoding="utf-8"))[1]) / 1000
    assert limits and sum(limits) < told, (limits, sum(limits), told)


# ---------------------------------------------------------------- foreign vault

def foreign(tmp_path, n=120, raised=True, extra_toml=""):
    """A vault from a colleague who writes longer: 20-word titles, 11 links, 700-word bodies, limits raised in its sb.toml."""
    root = init_vault(tmp_path)
    if raised:
        toml = (root / "sb.toml").read_text(encoding="utf-8")
        for k, old, new in (("title_words", 16, 22), ("body_words", 600, 900), ("links", 8, 12)):
            assert f"{k} = {old}" in toml
            toml = toml.replace(f"{k} = {old}", f"{k} = {new}")
        (root / "sb.toml").write_text(toml + extra_toml, encoding="utf-8")
    rng = random.Random(3)
    slugs = [f"fn-{i:03d}" for i in range(n)]
    for i, s in enumerate(slugs):
        body = "\n" + " ".join(f"w{rng.randrange(4000)}" for _ in range(700)) + "\n\n## Links\n" + "".join(
            f"- [[{x}]] because\n" for x in rng.sample([x for x in slugs if x != s], 11))
        add_note(root, s, project="lab", title=" ".join(f"t{rng.randrange(900)}" for _ in range(19)) + f" n{i}", cue=f"cue {i}",
                 gist=f"Gist: note {i}.", body=body, extra={"created": "2026-11-01", "updated": "2026-11-01"})
    return root


def test_a_foreign_vault_with_raised_limits_is_clean(tmp_path):
    """Notes that exceed the default limits but not the vault's own: check, stats, plan and the hooks report no error."""
    v = foreign(tmp_path)
    code, out, err = sb(v, "check")
    assert code == 0 and "0 errors" in out, out[-300:]
    for args in (("stats",), ("sleep", "plan"), ("hook", "session-start"), ("recall", "note")):
        assert sb(v, *args)[0] == 0, args


def test_raised_limits_survive_an_old_sb_toml_beside_them(tmp_path):
    """An sb.toml from an earlier release (retired sections, a key that is no longer read) next to raised limits: still no error."""
    v = foreign(tmp_path, n=40, extra_toml="min_coverage = 0.4\n\n[lifecycle]\nnew_per_day = 9\n\n[activation]\nx = 1\n")
    code, out, err = sb(v, "check")
    assert code == 0 and "0 errors" in out, out[-400:]
    assert sb(v, "stats")[0] == 0


def test_a_vault_that_breaks_the_default_limits_does_not_block_other_edits(tmp_path, monkeypatch):
    """Without raised limits the foreign vault has hundreds of errors: they are listed, but the hooks stay quiet about notes not edited."""
    v = foreign(tmp_path, n=60, raised=False)
    code, out, err = sb(v, "check")
    assert code == 1 and "180 errors" in out and out.count("[limits]") >= 180, out[-200:]
    assert sb(v, "hook", "session-start")[1].count("error") == 0
    p = add_note(v, "short-one", project="lab", gist="Gist: short.", extra={"created": "2026-11-28", "updated": "2026-11-28"})
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_input": {"file_path": str(p)}})))
    assert sb(v, "hook", "after-edit") == (0, "", "")


# ---------------------------------------------------------------- import: no wave

def import_vault(tmp_path, n=2000):
    """n notes imported at once from years of work: all old, none used."""
    root = init_vault(tmp_path)
    rng = random.Random(5)
    kinds = ["finding"] * 9 + ["concept"] * 8 + ["source"] * 3 + ["derivation"] * 3 + ["question"] * 2 + ["decision"] * 2
    for i in range(n):
        t = rng.choice(kinds)
        d = (DAY - timedelta(days=rng.randint(100, 1500))).isoformat()
        add_note(root, f"imp-{i:04d}", project=rng.choice(["SW", "EDT", "mini"]), type=t, title=f"Imported note {i}", cue=f"cue {i}",
                 gist=f"Gist: imported {i}.", extra={"created": d, "updated": d, **({"ref": f"10.1000/imp{i}"} if t == "source" else {})})
    return root


def forget_curve(root, days):
    """Notes that have faded after d days without any use, for each d."""
    from scientific_brain import usage
    v, out = Vault(root), {}
    for d in days:
        out[d] = len(usage.forget_candidates(v, DAY + timedelta(days=d)))
    return out


# A sleeper clears about 15 items per sleep (median of the real log), with about 11 sleeps a week; forget gets at most
# half of that, so a week with more than 80 new candidates is a wave it cannot clear.
WEEK_FORGET = 80


@pytest.mark.parametrize("seed_days", [365, 400])
def test_z8_an_import_with_a_seed_fades_one_by_one(tmp_path, seed_days):
    """`sleep baseline --seed N` after an import of 2000 notes: no week brings more forget candidates than a sleeper clears."""
    root = import_vault(tmp_path)
    run_ok(root, "sleep", "baseline", "--seed", str(seed_days))
    days = list(range(0, 92, 7))
    curve = forget_curve(root, days)
    weeks = {d: curve[d] - curve[p] for p, d in zip(days, days[1:])}
    table = ", ".join(f"d{d}: {c}" for d, c in curve.items())
    assert curve[0] <= WEEK_FORGET, f"candidates right after the import: {table}"
    assert max(weeks.values()) <= WEEK_FORGET, f"candidates added per week (limit {WEEK_FORGET}): {weeks}; cumulative {table}"


def test_z8_an_import_without_a_seed_does_not_flood_the_forget_queue(tmp_path):
    """The plain `sleep baseline` after an import (no --seed): the old notes are not all forgettable on the first day."""
    root = import_vault(tmp_path, n=600)
    run_ok(root, "sleep", "baseline")
    curve = forget_curve(root, [0, 7])
    assert curve[0] <= WEEK_FORGET, f"{curve[0]} of 600 imported notes are forget candidates on day 0 (limit {WEEK_FORGET} for a week)"


# ---------------------------------------------------------------- real size

MIX = {"concept": 956, "finding": 716, "source": 358, "derivation": 300, "question": 238, "decision": 151}
PROJECTS = {"SW": 726, "EDT": 549, "laminates": 215, "mini": 189, "LLG": 187, "homKIT": 137, "_general": 59}


def pseudo_words(rng, n):
    seen = set()
    while len(seen) < n:
        seen.add("".join(rng.choices(string.ascii_lowercase, k=rng.randint(4, 11))))
    words = sorted(seen)
    rng.shuffle(words)
    return words, list(accumulate(1 / (i + 3) for i in range(n)))


SYLLABLES = "ba be bi bo da de di do fa fe fi ga ge gi ha he hi ka ke ki la le li lo ma me mi mo na ne ni no pa pe pi ra re ri ro sa se si so ta te ti to ve vi zu".split()
ENDINGS = "ung keit heit ation ierung lich isch tion ment ing ent er en es ter tat".split()


def natural_words(rng, n):
    """Words built from the syllables and endings of German and English, so that their trigrams recur across the vocabulary
    as they do in prose; a random string of letters has hardly a trigram in common with another, which is why a vault of
    those answers every index question quickly (the real vault, 22 to 50 ms)."""
    seen = set()
    while len(seen) < n:
        seen.add("".join(rng.choices(SYLLABLES, k=rng.randint(1, 3))) + rng.choice(ENDINGS if rng.random() < 0.8 else "snet"))
    words = sorted(seen)
    rng.shuffle(words)
    return words, list(accumulate(1 / (i + 3) for i in range(n)))


def build_big(root, natural=False):
    """2719 notes in the real mix of types and projects, 430 words each, 6 links each, a use for nearly every note, a
    working inbox; all checked once (baseline), then 25 edited: the verify queue of a normal day. Words are random
    strings, or with natural=True built from syllables so that the trigram lists of the index are as long as in prose."""
    rng = random.Random(1)
    make = natural_words if natural else pseudo_words
    gw, gc = make(rng, 20000)
    dom = {p: make(rng, 800) for p in PROJECTS}
    types = [t for t, c in MIX.items() for _ in range(c)]
    projs = [p for p, c in PROJECTS.items() for _ in range(c)]
    projs += ["SW"] * (len(types) - len(projs))
    rng.shuffle(types)
    rng.shuffle(projs)
    slugs = [f"{t[:3]}-{i:04d}" for i, t in enumerate(types)]
    root = init_vault(root.parent, root.name)

    def text(p, k):
        dw, dc = dom[p]
        return [rng.choices(dw, cum_weights=dc)[0] if rng.random() < 0.65 else rng.choices(gw, cum_weights=gc)[0] for _ in range(k)]
    for i, (t, s, p) in enumerate(zip(types, slugs, projs)):
        links = [x for x in rng.sample(slugs, 7) if x != s][:6]
        paras = [" ".join(text(p, 45)) + "." for _ in range(rng.randint(7, 11))]
        body = "\n" + "\n\n".join(paras) + "\n\n## Links\n" + "".join(f"- [[{x}]] because\n" for x in links)
        d = (DAY - timedelta(days=rng.randint(1, 120))).isoformat()
        add_note(root, s, project=p, type=t, title=" ".join(text(p, 5)) + f" zq{i}", cue=" ".join(text(p, 3)), gist=" ".join(text(p, 14)) + ".",
                 body=body, extra={"created": d, "updated": d, **({"ref": f"10.1000/{s}"} if t == "source" else {})})
    sbd = root / ".sb"
    sbd.mkdir(exist_ok=True)
    (sbd / "usage.tsv").write_text("".join(f"{DAY - timedelta(days=rng.randint(0, 60))}\twork\tshow\t{s}\n" for s in slugs if rng.random() < 0.985),
                                   encoding="utf-8")
    write_log(root, "inbox.tsv", *(f"{i:06x}\t{DAY - timedelta(days=rng.randint(0, 20))}\t_unsorted\tsrc\tcaptured line {i}" for i in range(52)))
    write_log(root, "inbox-done.tsv", *(f"{i:06x}\t{DAY}\tdropped" for i in range(12, 52)))
    run_ok(root, "sleep", "baseline")
    for s in slugs[:25]:
        p = next((root / "notes").rglob(f"{s}.md"))
        p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n\nAn added sentence.\n", encoding="utf-8")
    run_ok(root, "stats")  # the index sees the edits
    settle_index(root)


@pytest.fixture(scope="module")
def big_source(tmp_path_factory):
    """The big vault, built once per run by whichever worker needs it first and shared through a lock."""
    if resource is None:
        pytest.skip("needs POSIX locks and rlimits")
    base = tmp_path_factory.getbasetemp()
    shared = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "sb-big-vault"
    shared.mkdir(exist_ok=True)
    with open(shared / "lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (shared / "ready").exists():
            with build_env():
                build_big(shared / "vault")
            (shared / "ready").write_text("ok")
    return shared / "vault"


@pytest.fixture
def big(big_source, tmp_path):
    dst = tmp_path / "big"
    clone(big_source, dst)
    return dst


@pytest.fixture(scope="module")
def prose_source(tmp_path_factory):
    """The big vault once more, with words built from syllables (`natural_words`): the trigram lists of its index are as long
    as in prose, which is where an index question costs 22 to 50 ms and a plan of 50 of them most of its time (Z9, 29 November)."""
    if resource is None:
        pytest.skip("needs POSIX locks and rlimits")
    base = tmp_path_factory.getbasetemp()
    shared = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "sb-prose-vault"
    shared.mkdir(exist_ok=True)
    with open(shared / "lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (shared / "ready").exists():
            with build_env():
                build_big(shared / "vault", natural=True)
            (shared / "ready").write_text("ok")
    return shared / "vault"


@pytest.fixture
def prose(prose_source, tmp_path):
    dst = tmp_path / "prose"
    clone(prose_source, dst)
    return dst


WRAP = ("import resource, runpy, sys\nn = int(sys.argv[1])\nresource.setrlimit(resource.RLIMIT_CPU, (n, n + 5))\nsys.argv = ['sb'] + sys.argv[2:]\n"
        "runpy.run_module('scientific_brain.cli', run_name='__main__')\n")


def timed(vault, *args, stdin=None, cpu_limit=10, today=NOW):
    """Run sb in its own process, as a hook does, under a CPU limit; returns (cpu seconds, return code, stdout, stderr). A process
    over the limit is killed by the system, so a slow command costs at most cpu_limit seconds of the test."""
    e = {k: x for k, x in os.environ.items() if k != "SB_VAULT"}
    e.update(SB_VAULT=str(vault), SB_TODAY=today, SB_NO_UPDATE="1", PYTHONPATH=str(SRC))
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    r = subprocess.run([sys.executable, "-c", WRAP, str(cpu_limit), *args], input=stdin, env=e, capture_output=True, text=True,
                       timeout=cpu_limit * 6 + 60)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, r.returncode, r.stdout, r.stderr


def sleeps_ago(v, hours):
    now = datetime.fromisoformat(NOW)
    write_log(v, "sleep.tsv", *(log_row("g5", (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")) for h in hours))


def assert_plan_within(v, limit, case):
    cpu, code, out, err = timed(v, "sleep", "plan", cpu_limit=int(limit * MARGIN) + 1)
    assert code not in (-signal.SIGXCPU, -signal.SIGKILL), f"sleep plan ({case}) used more than {int(limit * MARGIN) + 1} s of CPU and was stopped; limit {limit} s (Z9)"
    assert code == 0, err
    assert cpu <= limit * MARGIN, f"sleep plan ({case}) took {cpu:.1f} s CPU at 2719 notes; limit {limit} s with margin {MARGIN}"


def test_z9_the_hooks_take_under_a_second_at_real_size(big):
    """session-start and after-edit at 2719 notes: the quickest of three runs each stays under one second."""
    note = next((big / "notes").rglob("*.md"))
    event = json.dumps({"tool_input": {"file_path": str(note)}})
    start = [timed(big, "hook", "session-start") for _ in range(3)]
    edit = [timed(big, "hook", "after-edit", stdin=event) for _ in range(3)]
    assert all(r[1] == 0 for r in start + edit), [r[1:] for r in start + edit]
    assert min(r[0] for r in start) < 1.0 and min(r[0] for r in edit) < 1.0, \
        f"session-start {[round(r[0], 2) for r in start]} s, after-edit {[round(r[0], 2) for r in edit]} s CPU (limit 1 s)"


def test_z9_stats_takes_under_three_seconds_at_real_size(big):
    cpu, code, out, err = timed(big, "stats")
    assert code == 0 and "notes: 2719" in out, (out, err)
    assert cpu <= 3.0 * MARGIN, f"stats took {cpu:.1f} s CPU at 2719 notes (limit 3 s)"


def test_z9_the_plan_after_a_normal_day_takes_under_five_seconds(big):
    """Last sleep ten hours ago, 25 edited notes waiting: the plan the sleeper asks for."""
    sleeps_ago(big, [250, 120, 50, 10])
    assert_plan_within(big, 5.0, "last sleep 10 hours ago")


def test_z9_the_plan_after_two_weeks_without_a_sleep_takes_under_five_seconds(big):
    """A holiday: the last sleep is 14 days back, so about half of the notes are compared with their neighbours again."""
    sleeps_ago(big, [400, 336])
    assert_plan_within(big, 5.0, "last sleep 14 days ago")


def test_z9_the_plan_after_a_month_without_a_sleep_takes_under_five_seconds(big):
    """A long break: the last sleep is 31 days back, every note is compared with its neighbours again and a wave of notes has
    faded (audit 29 November: 36 to 57 s at 2723 notes)."""
    sleeps_ago(big, [1000, 744])
    assert_plan_within(big, 5.0, "last sleep 31 days ago")


def test_z9_the_plan_over_prose_like_text_takes_under_five_seconds(prose):
    """The normal day of the first Z9 test on words whose trigrams recur, as in prose (real vault: 4.7 s CPU on average,
    33 of 101 plans over 5 s in steady operation)."""
    sleeps_ago(prose, [250, 120, 50, 10])
    assert_plan_within(prose, 5.0, "prose-like words, last sleep 10 hours ago")


def test_z9_the_plan_over_prose_like_text_after_a_month_takes_under_five_seconds(prose):
    sleeps_ago(prose, [1000, 744])
    assert_plan_within(prose, 5.0, "prose-like words, last sleep 31 days ago")


def test_z9_the_first_plan_after_an_import_takes_under_five_seconds(big):
    """The first sleep on a vault that has never slept compares every note with the others."""
    (big / ".sb" / "sleep.tsv").unlink(missing_ok=True)
    assert_plan_within(big, 5.0, "never slept")


def test_z9_a_lost_index_is_rebuilt_inside_the_hook_timeout(big):
    """The session-start hook that finds no index builds it at real size, and the hook's own timeout (hooks.json) is not reached."""
    for f in index_file(big).parent.glob("index.sqlite*"):
        f.unlink()
    limit = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]["timeout"]
    cpu, code, out, err = timed(big, "hook", "session-start", cpu_limit=limit)
    assert code == 0 and cpu < limit / 2, f"rebuilding the index took {cpu:.1f} s CPU, the hook timeout is {limit} s"


def per_term_reference(idx, terms, cover, limit=5):
    """What `Index.search` gave before it read the coverage from the ranked rows: the ranked rows filtered by the counts of one
    index scan for each term (`_hits`)."""
    good, _ = ix.prepare(terms, True)
    w, args = idx._where(("notes",), None)
    cov = idx._hits(good, [], ("notes",), None)
    need = idx._need(good, cover)
    cur = idx.db.execute(f"SELECT rowid, rslug, project, type, location, rtitle, rgist, rcue FROM fts WHERE fts MATCH ? AND {w}"
                         f" ORDER BY {ix.RANK}, rslug, project, location", (ix.COLS + "(" + " OR ".join(map(ix.quote_term, good)) + ")", *args))
    return [r[1:] for r in cur if need <= 1 or cov[r[0]] >= need][:limit]


def test_a_search_with_coverage_returns_what_one_index_scan_per_term_counts(prose):
    """The coverage is read from the rows in the order of their rank, not counted by a scan of the index for every term (eight
    scans a question): same rows, same order, at every coverage."""
    rng = random.Random(5)
    idx = ix.Index(Vault(prose))
    idx.refresh()
    notes = sorted((prose / "notes").rglob("*.md"))
    found = 0
    for _ in range(25):
        words = sorted(set(re.findall(r"[a-z]{4,}", rng.choice(notes).read_text(encoding="utf-8"))))
        terms = rng.sample(words, 8)
        for cover in (0.2, 0.5, 1.0):
            got = idx.search(terms, ("notes",), None, 5, cover)[0]
            assert got == per_term_reference(idx, terms, cover), (terms, cover)
            found += bool(got)
    assert found > 30, "the queries find too little to show anything"


def test_a_term_in_text_that_fold_left_in_capitals_still_counts_for_the_coverage(tmp_path):
    """NFKD turns the superscript T of F^T into a capital T after the lower casing; the tokenizer reads capitals as lower case,
    so the index finds `ftx` there and the coverage check on the rows has to as well."""
    v = init_vault(tmp_path)
    add_note(v, "con-transpose", type="concept", project="heat", title="Matrix transpose", cue="transpose",
             gist="The transpose of a matrix.", body="\nThe product F\u1d40x equals the tail.\n")
    idx = ix.Index(Vault(v))
    idx.refresh()
    assert idx.count(["ftx", "tail"], ("notes",)) == 1
    assert [r[0] for r in idx.search(["ftx", "tail"], ("notes",), None, 5, 1.0)[0]] == ["con-transpose"]


def fts_segments(vault) -> int:
    """Number of FTS5 segments of the index (the structure record, row 10 of fts_data: a 4-byte cookie, then the varints for
    the levels, the segments and the write counter)."""
    db = sqlite3.connect(index_file(vault))
    try:
        block = db.execute("SELECT block FROM fts_data WHERE id=10").fetchone()[0]
    finally:
        db.close()
    i = 4
    out = []
    for _ in range(2):
        v = 0
        for k in range(9):
            c = block[i]
            i += 1
            v = (v << 8 | c) if k == 8 else (v << 7 | c & 0x7F)
            if k == 8 or not c & 0x80:
                break
        out.append(v)
    return out[1]


def test_an_index_built_from_nothing_is_merged_into_one_segment(prose):
    """A query reads every segment of a trigram's list; an index built in one transaction holds 23 of them at 2700 notes unless
    it is merged (a ranked question 40 % slower, a plan 1.5 s: Z9, 29 November)."""
    for f in index_file(prose).parent.glob("index.sqlite*"):
        f.unlink()
    ix.Index(Vault(prose)).refresh()
    assert fts_segments(prose) == 1


def test_a_sleep_begins_with_the_index_merged_into_one_segment(tmp_path):
    """Every edit adds a segment; the plan that follows `sleep begin` asks the index some fifty questions, so begin merges them."""
    v = make_vault(tmp_path)
    run_ok(v, "stats")
    for n in range(4):
        add_note(v, f"con-edit-{n}", type="concept", project="heat", title=f"Edit {n}", cue="edit", gist=f"Edit number {n}.")
        run_ok(v, "stats")  # one more segment per sync that finds a change
    assert fts_segments(v) > 1
    run_ok(v, "sleep", "begin")
    assert fts_segments(v) == 1


# ---------------------------------------------------------------- isolation

def test_g10_the_tests_start_with_an_empty_vault_in_the_environment():
    """conftest points SB_VAULT to a folder without a vault, whatever the shell exports (Claude sessions export the real one)."""
    p = Path(os.environ["SB_VAULT"])
    assert p.is_dir() and not (p / "sb.toml").exists() and not any(p.iterdir()), p
    with pytest.raises(SbError):
        find_vault()


def test_g10_a_wrong_vault_variable_never_falls_back_to_the_working_folder(tmp_path, monkeypatch):
    """SB_VAULT set but wrong: an error, even when the working folder lies inside another vault, and that vault stays untouched."""
    from scientific_brain.cli import main
    other = make_vault(tmp_path)
    monkeypatch.chdir(other)
    monkeypatch.setenv("SB_VAULT", str(tmp_path / "no-such-vault"))
    before = {p: p.read_bytes() for p in (other / ".sb").iterdir()}
    for args in (["stats"], ["capture", "x y z"], ["recall", "stability"], ["sleep", "plan"]):
        assert main(args) == 2, args
    assert {p: p.read_bytes() for p in (other / ".sb").iterdir()} == before


def test_g10_without_the_variable_the_search_walks_up_from_the_working_folder_only(tmp_path, monkeypatch):
    """Without SB_VAULT sb looks upward from the working folder and nowhere else: a folder with no sb.toml above it finds no vault,
    and the repository of these tests has none above it either, so a test run from here cannot reach a vault by accident."""
    monkeypatch.delenv("SB_VAULT")
    with pytest.raises(SbError):
        find_vault(tmp_path)
    with pytest.raises(SbError):
        find_vault(ROOT)
    inside = make_vault(tmp_path)
    assert find_vault(inside / "notes" / "heat").root == inside.resolve()


def test_g10_the_code_and_the_tests_name_no_real_place():
    """No source or test file reads the home folder or holds the path of a real vault."""
    bad = []
    for f in [*SRC.joinpath("scientific_brain").glob("*.py"), *(ROOT / "tests").glob("*.py")]:
        text = f.read_text(encoding="utf-8")
        for pat in (r"expanduser", r"Path\.home\(", r"environ(\.get)?\(?\[?[\"']HOME", r"/Users/\w", r"_Claudes_Workspace"):
            if f.name != Path(__file__).name and re.search(pat, text):
                bad.append((f.name, pat))
    assert not bad, bad


def test_g10_a_day_of_commands_writes_only_inside_the_vault(tmp_path, monkeypatch, lived_src):
    """Every command of a day, with an empty home and an empty working folder: both stay empty, the vault is all that changes."""
    home, cwd, v = tmp_path / "home", tmp_path / "cwd", tmp_path / "v"
    home.mkdir()
    cwd.mkdir()
    clone(lived_src, v)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    outside = {p for p in tmp_path.rglob("*") if v not in p.parents and p != v}
    for args in (*BATTERY, ("rules",), ("capture", "a line", "-p", "heat"), ("sleep", "begin"), ("sleep", "plan"), ("sleep", "done", "x"),
                 ("show", "lived-03"), ("new", "finding", "isolated-note", "-p", "heat", "--why", "to test where files go")):
        sb(v, *args)
    assert list(home.iterdir()) == [] and list(cwd.iterdir()) == []
    assert {p for p in tmp_path.rglob("*") if v not in p.parents and p != v} == outside


def test_g10_the_test_helper_gives_the_environment_back(tmp_path):
    """sb() sets SB_VAULT for one call only, so a test that forgets its own setting still meets the empty vault."""
    v = make_vault(tmp_path)
    before = os.environ["SB_VAULT"]
    sb(v, "stats")
    assert os.environ["SB_VAULT"] == before != str(v)
