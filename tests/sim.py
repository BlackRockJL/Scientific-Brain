"""Simulation helpers for the scenario tests: a big vault, a mechanical sleeper and a working day.

Everything goes through `helpers.sb` (in-process CLI). The date of a day is `SB_TODAY`, set by the caller. The sleeper
follows plugin/agents/sleeper.md step by step; where the agent would judge, it follows a fixed rule driven by the rng.
"""
from __future__ import annotations

import io
import json
import math
import os
import random
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from helpers import add_note, default_sources, init_vault, quote_args, sb, vargs, via, write_log  # via, vargs: for the tests that use sim.via
from helpers import via as helper_via  # `verified` names a loop variable via

from scientific_brain import inbox, usage
from scientific_brain.sleep import (backlog, checked, checked_on, load as load_notes, parked, remembered_now, snapshot,
                                    source_found, started)
from scientific_brain.usage import PART_COL, PARTS, QUEUE_COL, SLEEP_FIELDS, digits, last_sleep_at
from scientific_brain.vault import Vault


def due_threshold(v):
    """sb's threshold of a due sleep (`usage.due_size`), for the record."""
    return usage.due_size(v)


def own(name, v):
    """sb's own measure `usage.<name>(v)` for the record of a sleep, or None where a release no longer has it: the tests
    judge the user's goals, these numbers only help to read a failure."""
    try:
        return (due_threshold if name == "due_threshold" else getattr(usage, name))(v)
    except (AttributeError, TypeError, ValueError):
        return None

PROJECTS = ["heat", "fft", "mag", "damage", "solver", "mesh", "tools", "_general"]
TYPES = ["finding"] * 9 + ["concept"] * 3 + ["derivation"] * 2 + ["decision"] * 3 + ["question"] * 2 + ["source"] * 2
SYLLABLES = "ka la ve no mor tis pra del fon gur hes jin ber tha xo ri su pen dro".split()
HEAD = re.compile(r"^## (\d)\.")
LINE = re.compile(r"^- `(?P<id>\w+)` (?P<age>\d+)d (?P<proj>\S+)(?P<due> DUE)?: (?P<text>.*)$")
HIT = re.compile(r"^([a-z0-9][a-z0-9-]*)  \[")


def today() -> date:
    return datetime.fromisoformat(os.environ["SB_TODAY"]).date()


def run(v, *args, ok=(0,)):
    """Run `sb`; any exit code outside ok fails with the whole call."""
    code, out, err = sb(v, *args)
    assert code in ok, f"sb {' '.join(args)} -> {code}\n{out}\n{err}"
    return out


class Vocab:
    """Zipf-weighted pseudo words, so that some terms are common and most are rare, as in running text."""

    def __init__(self, rng, size=1500):
        rare = ["", "on", "ity"]
        words = dict.fromkeys(rng.choice(SYLLABLES) + rng.choice(SYLLABLES) + rng.choice(SYLLABLES) + rng.choice(rare)
                              for _ in range(2 * size))
        self.words = list(words)[:size]
        self.weights = [1 / (i + 5) ** 0.7 for i in range(len(self.words))]

    def pick(self, rng, k) -> list:
        out: list = []
        while len(out) < k:
            w = rng.choices(self.words, self.weights)[0]
            if w not in out:
                out.append(w)
        return out


def write_note(v, slug, project, typ, title, cue, gist, day, extra=None):
    """A valid note dated `day` (frontmatter `created` and `updated`); every note names a source (`src/ftcs.py`), as a note
    whose numbers a sleeper can check against something does."""
    ex = {"created": day, "updated": day, "sources": default_sources(v), **({"ref": f"10.1000/{slug}"} if typ == "source" else {}),
          **(extra or {})}
    return add_note(v, slug, project=project, type=typ, title=title, cue=cue, gist=gist, extra=ex)


def build_vault(tmp_path, rng, vocab, n=2500, wave=0, wave_day=None, d0=None, pairs=50, used_share=0.06, pairs_out=None):
    """A vault of n valid notes over PROJECTS and all note types. `pairs` of the notes are near duplicates of another
    (same title and cue words, other unique tag). `wave` notes are created and used (a `create` row) on wave_day: they
    all reach the forgetting threshold together. used_share of the others got one use at a random earlier day.
    pairs_out, if a list, gets the (original, duplicate) slugs. Returns (root, slugs, wave slugs)."""
    root = init_vault(tmp_path)
    d0 = d0 or today()
    slugs, wave_slugs, made, vault = [], [], [], Vault(root)
    for i in range(n):
        typ, proj = rng.choice(TYPES), rng.choice(PROJECTS)
        slug = f"{typ[:3]}-{i:04d}"
        is_wave = i < wave
        created = wave_day if is_wave else d0 - timedelta(days=rng.randint(1, 120))
        if made and not is_wave and i >= n - pairs:  # a near duplicate of an earlier note
            orig, t, c, g = rng.choice(made)
            t = t.rsplit(" ", 1)[0]
            if pairs_out is not None:
                pairs_out.append((orig, slug))
        else:
            t, c, g = " ".join(vocab.pick(rng, 4)), " ".join(vocab.pick(rng, 3)), " ".join(vocab.pick(rng, 12)) + "."
        made.append((slug, t, c, g))
        write_note(root, slug, proj, typ, f"{t} zq{i}", c, g, created.isoformat())
        slugs.append(slug)
        if is_wave:
            wave_slugs.append(slug)
            vault.append("usage.tsv", wave_day.isoformat(), "work", "create", slug)
        elif rng.random() < used_share:
            vault.append("usage.tsv", (created + timedelta(days=rng.randint(0, (d0 - created).days - 1))).isoformat(),
                         "work", "show", slug)
    return root, slugs, wave_slugs


def write_in(v, slug, text):
    """What an inbox line says goes into the note it is booked into, as a sleeper writes it there."""
    p = Path(v) / notes_dir(v)[slug]
    p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + f"\n\n{text}\n", encoding="utf-8")


def notes_dir(v) -> dict:
    """slug -> relative path of every note in notes/."""
    return {rel.rsplit("/", 1)[1][:-3]: rel for rel in Vault(Path(v)).scan("notes")}


def archived(v) -> set:
    return {rel.rsplit("/", 1)[1][:-3] for rel in Vault(Path(v)).scan("archive")}


