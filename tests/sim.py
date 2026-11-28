"""Simulation helpers for the scenario tests: a big vault, a mechanical sleeper and a working day.

Everything goes through `helpers.sb` (in-process CLI). The date of a day is `SB_TODAY`, set by the caller. The sleeper
follows plugin/agents/sleeper.md step by step; where the agent would judge, it follows a fixed rule driven by the rng.
"""
from __future__ import annotations

import os
import random
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from helpers import add_note, init_vault, sb, write_log

from scientific_brain import inbox, usage
from scientific_brain.sleep import backlog
from scientific_brain.usage import (PART_COL, PARTS, QUEUE_COL, SLEEP_FIELDS, budget, budgets, demonstrated, digits,
                                    last_sleep_at, total_budget)
from scientific_brain.vault import Vault

PROJECTS = ["heat", "fft", "mag", "damage", "solver", "mesh", "tools", "_general"]
TYPES = ["finding"] * 9 + ["concept"] * 3 + ["derivation"] * 2 + ["decision"] * 3 + ["question"] * 2 + ["source"] * 2
SYLLABLES = "ka la ve no mor tis pra del fon gur hes jin ber tha xo ri su pen dro".split()
HEAD = re.compile(r"^## (\d)\.")
LINE = re.compile(r"^- `(?P<id>\w+)` (?P<age>\d+)d (?P<proj>\S+)(?P<due> DUE)?: (?P<text>.*)$")
HIT = re.compile(r"^([a-z0-9][a-z0-9-]*)  \[")


def today() -> date:
    return date.fromisoformat(os.environ["SB_TODAY"])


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
    """A valid note dated `day` (frontmatter `created` and `updated`)."""
    ex = {"created": day, "updated": day, **({"ref": f"10.1000/{slug}"} if typ == "source" else {}), **(extra or {})}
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


def notes_dir(v) -> dict:
    """slug -> relative path of every note in notes/."""
    return {rel.rsplit("/", 1)[1][:-3]: rel for rel in Vault(Path(v)).scan("notes")}


def archived(v) -> set:
    return {rel.rsplit("/", 1)[1][:-3] for rel in Vault(Path(v)).scan("archive")}


def title_words(v, slug, rel=None) -> list:
    n = Vault(Path(v)).read(rel or notes_dir(v)[slug])
    return n.get("title").split()


def edit_note(v, rel, sentence, day):
    """Append a sentence to the body and set `updated`: a file change that the next sb call finds as an edit."""
    p = Path(v) / rel
    text = re.sub(r"(?m)^updated: .*$", f"updated: {day}", p.read_text(encoding="utf-8"), count=1)
    p.write_text(text.rstrip("\n") + "\n\n" + sentence + "\n", encoding="utf-8")


def new_note(v, rng, vocab, project, typ="finding", why="a measured result with its condition", dup_of=None, slug=None):
    """`sb new` as the agent calls it (first without --anyway, then with when similar notes block it), then the
    skeleton is replaced by a filled note. Returns the slug."""
    day = today().isoformat()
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
                edit_note(v, live[ext[0]], f"Also: {m['text'][:80]}", d)
                slug = ext[0]
                res["extended"] += 1
            else:
                slug = new_note(v, rng, vocab, m["proj"] if m["proj"] != "_unsorted" else rng.choice(PROJECTS), "finding",
                                why="a line of the inbox with rank")
                live[slug] = notes_dir(v)[slug]
                res["created"].append(slug)
            run(v, "inbox", "resolve", m["id"], "--note", slug)
            res["promoted"] += 1
        elif r < 0.7:
            run(v, "inbox", "resolve", m["id"], "--drop")
            res["dropped"] += 1
        else:
            run(v, "inbox", "resolve", m["id"], "--wait")
            res["waited"] += 1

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
        if veto_every and i % veto_every == veto_every - 1:
            run(v, "sleep", "veto", s, "needed for the next measurement")
            res["vetoed"] += 1
            res["vetoed_slugs"].append(s)
        else:
            run(v, "archive", s, "--why", "faded")
            live.pop(s)
            res["faded"] += 1
            res["archived"].append(s)

    # 4. verify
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
    for k in range(0, len(ok), 40):
        run(v, "sleep", "verified", *ok[k:k + 40])
    res["verified"], res["verified_slugs"] = len(ok), ok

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
PHASES = ("inbox", "condense", "forget", "verify")


