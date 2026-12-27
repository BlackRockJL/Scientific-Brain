"""Sleep: the plan of candidate lists for the five phases, veto, unrelated, verified and done."""
from __future__ import annotations

import hashlib
import math
import os
import re
from bisect import bisect_right
from collections import Counter
from datetime import date, datetime, timedelta
from itertools import chain, permutations, zip_longest
from pathlib import Path

from . import inbox, now, usage
from .index import STOP, Index, fold, prepare
from .links import cr, fm_end
from .now import present_ids  # `now` is a local name in some functions here
from .vault import WIKI, SbError, Vault, clean, read_raw, write_atomic

SLEEPING, SNAP = "sleeping", "snapshot.tsv"  # .sb/ files: running sleep (start date, then shown/planned/verified ids), slug+hash of checked notes
DIGEST = "2"  # snapshot rows of this version hash a note without its ## Links section and with masked link targets
UNRELATED = "unrelated.tsv"  # .sb/ file: date, slug, slug, reason, renames so far of every pair judged unrelated
UNVERIFIABLE = "unverifiable.tsv"  # .sb/ file: date, slug, reason, renames so far, digest of every note parked as unverifiable
VERIFIED = "verified.tsv"  # .sb/ file: date, slug, the source or neighbour it was checked against, renames so far, the quote found there
# ("unchecked: " in front of one sb could not look up)
AGAIN = "again.tsv"  # .sb/ file: date, slug, renames so far of every note a finished sleep was to check again, or shown as core note, and left
LISTED = "listed.tsv"  # .sb/ file: date, slug, renames so far of every unchecked note a sleep plan listed under verify
FORGETTING = "forgetting.tsv"  # .sb/ file: date, slug, renames so far of the forget candidates the last live plan listed (FB 2)
CUT = "condense.tsv"  # .sb/ file: date, slug, renames so far of the notes of near-duplicate pairs the last live plan cut or did not reach
CORE, NEAREST = 5, 15  # core notes a plan offers beside newer ones (`overtaken`), and the nearest notes of a new one looked at for them
SEEDS, FAR_POOL = 20, 50  # dream: notes that seed the near pairs; most active concepts and derivations for the far pair
MIN_PROMOTION = 10  # the promotion warning needs at least this many settled lines, recent and before, to mean anything
SEED_MIN = 30  # `baseline --seed`: days before the first seeded note can fade


def started(v: Vault) -> date | None:
    """Start date of the running sleep, None if none runs; an unreadable file counts as ancient."""
    try:
        start = usage.marker(v)
    except ValueError:
        return date.min
    return start.date() if isinstance(start, datetime) else start


def stale(v: Vault, day: date) -> bool:
    """A marker left behind (see `usage.marker_stale`): it blocks nothing and tags nothing as sleep."""
    try:
        start = usage.marker(v)
    except ValueError:
        return True
    return start is not None and usage.marker_stale(start, day)


def running(v: Vault, day: date) -> bool:
    """A sleep runs: its marker is there and at most a day old."""
    return started(v) is not None and not stale(v, day)


def due(v: Vault, n_notes: int, day: date, work: dict | None = None) -> str | None:
    """The 'sleep due' line, or None; None while a sleep runs, since a second sleeper would be refused."""
    if running(v, day):
        return None
    work = backlog(v, day) if work is None else work
    return usage.sleep_due(v, n_notes, work["inbox"], day, work)


def begin(v: Vault, day: date, force=False) -> str:
    with v.locked():
        start, msg = started(v), f"sleep started {day}"
        if start is not None:
            if not force and not stale(v, day):
                raise SbError(f"a sleep has been running since {start}; finish it with 'sleep done' or use --force")
            settle(v)  # what the abandoned sleep verified stays verified
            release(v, start)
            (v.sb_dir / SLEEPING).unlink(missing_ok=True)
            msg += f" (replaced the sleep from {start})"
        v.sb_dir.mkdir(exist_ok=True)
        try:
            with open(v.sb_dir / SLEEPING, "x", encoding="utf-8") as f:  # exclusive: of two parallel begins one fails
                f.write(f"{day.isoformat()}\nbegun\t{usage.stamp(day)}\n")  # with the time: a marker left behind is noticed within hours
        except FileExistsError:
            raise SbError("another sleep began meanwhile; finish it with 'sleep done' or use --force") from None
        v.append("usage.tsv", day.isoformat(), "sleep", "begin", "-")  # the sleep's usage starts after this row
        remember(v, "donerows", [len(v.rows(inbox.DONE, 3))])  # bookings and rejections of this sleep follow these rows,
        remember(v, "unrelrows", [len(v.rows(UNRELATED, 5))])  # so a second sleep on one day does not count the first's
    if (v.sb_dir / "index.sqlite").exists():  # the plan asks the index dozens of questions: merged segments answer them faster
        try:
            Index(v).optimize()
        except SbError:
            pass  # a damaged or locked index is the next sync's concern, not the sleep's
    return msg


def since_begin(v: Vault, name: str, n: int, kind: str, at: int, start: date) -> list:
    """Rows of .sb/<name> written in the running sleep: after the row count its begin noted under kind; a marker
    without it (sb <= 0.3.0) falls back to rows dated from the sleep's date on (column at)."""
    rows, mark = v.rows(name, n), [int(x) for x in remembered(v, kind) if x.isdigit()]
    if mark:
        return rows[min(mark):]
    return [] if start == date.min else [r for r in rows if r[at] >= start.isoformat()]  # unreadable marker: no history


def booked_now(v: Vault, start: date) -> list:
    """(id, date, outcome) of the inbox bookings of the running sleep."""
    return since_begin(v, inbox.DONE, 3, "donerows", 1, start)


def rejected_now(v: Vault, start: date) -> set:
    """Pairs (frozensets of current slugs) judged unrelated in the running sleep."""
    fol = usage.follower(v)
    return {frozenset((fol(a, usage.count(n)), fol(b, usage.count(n))))
            for _, a, b, _, n in since_begin(v, UNRELATED, 5, "unrelrows", 0, start)}


def begin_row(v: Vault, start: date, rows: list):
    """Row number of the running sleep's begin row in usage.tsv rows, None if there is none."""
    return max((i for i, r in enumerate(rows) if r[1:3] == ["sleep", "begin"] and (start == date.min or r[0] == start.isoformat())),
               default=None)  # an unreadable marker has no date: its last begin row stands in


def pending(v: Vault, start: date) -> list:
    """(row number, row) of the usage logged as sleep since the running sleep began (its begin row, else its date)."""
    rows = v.rows("usage.tsv", 4)
    first = begin_row(v, start, rows)
    if first is None and start == date.min:
        return []
    return [(i, r) for i, r in enumerate(rows)
            if r[1] == "sleep" and (i > first if first is not None else r[0] >= start.isoformat())]


def bound(v: Vault, start: date, notes=None) -> set:
    """Current slugs of the notes the running sleep may claim (E3): those of its plan's work (verify, forget, condense),
    of its dream pairs, those it verified and those its booked inbox lines went into. Neighbours a plan only names
    are not among them: an edit of one is the user's."""
    fol, m = usage.follower(v), usage.renames(v)

    def follow(x, n):
        return fol(x, n) if n is not None else current(m, notes, x) if notes is not None else m.get(x, x)
    out = set()
    for item, n in remembered_rows(v, "work"):
        kind, _, x = item.partition(":")
        out.update(follow(s, n) for s in (x.split("|") if kind == "condense" else [x]) if kind != "inbox")
    for p, n in remembered_rows(v, "dream"):
        out.update(follow(s, n) for s in p.split("|"))
    out |= remembered_now(v, "verified", notes)
    out |= {follow(o[5:], None) for _, _, o in booked_now(v, start) if o.startswith("note:")}
    return out


def release(v: Vault, start: date, held: set | None = None):
    """Give back the use the main session logged during the sleep: recall and show, edits of notes the sleep cannot claim
    (`bound`), each with its caller (edits are found by the index sync). The sleeper reads what its plans name and the
    candidates it may forget: that is no use (FB 1), so a read after the first plan of a note a plan named or the sleep claims,
    and a read of a forgetting candidate at any time, stay sleep; a read before the plan, or of any other note, is the other
    session's. Veto counts anyway, create is logged as work from the start. A row given back already (a `done` that died
    half way, a begin that replaced it) is not given back again: the rows after the begin row tell which."""
    if start == date.min:
        return
    cur, rows = usage.renamer(v), v.rows("usage.tsv", 4)
    held = bound(v, start) if held is None else held
    plan_row = min((int(x) for x in remembered(v, "planrow") if x.isdigit()), default=None)  # usage rows before the first plan
    named = cands = None  # computed on the first read, before anything is given back (a candidate is judged by use before the sleep)
    first = begin_row(v, start, rows)
    back = Counter(tuple(r[0:1] + r[2:]) for i, r in enumerate(rows)
                   if r[1] in ("work", "sync") and r[2] in ("show", "recall", "edit") and first is not None and i > first)
    pend = pending(v, start)
    for i, (d, _, kind, slug) in pend:
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        if kind in ("show", "recall"):
            if named is None:
                named = held | remembered_now(v, "planned") | checklist(v, {}, hot=True)
                cands = {x[0] for x in usage.forget_candidates(v, usage.today())}
                for j, (d0, _, k, sl) in pend:  # a note vetoed in this sleep was a candidate, though no longer one
                    try:
                        if k == "veto":
                            cands.add(cur(sl, j, date.fromisoformat(d0)))
                    except ValueError:
                        pass
            if cur(slug, i, day) in cands or plan_row is not None and i >= plan_row and cur(slug, i, day) in named:
                continue
        if kind in ("show", "recall") or kind == "edit" and cur(slug, i, day) not in held:
            key = (d, kind, cur(slug, i, day))
            if back[key]:
                back[key] -= 1
                continue
            v.append("usage.tsv", d, "sync" if kind == "edit" else "work", kind, key[2])


def claimed(v: Vault, start: date) -> dict:
    """What the running sleep claims of the work logged since its begin (E3): 'archive' the archived notes of its forget,
    condense and verify work, 'create' (date, slug) of the notes created for an inbox line it booked or linking both notes
    of one of its dream pairs, 'held' the notes whose edits are its own (`bound`), 'logged' the claims written already.
    Everything else another session did meanwhile is that session's work."""
    rows, notes = v.rows("usage.tsv", 4), load(v)
    first, cur, fol, m = begin_row(v, start, rows), usage.renamer(v), usage.follower(v), usage.renames(v)
    held = bound(v, start, notes)
    upkeep = set()
    for item, n in remembered_rows(v, "work"):
        kind, _, x = item.partition(":")
        if kind in ("forget", "condense", "verify"):  # verify archives what is wrong beyond repair
            upkeep.update(fol(s, n) if n is not None else current(m, notes, s) for s in x.split("|"))
    upkeep |= remembered_now(v, "upkeep", notes)  # what a later plan showed
    upkeep |= {s for kind in ("check", "recheck", "core") for s in remembered_now(v, kind, notes)  # a check archives what is wrong or
               if (rel := v.find(s, ("archive",))) and v.read(rel).get("archived_why") != "faded"}  # answered; faded is another session's
    booked = {o[5:] for _, _, o in booked_now(v, start) if o.startswith("note:")}
    pairs = [{fol(s, n) if n is not None else m.get(s, s) for s in p.split("|")} for p, n in remembered_rows(v, "dream")]
    out = {"archive": [], "create": [], "held": held, "logged": set()}
    planless = not remembered(v, "size")  # no plan (or an unreadable marker): nothing tells, the old rule counts all
    if first is None:
        return out
    for i, (d, caller, kind, slug) in enumerate(rows[first + 1:], first + 1):
        try:
            now = cur(slug, i, date.fromisoformat(d))
        except ValueError:
            continue
        if kind == "archive" and caller == "sleep" and (planless or now in upkeep):
            out["archive"].append(now)
        elif kind == "create" and (planless or now in booked or slug in booked
                                   or now in notes and any(p <= set(notes[now].targets) for p in pairs if len(p) == 2)):
            out["create"].append((d, slug))
        elif kind == "claim" and caller == "sleep":
            out["logged"].add((d, slug))
    return out