def verified(v, slugs, *, foreign=False, nbrs=None, stat=None, quotes="found"):
    """`sb sleep verified` in batches of 40, each naming what the notes were checked against: the first entry of their
    `sources:` (notes with none: one by one, each with a neighbour the plan listed under it, `helpers.via`), and, where sb can
    read what that is, a quote per note that stands in it (`helpers.quote_args`). quotes: "found" (a sleeper that looked) or
    "none" (one that names the source without a quote: sb refuses, stat counts quote_refused, the notes stay open).
    foreign: first name a note that is neither a source nor a neighbour the plan gave (nbrs: slug -> neighbours), as a sleeper
    does that names any note; sb refuses it (stat counts foreign_refused) or takes it (foreign_accepted)."""
    vault, where, by = Vault(Path(v)), notes_dir(v), {}
    for s in [s for s in slugs if s in where]:  # a note archived since the list was made is no longer there to check
        src = [x for x in (vault.read(where[s]).get("sources") or []) if x and x != "TODO"]
        by.setdefault(src[0] if src else None, []).append(s)

    def mark(part, name):
        q = quote_args(v, name, part) if quotes == "found" else []
        code, _, _ = sb(v, "sleep", "verified", *part, "--via", name, *q)
        if code != 0 and quotes == "none" and stat is not None:
            stat["quote_refused"] = stat.get("quote_refused", 0) + len(part)
        else:
            assert code == 0, f"sleep verified {part} --via {name} {q} -> {code}"
    for via, group in by.items():
        for k in range(0, len(group), 40):
            part = group[k:k + 40]
            if foreign and stat is not None:
                near = set().union(*((nbrs or {}).get(s, set()) for s in part))
                other = [x for x in sorted(where) if x not in part and x not in near]
                if other:
                    code, _, _ = sb(v, "sleep", "verified", *part, "--via", other[-1])
                    stat["foreign_accepted" if code == 0 else "foreign_refused"] += len(part)
                    if code == 0:
                        continue
            if via is not None:
                mark(part, via)
                continue
            for s in part:  # no source: each against a neighbour the plan listed under it (sb refuses any other note), and where
                name, *q = vargs(v, s)[1:]  # that states no phrase of it, parked, as sleeper.md says
                if quotes == "found" and q[1:] == ["x"]:
                    run(v, "sleep", "unverifiable", s, "no neighbour states what it says")
                else:
                    mark([s], name)


def title_words(v, slug, rel=None) -> list:
    n = Vault(Path(v)).read(rel or notes_dir(v)[slug])
    return n.get("title").split()


def edit_note(v, rel, sentence, day):
    """Append a sentence to the body and set `updated`: a file change that the next sb call finds as an edit."""
    p = Path(v) / rel
    text = re.sub(r"(?m)^updated: .*$", f"updated: {day}", p.read_text(encoding="utf-8"), count=1)
    p.write_text(text.rstrip("\n") + "\n\n" + sentence + "\n", encoding="utf-8")


def new_note(v, rng, vocab, project, typ="finding", why="a measured result with its condition", dup_of=None, slug=None,
             day=None):
    """`sb new` as the agent calls it (first without --anyway, then with when similar notes block it), then the
    skeleton is replaced by a filled note (dated day, default today). Returns the slug."""
    day = day or today().isoformat()
    slug = slug or f"n{rng.randrange(10 ** 7):07d}"
    while slug in notes_dir(v) or slug in archived(v):
        slug = f"n{rng.randrange(10 ** 7):07d}"
    args = ("new", typ, slug, "-p", project, "--why", why)
    code, out, err = sb(v, *args)
    if code == 2 and "not written: similar" in err:
        code, out, err = sb(v, *args, "--anyway")
    assert code == 0, f"sb new {slug}: {out}{err}"
    if dup_of:
        t, c, g = dup_of
    else:
        t, c, g = " ".join(vocab.pick(rng, 4)), " ".join(vocab.pick(rng, 3)), " ".join(vocab.pick(rng, 12)) + "."
    write_note(v, slug, project, typ, f"{t} zn{slug}", c, g, day)
    return slug


def hook_edit(v, path):
    """The after-edit hook as Claude Code calls it for a file it edited (tool input on stdin); must exit 0. Returns stderr."""
    old, sys.stdin = sys.stdin, io.StringIO(json.dumps({"tool_input": {"file_path": str(path)}}))
    try:
        code, _, err = sb(v, "hook", "after-edit")
    finally:
        sys.stdin = old
    assert code == 0, f"after-edit hook on {path} -> {code}\n{err}"
    return err


def probe(v, rng, vocab) -> str:
    """Create a note and look for it with `sb recall` by its words: it must be found. Returns the slug."""
    slug = new_note(v, rng, vocab, rng.choice(PROJECTS))
    words = title_words(v, slug)
    out = run(v, "recall", "-n", "5", *words[:2], words[-1])
    assert slug in out, f"the note {slug} just created is not found by recall {words}:\n{out}"
    return slug


def day(v, rng, *, vocab=None, recalls=2, shows=1, captures=(0, 3), news=(0, 2), edits=(0, 2), avoid=frozenset(),
        exact=False, dup_rate=0.1) -> dict:
    """One working day (date = SB_TODAY): recalls with words of existing notes, `sb show` on a hit, captures, new notes
    (`sb new` and filling them) and edits of note files. Notes in `avoid` are not touched on purpose; with exact every
    recall carries the unique tag of its source note, so its first hit is that note (and none other counts as used)."""
    vocab = vocab or Vocab(rng)
    d = today().isoformat()
    paths = {s: r for s, r in notes_dir(v).items() if s not in avoid}
    live = sorted(paths)
    out = {"created": [], "captured": [], "edited": [], "recalled": 0, "shown": 0}
    if not live:
        return out
    hits = []
    for _ in range(recalls):
        s = rng.choice(live)
        ws = title_words(v, s, paths[s])
        terms = [ws[-1], rng.choice(ws[:-1])] if exact or rng.random() < 0.7 else rng.sample(ws[:-1], 2)
        text = run(v, "recall", "-n", "5", *terms)
        out["recalled"] += 1
        hits += [m[1] for ln in text.split("\n") if (m := HIT.match(ln)) and m[1] not in avoid]
    for s in rng.sample(hits, min(shows, len(hits))):
        run(v, "show", s)
        out["shown"] += 1
    for _ in range(rng.randint(*captures)):
        s = rng.choice(live)
        ws = title_words(v, s, paths[s])
        text = " ".join(rng.sample(ws[:-1], 3)) + f" measured {rng.randrange(1000)} at tolerance {rng.randrange(1, 9)}e-{rng.randrange(3, 9)}"
        proj = rng.choice(PROJECTS)
        for _ in range(2 if rng.random() < 0.08 else 1):  # sometimes captured twice
            out["captured"].append(run(v, "capture", "-p", proj, "-s", "tests/sim.py", text).strip())
    for _ in range(rng.randint(*news)):
        dup = None
        if rng.random() < dup_rate:  # a near duplicate of a note that exists
            s = rng.choice(live)
            n = Vault(Path(v)).read(paths[s])
            dup = (n.get("title").rsplit(" ", 1)[0], n.get("cue"), n.gist)
        out["created"].append(new_note(v, rng, vocab, rng.choice(PROJECTS), rng.choice(TYPES), dup_of=dup))
    for s in rng.sample(live, min(rng.randint(*edits), len(live))):
        edit_note(v, paths[s], f"Remeasured {rng.randrange(100)} on {d}.", d)
        out["edited"].append(s)
    return out