@dataclass
class Sleeper:
    """How a sleep goes. cap: items per sleep (a condense pair counts 2), in phase order; skip: phases left out; lazy: share
    of the verify list left open; park: every park-th new note of it is parked as unverifiable; bad: indices of sleeps
    that do one item only; abandon: indices of sleeps that begin and plan, then stop (no `done`)."""
    name: str
    cap: int | None = None
    skip: tuple = ()
    lazy: float = 0.0
    park: int = 0
    bad: tuple = ()
    abandon: tuple = ()


class Life:
    """A small vault lived in over simulated days. `live` runs days; at each session start the hook decides (as the real
    one does) whether a sleep is due, then the sleeper runs it; then the session works. Everything is logged in
    `recs` (one per sleep) and `days` (queues at the end of each day)."""

    def __init__(self, root, rng, start, hours=HOURS):
        self.root, self.rng, self.start, self.hours = Path(root), rng, start, hours
        self.vocab, self.d, self.recs, self.days, self.n, self.pool = Vocab(rng), 0, [], [], 10000, []
        self.fading: set = set()
        self.sessions: list = []  # one per session: time, hours since the last sleep (None: never), waiting work, due

    def clock(self, day, hour, minute=0):
        os.environ["SB_TODAY"] = f"{day.isoformat()}T{hour:02d}:{minute:02d}"

    def at(self) -> datetime:
        return datetime.fromisoformat(os.environ["SB_TODAY"])

    def note(self, typ=None, day=None, project=None) -> str:
        """A valid note written straight to notes/ (the index finds it with the next call)."""
        typ = typ or self.rng.choice(TYPES)
        day = (day or self.at().date()).isoformat()
        self.n += 1
        slug = f"{typ[:3]}-{self.n:05d}"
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
        pool = [x for x in self.pool if x[0] not in self.fading]
        for slug, path, _ in self.rng.sample(pool, min(edits, len(pool))):
            edit_note(self.root, path, f"Remeasured {self.rng.randrange(100)} on {d}.", d)
        for _ in range(recalls if pool else 0):
            slug, _, ws = self.rng.choice(pool)
            hits = [m[1] for ln in run(self.root, "recall", "-n", "5", *ws[:2]).split("\n") if (m := HIT.match(ln))]
            if hits:
                run(self.root, "show", hits[0])

    def queues(self) -> dict:
        return backlog(Vault(self.root), self.at().date())

    def due(self) -> bool:
        """What the session-start hook says."""
        return "sleep due" in run(self.root, "hook", "session-start")

    def live(self, days, load, sleeper, holiday=()):
        """days more days. load(d, date) gives the day's work totals (captures, news, edits, recalls); a day in holiday has
        no session at all."""
        for _ in range(days):
            day, d, nth = self.start + timedelta(days=self.d), self.d, 0
            if d not in holiday:
                tot = load(d, day)
                for i, h in enumerate(self.hours):
                    self.clock(day, h)
                    due = self.due()
                    at = last_sleep_at(Vault(self.root), day)
                    since = None if at is None else (self.at() - at).total_seconds() / 3600
                    # waiting work is read only where a sleep was allowed but not due (a sleep logs its own queues)
                    free = not due and (since is None or since >= usage.GAP_HOURS)
                    self.sessions.append(dict(at=self.at(), since=since, due=due, waiting=sum(self.queues().values()) if free else None))
                    if due:
                        nth += 1
                        self.sleep(sleeper, nth)
                    n = len(self.hours)
                    self.work(**{k: x * (i + 1) // n - x * i // n for k, x in tot.items()})
            self.clock(day, self.hours[-1], 59)
            self.days.append(dict(d=d, date=day, sleeps=nth, off=d in holiday, **{"q_" + k: x for k, x in self.queues().items()}))
            self.d += 1

    def sleep(self, sl: Sleeper, nth=1) -> dict:
        """One sleep by profile `sl`, logged in recs. The record has the state before it (queues, learned budgets, C), the
        plan (total, room and size per part, what it listed), what was done and the log row."""
        v, root, i = self.root, Vault(self.root), len(self.recs)
        day = self.at().date()
        rec = dict(i=i, at=self.at(), day=day, nth=nth, abandoned=i in sl.abandon, before=backlog(root, day),
                   learned=dict(budgets(root)[0]), C=budget(root), F=total_budget(root), D=demonstrated(root),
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
        items = [(m[1], m[2]) for ln in sec[4] if (m := re.match(r"^- (\S+) \((new|changed)", ln))]
        hot = [m[1] for ln in sec[4] if (m := re.match(r"^- (\S+) \(R=", ln))]
        rec["listed"] = dict(inbox=len(lines), due=sum(bool(m["due"]) for m in lines), ids=[m["id"] for m in lines],
                             condense=len(pairs), forget=len(cands), verify=len(items), hot=len(hot))
        if rec["abandoned"]:
            self.recs.append(rec)
            return rec
        left = 1 if i in sl.bad else sl.cap  # items the sleeper still takes on; None: any number
        did = dict.fromkeys(PHASES, 0)

        def room(cost=1) -> bool:
            return left is None or left >= cost

        def spend(cost=1):
            nonlocal left
            left = left if left is None else left - cost
        live = notes_dir(v)
        if "inbox" not in sl.skip:
            for m in lines:
                if not room():
                    break
                spend()
                if self.rng.random() < (0.5 if m["due"] else 0.4):
                    slug = self.note("finding", project=m["proj"] if m["proj"] != "_unsorted" else None)
                    run(v, "inbox", "resolve", m["id"], "--note", slug)
                else:
                    run(v, "inbox", "resolve", m["id"], "--drop")
                did["inbox"] += 1
        if "condense" not in sl.skip:
            for a, b in pairs:
                if not room(2):
                    break
                spend(2)
                if a in live and b in live:
                    run(v, "sleep", "unrelated", a, b, "different quantities despite shared words")
                did["condense"] += 1
        if "forget" not in sl.skip:
            for k, s in enumerate(cands):
                if not room():
                    break
                spend()
                if s in live:
                    if k % 7 == 6:
                        run(v, "sleep", "veto", s, "needed for the next measurement")
                    else:
                        run(v, "archive", s, "--why", "faded")
                did["forget"] += 1
        rec["parked"] = 0
        if "verify" not in sl.skip:
            todo = items[:len(items) - int(sl.lazy * len(items))]
            ok = []
            for k, (s, kind) in enumerate(todo, 1):
                if not room():
                    break
                spend()
                if sl.park and kind == "new" and k % sl.park == 0:
                    run(v, "sleep", "unverifiable", s, "no source or neighbour states this number")
                    rec["parked"] += 1
                else:
                    ok.append(s)
            did["verify"] = len(ok)
            marked = ok + (hot if room() else [])  # the most active notes (verify b) go along when verify has time
            for k in range(0, len(marked), 40):
                run(v, "sleep", "verified", *marked[k:k + 40])
        out = run(v, "check")
        assert " 0 errors" in out, out
        self.clock(day, self.at().hour, SLEEP_MIN)
        run(v, "sleep", "done", f"alltag sleep {i} of {day}")
        row = Vault(self.root).rows("sleep.tsv", SLEEP_FIELDS)[-1]
        rec.update(did=did, row=row, done_at=self.at(), size=int(row[8]), left=int(row[9]), expired=int(row[6]),
                   pleft={k: int(row[PART_COL[k] + 2]) if digits(row[PART_COL[k] + 2]) else None for k in PARTS},
                   after=dict(zip(("inbox", "verify", "forget"), (int(x) if digits(x) else None for x in row[QUEUE_COL:QUEUE_COL + 3]))))
        self.recs.append(rec)
        return rec


def make_life(tmp_path, *, start=date(2026, 11, 2), seed=1, notes=100, unchecked=0, inbox=0, forget=0, fade=(), hours=HOURS,
              log=None, inbox_age=(1, 6)) -> Life:
    """A vault for `Life`. notes: checked notes (baseline), spread over the last 40 days; forget: that many more are
    already forgetting candidates; fade[j]: notes that become candidates on day j; unchecked: new notes after the
    baseline; inbox: captures aged inbox_age days; log: rows of sleep.tsv (default: one empty sleep the evening before).
    The clock is set to the first session."""
    rng = random.Random(seed)
    life = Life(init_vault(tmp_path), rng, start, hours)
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
    life.clock(start, hours[0])
    return life