def succeeds_now(v: Vault, slug: str) -> str | None:
    """The archived note slug became the successor of in the running sleep, None if there is none."""
    if (start := started(v)) is None:
        return None
    rows, cur = v.rows("usage.tsv", 4), usage.renamer(v)
    if (first := begin_row(v, start, rows)) is None or not any(
            r[2] == usage.SUCCESSOR and cur(r[3], i, usage.today()) == slug for i, r in enumerate(rows) if i > first):
        return None
    for rel in v.scan("archive"):  # one taken back meanwhile (`restore`) needs no successor
        try:
            if slug in (n := v.read(rel)).get("superseded_by", []):
                return n.slug
        except SbError:
            continue
    return None


def text_digest(raw: str, links=False) -> str:
    """Content hash of a note's text without its frontmatter `verified:` field, which sleep itself sets. Without links
    (the current form) the ## Links section is left out and link targets are masked, so renames, repaired links and
    new links found in a dream change nothing; with links, the hash of snapshot rows before DIGEST."""
    parts = raw.replace("\r\n", "\n").split("\n")
    end, keep, sec = fm_end(parts), [], ""
    for i, x in enumerate(parts):
        if 0 < i < end and x.startswith("verified:"):
            continue
        if i > end and not links:
            sec = x[3:].strip() if x.startswith("## ") else sec
            if sec == "Links":
                continue
            x = WIKI.sub("[[]]", x)
        keep.append(x)
    text = "\n".join(keep)
    return hashlib.sha1((text if links else text.rstrip()).encode()).hexdigest()


def digest(n) -> str:
    """Content hash of a note as the snapshot holds it (see text_digest); kept on the note, which never changes."""
    if (d := n.__dict__.get("_digest")) is None:
        d = n.__dict__["_digest"] = text_digest(n.raw)
    return d


def checked(n, snap: dict) -> bool:
    """Unchanged since its last check: the snapshot hash matches, or, never snapshotted, verified on or after updated."""
    if (h := snap.get(n.slug)) is not None:
        return h == digest(n)
    return bool(n.get("verified")) and str(n.get("verified")) >= str(n.get("updated") or "")


def checked_on(n) -> date | None:
    """The day of a note's last check (`verified:`), None if never or unreadable."""
    try:
        return date.fromisoformat(str(n.get("verified"))[:10]) if n.get("verified") else None
    except ValueError:
        return None


def remember(v: Vault, kind: str, ids):
    """Note in the running sleep's marker which inbox lines a plan showed or which notes were verified, each with the
    number of renames so far, so that a slug follows only the renames made after it."""
    if started(v) is not None:
        n = len(v.rows("renames.tsv", 5))
        with open(v.sb_dir / SLEEPING, "a", encoding="utf-8") as f:
            f.writelines(f"{kind}\t{i}\t{n}\n" for i in ids)


def remembered_rows(v: Vault, kind: str) -> list:
    """(id, renames count or None) of the marker lines of kind, in the order they were written."""
    try:
        rows = (v.sb_dir / SLEEPING).read_text(encoding="utf-8").split("\n")[1:]
    except OSError:
        return []
    return [(r.split("\t")[1], usage.count(r.split("\t")[2]) if r.count("\t") > 1 else None)
            for r in rows if r.startswith(kind + "\t")]


def remembered(v: Vault, kind: str) -> set:
    return {i for i, _ in remembered_rows(v, kind)}


def remembered_now(v: Vault, kind: str, notes=None) -> set:
    """Current slugs of the marker lines of kind (planned, verified); a line without a count (sb <= 0.3) maps by name."""
    fol, m = usage.follower(v), usage.renames(v)
    return {fol(s, n) if n is not None else current(m, notes, s) if notes is not None else m.get(s, s)
            for s, n in remembered_rows(v, kind)}