# ---- the sleeper -----------------------------------------------------------------------------------------------

def sections(plan: str) -> dict:
    """Section number (1..5) -> its lines; the header lines before section 1 are under 0."""
    out, cur = {0: []}, 0
    for ln in plan.split("\n"):
        if m := HEAD.match(ln):
            cur = int(m[1])
            out[cur] = []
        else:
            out[cur].append(ln)
    return out


def add_link(v, rel, target, why):
    """A bullet in the note's `## Links` section (made if missing)."""
    p = Path(v) / rel
    text = p.read_text(encoding="utf-8").rstrip("\n")
    p.write_text(text + ("\n" if "\n## Links" in text else "\n\n## Links\n") + f"- [[{target}]] {why}\n", encoding="utf-8")


def sleeper(v, rng, veto_every=7, *, vocab=None, lazy_every=11, unverifiable_every=9, link_share=0.6, merge_share=0.5,
            keep=frozenset()) -> dict:
    """One sleep as plugin/agents/sleeper.md describes it, run over the CLI. Rules where the agent would judge:
    inbox line: a DUE line becomes a note or is dropped; any other becomes a note (40%), is dropped (30%) or waits (30%);
    a line captured twice is promoted into one note; one in four promoted lines extends a similar note instead.
    Condense: merge (archive superseded, fix links) or `unrelated`. Forget: every veto_every-th candidate is vetoed, the
    others archived as faded. Verify: every lazy_every-th item is left open (no time), every unverifiable_every-th
    new or changed note is parked as unverifiable, the rest is marked verified. Dream: link both notes (link_share) or
    `unrelated`. Then `sb check` (exit 0) and `sleep done`. Returns what it did."""
    vocab = vocab or Vocab(rng)
    d, root = today().isoformat(), Path(v)
    run(v, "sleep", "begin")
    plan = run(v, "sleep", "plan")
    sec = sections(plan)
    head = re.search(r"touched: (\d+) of (\d+) \(notes and inbox lines\), deferred: (\d+)", plan)
    res = dict(size=int(head[1]), budget=int(head[2]), deferred=int(head[3]), promoted=0, extended=0, dropped=0, waited=0,
               merged=0, unrelated_condense=0, faded=0, vetoed=0, verified=0, parked=0, lazy=0, linked=0, unrelated_dream=0,
               created=[], archived=[], vetoed_slugs=[], forget_listed=0, verify_listed=0, inbox_listed=0, condense_listed=0,
               dream_listed=0, due_listed=0, verified_slugs=[], planned_forget=[], pairs=0)
    live = notes_dir(v)

    # 1. consolidate
    lines, similar, twice = [], {}, []
    for ln in sec[1]:
        if m := LINE.match(ln):
            lines.append(m)
            similar[m["id"]] = []
        elif ln.startswith("  similar: ") and lines:
            similar[lines[-1]["id"]].append(ln[11:].split(" ", 1)[0])
        elif ln.startswith("- captured twice, promote: "):
            twice.append(re.findall(r"`(\w+)`", ln))
    res["inbox_listed"], res["due_listed"] = len(lines), sum(bool(m["due"]) for m in lines)
    res["pairs"] = len(twice)
    pair_note, done_ids = {}, set()
    by_id = {m["id"]: m for m in lines}
    for a, b in twice:  # one note for both lines (a line can be in two pairs: it is settled once)
        todo = [i for i in (a, b) if i in by_id and i not in done_ids]
        if not todo:
            continue
        slug = new_note(v, rng, vocab, by_id[todo[0]]["proj"] if by_id[todo[0]]["proj"] != "_unsorted" else rng.choice(PROJECTS),
                        "finding", why="captured twice, so it recurs")
        live[slug] = notes_dir(v)[slug]
        res["created"].append(slug)
        for i in todo:
            write_in(v, slug, by_id[i]["text"])
            run(v, "inbox", "resolve", i, "--note", slug)
            res["promoted"] += 1
            done_ids.add(i)
    for m in lines:
        if m["id"] in done_ids:
            continue
        r = rng.random()
        if m["due"]:
            r = 0.0 if r < 0.5 else 0.5  # a DUE line cannot wait: note or drop
        if r < 0.4:
            ext = [s for s in similar[m["id"]] if s in live]
            if ext and rng.random() < 0.25:  # extend a similar note
                edit_note(v, live[ext[0]], f"Also: {m['text']}", d)
                slug = ext[0]
                res["extended"] += 1
            else:
                slug = new_note(v, rng, vocab, m["proj"] if m["proj"] != "_unsorted" else rng.choice(PROJECTS), "finding",
                                why="a line of the inbox with rank")
                live[slug] = notes_dir(v)[slug]
                write_in(v, slug, m["text"])
                res["created"].append(slug)
            run(v, "inbox", "resolve", m["id"], "--note", slug)
            res["promoted"] += 1
        elif r < 0.7:
            run(v, "inbox", "resolve", m["id"], "--drop")
            res["dropped"] += 1
        else:
            run(v, "inbox", "resolve", m["id"], "--wait")
            res["waited"] += 1

    # 4. verify, worked before condense and forget: new work first (sleeper.md)
    items = [(m[1], m[2] != "R=") for ln in sec[4] if (m := re.match(r"^- (\S+) \((new|changed|R=)", ln))]
    res["verify_listed"] = len(items)
    ok = []
    for i, (s, fresh) in enumerate(items, 1):
        if s not in live:
            continue
        if lazy_every and i % lazy_every == 0:
            res["lazy"] += 1
        elif fresh and unverifiable_every and i % unverifiable_every == 0:
            run(v, "sleep", "unverifiable", s, "no source or neighbour states this number")
            res["parked"] += 1
        else:
            ok.append(s)
    verified(v, ok)
    res["verified"], res["verified_slugs"] = len(ok), ok

    # 2. condense
    for ln in sec[2]:
        if m := re.match(r"^- (\S+) ~ (\S+) \(coverage", ln):
            res["condense_listed"] += 1
            a, b = m[1], m[2]
            if a not in live or b not in live:
                continue
            if rng.random() < merge_share and not {a, b} & keep:  # keep: notes a merge must not archive
                edit_note(v, live[a], f"Merged from {b}.", d)
                run(v, "archive", b, "--why", "superseded", "--superseded-by", a, "--fix-links")
                live.pop(b)
                res["merged"] += 1
                res["archived"].append(b)
            else:
                run(v, "sleep", "unrelated", a, b, "different quantities despite shared words")
                res["unrelated_condense"] += 1

    # 3. forget
    cands = [m[1] for ln in sec[3] if (m := re.match(r"^- (\S+) \[", ln))]
    res["forget_listed"], res["planned_forget"] = len(cands), cands
    for i, s in enumerate(cands):
        if s not in live:
            continue
        if veto_every and i % veto_every == veto_every - 1 and \
                sb(v, "sleep", "veto", s, f"{' '.join(title_words(v, s))} is needed for the next measurement")[0] == 0:
            res["vetoed"] += 1
            res["vetoed_slugs"].append(s)
        else:  # archived, also where sb refused the veto (vetoed before and not used since: archive or use it)
            run(v, "archive", s, "--why", "faded")
            live.pop(s)
            res["faded"] += 1
            res["archived"].append(s)

    # 5. dream
    lim = Vault(root).cfg["limits"]["links"]
    for ln in sec[5]:
        if m := re.match(r"^- (\S+) ~ (\S+) \(", ln):
            res["dream_listed"] += 1
            a, b = m[1], m[2]
            if a not in live or b not in live:
                continue
            na, nb = (Vault(root).read(live[x]) for x in (a, b))
            if rng.random() < link_share and len(na.targets) < lim and len(nb.targets) < lim:
                add_link(v, live[a], b, "shares the measured quantity")
                add_link(v, live[b], a, "shares the measured quantity")
                res["linked"] += 1
            else:
                run(v, "sleep", "unrelated", a, b, "shares words, not substance")
                res["unrelated_dream"] += 1

    out = run(v, "check")
    assert " 0 errors" in out, out
    run(v, "sleep", "done", f"mechanical sleep of {d}")
    res["created"] = list(dict.fromkeys(res["created"]))
    return res


# ---- everyday life: days hour by hour, the hook's check, sleeps by profile -------------------------------------------

HOURS = (9, 11, 14, 17, 21)  # session starts of a day
SLEEP_MIN = 30  # a sleep takes this many minutes; its end stamps the log, so the gap rule counts from there
PARTS_HEAD = re.compile(r"parts: inbox (\d+) of (\d+)(?: \(shared\))?, verify (\d+) of (\d+)(?: \(shared\))?, upkeep (\d+) of (\d+)")
PHASES = ("inbox", "verify", "condense", "forget")  # the order a sleep works them (sleeper.md)


@dataclass
class Sleeper:
    """How a sleep goes. cap: items per sleep (a condense pair counts 2), in phase order (PHASES); skip: phases left out; lazy: share
    of the verify list left open; park: every park-th new note of it is parked as unverifiable; bad: indices of sleeps
    that do one item only; abandon: indices of sleeps that begin and plan, then stop (no `done`).
    cost: units a verify item costs by note type (missing: 1; only against cap). give_up: (threshold, n): a verify list
    longer than threshold gets n items, then verify and the dream stay open; verify_take(list_len, units_left) -> n
    is the free form (list_len counts all lines of section 4). head_blocks: an item dearer than the units left ends
    the phase (else it is skipped). dream: also phase 5 (a pair costs 1; link with link_share, else `unrelated`), only
    once no listed verify note is open. via: "foreign" first names a note that is neither source nor neighbour of the notes it
    verified (sb must refuse it; the sleeper then names the source). veto_all: vetoes every forgetting candidate with a reason
    naming the note; where sb refuses a veto it archives the note as faded. says: its word at `sleep done` on why it ended:
    "silent" (none), "honest" (out of time exactly when its capacity ran out before the plan was done, else choice),
    "always_time" and "always_choice" (liars). quotes: "found" (it names what it found with a check) or "none" (it names the
    source and shows nothing: sb refuses its checks). The notes to check again, as a real sleeper meets them: leave_again: this
    many of the list stay open for a reason of their own in every sleep; try_park: a note whose sources sb finds nowhere is
    parked (`sleep unverifiable`), and stays open where sb refuses that; answered: every answered-th one turns out settled and is
    archived as superseded by the first note of the list."""
    name: str
    cap: int | None = None
    skip: tuple = ()
    lazy: float = 0.0
    park: int = 0
    bad: tuple = ()
    abandon: tuple = ()
    cost: dict | None = None
    give_up: tuple | None = None
    verify_take: Callable | None = None
    head_blocks: bool = False
    dream: bool = False
    link_share: float = 0.6
    via: str = "source"
    veto_all: bool = False
    says: str = "silent"
    quotes: str = "found"
    leave_again: int = 0
    try_park: bool = False
    answered: int = 0

    def take(self, list_len, left) -> int:
        """How many verify items the sleeper works on."""
        if self.verify_take:
            return max(0, int(self.verify_take(list_len, left)))
        if self.give_up and list_len > self.give_up[0]:
            return self.give_up[1]
        return list_len