def snapshot(v: Vault) -> dict:
    """Slug -> content hash at its last check. A row follows only the renames made after it was written (third column:
    rows of renames.tsv then), so a note created under a freed name keeps its own row; an old row without it follows
    all renames unless the target has a row of its own. Rows hashed before DIGEST (fourth column) are migrated once."""
    try:
        raw = (v.sb_dir / SNAP).read_text(encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    rows = [r for r in v.rows(SNAP, 4) if r[0]]
    fol, m, own, out, old = usage.follower(v), usage.renames(v), {r[0] for r in rows}, {}, set()
    for s, h, c, ver in rows:
        if (n := usage.count(c)) is not None:
            s = fol(s, n)
        elif (t := m.get(s, s)) not in own:
            s = t
        out[s] = h
        (old.add if ver != DIGEST else old.discard)(s)
    if old:
        out = migrate(v, out, old, raw)
    return out


def migrate(v: Vault, snap: dict, old: set, raw: str) -> dict:
    """Rehash rows of an older digest: a note still as it was checked gets its current hash, a changed one keeps the
    old hash and stays changed. So a new digest does not put every note back into verify. Written once, unless
    another process rewrote the snapshot meanwhile (checked under the vault lock)."""
    out = dict(snap)
    for loc in ("notes", "archive"):
        for rel in v.scan(loc):
            s = rel.rsplit("/", 1)[1][:-3]
            if s in old:
                try:
                    n = v.read(rel)
                except SbError:
                    continue
                if text_digest(n.raw.replace("\r", "\n"), links=True) == snap[s]:  # sb <= 0.3 read a lone CR as a line break
                    out[s] = digest(n)
    try:
        with v.locked():
            if (v.sb_dir / SNAP).read_text(encoding="utf-8", errors="replace") == raw:
                save_snapshot(v, out)
    except OSError:
        pass  # read-only or gone: migrate again next time
    return out


def save_snapshot(v: Vault, rows: dict):
    """Write the rows with the number of renames they already account for and the digest version."""
    n = len(v.rows("renames.tsv", 5))
    v.sb_dir.mkdir(exist_ok=True)
    write_atomic(v.sb_dir / SNAP, "".join(f"{s}\t{h}\t{n}\t{DIGEST}\n" for s, h in sorted(rows.items())))


def unverify(v: Vault, slug: str):
    """The note must be checked again whatever its text: its snapshot row gets a hash no text has. For a note restored
    from `wrong` (cli restore calls it), whose old row would otherwise still match."""
    with v.locked():
        save_snapshot(v, snapshot(v) | {slug: "-"})


def settle(v: Vault):
    """Snapshot what the running (or abandoned) sleep checked: a note verified in it with the hash it had when it was
    verified (an edit after that is not blessed), unless its row holds its current hash already; a note without row
    that `checked` accepts, with its current hash. Archived notes keep their row, so a restored note is compared."""
    notes, m, fol = load(v), usage.renames(v), usage.follower(v)
    snap, done, at = snapshot(v), remembered_now(v, "verified", notes), {}
    for item, n in remembered_rows(v, "vhash"):
        s, _, h = item.rpartition("|")
        at[fol(s, n) if n is not None else current(m, notes, s)] = h
    rows = dict(snap)
    for s, note in notes.items():
        if s in done and rows.get(s) != digest(note):
            rows[s] = at.get(s, digest(note))
        elif s not in snap and checked(note, snap):
            rows[s] = digest(note)
    save_snapshot(v, rows)


def last_listed(v: Vault, notes: dict, log: str = LISTED) -> dict:
    """Current slug -> date of the last row of log (listed.tsv, or again.tsv for the notes to check again) that named it under
    verify after its last `verified:` (a listing that a check followed no longer counts)."""
    fol, out = usage.follower(v), {}
    for d, s, n in v.rows(log, 3):
        if (s := fol(s, usage.count(n))) in notes and d > str(notes[s].get("verified") or ""):
            out[s] = d
    return out


def cut_pending(v: Vault, notes: dict) -> set:
    """Current slugs of the notes of near-duplicate pairs the last live plan found but had no room for, and of the notes
    its search did not reach. The next plan compares them first, so a cut pair comes back in the next sleep instead of
    in its turn, when a newer note may hide it. Each live plan replaces the file: a pair that no longer turns up leaves it."""
    return set(cut_since(v, notes))


def cut_since(v: Vault, notes: dict) -> dict:
    """`cut_pending` with the date each note was first cut or left unread (a plan keeps the date when it cuts the note
    again), so the next plan takes the longest waiting first and no note waits behind others for good."""
    fol, out = usage.follower(v), {}
    for d, s, n in v.rows(CUT, 3):
        if (t := fol(s, usage.count(n))) in notes and d < out.get(t, "\uffff"):
            out[t] = d
    return out


def current(m: dict, notes, s: str) -> str:
    """Slug a name stands for now: itself while a note has it (a freed name may be reused), else its rename target."""
    return s if s in notes else m.get(s, s)


def baseline(v: Vault, day: date, seed_days: int | None = None) -> tuple:
    """Accept every note in notes/ as checked in its current form, e.g. after an import; `verified` stays untouched.
    With seed_days, notes without any use (index-found edits do not count) get one start use today, weighted so that they fade one by one between
    SEED_MIN and seed_days days from now, the least recently updated first. Returns (unchecked before, seeded)."""
    if started(v) is not None and not stale(v, day):
        raise SbError("a sleep is running; finish it first (sb sleep done)")
    if seed_days is not None and seed_days <= SEED_MIN:
        raise SbError(f"--seed needs more than {SEED_MIN} days")
    with v.locked():
        notes, snap = load(v), snapshot(v)
        new = sum(not checked(n, snap) for n in notes.values())
        save_snapshot(v, snap | {s: digest(n) for s, n in notes.items()})  # archived notes keep their row
    used = set(usage.events(v, ignore_sync=True)) | set(usage.seeds(v))  # index-found edits are no use; seeded once is enough
    if seed_days is None:
        return new, spread(v, day, notes, used)
    bare = sorted((str(n.get("updated") or n.get("created") or ""), s) for s, n in notes.items() if s not in used)
    for i, (_, s) in enumerate(bare):
        t = SEED_MIN + (seed_days - SEED_MIN) * (i / (len(bare) - 1) if len(bare) > 1 else 1)
        # one use of weight w fades after T days when w^2 (H + 1) = T + 1
        v.append(usage.SEEDS, day.isoformat(), s, f"{((t + 1) / (usage.OLD_H.get(notes[s].get('type'), 90) + 1)) ** 0.5:.6f}")
    return new, len(bare)


def spread(v: Vault, day: date, notes: dict, used: set) -> int:
    """Plain `baseline` after an import (E4): notes without any use that would fade by today or soon are not all forget
    candidates at once. Ordered by the day they fade on their own (then the oldest change first), as many as one plan
    holds (C: the plan size, or the most a sleep ever managed if that is more: a weak week at the import must not set the pace of
    a whole import, `usage.proven_size`) keep it; each further one gets a start use that lets it fade from SEED_MIN days on, C notes
    per WEEK days, unless it fades later on its own (a seed sets the rest a later use grows from, so never a short one). So a sleep can always clear what fades, and an import fades one by one as with
    --seed. Returns the number of notes seeded."""
    c = max(usage.plan_size(v), usage.proven_size(v), 1)
    sc = {x[0]: x for x in usage.scores(v, day)}
    bare = sorted(((usage.fade_day(sc[s][4], sc[s][5], day), str(n.get("updated") or n.get("created") or ""), s)
                   for s, n in notes.items() if s not in used and s in sc), key=lambda x: (x[0], x[1], x[2]))
    seeded = 0
    for j, (fade, _, s) in enumerate(bare[c:]):
        t = SEED_MIN + usage.WEEK * (j + 1) / c  # days from today: C notes a week after the rest a seed has at least
        if (fade - day).days >= t:
            continue
        # one use of weight w fades after T days when w^2 (H + 1) = T + 1
        v.append(usage.SEEDS, day.isoformat(), s, f"{((t + 1) / (usage.OLD_H.get(notes[s].get('type'), 90) + 1)) ** 0.5:.6f}")
        seeded += 1
    return seeded


def backlog(v: Vault, day: date, settled=False) -> dict:
    """Work waiting for a sleep: undecided inbox lines, notes not checked since they changed, forget candidates. With
    settled, as `settle` will leave it: a note the running sleep verified and did not edit since counts as checked."""
    notes, snap, s0 = load(v), snapshot(v), usage.learned(v, day)  # what is learned is computed once for all three
    rest = parked(v, day, notes, s0)
    if settled:
        fol, at = usage.follower(v), {}
        for item, n in remembered_rows(v, "vhash"):
            sl, _, h = item.rpartition("|")
            at[fol(sl, n) if n is not None else sl] = h
        rest = rest | {s for s in remembered_now(v, "verified", notes) if s in notes and at.get(s, digest(notes[s])) == digest(notes[s])}
    return {"inbox": len(inbox.undecided(v, day)), "verify": sum(not checked(n, snap) and s not in rest for s, n in notes.items()),
            "forget": len(usage.forget_candidates(v, day, usage.scores(v, day, s0)))}


def old_checks(notes: dict, snap: dict, out: set, sc: list, day: date) -> tuple:
    """The rows of sc (`usage.scores`) of the notes to check again, the most active first: (faded, never), those checked longer
    ago than their stability and those a baseline took over without a check. out: notes left out (parked, forget candidates)."""
    pool = [x for x in sorted(sc, key=usage.active) if x[0] in notes and x[0] not in out and checked(notes[x[0]], snap)]
    return ([x for x in pool if (c := checked_on(notes[x[0]])) and (day - c).days > x[4]],
            [x for x in pool if not notes[x[0]].get("verified")])


def old_state(v: Vault, day: date, sc: list) -> dict:
    """The stock of old checks for `sb stats` and `sb review`: faded and never as in `old_checks`, done: those the sleeps of
    the last WEEK days settled, coming: those that fade within the next WEEK days."""
    notes = load(v)
    out = parked(v, day, notes) | {x[0] for x in usage.forget_candidates(v, day, sc)}
    snap = snapshot(v)
    faded, never = old_checks(notes, snap, out, sc, day)
    soon = old_checks(notes, snap, out, sc, min(day, date.max - timedelta(days=usage.WEEK)) + timedelta(days=usage.WEEK))[0]
    now = datetime.fromisoformat(usage.stamp(day))
    done = sum(p["hot_done"] for at, r in usage.sleep_rows(v, day) if now - at <= timedelta(days=usage.WEEK)
               and (p := usage.part_row(r))["hot_logged"])
    return {"faded": len(faded), "never": len(never), "done": done, "coming": len(soon) - len(faded)}


def load(v: Vault) -> dict:
    out = {}
    for rel in v.scan("notes"):
        try:
            n = v.read(rel)
        except SbError:
            continue
        out[n.slug] = n
    return out


WORD = re.compile(r"\w+")


def words(text) -> list:
    return list(dict.fromkeys(re.findall(r"\w+", text)))


class Holders:
    """Which notes contain a word as a substring of their folded text (as `cover` counts it), found in one string that
    joins all texts, so a word costs one scan of memory and not one test per note."""

    def __init__(self, txt: dict, wsets: list | None = None):
        self.pos, self.memo, self.texts, self.names = {name: i for i, name in enumerate(txt)}, {}, list(txt.values()), list(txt)
        self.wsets, self.corpus, self.vocab = wsets, None, None

    @staticmethod
    def _joined(parts: list) -> tuple:
        starts, at = [], 0
        for t in parts:
            starts.append(at)
            at += len(t) + 1
        return "\0".join(parts), starts

    @staticmethod
    def _scan(corpus: str, starts: list, w: str) -> set:
        """Indices of the parts of corpus that contain w: each find jumps to the next part, one scan in all."""
        out, i, n = set(), corpus.find(w), len(starts)
        while i >= 0:
            d = bisect_right(starts, i) - 1
            out.add(d)
            i = corpus.find(w, starts[d + 1]) if d + 1 < n else -1
        return out

    def of(self, w: str) -> frozenset:
        """Indices of the notes whose text contains w. A w of word characters lies inside one word of a text, so the
        words are searched (about a tenth of the text) and their notes joined; any other w scans the texts."""
        if (hit := self.memo.get(w)) is None:
            if self.wsets is not None and WORD.fullmatch(w):
                if self.vocab is None:
                    holders: dict = {}
                    for d, ws in enumerate(self.wsets):
                        for u in ws:
                            holders.setdefault(u, []).append(d)
                    words = list(holders)
                    self.vocab = (*self._joined(words), [holders[u] for u in words])
                corpus, starts, notes_of = self.vocab
                hit = frozenset(chain.from_iterable(notes_of[k] for k in self._scan(corpus, starts, w)))
            else:
                if self.corpus is None:
                    self.corpus = self._joined(self.texts)
                hit = frozenset(self._scan(*self.corpus, w))
            self.memo[w] = hit
        return hit

    def some_cover(self, ws: list, skip: str, share: float, also=None) -> bool:
        """True when a note other than skip contains enough of the words ws for found / len(ws) >= share, and also(its
        name) holds if given. A note with `need` of the k words contains at least one of any k - need + 1 of them, so only
        the holders of those are tested."""
        k = len(ws)
        need = next((c for c in range(k + 1) if c / k >= share), k + 1)
        if need <= 0:
            return also is None or any(also(x) for x in self.names if x != skip)
        me = self.pos.get(skip, -1)
        pool = sorted({d for w in ws[:k - need + 1] for d in self.of(w)}) if need <= k else ()
        held = [self.of(w) for w in ws]  # a note contains w if it is among its holders: a set lookup, not a text scan
        return any(d != me and sum(d in h for h in held) >= need and (also is None or also(self.names[d])) for d in pool)


def plan(v: Vault, idx, day: date) -> str:
    lc, notes = v.cfg["lifecycle"], load(v)
    live = (st := started(v)) is not None and not stale(v, day)  # a forgotten marker is no running sleep: remember nothing, read nothing

    def rem(kind, ids):
        if live:
            remember(v, kind, ids)
    txt = {s: fold(f"{n.get('title')} {n.get('cue')} {n.body}") for s, n in notes.items()}
    wsets = [set(re.findall(r"\w+", t)) for t in txt.values()]  # the words of each folded text, for df and `Holders`
    df, lim = Counter(chain.from_iterable(wsets)), max(3, len(notes) // 2)

    kept = {}  # (text, lo, cap) -> keys: df and lim are fixed for this plan, so a text always gives the same keys

    def keys(text, lo=0, cap=None) -> list:
        """Folded words of text that occur in lo..lim notes (stop words fall out), the rarest cap of them."""
        if (hit := kept.get((text, lo, cap))) is None:
            ws = [w for w in prepare(words(text))[0] if lo <= df[w] <= lim]
            hit = kept[text, lo, cap] = sorted(ws, key=lambda w: df[w])[:cap]
        return list(hit)

    def near(ws, skip, n, cover=None, locs=("notes",)) -> list:
        return [r for r in idx.search(ws, locs, None, n + 1, cover)[0] if r[0] != skip][:n] if ws else []

    listed = set()  # notes the plan names, neighbours included
    s0 = usage.learned(v, day)
    sc = usage.scores(v, day, s0)
    last_use = {x[0]: x[5] for x in sc}
    queue_lines = sorted(inbox.undecided(v, day), key=lambda r: (r[1], r[0]))  # a waiting line returns once due
    cands = usage.forget_candidates(v, day, sc)
    # forgetting that got nothing done last time: the candidates the last plan listed all wait still, so they come before the
    # others and the first of them is worked first (sleeper.md). New work goes before cleanup, but the one place forgetting is
    # guaranteed is not left out for good under a flood (FB 2, as a cut pair in condense); once one candidate of a plan was
    # settled, forgetting is served and the order stays. The first plan of a sleep sets the set, a later one repeats it.
    fol_f = usage.follower(v)
    if live and remembered(v, "planday"):
        left = remembered_now(v, "left") & {x[0] for x in cands}
    else:
        listed_f = {fol_f(s, usage.count(n)) for _, s, n in v.rows(FORGETTING, 3)}
        left = listed_f & {x[0] for x in cands}
        left = left if left == listed_f else set()
        rem("left", sorted(left))
    cands = sorted(cands, key=lambda x: x[0] not in left)
    snap, last = snapshot(v), usage.last_sleep(v)
    def fresh(s, n) -> bool:
        """Changed or created since the last sleep (everything before the first); a note without a snapshot row counts
        as changed when updated after it."""
        return (not last or (s in snap and snap[s] != digest(n)) or str(n.get("created") or "") >= last.isoformat()
                or (s not in snap and str(n.get("updated") or "") > last.isoformat()))

    def cover(s, o, ws=None) -> float:
        """Share of the title and cue words of s found in o, the smaller of both ways: an overview note contains the
        words of every note it summarises, yet duplicates neither."""
        ws = ws or keys(f"{notes[s].get('title')} {notes[s].get('cue')}", 0, 8)
        back = keys(f"{notes[o].get('title')} {notes[o].get('cue')}", 0, 8) or ws
        return min(sum(w in txt[o] for w in ws) / len(ws), sum(w in txt[s] for w in back) / len(back)) if ws else 0.0

    span = int(usage.FLOOR)  # fixed: no learned rest is shorter, so each note is compared before it can fade, and no day shifts
    gone = span if not last else min((day - last).days, span)

    def turn(s) -> bool:
        """The day of s in the rolling condense came since the last sleep, so a pair no plan could list returns."""
        return (day.toordinal() - int(hashlib.sha1(s.encode()).hexdigest()[:8], 16)) % span < gone

    rest = parked(v, day, notes, s0)
    seen, since = last_listed(v, notes), last.isoformat() if last else ""
    ours = planned(v, notes) if live else set()  # this sleep's first plan listed them: a later plan shows them again first
    done_now = remembered_now(v, "verified", notes) if live else set()
    # the longest waiting first, so no note waits long: a new note since it was created, a changed one since its last
    # check (else since its change), so a note edited again and again still comes up (Z2); one the plans since the last
    # sleep listed and left goes behind once, so a note the sleeper cannot get past blocks nothing and still returns
    def waiting(s):
        n = notes[s]
        return str(n.get("verified") or (n.get("created") if s not in snap else n.get("updated")) or n.get("created"))
    changed = sorted((s for s, n in notes.items() if not checked(n, snap) and s not in rest and s not in done_now),
                     key=lambda s: (s not in ours, s not in ours and seen.get(s, "") >= since and s in seen, waiting(s), s not in snap, s))
    # the parts (inbox, verify, upkeep) split the capacity fairly (`usage.plan_parts`), each within the limit learned
    # from what the sleeper got done, so no part takes another's room and no list outgrows the sleeper
    week = usage.week_parts(v)
    limits, cap = usage.budgets(v)[0], usage.plan_size(v)

    found = {}  # near-duplicate pairs: frozenset -> coverage; notes changed or created since the last sleep, and the rest in turn
    holds, apart = Holders(txt, wsets), locked(v, day, s0)  # a pair judged apart by `sleep unrelated` rests like a dream pair
    again_cut = cut_since(v, notes)
    # the notes of pairs cut and the notes not reached before first, the longest waiting first, then those whose turn came
    # (so each is compared within the span) and those changed or created since the last sleep
    todo = (sorted(again_cut, key=lambda s: (again_cut[s], s))
            + sorted(s for s, n in notes.items() if s not in again_cut and (turn(s) or fresh(s, n))))
    # the search stops one pair beyond what the whole plan (capacity C) could hold, or once it asked the index C times:
    # a question is what a pair costs to find, and a plan judges at most C items, so a plan after a long pause costs what a
    # normal one does (Z9). The rest is estimated from the share found among the notes not yet paired, and a note not
    # reached is compared first next time, so none is lost
    compared = asked = 0
    for s in todo:
        if len(found) > cap // 2 or asked >= cap:
            break
        compared += 1
        n = notes[s]
        ws = keys(f"{n.get('title')} {n.get('cue')}", 0, 8)

        def other_way(o, s=s, n=n, ws=ws) -> bool:
            """o could pair with s: not linked or judged apart, and enough of its title and cue words are in s (`cover`)."""
            if o in n.targets or s in notes[o].targets or frozenset((s, o)) in apart:
                return False
            b = keys(f"{notes[o].get('title')} {notes[o].get('cue')}", 0, 8) or ws
            return sum(w in txt[s] for w in b) / len(b) >= lc["condense_coverage"]
        # the index is asked only when some other note could reach the coverage both ways (the smaller share counts):
        # a pair needs one, so the answer is the same as asking for every note
        if not (ws and holds.some_cover(ws, s, lc["condense_coverage"], other_way)):
            continue
        asked += 1
        if (hit := near(ws, s, 1, 0)) and (o := hit[0][0]) in notes:  # coverage is measured below, not by the index
            if o in n.targets or s in notes[o].targets or frozenset((s, o)) in apart:  # linked parts of one topic are not duplicates
                continue
            pair, cov = frozenset((s, o)), cover(s, o, ws)
            if cov >= lc["condense_coverage"]:
                found[pair] = max(cov, found.get(pair, 0))
    found_all = sorted(found, key=lambda p: (len({notes[s].folder for s in p}) > 1, -found[p], sorted(p)))
    paired = {x for p in found_all for x in p}
    unread = sum(x not in paired for x in todo[compared:])
    pairs_n = len(found_all) + (round(len(found_all) * unread / max(compared, 1)) if compared < len(todo) else 0)
    queue = {"inbox": len(queue_lines), "verify": len(changed), "upkeep": len(cands) + 2 * pairs_n}
    # forget takes only the room inbox and verify leave (new work is settled before old is cleared away, and forgetting
    # makes no sleep due), at least one item while candidates wait; condense pairs share the plan as a part does. The parts
    # share the size the sleeper confirmed; the span of a probe above it goes to verify first, then upkeep, then the inbox,
    # so the inbox (worked first) never takes a later part's place, and a probe that fails shows in verify (Z3)
    conf = min(usage.confirmed_size(v), cap)
    eff, budget = usage.plan_parts(limits, conf, queue | {"upkeep": min(len(cands), 1) + 2 * pairs_n}, usage.latest_done(week))
    spare = max(cap - sum(eff.values()), 0)
    for k in ("verify", "upkeep", "inbox"):
        more = min(spare, max(min(limits.get(k, queue[k]), queue[k]) - eff[k], 0))
        eff[k], spare = eff[k] + more, spare - more
    # the left-over candidate is worked before the inbox: its place is the inbox's (so verify keeps its own), and the log counts
    # it with the inbox (`lead`, `leftover_parts`), where the order of the parts says it was reached, not with upkeep, whose
    # progress would show the sleeper went past verify
    lead = int(bool(eff["upkeep"] and cands and cands[0][0] in left))  # shortened below where the size of upkeep is known
    eff["inbox"] -= lead and len(queue_lines) > eff["inbox"] > 1  # its place is the inbox's where the inbox fills its room
    budget = max(cap, sum(eff.values()))
    # logged budget of a part: its limit, else its room where the room bound it, else the plan total (it could take more)
    had = {k: limits[k] if k in limits else eff[k] if queue[k] > eff[k] else budget for k in usage.PARTS}
    lines = queue_lines[:eff["inbox"]]  # oldest first; a due line expires only once shown, so one left out just waits
    size = {"inbox": len(lines), "verify": 0, "upkeep": 0}  # items: a line, a note, a candidate, a note of a pair
    # inside upkeep the pairs come first, at least one while one waits (a pair costs two), and forget takes the rest, at
    # least one candidate while one waits; what forget leaves goes back to the pairs
    up = eff["upkeep"]
    n_c = min(len(found_all), max((up - min(len(cands), 1)) // 2, 1 if found_all and up else 0))
    n_f = min(len(cands), max(up - 2 * n_c, 1 if cands and up else 0))
    n_c = min(len(found_all), max(n_c, (up - n_f) // 2))
    forget, dup = cands[:n_f], found_all[:n_c]
    size["upkeep"] = n_f + 2 * n_c
    fading = {x[0] for x in forget}  # a note up for forgetting is not verified in the same plan
    to_check = [s for s in changed if s not in fading]
    verify_a = to_check[:eff["verify"]]
    size["verify"] = len(verify_a)
    touched = {"inbox:" + r[0] for r in lines} | set(verify_a) | fading | {s for p in dup for s in p}
    taken_i, taken_f, taken_c = {r[0] for r in lines}, {x[0] for x in forget}, set(dup)
    rest_q = {"inbox": [r for r in queue_lines if r[0] not in taken_i], "verify": to_check[len(verify_a):],
              "forget": [x for x in cands if x[0] not in taken_f], "condense": [p for p in found_all if p not in taken_c]}
    while len(touched) < sum(eff.values()):  # a note in two parts counts once: the place it saved goes by pressure
        more = {"inbox": rest_q["inbox"] if len(lines) < limits.get("inbox", budget) else [],
                "verify": rest_q["verify"] if len(verify_a) < limits.get("verify", budget) else [],
                "upkeep": rest_q["forget"] if size["upkeep"] < limits.get("upkeep", budget) else []}
        if not any(more.values()):
            break
        k = max((k for k in usage.PARTS if more[k] and (k != "upkeep" or not more["inbox"] and not more["verify"])),
                key=lambda k: len(more[k]) / max(eff[k], 1))  # forget last: it takes what the others leave
        x = more[k].pop(0)
        (lines if k == "inbox" else verify_a if k == "verify" else forget).append(x)
        touched.add("inbox:" + x[0] if k == "inbox" else x if k == "verify" else x[0])
        size[k] += 1
    # verify (b): a check fades like the note it checked, so a note checked longer ago than its stability comes up
    # again; with them the notes a baseline took over without a check. Each the most active first, one of each in turn:
    # faded checks keep coming in, so notes never checked would wait behind them for good. Never a forget candidate:
    # whether it is still needed comes first
    out_c = {x[0] for x in cands}
    # One the last finished sleep listed and left goes behind the others once (as with new notes), so notes nothing settles never
    # hold the places, and the list of a sleep that died comes back; this sleep's own list stays first in a later plan
    mine = remembered_now(v, "recheck", notes) if live else set()
    left_on = last_listed(v, notes, AGAIN)
    faded, never = (sorted(xs, key=lambda x: (x[0] not in mine, x[0] not in mine and x[0] in left_on and left_on[x[0]] >= since))
                    for xs in old_checks(notes, snap, out_c | rest, sc, day))
    again = [x for two in zip_longest(faded, never) for x in two if x]
    later = live and bool(remembered(v, "planrow"))
    if later:  # the first plan set what this sleep checks again: a later one that filled up its room would keep the sleep from ending
        again = [x for x in again if x[0] in mine]
    # they only join a plan that holds all waiting inbox and verify work (deferred forgetting does not hurry and blocks
    # nothing), up to the reach learned from their own rest (`usage.observations`), and as the sleeper reads them in one
    # list with the new notes: once such a list was too long in the week, only up to the longest one a sleep got through
    reach = 0 if rest_q["inbox"] or rest_q["verify"] else min(limits.get("verify", budget), usage.longest_list(week) or budget)
    verify_b = []
    for x in again:
        if len(verify_b) >= min(limits.get("recheck", budget), RECHECKS) or len(verify_a) + len(verify_b) >= reach:
            break
        if x[0] in touched or len(touched) < budget:
            verify_b.append(x)
            touched.add(x[0])
    deferred = ({"inbox:" + r[0] for r in rest_q["inbox"]} | set(rest_q["verify"]) | {x[0] for x in rest_q["forget"]}
                | {s for p in rest_q["condense"] for s in p}) - touched
    ids = {r[0] for r in lines}
    rem("shown", ids)
    rem("order", ["|".join(r[0] for r in lines)] if lines else [])  # the plan's order: a DUE line expires once passed (`finish`)
    rem("due", sorted(r[0] for r in lines if inbox.age(r, day) > lc["inbox_wait_days"]))  # done expires only these (E7)
    rem("planday", [day.isoformat()])
    pairs = {frozenset((r[0], h[0][6:])) for r in lines for h in near(keys(r[4]), "inbox:" + r[0], 3, locs=("inbox",))
             if h[0][6:] in ids}

    if again := live and bool(remembered(v, "dreamed") or remembered(v, "dream")):  # one set per sleep: a new plan repeats the open pairs
        dream = held_pairs(v, notes, remembered(v, "dream"))
    else:
        dream = dream_pairs(v, notes, sc, day, found, keys, near, cover, fresh, s0)
        rem("dreamed", ["1"])  # also when no pair was found
        rem("dream", (f"{a}|{b}" for a, b, _ in dream))
        rem("dreamkind", (f"{a}|{b}|{k}" for a, b, k in dream))
    if not again:  # the first plan sets the sleep's work; a later one only shows what is left of it, or what it deferred
        rem("work", sorted([f"inbox:{r[0]}" for r in lines] + [f"forget:{x[0]}" for x in forget] + [f"verify:{x}" for x in verify_a]
                           + ["condense:" + "|".join(sorted(p)) for p in dup]))
        rem("size", [str(len(touched))])
        rem("planrow", [str(len(v.rows("usage.tsv", 4)))])  # a read of a note before this plan is not the sleeper's (`release`)
        lead = lead and size["upkeep"] > 1  # the lead alone is all of upkeep: then its progress counts there, as before
        rem("parts", [f"{k}:{had[k]}:{size[k] + lead * {'inbox': 1, 'upkeep': -1}.get(k, 0)}" for k in usage.PARTS])
        rem("lead", [forget[0][0]] if lead else [])
        held = {"inbox": len(rest_q["inbox"]), "verify": len(rest_q["verify"]), "upkeep": len(rest_q["forget"]) + 2 * (pairs_n - len(dup))}
        rem("held", [f"{k}:{held[k]}" for k in usage.PARTS])  # work that waited and found no room: the evidence for more
        busy = set(verify_a) | fading | {x for p in dup for x in p}  # a note to check again already in other work counts there
        rem("hot", [x[0] for x in verify_b if x[0] not in busy])  # the notes to check again: done only once verified
    rem("upkeep", [x[0] for x in forget] + [x for p in dup for x in p])  # every plan: a later one may show more to archive
    rem("check", verify_a)  # every plan: the notes to check this sleep may verify or park (a later plan adds new ones)
    rem("recheck", [x[0] for x in verify_b])  # every plan: the notes to check again it listed, also those in other work
    if live:
        n_ren = len(v.rows("renames.tsv", 5))
        if not again:  # only the first plan of a sleep replaces what the last one listed
            write_atomic(v.sb_dir / FORGETTING, "".join(f"{day.isoformat()}\t{x[0]}\t{n_ren}\n" for x in forget))
        for s in verify_a:
            v.append(LISTED, day.isoformat(), s, n_ren)
        cut = ({x for p in rest_q["condense"] for x in p} | set(todo[compared:])) - {x for p in dup for x in p}  # and the unread
        write_atomic(v.sb_dir / CUT, "".join(f"{again_cut.get(s, day.isoformat())}\t{s}\t{n_ren}\n" for s in sorted(cut)))
    out = [f"# Sleep plan {day}", f"touched: {len(touched)} of {budget} (notes and inbox lines), deferred: {len(deferred - touched)}",
           "parts: " + ", ".join(f"{k} {size[k]} of {eff[k]}" + ("" if k in limits else " (shared)") for k in usage.PARTS),
           "", f"## 1. Consolidate: {len(lines)} open inbox lines",
           "Settle each with `sb inbox resolve <id> --note <slug>` (extend or create the note first), `--drop` or `--wait`."]
    was = now.latest(v) if lines else {}  # a line that was present is an instruction that ran out
    for id, d, proj, src, text in lines:
        n = inbox.age((id, d), day)
        out.append(f"- `{id}` {n}d {proj}" + (" DUE" if n > lc["inbox_wait_days"] else "") + f": {text}" + (f" (source: {src})" if src else "")
                   + (f" (was present until {now.fmt(was[id])})" if id in was else ""))
        sim = near(keys(text, 1), "", 3)
        listed.update(r[0] for r in sim)
        out += [f"  similar: {r[0]} ({r[4]})" for r in sim]
    out += [f"- captured twice, promote: `{min(p)}` ~ `{max(p)}`" for p in sorted(pairs, key=sorted)]
    out += ["", f"## 2. Condense: {len(dup)} near-duplicate pairs", "Merge into one note (archive the other as superseded) or keep apart with sharper titles."]
    for p in dup:
        a, b = sorted(p)
        out.append(f"- {a} ~ {b} (coverage {found[p]:.2f}; {notes[a].folder}, {notes[b].folder})")
    out += ["", f"## 3. Forget: {len(forget)} candidates",
            "Archive with `sb archive <slug> --why faded`, or `sb sleep veto <slug> \"reason\"`: why what this note states "
            "still holds (a link from another note is no reason). A part note its main note marks as outdated is archived."]
    out += [f"- {s} [{t}] R={r:.2f} stability {S:.0f} days, last used {last_use.get(s)}" + (" (left over: settle it first)" * (k == 0 and s in left))
            for k, (s, t, r, S) in enumerate(forget)]  # one: the place forgetting is guaranteed; more would crowd out new work
    out += ["", f"## 4. Verify: {len(verify_a)} new or changed, {len(verify_b)} to check again",
            "Read the whole note first, also a changed one (a change leaves the other sentences as they were), and name its main claim (title and first sentence). Does the source carry that claim, and does it "
            "still hold beside the neighbours and what the note itself says further down? Fix what does not. Then check the numbers against "
            "the sources, and mark the note: `sb sleep verified <slug> --via "
            "<source or neighbour> --quote \"<phrase or number>\"`, naming what you compared it with (an entry of its sources "
            ", a file in a folder they name, or a neighbour listed under it) and what the note states that you found there, word for word, from "
            "the main claim where you can: a phrase of two words or more, for a file also a name or a number of three digits. sb "
            "looks it up where it can read the source. Mark only what you checked: that a note came from an "
            "inbox line is no check. A note that neither a source nor its neighbours can check goes to `sb sleep "
            "unverifiable <slug> \"reason\"` (refused while a source file holds a number or phrase of it). Fewer notes checked well beat many "
            "checked in passing. The plan holds what a sleep gets done: work every note. Then the dream, once each note "
            "of this list is verified, parked or archived; notes waiting beyond it do not hold it up."]
    vias = []  # note|neighbour: what `sleep verified --via` takes besides the note's sources (`check_via`)
    for s, head in [(s, f"({'changed' if s in snap else 'new'})") for s in verify_a] + [
            (x[0], f"(R={x[3]:.2f}, verified {notes[x[0]].get('verified') or 'never'})") for x in verify_b]:
        n = notes[s]
        out.append(f"- {s} {head} [{n.get('type')}, {n.folder}] sources: " + (", ".join(n.get("sources", [])) or "none"))
        comp = near(keys(f"{n.get('title')} {n.gist}", 2, 8), s, 3, 0.2)
        listed.update(r[0] for r in comp)
        vias += [f"{s}|{r[0]}" for r in comp]
        out.append("  compare with: " + ("; ".join(f"{r[0]} ({r[4]})" for r in comp) or "none"))
    if core := overtaken(v, notes, snap, out_c | rest, keys, dict(zip(txt, wsets)), day, set(verify_a), done_now,
                          remembered_now(v, "core", notes) if later else None):
        out += ["", "Core notes that newer notes may have overtaken (many notes link to them; checked before these were written). Read each "
                "to its end beside the newer ones: where it states what no longer holds, fix it there, the head first, and link the note that "
                "changed it. A check dates the whole note: check its main claim at its own source too, then `sb sleep verified <core> --via "
                "<its source> --quote \"<phrase both state>\"` (a newer note only where it names no source); else leave it unmarked. They are "
                "extra, no part of what a sleep must finish."]
        for s, by in core:
            out.append(f"- {s} (core, checked {notes[s].get('verified') or 'never'}) [{notes[s].get('type')}, {notes[s].folder}] newer: " + "; ".join(by))
            vias += [f"{s}|{x}" for x in by]
            listed.update([s, *by])
        rem("core", [s for s, _ in core])
    rem("via", vias)
    out += ["", f"## 5. Dream: {len(dream)} candidate pairs" + (" (still open from this sleep's first plan)" if again else ""),
            "For each pair read both notes. Link them when they meet in substance: one names, uses, implements, corrects, "
            "measures or contradicts what the other states, or both share a mechanism, quantity or method. Add the link in both "
            "notes under `## Links` with a half-sentence why (where one note is full, in the other). If the connection is real but unnamed and has rank, create a question "
            "or concept note linking both. Use `sb sleep unrelated <a> <b> \"reason\"` only when they share words, not substance. "
            "The far pair needs a shared mechanism, quantity or method; a hunch with rank becomes a question note."]
    for a, b, kind in dream:
        out.append(f"- {a} ~ {b} ({kind}; {notes[a].folder}, {notes[b].folder})")
        out += [f"  {s} [{notes[s].get('type')}]: {sentence(notes[s].gist)}" for s in (a, b)]
    rem("planned", sorted(listed | {t for t in touched if not t.startswith("inbox:")} | {s for a, b, _ in dream for s in (a, b)}))
    return "\n".join(out) + "\n"


def overtaken(v: Vault, notes: dict, snap: dict, out: set, keys, words_of: dict, day: date, listed: set, done: set, only: set | None = None) -> list:
    """(core note, newer notes) for at most CORE core notes that notes written since their last check may have overtaken, those with
    the most such notes first. A core note is one more notes link to than a note may link itself; newer is a note created within
    the last WEEK days in the same project whose nearest notes (by the rare words of its title and gist) include it. A core note checked within these days rests, and one
    in other work of the plan (out, listed) is read there. only: those a later plan of a sleep may repeat. Without this a core note stayed as it was: full of links it met no
    new note in a dream, and its check compares it with its sources, not with what came since."""
    inbound = Counter(t for n in notes.values() for t in n.targets if t != n.slug)
    lim, hits = v.cfg["limits"]["links"], {}
    recent = (day - timedelta(days=usage.WEEK)).isoformat() if day > date.min + timedelta(days=usage.WEEK) else ""
    core = {s for s, n in notes.items() if inbound[s] > lim and s not in out and s not in listed and s not in done
            and (only is None or s in only) and checked(n, snap) and str(n.get("verified") or n.get("updated") or n.get("created")) < recent}
    folders = {notes[s].folder for s in core}
    newer = [s for s, n in notes.items() if recent <= str(n.get("created")) <= day.isoformat() and n.folder in folders]
    if not newer:
        return []
    holders: dict = {}  # word -> notes with it: whole words, in memory, so forty new notes cost no search of the index
    for s, ws in words_of.items():
        for w in ws:
            holders.setdefault(w, []).append(s)
    for s in newer:
        ks, near = keys(f"{notes[s].get('title')} {notes[s].gist}", 0, 12), {}
        for w in ks:
            for o in (held := holders.get(w, ())):
                if o != s:
                    n, x = near.get(o, (0, 0.0))
                    near[o] = n + 1, x + math.log(1 + len(notes) / len(held))
        close = sorted((o for o, (n, _) in near.items() if 5 * n >= len(ks)), key=lambda o: (-near[o][1], o))[:NEAREST]
        for o in close:
            if o in core and notes[o].folder == notes[s].folder:
                hits.setdefault(o, []).append(s)
    shown = last_listed(v, notes, AGAIN)  # one a sleep left goes behind those not shown since their check, the longest ago first
    top = sorted(hits, key=lambda c: (shown.get(c, ""), -len(hits[c]), -inbound[c], c))[:CORE]
    return [(c, sorted(hits[c])[:3]) for c in top]


def sentence(text: str, cap=200) -> str:
    """First sentence, cut at cap characters."""
    s = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return s if len(s) <= cap else s[:cap - 3].rstrip() + "..."


def rejected(v: Vault) -> dict:
    """Pair (frozenset of current slugs) -> dates it was judged unrelated; a row follows the renames made after it."""
    fol, out = usage.follower(v), {}
    for d, a, b, _, n in v.rows(UNRELATED, 5):
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        out.setdefault(frozenset((fol(a, usage.count(n)), fol(b, usage.count(n)))), []).append(day)
    return out


def locked(v: Vault, day: date, s0: dict | None = None) -> set:
    """Pairs judged unrelated that still rest: like a note, a pair rests for its stability (the vault's initial one,
    grown by each further rejection) after its last rejection."""
    base = (s0 or usage.learned(v, day))[""]
    out = set()
    for p, ds in rejected(v).items():
        S, last = usage.replay({d: 1.0 for d in ds}, None, base)
        if usage.retrievability(S, (day - last).days) >= 0.5 - usage.EPS:
            out.add(p)
    return out


def parked(v: Vault, day: date, notes=None, s0: dict | None = None) -> set:
    """Current slugs of notes parked as unverifiable that still rest: unchanged since the last parking, and like a
    pair in `locked` resting for the stability the vault's initial one grows to by each further parking."""
    fol, rows = usage.follower(v), {}
    for d, s, _, n, h, src in v.rows(UNVERIFIABLE, 6):
        try:
            if (dd := date.fromisoformat(d)) <= day:
                rows.setdefault(fol(s, usage.count(n)), []).append((dd, h, src))
        except ValueError:
            continue
    if not rows:
        return set()
    notes = load(v) if notes is None else notes
    base, snap, out = (s0 or usage.learned(v, day))[""], snapshot(v), set()
    for s, rs in rows.items():
        if s not in notes or snap.get(s) == "-" or source_found(v, notes[s]) and not (
                rs[-1][2] and (rs[-1][2] == sources_mark(v, notes[s]) or silent_sources(v, notes[s]))):
            continue
        if not (ds := [d for d, h, _ in rs if h == digest(notes[s])]) or rs[-1][1] != digest(notes[s]):
            continue
        S, last = usage.replay({d: 1.0 for d in ds}, None, base)
        if usage.retrievability(S, (day - last).days) >= 0.5 - usage.EPS:
            out.add(s)
    return out


def sources_mark(v: Vault, n) -> str:
    """Size and time of the source files and folders of a note: a note parked beside a source that holds
    nothing of it returns once a source changed and holds something of it. Asked by every command that counts waiting work, so
    an unchanged file is not read."""
    out = []
    for e in n.get("sources", []):
        if not (e and e != "TODO" and source_found(v, {"sources": [e]})):
            continue
        st = (source_file(v, e) or next(iter(folders(v, {"sources": [e]})), v.root)).stat()
        out.append(f"{st.st_size}:{st.st_mtime_ns}")
    return " ".join(out)


def silent_sources(v: Vault, n) -> bool:
    """No source of the note that exists holds a quote `check_quote` would take: no check against them can succeed, so the note may
    be parked. A named file that is no text or over BIG bytes is not searched: it counts as one that says something. Of a folder
    the first files are searched, and what cannot be read there says nothing."""
    text, found = note_text(n), False
    own, own_names = grips(text), names(f"{n.get('title')} {n.get('cue')} {n.body}")

    def says(p, unread) -> bool:
        if p.stat().st_size > BIG or (t := file_text(p)) is None:
            return unread
        return bool(own & grips(t)) or any(quote_re(x).search(t) for x in own_names)
    for e in n.get("sources", []):
        if not (e and e != "TODO" and source_found(v, {"sources": [e]})):
            continue
        found = True
        if p := source_file(v, e):
            if says(p, True):
                return False
        elif any(says(p, False) for d in folders(v, {"sources": [e]}) for p in folder_files(d)):
            return False
    return found


def source_found(v: Vault, n) -> str | None:
    """First path in the note's `sources:` that exists as a local file: an entry as a whole, or a word of it with a `/`."""
    roots = [v.root / r for r in v.cfg["source_roots"]] or [v.root]
    for p in n.get("sources", []):
        if not p or p == "TODO":
            continue
        for c in [p] + [w for w in (x.strip("()[]{}<>,;:\"'").removesuffix(".") for x in p.split()) if "/" in w]:
            if "://" in c or c == "TODO" or not c:
                continue
            try:
                if any((r / c).exists() for r in roots):
                    return c
            except (OSError, ValueError):
                pass
    return None


def held_pairs(v: Vault, notes, held) -> list:
    """(a, b, kind) of the pairs the sleep's first plan showed that are still open: both notes there, not linked,
    not judged unrelated in this sleep."""
    m, fol = usage.renames(v), usage.follower(v)
    kinds = {p.rsplit("|", 1)[0]: p.rsplit("|", 1)[1] for p in remembered(v, "dreamkind")}
    nope, out = rejected_now(v, started(v)), []
    counts = dict(remembered_rows(v, "dream"))
    for p in held:
        a, b = (fol(s, counts[p]) if counts.get(p) is not None else m.get(s, s) for s in p.split("|"))
        if (a != b and a in notes and b in notes and b not in notes[a].targets and a not in notes[b].targets
                and frozenset((a, b)) not in nope):
            out.append((a, b, kinds.get(p, "shown before")))
    order = {"across projects": 0, "same project": 1, "far": 3}  # near pairs first, the far pair last
    return sorted(out, key=lambda x: (order.get(x[2], 2), x[0], x[1]))


def dream_pairs(v: Vault, notes, sc, day, found, keys, near, cover, fresh, s0=None) -> list:
    """(a, b, kind) of unlinked notes worth a look: near pairs across projects and within one, seeded by new, changed and
    active notes, then one far pair. Duplicates, locked pairs and pairs of two full notes stay out (a full note is linked from
    the other: the core notes are the full ones, and left out they met no new note any more); a note appears once."""
    lc, lim = v.cfg["lifecycle"], v.cfg["limits"]["links"]
    if not (want := lc["dream_pairs"]):
        return []
    lock, used, out = locked(v, day, s0), set(), []

    def free(a, b) -> bool:
        return (a != b and a in notes and b in notes and b not in notes[a].targets and a not in notes[b].targets
                and frozenset((a, b)) not in found and frozenset((a, b)) not in lock
                and min(len(notes[a].targets), len(notes[b].targets)) < lim and cover(a, b) < lc["condense_coverage"])

    def pick(pool, kind, k, cap):
        for a, b in pool:
            if k <= 0 or len(out) >= cap:
                return
            if not used & {a, b}:
                used.update((a, b))
                out.append((*sorted((a, b)), kind))
                k -= 1

    new = sorted((s for s, n in notes.items() if fresh(s, n)), key=lambda s: (str(notes[s].get("created")), s), reverse=True)
    seeds = list(dict.fromkeys(new + [x[0] for x in sorted(sc, key=usage.active)]))[:SEEDS]
    across, within, seen = [], [], set()
    for s in seeds:
        n = notes[s]
        for r in near(keys(f"{n.get('title')} {n.get('cue')} {n.gist}", 0, 8), s, 10, 0.2):
            if (p := frozenset((s, r[0]))) not in seen and free(s, r[0]):
                seen.add(p)
                (across if n.folder != notes[r[0]].folder else within).append((s, r[0]))
    near_n = max(want - 1, 1)  # the last place is the far pair
    pick(across, "across projects", (near_n + 1) // 2, near_n)
    pick(within, "same project", near_n // 2, near_n)
    pick(across, "across projects", near_n, near_n)  # a kind with too few candidates is filled up by the other
    pick(within, "same project", near_n, near_n)
    if want > 1:
        top = [x[0] for x in sorted(sc, key=usage.active) if x[1] in ("concept", "derivation") and x[0] in notes][:FAR_POOL]
        ks = {}  # slug -> title and cue keys

        def key_set(s):
            if (hit := ks.get(s)) is None:
                hit = ks[s] = set(keys(f"{notes[s].get('title')} {notes[s].get('cue')}"))
            return hit

        pool = [(b, n.folder, key_set(b)) for b, n in notes.items() if n.get("type") in ("finding", "question")]
        far = sorted(((a, b) for a in top for b, fb, kb in pool if fb != notes[a].folder and len(key_set(a) & kb) <= 1),
                     key=lambda p: hashlib.sha256(f"{day}{p[0]}{p[1]}".encode()).hexdigest())
        for a, b in far:
            if not used & {a, b} and free(a, b):
                used.update((a, b))
                out.append((a, b, "far"))
                break
        else:
            pick(across, "across projects", want, want)
            pick(within, "same project", want, want)
    return out


def said(reason: str) -> str:
    """A reason as compared between vetoes: folded words only."""
    return " ".join(re.findall(r"\w+", fold(reason)))


def veto(v: Vault, slug: str, reason: str, day: date):
    """Keep a forget candidate. The reason must say why its content still holds: it names something of the note's own
    title or cue (links and slugs of other notes do not count: that a note is linked says nothing about its content),
    and it was never given for another note (a stock sentence fits every note, so it checks none). A veto bets the note
    is still needed (`usage.veto_strength`): a note vetoed before, not used by work since and past the full rest of that
    veto (`usage.veto_spent`) is refused, since the bet was lost; it is archived or kept by use."""
    if not (rel := v.find(slug, ("notes",))):
        raise SbError(f"no note '{slug}' in notes/")
    if not clean(reason):
        raise SbError("a veto needs a reason of one sentence")
    cur, last, used = usage.renamer(v), None, False  # the latest veto of the note, and a use by work logged after it
    for i, (d, caller, kind, s) in enumerate(v.rows("usage.tsv", 4)):
        try:
            if d > day.isoformat() or cur(s, i, date.fromisoformat(d)) != slug:
                continue
        except ValueError:
            continue
        if kind == "veto":
            last, used = (last if last and not used else d), False  # the first veto since the last use opened the bet
        elif caller == "work" and kind in ("create", "show", "edit", "recall") or caller == "sync" and kind == "edit":
            used = True
    if last and not used and usage.veto_spent(v, slug, date.fromisoformat(last), day):
        raise SbError(f"{slug} was vetoed on {last} and not used since: its veto is spent; archive it (`sb archive {slug} "
                      "--why faded`), or keep it by using it")
    why = said(reason)
    if (other := next((s for _, s, r in v.rows("vetoes.tsv", 3) if s != slug and said(r) == why), None)):
        raise SbError(f"the same reason was given for {other}; say why the content of {slug} still holds")
    n = v.read(rel)
    bare = re.sub(r"\[\[[^\]]*\]\]", " ", reason)  # links, and slugs of notes written out, name other notes
    bare = " ".join(w for w in bare.split() if not ("-" in (t := w.strip("()[]{}<>,;:.!?\"'`")) and v.find(t, ("notes",))))
    own, toks = prepare(words(fold(f"{n.get('title')} {n.get('cue')}")))[0], words(fold(bare))
    if not any(t.startswith(w) for w in own for t in toks):  # a word of the reason that begins with one of the note's
        raise SbError(f"the reason names nothing of what {slug} states (its title or cue); say why its content still "
                      "holds: that other notes link to it or that it belongs to a chain is no reason")
    usage.log(v, "veto", slug, day)
    v.append("vetoes.tsv", day.isoformat(), slug, reason)


def unrelated(v: Vault, a: str, b: str, reason: str, day: date):
    """Log a dream or condense pair as unrelated; it is locked for a while (see `locked`)."""
    for s in (a, b):
        if not v.find(s, ("notes",)):
            raise SbError(f"no note '{s}' in notes/")
    if a == b:
        raise SbError("a pair needs two different notes")
    if not clean(reason):
        raise SbError("unrelated needs a reason of one sentence")
    v.append(UNRELATED, day.isoformat(), *sorted((a, b)), reason, len(v.rows("renames.tsv", 5)))


def planned(v: Vault, notes) -> set:
    """Current slugs of the notes the running sleep's plan listed under verify."""
    fol, m = usage.follower(v), usage.renames(v)
    return {fol(x, n) if n is not None else current(m, notes, x)
            for item, n in remembered_rows(v, "work") for k, _, x in [item.partition(":")] if k == "verify"}


def checklist(v: Vault, notes, hot=False) -> set:
    """Current slugs of the notes any plan of the running sleep listed to check: the first plan's work and what a later
    plan showed (a note created or changed during the sleep joins a later plan); with hot also the notes to check again."""
    fol, m = usage.follower(v), usage.renames(v)
    return planned(v, notes) | {fol(x, n) if n is not None else current(m, notes, x)
                                for kind in ("check", "hot", "recheck", "core")[:1 + 3 * hot] for x, n in remembered_rows(v, kind)}


def unlisted(slug: str, what: str) -> SbError:
    return SbError(f"{slug} is not on this sleep's verify lists, so it cannot be {what} now; run `sb sleep plan` again: "
                   "a note that is due (new, changed or unchecked) joins it there, else it waits for a later sleep")


def unverifiable(v: Vault, slug: str, reason: str, day: date):
    """Park a note no source or neighbour can check, new or listed to check again; it rests like a rejected pair (see `parked`)."""
    if started(v) is None:
        raise SbError("sleep unverifiable works only during a sleep (sb sleep begin)")
    if not (rel := v.find(slug, ("notes",))):
        raise SbError(f"no note '{slug}' in notes/")
    if not clean(reason):
        raise SbError("unverifiable needs a reason of one sentence")
    n = v.read(rel)
    if slug not in checklist(v, {slug: n}, hot=True):
        raise unlisted(slug, "parked")
    if slug in checklist(v, {slug: n}) and checked(n, snapshot(v)) or slug in remembered_now(v, "verified", {slug: n}):
        raise SbError(f"{slug} is checked; nothing to park")
    mark = ""
    if p := source_found(v, n):
        if not silent_sources(v, n):
            raise SbError(f"{slug} has a source at {p}; check it against that")
        mark = sources_mark(v, n)
    v.append(UNVERIFIABLE, day.isoformat(), slug, reason, len(v.rows("renames.tsv", 5)), digest(n), mark)


def source_entries(n) -> set:
    """The entries of a note's `sources:`, each as a whole and each word of it with a `/` (as `source_found` reads them)."""
    out = set()
    for p in n.get("sources", []):
        if p and p != "TODO":
            out |= {p} | {w for w in (x.strip("()[]{}<>,;:\"'").removesuffix(".") for x in p.split()) if "/" in w}
    return out


def neighbours(v: Vault, slug: str) -> set:
    """Current slugs of the notes the plans of the running sleep gave slug to compare with (marker lines `via`)."""
    fol, m, out = usage.follower(v), usage.renames(v), set()
    for item, k in remembered_rows(v, "via"):
        a, _, b = item.partition("|")
        if (fol(a, k) if k is not None else m.get(a, a)) == slug:
            out.add(fol(b, k) if k is not None else m.get(b, b))
    return out


NUMBER = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)?(?!\w)")  # a number standing alone: 3.2, not the 3.2 of 13.25


def normal(text: str) -> str:
    """Text as a quote is compared: case folded, every run of white space one space, a decimal comma a point (also the {,} of
    TeX), a number apart from the TeX macro in front of it, no $, and the small spaces of TeX spaces: $9{,}5$~mT is 9.5 mt."""
    text = SPACE.sub(" ", text.replace("{,}", ",").replace("$", ""))
    return COMMA.sub(".", " ".join(MACRO.sub(r"\1 ", text).casefold().split()))


MACRO = re.compile(r"(\\[A-Za-z]+)(?=\d)")
COMMA = re.compile(r"(?<=\d),(?=\d)")
SPACE = re.compile(r"\\[,;: ]|(?<=[\w}])~(?=\w)")
TOKEN = re.compile(r"\w[\w.-]*\w|\w")
PLAIN = re.compile(r"\d+(?:\.\d+)?")
CODE = re.compile(r"(?=.{5})(?=.*[a-z])(?:.*_.*|.*\w\.\w.*|.*[a-z]\d.*)")  # a name of the code or a file: tau_safety, plan.py
RECHECKS = 10  # old notes a sleep checks again: with fifty the sleeper only looked for a quote (82 notes in 17 minutes, December 2026)
BIG = 5_000_000  # bytes of a source `silent_sources` searches for any quote (about a second)
NAME = re.compile(r"""(?<![\w:/.\\-])(?:
    --[a-z][\w-]{2,}                            # an option: --exclusive
  | [A-Za-z]{2,}:(?=[\w.-]{2})[A-Za-z0-9][\w.-]*\w   # a label: thm:a2
  | (?=[\w./-]*[A-Za-z])[\w.-]+(?:/[\w.-]+){2,}  # a path of three parts or more
  | [A-Za-z]{1,3}\d+(?:\.\d+)+                  # a numbered item: M8.1
  | [A-Za-z]{3,}\d+                             # a short code: abc3
  | (?=\w{8})[A-Za-z]*[a-z][A-Z]\w*             # a class or variable: HeatKernelStep
  )(?!\w)""", re.X)
YEAR = re.compile(r"20[2-9]\d")  # a year the vault lives in stands in any file; 2000 may be a length
LONG = 16  # letters of a word that stands for itself: a class name (case is folded here) or a long compound


def grips(text: str, alone: bool = True) -> set:
    """The smallest pieces of a normalised text that show a note was compared with it: two words of their own in a row (stop words
    between them count along), or a number and such a word; alone also a single number of three digits or more (no year), one with its unit, and a single code name or long word. One common
    word shows nothing, nor does a number in a note: of 235 real checks against a neighbour 215 share such a phrase, of the same
    notes with any other note of the project 67, while a number is shared with 190 of those."""
    out, last, own = set(), None, {}
    for m in TOKEN.finditer(text):
        w = m[0]
        if w not in own:
            own[w] = "n" if PLAIN.fullmatch(w) else "w" if any(c.isalpha() for c in w) and prepare([w])[0] else ""
        kind = own[w]
        if w[0].isdigit() and text[max(m.start() - 1, 0):m.start()] in (".", ","):  # the end of a longer number: `quote_re` finds it nowhere
            kind = ""
        if alone and (kind == "n" and sum(c.isdigit() for c in w) > 2 and not YEAR.fullmatch(w) or kind == "w" and (len(w) >= LONG or CODE.fullmatch(w))):
            out.add(w)
        if last and text[last[1]:m.start()] != " ":  # a new clause
            last = None
        unit = alone and not kind and len(w) < 3 and w.isalpha() and w not in STOP  # 42 K: a unit is too short for a word of its own
        if last and (kind and "w" in (kind, last[2]) or unit and last[2] == "n"):
            out.add(text[last[0]:m.end()])
        last = (m.start(), m.end(), kind) if kind else last and (last[0], m.end(), last[2])
    return out


def names(text: str) -> set:
    """The names in a text as written (case tells a class name from a word), normalised: labels, paths, options, short codes, class
    names, and a formula, a run without a space with three signs of TeX. Each stands for itself in a file, like a code name in `grips`."""
    formulas = {w for w in (x.strip("$`.,;()") for x in text.split()) if len(w) >= 8 and sum(c in "\\_^{}=" for c in w) > 2}
    return {normal(w) for w in {m[0] for m in NAME.finditer(text)} | formulas}


def file_text(path: Path) -> str | None:
    """The normalised text of a file, None if it is no text file."""
    try:
        return normal(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def quote_re(q: str):
    """Pattern for the normalised quote q as whole words or numbers: not inside a longer word or number."""
    return re.compile(("(?<![\\w.,])" if q[0].isdigit() else "(?<!\\w)" if q[0].isalnum() or q[0] == "_" else "")
                      + re.escape(q) + ("(?!\\w)" if q[-1].isalnum() or q[-1] == "_" else ""))


def source_file(v: Vault, entry: str) -> Path | None:
    """The local text file a `sources:` entry names (as a whole, or a word of it with a `/`), None if there is none."""
    roots = [v.root / r for r in v.cfg["source_roots"]] or [v.root]
    for c in [entry] + [w for w in (x.strip("()[]{}<>,;:\"'").removesuffix(".") for x in entry.split()) if "/" in w]:
        if "://" in c or c == "TODO" or not c:
            continue
        for r in roots:
            try:
                if (r / c).is_file():
                    return r / c
            except (OSError, ValueError):
                pass
    return None


LOCAL = re.compile(r"[~\w.][\w.~*+-]*(?:/[\w.~*+-]*)+")  # reads like a path on this computer
DOI = re.compile(r"10\.\d{4,}/")


def no_file(v: Vault, entry: str) -> str | None:
    """What a source entry without a file (`source_file`) names on this computer: a folder, a device, a path that is gone; None where
    it names nothing local (a URL, a DOI, a talk): that stays a name."""
    roots = [v.root / r for r in v.cfg["source_roots"]] or [v.root]
    for c in [entry] + [w for w in (x.strip("()[]{}<>,;:\"'").removesuffix(".") for x in entry.split()) if "/" in w and re.search(r"\w", w)]:
        if "://" in c or DOI.match(c):
            continue
        try:
            if any((r / c).exists() for r in roots):
                return c
        except (OSError, ValueError):
            pass
        if LOCAL.fullmatch(c) and (c == entry or c.count("/") > 1 or c.endswith("/")):
            return c
    return None


def folders(v: Vault, n) -> list:
    """The folders the note's `sources:` name: a file in one is a source of the note."""
    roots = [v.root / r for r in v.cfg["source_roots"]] or [v.root]
    out = []
    for e in sorted(source_entries(n)):
        if re.search(r"\w", e) and "://" not in e:
            try:
                out += [r / e for r in roots if (r / e).is_dir()]
            except (OSError, ValueError):
                pass
    return out


def in_folder(v: Vault, n, via: str) -> bool:
    """Whether via is a file in a folder the note's `sources:` name."""
    return (p := source_file(v, via)) is not None and any(p.resolve().is_relative_to(d.resolve()) for d in folders(v, n))


def folder_files(path: Path) -> list:
    """The files of a folder `silent_sources` looks into, hidden ones aside: the first 200 it meets."""
    out = []
    for at, dirs, files in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d[0] != ".")
        out += [Path(at) / f for f in sorted(files) if f[0] != "."]
        if len(out) >= 200:
            break
    return out[:200]


def in_file(path: Path, q: str) -> bool | None:
    """Whether the normalised quote q stands in the text file (lines count as white space); None if it is no text file."""
    rx, tail = quote_re(q), ""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                buf = tail + " " + normal(line)
                if rx.search(buf):
                    return True
                if not line.strip():  # an empty line is white space like any other
                    continue
                tail = buf[-(len(q) + 1):]
    except (OSError, UnicodeDecodeError):
        return None
    return False


def note_text(n) -> str:
    """The normalised words of a note a check is about: title, cue and body."""
    return normal(f"{n.get('title')} {n.get('cue')} {n.body}")


def witness(v: Vault, n, via: str):
    """What a check against via can be read in: ('file', path) for a source entry that is a local text file, or such a file in a
    folder the entries name, ('note', text) for a neighbour note; None for a source sb cannot read (not local, no text file): a
    name. What is no file checks nothing and is refused: a folder, a device, a path that is gone, the note itself."""
    if via in source_entries(n) or in_folder(v, n, via):
        way = "name the file you compared the note with or a neighbour, or park the note with `sb sleep unverifiable`"
        if (p := source_file(v, via)) is None:
            if gone := no_file(v, via):
                raise SbError(f"--via {via}: {gone} is no file sb finds, so nothing was compared with it; {way}")
            return None
        if p.resolve() == (v.root / n.rel).resolve():
            raise SbError(f"--via {via} is the note itself; {way}")
        try:
            with open(p, encoding="utf-8") as f:
                f.read(4096)
        except (OSError, UnicodeDecodeError):
            return None
        return "file", p
    return ("note", note_text(v.read(rel))) if (rel := v.find(via, ("notes",))) else None


def check_quote(v: Vault, slug: str, n, via: str, quote: str | None) -> bool:
    """A check shows what it found (FB 5): a number or phrase the note states that stands word for word, as sb compares text
    (case and white space aside), in the source file or the neighbour named by `--via`. In a source sb cannot read it looks nothing
    up, but the note has to state the quote all the same. A quote without a grip (`grips`: two words of its own, a number and a word,
    in a file also a number, a code name or one of `names`) shows nothing. Returns whether sb looked the quote up."""
    w, q = witness(v, n, via), normal(quote or "")
    kind = w[0] if w else "name"
    where = {"file": f"the file {w and w[1]}", "note": f"the note {via}", "name": "a source sb cannot read"}[kind]
    if not q:
        raise SbError(f"{slug}: --via {via} is {where}, so say what you found there: `--quote` a number or "
                      "phrase of the note that it states too (one --quote per note, in the order of the notes)")
    if not grips(q, kind != "note") and not (kind != "note" and names(quote)):
        raise SbError(f"{slug}: the quote {quote!r} shows no comparison; quote " + ("a number of three digits or more, a name or "
                      if kind != "note" else "") + "a phrase of two words or more that both state")
    if not quote_re(q).search(note_text(n)):
        raise SbError(f"{slug}: the quote {quote!r} is not in the note (title, cue or text); quote what the note states")
    if w is None:
        return False
    found = in_file(w[1], q) if w[0] == "file" else bool(quote_re(q).search(w[1]))
    if found is False:  # None: the file turned out to be no text file after all, as unreadable as a source not local
        raise SbError(f"{slug}: the quote {quote!r} is not in {where}; compare what the note states with it and quote what both "
                      "say, or park the note with `sb sleep unverifiable`")
    return found is not None


def check_via(v: Vault, slug: str, n, via: str):
    """A check names what the note was compared with: an entry of its `sources:`, or a neighbour that bears on it: in a
    sleep whose plan ran, one a plan of it gave the note to compare with; else a note it links to or that links to it.
    Any note at all would let through a check that nothing backs."""
    if via in source_entries(n) or in_folder(v, n, via):
        return
    if via == slug:
        raise SbError(f"{slug} cannot be checked against itself; name a source or a neighbour note")
    if started(v) is not None and remembered(v, "planday"):
        if via in neighbours(v, slug):
            return
        what = "nor a neighbour this sleep's plan listed under it"
    else:
        if (rel := v.find(via, ("notes",))) and (via in n.targets or slug in v.read(rel).targets):
            return
        what = "nor a note it links to or that links to it"
    hint = f"; add it to the sources: of {slug} first" if source_found(v, {"sources": [via]}) else ""
    raise SbError(f"--via {via} is neither in the sources: of {slug} {what}{hint}; name the source or the neighbour you "
                  "compared it with, or park the note with `sb sleep unverifiable`")


def mark_verified(v: Vault, slugs, day: date, via: str | None = None, quotes: list | None = None) -> list:
    """Set verified: <day> in the frontmatter, leave updated alone and the line endings as they are; remember the
    hash each note has now, so an edit after the check is not taken as checked; returns the paths. During a sleep only
    a note a plan of it listed to check, and only with `via`, the source or neighbour it was checked against
    (`check_via`), and, where sb can read what it names, with a quote of what was found there per note (`check_quote`); outside
    a sleep a given `via` is checked as well."""
    rels = [v.find(s, ("notes",)) or "" for s in slugs]
    if (bad := [s for s, r in zip(slugs, rels) if not r]):
        raise SbError(f"no note '{bad[0]}' in notes/")
    if started(v) is not None:
        notes = {s: v.read(r) for s, r in zip(slugs, rels)}
        if remembered(v, "planday"):  # once a plan of this sleep ran, only what its plans listed: a list, not the vault
            ok = checklist(v, notes, hot=True)
            if (bad := [s for s in slugs if s not in ok]):
                raise unlisted(bad[0], "verified")
        if not clean(via or ""):
            raise SbError("sleep verified needs --via: the source or neighbour note each note was checked against")
    looked = [True] * len(slugs)
    if clean(via or ""):
        if quotes and len(quotes) != len(slugs):
            raise SbError(f"{len(quotes)} --quote for {len(slugs)} notes: give one per note, in the order of the notes")
        for k, (s, r) in enumerate(zip(slugs, rels)):
            n = v.read(r)
            check_via(v, s, n, clean(via))
            looked[k] = check_quote(v, s, n, clean(via), quotes[k] if quotes else None)
    with v.locked():
        texts = []
        for rel in rels:
            try:
                texts.append(read_raw(v.root / rel).split("\n"))
            except SbError as e:
                raise SbError(f"{e}; nothing was verified") from e
        for rel, parts in zip(rels, texts):
            if not fm_end(parts):
                raise SbError(f"{rel}: the frontmatter is not closed; fix the note first")
        for k, (s, rel, parts) in enumerate(zip(slugs, rels, texts)):
            end = fm_end(parts)
            i = next((i for i in range(1, end) if parts[i].startswith("verified:")), None)
            lo, hi = (end, end) if i is None else (i, i + 1)
            parts[lo:hi] = [f"verified: {day}" + cr(parts)]
            text = "\n".join(parts)
            write_atomic(v.root / rel, text)
            remember(v, "verified", [s])
            remember(v, "vhash", [f"{s}|{text_digest(text)}"])
            if via and started(v) is not None:
                v.append(VERIFIED, day.isoformat(), s, clean(via), len(v.rows("renames.tsv", 5)),
                         ("" if looked[k] else "unchecked: ") + clean(quotes[k] if quotes else ""))
    return rels


def leftover(v: Vault, day: date, start: date) -> tuple:
    """(size, left, parked) of the running sleep: the largest plan it printed, and the work items of its plans still
    waiting (an inbox line not booked in this sleep, a forget candidate neither archived nor vetoed, a changed note
    unverified). A verify note parked as unverifiable is neither left nor part of the size: parking says nothing about
    capacity; `parked` counts them. Called before due lines expire, so an expired line counts as left."""
    return leftover_parts(v, day, start)[:3]


def leftover_parts(v: Vault, day: date, start: date) -> tuple:
    """`leftover` and, per part, (budget, size, left) of the first plan: inbox lines not booked; verify notes neither
    verified nor checked (parked ones out of size and left); 'hot': the notes to check again the plan listed and of them
    those still open, neither verified nor archived nor parked (in the size and the left of the total, which `usage.total` takes out again); forget candidates still candidates, and the two notes of
    a condense pair that none of archive, link, `sleep unrelated` or an edit in this sleep settled. Condense counts
    only in its part, so the total stays as in sb <= 0.3.6."""
    work = dict(remembered_rows(v, "work"))
    size = max((int(x) for x in remembered(v, "size") if x.isascii() and x.isdigit()), default=0)
    plan = {}
    for x in remembered(v, "parts"):
        k, _, rest_ = x.partition(":")
        b, _, n = rest_.partition(":")
        if k in usage.PARTS and usage.digits(b, n):
            plan[k] = (int(b), int(n))
    held = {}
    for x in remembered(v, "held"):
        k, _, n = x.partition(":")
        if k in usage.PARTS and usage.digits(n):
            held[k] = int(n)
    left_k = dict.fromkeys(usage.PARTS, 0)
    park = f_left = hot_n = hot_open = hot_park = 0
    if work or remembered(v, "hot"):  # a plan of nothing but notes to check again is work too
        m, fol = usage.renames(v), usage.follower(v)
        booked = {i for i, d, o in booked_now(v, start) if o != "expired"}
        s0 = usage.learned(v, day)
        cands = {s for s, *_ in usage.forget_candidates(v, day, usage.scores(v, day, s0))}
        notes, snap = load(v), snapshot(v)
        done, rest = remembered_now(v, "verified", notes), parked(v, day, notes, s0)
        apart = rejected_now(v, start)
        cur = usage.renamer(v)
        edited = {cur(r[3], i, day) for i, r in pending(v, start) if r[2] in ("edit", "archive")}  # day: rows carry counts

        def follow(x, n):
            return fol(x, n) if n is not None else current(m, notes, x)
        checking = {follow(i.partition(":")[2], n) for i, n in work.items() if i.startswith("verify:")}
        lead = remembered_now(v, "lead", notes)
        pres = present_ids(v)  # a line made present during the sleep is no one's work
        for item, n in work.items():
            kind, _, x = item.partition(":")
            if kind == "inbox":
                left_k["inbox"] += x not in booked and x not in pres
            elif kind == "forget":
                f_left += (gone := follow(x, n) in cands)
                left_k["inbox" if follow(x, n) in lead else "upkeep"] += gone  # the lead is worked with the inbox (`plan`)
            elif kind == "verify":
                now = follow(x, n)
                if now in notes and now not in done and not checked(notes[now], snap):
                    park, left_k["verify"] = park + (now in rest), left_k["verify"] + (now not in rest)
            elif kind == "condense":
                a, b = (follow(s, n) for s in x.split("|", 1))
                # an edit settles a pair only for a note verify did not list: a fix during verify is no judgement of it
                settled = (a not in notes or b not in notes or b in notes[a].targets or a in notes[b].targets
                           or frozenset((a, b)) in apart or bool({a, b} & edited - checking))
                left_k["upkeep"] += 0 if settled else 2
        # a note to check that the sleeper verified beyond the first plan's list (a later plan showed it) is work done in
        # place of one left on it; the notes to check again are part of verify, done only once verified
        hot = {follow(x, n) for x, n in remembered_rows(v, "hot")}
        extra = {s for s in done if s not in checking and s not in hot}
        # one the sleep archived is settled, one it parked is out of the size too: neither was left for want of room
        hot_park = len((hot & rest) - done)
        hot_n, hot_open = len(hot) - hot_park, len((hot & set(notes)) - done - rest)
        left_k["verify"] = max(left_k["verify"] - len(extra), 0)
    total_left = left_k["inbox"] + left_k["verify"] + f_left + hot_open  # a note to check again left unverified is not done
    size = max(size - park - hot_park, 0)
    parts = {}
    for k, (b, n) in plan.items():
        n = max(n - park, 0) if k == "verify" else n
        parts[k] = (b, n, min(left_k[k], n), held.get(k, ""))
    if parts:
        parts["hot"] = (hot_n, hot_open)  # the notes to check again listed, and of them still open (columns 27 and 28)
    if hot_park:
        parts["hot_parked"] = hot_park  # apart from `parked`, which counts work that waits (`usage.part_row`)
    return size, min(total_left, size), park, parts


def binomial_tail(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p), summed in log space."""
    if k <= 0:
        return 1.0
    if p <= 0:
        return 0.0
    if p >= 1:
        return 1.0
    lg = math.lgamma
    return min(1.0, sum(math.exp(lg(n + 1) - lg(i + 1) - lg(n - i + 1) + i * math.log(p) + (n - i) * math.log1p(-p))
                        for i in range(k, n + 1)))


def promotion_warning(v: Vault) -> str | None:
    """The warning when the inbox lines settled by the sleeps of the last WEEK days (the latest included) were promoted
    clearly more often than the vault's own share before them (E1): the binomial chance of so many promotions at the
    long-term share (with one promoted and one not added, so no share is 0 or 1) is lower than one in the number of
    earlier sleeps, so on its own record such a week is rarer than any seen. Both sides need MIN_PROMOTION settled lines."""
    rows = [(at, int(r[1]), int(r[2])) for at, r in usage.sleep_rows(v) if usage.digits(r[1], r[2]) and int(r[2]) <= int(r[1])]
    if not rows:
        return None
    last = rows[-1][0]
    recent = [(n, k) for at, n, k in rows if last - at <= timedelta(days=usage.WEEK)]
    before = [(n, k) for at, n, k in rows if last - at > timedelta(days=usage.WEEK)]
    n, k = sum(x for x, _ in recent), sum(y for _, y in recent)
    big_n, big_k = sum(x for x, _ in before), sum(y for _, y in before)
    if n < MIN_PROMOTION or big_n < MIN_PROMOTION:
        return None
    p = (big_k + 1) / (big_n + 2)
    if k / n <= p or binomial_tail(k, n, p) >= 1 / (len(before) + 1):
        return None
    return (f"warning: {k} of {n} inbox lines settled in the last {usage.WEEK} days were promoted ({k / n:.0%}), clearly "
            f"more than the vault's own {big_k / big_n:.0%} before; capture less, or check the rank")


def finish(v: Vault, summary: str, day: date, out_of_time: bool | None = None) -> list:
    """End the sleep: expire due inbox lines the plan showed, snapshot the checked notes, log the sleep; returns the output lines.
    out_of_time: the sleeper's word that time or context ran short before the plan was done (True), or that it stopped with
    time left or finished (False); None when it did not say. It is the last column of the row (`usage.ENDED_COL`), absent when None."""
    with v.locked():
        start = started(v)
        if start is None:
            raise SbError("no sleep is running (sb sleep begin)")
        size, left, park, parts = leftover_parts(v, day, start)
        # only the lines a plan called DUE, judged on the plan's day (a sleep over midnight makes no more due), and only
        # those the sleeper went past: it settled a line its plan listed after them; a sleeper that stopped before them
        # leaves them to the next plan. A marker of an older release names no DUE lines: its shown lines, judged on the
        # sleep's first day
        due, orders = remembered(v, "due"), [x.split("|") for x, _ in remembered_rows(v, "order")]
        if orders:
            took = {i for i, _, o in booked_now(v, start) if o != "expired"}
            due = {d for d in due if any(d in o and took & set(o[o.index(d) + 1:]) for o in orders)}
        expired = (inbox.expire_inbox(v, day, due, asof=date.min) if remembered(v, "planday")
                   else inbox.expire_inbox(v, day, remembered(v, "shown"), asof=start))
        pairs, pend = dict(remembered_rows(v, "dream")), pending(v, start)
        booked = [o for _, d, o in booked_now(v, start) if o not in ("wait", "expired")]
        claims = claimed(v, start)
        use = Counter({"archive": len(claims["archive"]), "create": len(claims["create"]), "veto": sum(r[2] == "veto" for _, r in pend)})
        prom = sum(o.startswith("note:") for o in booked)
        after = backlog(v, day, settled=True) if parts else {}  # queues after the sleep, before anything is written
        release(v, start, claims["held"])
        for d, s in claims["create"]:
            if (d, s) not in claims["logged"]:  # a done run again after a crash claims nothing twice
                v.append("usage.tsv", d, "sleep", "claim", s)  # the note is the sleep's: it counts not for the day's limit
        settle(v)
        now_, held_ = load(v), remembered_now(v, "verified")
        for s in sorted((remembered_now(v, "recheck", now_) | remembered_now(v, "core", now_)) & set(now_) - held_ - parked(v, day, now_)):
            v.append(AGAIN, day.isoformat(), s, len(v.rows("renames.tsv", 5)))
        cols = [x for k in usage.PARTS for x in (parts.get(k) or ("", "", "", ""))[:3]] if parts else []
        tail = [after["inbox"], after["verify"], after["forget"], *((parts.get(k) or ("",) * 4)[3] for k in usage.PARTS),
                *parts["hot"]] if parts else []
        row = [usage.stamp(day), len(booked), prom, use["archive"], use["create"], use["veto"], len(expired), summary, size, left, park,
               *cols, *tail]
        if out_of_time is not None:  # no word, no column: the row stays as before
            row += [""] * (usage.ENDED_COL - len(row)) + ["time" if out_of_time else "choice"]  # padded: the word keeps its column
        v.append("sleep.tsv", *row)
        m, fol, notes = usage.renames(v), usage.follower(v), load(v)
        nope = rejected_now(v, start)
        (v.sb_dir / SLEEPING).unlink()
    warn = promotion_warning(v)
    shown = {frozenset(fol(s, n) if n is not None else m.get(s, s) for s in p.split("|")) for p, n in pairs.items()}
    linked = {p for p in shown if len(p) == 2 and all(s in notes for s in p) and any(b in notes[a].targets for a, b in permutations(p))}
    nope &= shown - linked
    text = {r[0]: r[4] for r in inbox.lines(v)}
    return ([warn] * bool(warn)
            + [f"slept {day}: {len(booked)} inbox lines settled ({prom} promoted), {len(expired)} expired, {use['archive']} archived, "
               f"{use['create']} created, {use['veto']} vetoes"
               + (f"; {left} of {size} planned items left undone" if left else "")
               + (f"; {both} parked as unverifiable" if (both := park + parts.get("hot_parked", 0)) else "")]
            + [f"expired {i}: {sentence(text.get(i, ''), 80)}" for i in expired]
            + [f"dream: {len(linked)} linked, {len(nope)} unrelated, {len(shown) - len(linked) - len(nope)} open of {len(shown)}"] * bool(shown))