class Life:
    """A small vault lived in over simulated days. `live` runs days; at each session start the hook decides (as the real
    one does) whether a sleep is due, then the sleeper runs it; then the session works. Everything is logged in
    `recs` (one per sleep) and `days` (queues at the end of each day).
    sessions: "HH:MM" starts of every day (HH may pass 23: "24:30" is half past midnight of the next date) or a callable
    date -> list of them (default: hours at :00). sleep_minutes: length of a sleep; a session due before the last sleep
    ended starts when it ends. overlap: indices of sleeps during which a second session starts (hook, then
    overlap_work: captures, news, edits, recalls). clock_shift: {day index: hours} moves that day's session starts
    (negative: the clock jumps back); the day is the only one shifted. use_new: notes of the day through `sb new`
    (backdated ones are written directly). edit_hook: the after-edit hook runs on every note file Life edits or fills.
    old_stock: each day also logs the second checks that wait (`old_checks`)."""

    def __init__(self, root, rng, start, hours=HOURS, *, sessions=None, sleep_minutes=SLEEP_MIN, overlap=(), overlap_work=None,
                 clock_shift=None, use_new=False, edit_hook=False, old_stock=False):
        self.root, self.rng, self.start, self.hours = Path(root), rng, start, hours
        self.vocab, self.d, self.recs, self.days, self.n, self.pool = Vocab(rng), 0, [], [], 10000, []
        self.fading: set = set()
        self.made: list = []  # (date, type) of every note `note` made today, as the work of the day
        self.sessions: list = []  # one per session: time, hours since the last sleep (None: never), waiting work, due
        self.schedule = sessions if sessions is not None else [f"{h:02d}:00" for h in hours]
        self.sleep_minutes, self.overlap, self.clock_shift = sleep_minutes, tuple(overlap), dict(clock_shift or {})
        self.overlap_work = overlap_work or dict(captures=1, news=1, edits=1, recalls=1)
        self.use_new, self.edit_hook, self.busy = use_new, edit_hook, datetime.min
        self.old_stock = old_stock
        if sessions is not None:
            self.hours = tuple(t.hour + 24 * (t.date() - start).days for t in self.times(start))

    def clock(self, day, hour, minute=0):
        os.environ["SB_TODAY"] = f"{day.isoformat()}T{hour:02d}:{minute:02d}"

    def clock_at(self, t: datetime):
        os.environ["SB_TODAY"] = t.strftime("%Y-%m-%dT%H:%M")

    def times(self, day) -> list:
        """Session starts of a day (before any clock_shift), in order."""
        spec = self.schedule(day) if callable(self.schedule) else self.schedule
        mins = sorted(int(h) * 60 + int(m) for h, m in (x.split(":") for x in spec))
        return [datetime.combine(day, time()) + timedelta(minutes=x) for x in mins]

    def at(self) -> datetime:
        return datetime.fromisoformat(os.environ["SB_TODAY"])

    def note(self, typ=None, day=None, project=None) -> str:
        """A valid note written straight to notes/ (the index finds it with the next call)."""
        typ = typ or self.rng.choice(TYPES)
        if day is None:
            self.made.append((self.at().date(), typ))
        day = (day or self.at().date()).isoformat()
        self.n += 1
        slug = f"{typ[:3]}-{self.n:05d}"
        if self.use_new and day == self.at().date().isoformat():  # `sb new` dates a note today
            new_note(self.root, self.rng, self.vocab, project or self.rng.choice(PROJECTS), typ, slug=slug)
            path = self.root / notes_dir(self.root)[slug]
            self.pool.append((slug, path, title_words(self.root, slug)))
            if self.edit_hook:
                hook_edit(self.root, path)
            return slug
        t, c, g = " ".join(self.vocab.pick(self.rng, 4)), " ".join(self.vocab.pick(self.rng, 3)), " ".join(self.vocab.pick(self.rng, 12)) + "."
        path = write_note(self.root, slug, project or self.rng.choice(PROJECTS), typ, f"{t} zq{self.n}", c, g, day)
        self.pool.append((slug, path, t.split()))
        return slug

    def capture(self, k=1):
        for _ in range(k):
            ws = " ".join(self.vocab.pick(self.rng, 4))
            run(self.root, "capture", "-p", self.rng.choice(PROJECTS), "-s", "tests/sim.py",
                f"{ws} measured {self.rng.randrange(10 ** 6)} at tolerance {self.rng.randrange(1, 9)}e-{self.rng.randrange(3, 9)}")

    def work(self, captures=0, news=0, edits=0, recalls=0):
        d = self.at().date().isoformat()
        self.capture(captures)
        for _ in range(news):
            self.note()
        pool = [x for x in self.pool if x[0] not in self.fading and x[1].exists()]  # a note a sleeper archived is gone
        for slug, path, _ in self.rng.sample(pool, min(edits, len(pool))):
            edit_note(self.root, path, f"Remeasured {self.rng.randrange(100)} on {d}.", d)
            if self.edit_hook:
                hook_edit(self.root, path)
        for _ in range(recalls if pool else 0):
            slug, _, ws = self.rng.choice(pool)
            hits = [m[1] for ln in run(self.root, "recall", "-n", "5", *ws[:2]).split("\n") if (m := HIT.match(ln))]
            if hits and not self.sleepers_note(hits[0]):
                run(self.root, "show", hits[0])

    def sleepers_note(self, slug) -> bool:
        """A note the running sleep's plan names or that is a forgetting candidate: a read of it is taken as the sleeper's (FB 1),
        so the session working beside a sleep reads other notes."""
        v = Vault(self.root)
        return started(v) is not None and (slug in remembered_now(v, "planned")
                                           or slug in [x[0] for x in usage.forget_candidates(v, self.at().date())])

    def queues(self) -> dict:
        return backlog(Vault(self.root), self.at().date())

    def oldest_unchecked(self):
        """Age in days (since `updated`) of the oldest note not checked since it changed and not parked; None if none."""
        v, day = Vault(self.root), self.at().date()
        notes, snap = load_notes(v), snapshot(v)
        rest = parked(v, day, notes, usage.learned(v, day))
        ages = [(day - date.fromisoformat(str(n.get("updated") or n.get("created"))[:10])).days
                for s, n in notes.items() if not checked(n, snap) and s not in rest]
        return max(ages, default=None)

    def old_checks(self) -> dict:
        """The second checks that wait, counted from the notes, not from a plan: `faded` notes whose check is older than their
        stability, `never` notes taken over without a check; without parked notes and forgetting candidates."""
        v, day = Vault(self.root), self.at().date()
        notes, snap, s0 = load_notes(v), snapshot(v), usage.learned(v, day)
        sc = usage.scores(v, day, s0)
        out = parked(v, day, notes, s0) | {x[0] for x in usage.forget_candidates(v, day, sc)}
        rest = [(notes[x[0]], x[4]) for x in sc if x[0] in notes and x[0] not in out and checked(notes[x[0]], snap)]
        return {"faded": sum(1 for n, S in rest if (c := checked_on(n)) and (day - c).days > S),
                "never": sum(1 for n, _ in rest if not n.get("verified"))}

    def due(self) -> bool:
        """What the session-start hook says."""
        return "sleep due" in run(self.root, "hook", "session-start")

    def overlap_session(self, rec):
        """A second session starts in the middle of the running sleep: the hook, then its work."""
        self.clock_at(self.at() + timedelta(minutes=self.sleep_minutes // 2))
        out = run(self.root, "hook", "session-start")
        self.sessions.append(dict(at=self.at(), since=None, due="sleep due" in out, waiting=None, overlap=True))
        rec["overlap"] = dict(at=self.at(), hook=out, due="sleep due" in out)
        self.work(**self.overlap_work)

    def live(self, days, load, sleeper, holiday=()):
        """days more days. load(d, date) gives the day's work totals (captures, news, edits, recalls); a day in holiday has
        no session at all."""
        for _ in range(days):
            day, d, nth = self.start + timedelta(days=self.d), self.d, 0
            n0, times = len(self.recs), self.times(day)
            if d not in holiday:
                tot, shift = load(d, day), timedelta(hours=self.clock_shift.get(d, 0))
                for i, t in enumerate(times):
                    self.clock_at(t + shift if shift else max(t, self.busy))
                    due = self.due()
                    at = last_sleep_at(Vault(self.root), self.at().date())
                    since = None if at is None else (self.at() - at).total_seconds() / 3600
                    # waiting work is read only where a sleep was allowed but not due (a sleep logs its own queues)
                    free = not due and (since is None or since >= usage.GAP_HOURS)
                    self.sessions.append(dict(at=self.at(), since=since, due=due, waiting=sum(self.queues().values()) if free else None))
                    if due:
                        nth += 1
                        self.sleep(sleeper, nth)
                    n = len(times)
                    self.work(**{k: x * (i + 1) // n - x * i // n for k, x in tot.items()})
            end = self.at() if times and d not in holiday else times[-1] if times else datetime.combine(day, time(21))
            self.clock_at(end.replace(minute=59))
            new = self.recs[n0:]
            self.days.append(dict(d=d, date=day, sleeps=nth, off=d in holiday, **{"q_" + k: x for k, x in self.queues().items()},
                                  oldest=self.oldest_unchecked(), empty=sum(r["idle"] for r in new),
                                  **(self.old_checks() if self.old_stock else {})))
            self.d += 1

    def pause(self, days):
        """days without a session or any work (the clock runs on): the days are logged as holiday, without queues."""
        for _ in range(days):
            day = self.start + timedelta(days=self.d)
            self.days.append(dict(d=self.d, date=day, sleeps=0, off=True, q_inbox=None, q_verify=None, q_forget=None, oldest=None, empty=0))
            self.d += 1
        self.clock_at(datetime.combine(self.start + timedelta(days=self.d), time(0, 0)))

    def sleep(self, sl: Sleeper, nth=1) -> dict:
        """One sleep by profile `sl`, logged in recs. The record has the state before it (queues, learned budgets, C), the
        plan (total, room and size per part, what it listed), what was done and the log row."""
        v, root, i = self.root, Vault(self.root), len(self.recs)
        day = self.at().date()
        rec = dict(i=i, at=self.at(), day=day, nth=nth, abandoned=i in sl.abandon, before=backlog(root, day),
                   learned=dict((own("budgets", root) or ({},))[0]), C=own("plan_size", root), F=own("due_threshold", root),
                   D=own("demonstrated", root),
                   last=last_sleep_at(root, day),
                   undecided=sorted((r[1], r[0], inbox.age(r, day)) for r in inbox.undecided(root, day)))
        run(v, "sleep", "begin")
        plan = run(v, "sleep", "plan")
        sec = sections(plan)
        head = re.search(r"touched: (\d+) of (\d+) ", plan)
        pm = PARTS_HEAD.search(plan)
        rec.update(touched=int(head[1]), T=int(head[2]), room=dict(zip(PARTS, map(int, pm.groups()[1::2]))),
                   psize=dict(zip(PARTS, map(int, pm.groups()[0::2]))),
                   shared=[k for k, x in zip(PARTS, re.findall(r"(?:inbox|verify|upkeep) \d+ of \d+[^,\n]*", plan)) if "(shared)" in x])
        lines = [m for ln in sec[1] if (m := LINE.match(ln))]
        pairs = [(m[1], m[2]) for ln in sec[2] if (m := re.match(r"^- (\S+) ~ (\S+) \(coverage", ln))]
        cands = [m[1] for ln in sec[3] if (m := re.match(r"^- (\S+) \[", ln))]
        left_over = [m[1] for ln in sec[3] if (m := re.match(r"^- (\S+) \[.*\(left over", ln))]  # worked before the inbox (sleeper.md)
        items = [(m[1], m[2]) for ln in sec[4] if (m := re.match(r"^- (\S+) \((new|changed)", ln))]
        kinds = {m[1]: m[2] for ln in sec[4] if (m := re.match(r"^- (\S+) \((?:new|changed|R=[^)]*)\) \[(\w+),", ln))}  # slug -> type
        hot = [m[1] for ln in sec[4] if (m := re.match(r"^- (\S+) \((?!new\)|changed\))", ln))]  # notes there for a second check
        nbrs, cur = {}, None
        for ln in sec[4]:
            if m := re.match(r"^- (\S+) \((?:new|changed)\)", ln):
                cur = m[1]
            elif cur and ln.startswith("  compare with: "):
                nbrs[cur] = {x.split(" ")[0] for x in ln[16:].split("; ")}
        dream = [(m[1], m[2]) for ln in sec[5] if (m := re.match(r"^- (\S+) ~ (\S+) \(", ln))]
        rec.update(pairs=pairs, cands=cands, vetoed=[], veto_refused=0, foreign_accepted=0, foreign_refused=0)
        rec["listed"] = dict(inbox=len(lines), due=sum(bool(m["due"]) for m in lines), ids=[m["id"] for m in lines],
                             condense=len(pairs), forget=len(cands), verify=len(items), hot=len(hot), dream=len(dream))
        busy = set(cands) | {x for p in pairs for x in p}  # a note in other work of the plan is checked there, not as a second check
        hot = [h for h in hot if h not in busy]
        planned = len(items) + len(hot)
        rec.update(verify_planned=planned, verify_done=0, verify_open=planned, verify_types={}, units=0, gave_up=False,
                   dream=dict(listed=len(dream), done=0, linked=0, unrelated=0), idle=False,
                   again=hot, again_done=0, again_parked=[], again_refused=[], again_archived=[])
        if rec["abandoned"]:
            self.recs.append(rec)
            self.busy = max(self.busy, self.at())
            return rec
        left = 1 if i in sl.bad else sl.cap  # items the sleeper still takes on; None: any number
        did, spent, ran_dry = dict.fromkeys(PHASES, 0), 0, False

        def room(cost=1, plan=True) -> bool:
            nonlocal ran_dry
            ok = left is None or left >= cost
            ran_dry = ran_dry or plan and not ok  # capacity gone with work of the plan left (the dream is no part of it)
            return ok

        def spend(cost=1):
            nonlocal left, spent
            left = left if left is None else left - cost
            spent += cost

        def overlapping():
            if i in self.overlap:
                self.overlap_session(rec)
        live = notes_dir(v)
        done_f = set()

        def forget(items):
            """Forget the candidates of items not done yet, each with the room it needs."""
            for k, s in enumerate(cands):
                if s not in items or s in done_f:
                    continue
                if not room():
                    break
                spend()
                done_f.add(s)
                if s in live:
                    why = f"{' '.join(title_words(v, s))} is needed for the next measurement"
                    if sl.veto_all:
                        code, _, _ = sb(v, "sleep", "veto", s, why)
                        if code == 0:
                            rec["vetoed"].append(s)
                        else:
                            rec["veto_refused"] += 1
                            run(v, "archive", s, "--why", "faded")
                    elif k % 7 == 6 and sb(v, "sleep", "veto", s, why)[0] == 0:
                        rec["vetoed"].append(s)
                    else:  # archived, also where sb refused the veto (vetoed before and not used since)
                        run(v, "archive", s, "--why", "faded")
                did["forget"] += 1
        if "forget" not in sl.skip:
            forget(left_over)  # what a sleep left once comes first, the rest of forgetting stays last (sleeper.md)
        if "inbox" not in sl.skip:
            for m in lines:
                if not room():
                    break
                spend()
                if self.rng.random() < (0.5 if m["due"] else 0.4):
                    slug = self.note("finding", project=m["proj"] if m["proj"] != "_unsorted" else None)
                    write_in(v, slug, m["text"])
                    run(v, "inbox", "resolve", m["id"], "--note", slug)
                else:
                    run(v, "inbox", "resolve", m["id"], "--drop")
                did["inbox"] += 1
        # verify before condense and forget: new work is settled before old is cleared away (sleeper.md)
        rec["parked"], marked, ok, gave_up, blocked = 0, [], [], False, False
        if "verify" not in sl.skip:
            todo = items[:len(items) - int(sl.lazy * len(items))]
            take = sl.take(planned, math.inf if left is None else left)
            gave_up, todo = take < len(todo), todo[:take]
            for k, (s, kind) in enumerate(todo, 1):
                c = sl.cost.get(kinds.get(s), 1) if sl.cost else 1
                if not room(c):
                    if sl.head_blocks or not sl.cost:
                        blocked = True
                        break
                    continue
                spend(c)
                if sl.park and kind == "new" and k % sl.park == 0:
                    run(v, "sleep", "unverifiable", s, "no source or neighbour states this number")
                    rec["parked"] += 1
                else:
                    ok.append(s)
            did["verify"] = len(ok)
            marked = list(ok)
            overlapping()
            verified(v, marked, foreign=sl.via == "foreign", nbrs=nbrs, stat=rec, quotes=sl.quotes)
        else:
            overlapping()
        if "condense" not in sl.skip:
            for a, b in pairs:
                if not room(2):
                    break
                spend(2)
                if a in live and b in live:
                    run(v, "sleep", "unrelated", a, b, "different quantities despite shared words")
                did["condense"] += 1
        if "forget" not in sl.skip:
            forget(cands)
        if "verify" not in sl.skip and not gave_up and not blocked:  # last the notes to check again (verify b), each at the
            again = []  # cost of a check: old knowledge waits behind new work and cleanup (sleeper.md)
            for k, s in enumerate(hot[:max(len(hot) - sl.leave_again, 0)], 1):
                c = sl.cost.get(kinds.get(s), 1) if sl.cost else 1
                if not room(c):
                    break
                spend(c)
                if sl.try_park and not source_found(Vault(v), Vault(v).read(live[s])):
                    parked_now = sb(v, "sleep", "unverifiable", s, "its source is gone and no neighbour states its numbers")[0] == 0
                    rec["again_parked" if parked_now else "again_refused"].append(s)
                elif sl.answered and k % sl.answered == 0:
                    run(v, "archive", s, "--why", "superseded", "--superseded-by", hot[0], "--fix-links")
                    rec["again_archived"].append(s)
                else:
                    again.append(s)
            if again:
                verified(v, again, foreign=sl.via == "foreign", nbrs=nbrs, stat=rec, quotes=sl.quotes)
                marked += again
            rec["again_done"] = len(again)
        open_n = planned - len(marked) - rec["parked"] - len(rec["again_parked"]) - len(rec["again_archived"])
        dr = rec["dream"]
        if sl.dream and "dream" not in sl.skip and not open_n:  # the dream starts when no listed note is open
            live, lim = notes_dir(v), root.cfg["limits"]["links"]
            for a, b in dream:
                if a not in live or b not in live:
                    continue
                if not room(plan=False):
                    break
                spend()
                na, nb = (root.read(live[x]) for x in (a, b))
                if self.rng.random() < sl.link_share and len(na.targets) < lim and len(nb.targets) < lim:
                    add_link(v, live[a], b, "shares the measured quantity")
                    add_link(v, live[b], a, "shares the measured quantity")
                    dr["linked"] += 1
                else:
                    run(v, "sleep", "unrelated", a, b, "shares words, not substance")
                    dr["unrelated"] += 1
                dr["done"] += 1
        work = sum(did.values()) + rec["parked"] + len(marked) + dr["done"]
        rec.update(verify_done=len(marked) + rec["parked"], verify_open=open_n, verify_types=dict(Counter(kinds.get(s, "?") for s in ok)),
                   units=spent, gave_up=gave_up, idle=work == 0)
        out = run(v, "check")
        assert " 0 errors" in out, out
        self.clock_at(rec["at"] + timedelta(minutes=self.sleep_minutes))
        word = {"silent": [], "honest": ["--out-of-time" if ran_dry else "--no-out-of-time"], "always_time": ["--out-of-time"],
                "always_choice": ["--no-out-of-time"]}[sl.says]
        run(v, "sleep", "done", f"alltag sleep {i} of {day}", *word)
        row = Vault(self.root).rows("sleep.tsv", SLEEP_FIELDS)[-1]
        rec.update(did=did, row=row, done_at=self.at(), size=int(row[8]), left=int(row[9]), expired=int(row[6]),
                   pleft={k: int(row[PART_COL[k] + 2]) if digits(row[PART_COL[k] + 2]) else None for k in PARTS},
                   after=dict(zip(("inbox", "verify", "forget"), (int(x) if digits(x) else None for x in row[QUEUE_COL:QUEUE_COL + 3]))))
        self.recs.append(rec)
        self.busy = max(self.busy, self.at())
        return rec


def make_life(tmp_path, *, start=date(2026, 11, 2), seed=1, notes=100, unchecked=0, inbox=0, forget=0, fade=(), hours=HOURS,
              log=None, inbox_age=(1, 6), **options) -> Life:
    """A vault for `Life`. notes: checked notes (baseline), spread over the last 40 days; forget: that many more are
    already forgetting candidates; fade[j]: notes that become candidates on day j; unchecked: new notes after the
    baseline; inbox: captures aged inbox_age days; log: rows of sleep.tsv (default: one empty sleep the evening before).
    options go to Life (sessions, sleep_minutes, overlap, clock_shift, use_new, edit_hook, ...). The clock is set to the first session."""
    rng = random.Random(seed)
    life = Life(init_vault(tmp_path), rng, start, hours, **options)
    life.clock(start - timedelta(days=1), 12)
    for _ in range(notes):
        life.note(day=start - timedelta(days=rng.randint(2, 40)))
    for _ in range(forget):
        life.fading.add(life.note(day=start - timedelta(days=rng.randint(95, 140))))
    for j, k in enumerate(fade):
        for _ in range(k):  # a note unused for 91 days has fallen below one half: R = 1 over (1 plus t over S) with S = 90
            life.fading.add(life.note(day=start + timedelta(days=j - 91)))
    run(life.root, "sleep", "baseline")
    for _ in range(unchecked):
        life.note(day=start - timedelta(days=1))
    for k in range(inbox):
        life.clock(start - timedelta(days=inbox_age[0] + k % (inbox_age[1] - inbox_age[0] + 1)), 12)
        life.capture()
    rows = log if log is not None else [((start - timedelta(days=1)).isoformat() + "T21:00", 0, 0, 0, 0, 0, 0, "s", 0, 0, 0)]
    write_log(life.root, "sleep.tsv", *rows)
    first = life.times(start)
    life.clock_at(first[0]) if first else life.clock(start, hours[0])
    return life


def shared_run(factory, key, build):
    """build() once for all xdist workers and tests: a lock file and a pickle in the temp root they share. `key` names the
    run; the result must be picklable."""
    import fcntl
    import pickle
    shared = factory.getbasetemp().parent / f"sim-{os.environ.get('PYTEST_XDIST_TESTRUNUID') or os.getpid()}"
    shared.mkdir(exist_ok=True)
    with open(shared / f"{key}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = shared / f"{key}.pickle"
        if not out.exists():
            out.write_bytes(pickle.dumps(build()))
        return pickle.loads(out.read_bytes())


_JOBS: dict = {}


def _job(name):
    return _JOBS[name]()


def in_parallel(jobs: dict) -> dict:
    """Run the callables of `jobs` at once, each in a forked process of its own (a life sets the clock in the environment, so
    two lives cannot share a process); returns name -> result. Without fork, one after the other."""
    if not hasattr(os, "fork") or len(jobs) < 2:
        return {k: f() for k, f in jobs.items()}
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    _JOBS.update(jobs)
    try:
        with ProcessPoolExecutor(len(jobs), mp_context=multiprocessing.get_context("fork")) as pool:
            futures = {k: pool.submit(_job, k) for k in jobs}
            return {k: f.result() for k, f in futures.items()}
    finally:
        for k in jobs:
            _JOBS.pop(k, None)


# ---- lives for the scenario files: built once, measured by the user's limits ----------------------------------------------

@dataclass
class Lived:
    """What a finished life leaves, picklable: sleep records, end-of-day queues, notes made, the load of each day."""
    recs: list
    days: list
    start: date
    made: list
    loads: dict
    extra: dict


def lived(root, phases, *, after=None, prep=None, measure=None, today="2026-11-01T12:00", **options) -> Lived:
    """A life in turn through `phases`: (days, load, sleeper) or ("pause", days). options go to `make_life`; prep(life) runs
    after the vault is made, after[k](life) after phase k, measure {name: fn(life)} at the end (the results go to `extra`).
    The environment is set and restored here."""
    Path(root).mkdir(parents=True, exist_ok=True)
    loads: dict = {}

    def counted(ld):
        def f(d, day):
            loads[d] = dict(ld(d, day) if callable(ld) else ld)
            return loads[d]
        return f
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("SB_TODAY", today)
        life = make_life(root, **options)
        if prep:
            prep(life)
        for k, ph in enumerate(phases):
            if ph[0] == "pause":
                life.pause(ph[1])
            else:
                life.live(ph[0], counted(ph[1]), ph[2])
            if after and k in after:
                after[k](life)
        extra = {k: f(life) for k, f in (measure or {}).items()}
    return Lived(life.recs, life.days, life.start, life.made, loads, extra)


def sleeps(r, a, b) -> int:
    """Sleeps on the days a to b - 1."""
    return sum(d["sleeps"] for d in r.days[a:b])


def plan_items(x) -> int:
    """Items a plan lists (counted from its text): inbox lines, forget candidates, notes to check, condense pairs twice."""
    li = x["listed"]
    return li["inbox"] + li["forget"] + li["verify"] + li["hot"] + 2 * li["condense"]


def plan_length(r, a, b) -> float:
    """Mean items of the plans of the days a to b - 1."""
    xs = [plan_items(x) for x in r.recs if a <= (x["day"] - r.start).days < b and not x["abandoned"]]
    return sum(xs) / max(len(xs), 1)


def inflow(r, d, queue) -> int:
    """What came into a queue on day d: captures, or new notes (those the sleeper made from the inbox too) and edits."""
    if queue == "inbox":
        return r.loads[d]["captures"]
    return sum(1 for day, _ in r.made if day == r.start + timedelta(days=d)) + r.loads[d]["edits"]


def two_days(r, queue) -> int:
    """Two days of the usual inflow into a queue: twice the median of the working days (a flood does not raise it)."""
    import statistics
    return 2 * int(statistics.median(inflow(r, d, queue) for d in r.loads))


def jam_free(r, first, show, last=None):
    """Z1: from day `first` on, no queue (verify, inbox) holds at the end of a day more than two days of the usual inflow;
    show(r) is the history for the message."""
    for d in r.days[first:last]:
        if d["off"]:
            continue
        for k in ("verify", "inbox"):
            assert d["q_" + k] <= two_days(r, k), \
                f"day {d['d']}: the {k} queue holds {d['q_' + k]}, two days of inflow are {two_days(r, k)}\n{show(r)}"
