"""Inbox: append-only capture, resolution and expiry."""
from __future__ import annotations

import hashlib
import os
import re
from datetime import date
from pathlib import Path

from .vault import SbError, Vault, clean

INBOX, DONE = "inbox.tsv", "inbox-done.tsv"  # rows: id, date, project, source, text | id, date, outcome


def project_for_cwd(v: Vault, cwd=None) -> str:
    """Project of the folder_map entry whose folder contains the working directory (longest match), else _unsorted."""
    here, best, name = Path(cwd or os.getcwd()).resolve(), -1, "_unsorted"
    for folder, proj in v.cfg["folder_map"].items():
        p = (v.root / folder).resolve()  # an absolute folder replaces the vault root
        if (here == p or p in here.parents) and len(p.parts) > best:
            best, name = len(p.parts), proj
    return name


def lines(v: Vault) -> list:
    """Captured lines; an id present twice (a merged or synced file) counts once, its first line."""
    seen, out = set(), []
    for r in v.rows(INBOX, 5, tail=True):
        if r[0] and r[4].strip() and r[0] not in seen:  # a row cut off before its text is no capture
            seen.add(r[0])
            out.append(r)
    return out


def done(v: Vault) -> dict:
    """id -> (date, outcome) of the last booking."""
    return {i: (d, o) for i, d, o in v.rows(DONE, 3)}


def open_lines(v: Vault) -> list:
    """Lines without a booking or last booked as wait."""
    fin = done(v)
    return [r for r in lines(v) if fin.get(r[0], ("", "wait"))[1] == "wait"]


def undecided(v: Vault, today: date) -> list:
    """Open lines a sleep still has to decide: never booked, or booked as wait and now past inbox_wait_days; not present ones."""
    from . import now  # now imports this module
    fin, wait, pres = done(v), v.cfg["lifecycle"]["inbox_wait_days"], now.present_ids(v)
    return [r for r in open_lines(v) if r[0] not in pres and (r[0] not in fin or age(r, today) > wait)]


def age(row, today: date) -> int:
    try:
        return (today - date.fromisoformat(row[1])).days
    except ValueError:
        return 36500  # an unreadable date is as old as it gets: the line is due


def capture(v: Vault, text: str, project: str, source: str, day: date) -> str:
    """Append a line; the id is the start of sha1(date+text), lengthened on collision."""
    text = clean(text)
    if not text:
        raise SbError("nothing to capture")
    with v.locked():  # no other session may take the same id between the look and the append
        ids, seed = {r[0] for r in lines(v)}, day.isoformat() + text
        n, k = 6, 0
        h = hashlib.sha1(seed.encode()).hexdigest()
        while h[:n] in ids:
            n += 1
            if n > 40:  # the same text twice on one day: salt the hash
                n, k = 6, k + 1
                h = hashlib.sha1(f"{seed}{k}".encode()).hexdigest()
        v.append(INBOX, h[:n], day.isoformat(), project, source, text)
    return h[:n]


FIGURE = re.compile(r"(?<![\w.,-])\d+(?:[.,]\d+)?(?![\w-])")  # no part of a date or a name


def figures(text: str) -> dict:
    """The numbers of two digits or more in text: as compared (decimal point) -> as written."""
    return {x.replace(",", "."): x for x in FIGURE.findall(text) if sum(c.isdigit() for c in x) > 1}


def missing(line: str, text: str) -> list:
    """What of an inbox line a note does not hold, [] when the note may well carry it: at least half of the line's words or
    half of its numbers are there (half, as for a hit of `recall`). Of 642 real bookings 12 fell below in both, two of them booked
    into the wrong note; of the same lines against another note of the project 592 did."""
    from .index import fold, prepare  # index imports this module
    ws, own = prepare(re.findall(r"\w+", fold(line)))[0], fold(text)
    nums, there = figures(line), figures(text)
    lost, gone = [w for w in ws if w not in own], [x for k, x in nums.items() if k not in there]
    if 2 * len(lost) <= len(ws) or nums and 2 * len(gone) <= len(nums):
        return []
    return list(dict.fromkeys(gone + lost))


def resolve(v: Vault, id: str, outcome: str, day: date, anyway: bool = True):
    """Book an open line as note:<slug>, dropped or wait. Without anyway a note that does not hold what the line says is
    refused (`missing`): the line would be settled and what it said lost."""
    with v.locked():  # a parallel resolve of the same line sees this booking
        _resolve(v, id, outcome, day, anyway)


def _resolve(v: Vault, id: str, outcome: str, day: date, anyway: bool = True):
    if not any(r[0] == id for r in lines(v)):
        raise SbError(f"no inbox line '{id}'")
    if not any(r[0] == id for r in open_lines(v)) and done(v)[id][1] != "expired":  # expired is not settled
        raise SbError(f"inbox line {id} is already settled ({done(v)[id][1]})")
    if outcome.startswith("note:") and not v.find(outcome[5:], ("notes",)):
        raise SbError(f"no note '{outcome[5:]}' in notes/")
    if outcome.startswith("note:") and not anyway:
        n = v.read(v.find(outcome[5:], ("notes",)))
        if lost := missing(next(r[4] for r in lines(v) if r[0] == id), f"{n.get('title')} {n.get('cue')} {n.body}"):
            raise SbError(f"the note {outcome[5:]} does not say what the line {id} says; missing there: {', '.join(lost[:8])}. Write it "
                          "into the note first, name the right note, or `--anyway` when the note says it in other words")
    wait = v.cfg["lifecycle"]["inbox_wait_days"]
    if outcome == "wait" and age(next(r for r in lines(v) if r[0] == id), day) > wait:
        raise SbError(f"inbox line {id} is due (a line waits at most {wait} days from capture): settle it with --note or --drop")
    v.append(DONE, id, day.isoformat(), outcome)


def expire_inbox(v: Vault, today: date, shown=None, asof: date | None = None) -> list:
    """Book open lines older than inbox_wait_days on day asof (default today) as expired, only those in shown if given;
    returns their ids. A due line cannot be put on wait again, so every due line left open expires. asof date.min:
    shown are the lines found due already, each expires if still open."""
    from . import now  # now imports this module
    wait, asof, pres = v.cfg["lifecycle"]["inbox_wait_days"], asof or today, now.present_ids(v)  # a present line never expires
    ids = [r[0] for r in open_lines(v) if r[0] not in pres and (asof == date.min or age(r, min(asof, today)) > wait) and (shown is None or r[0] in shown)]
    for i in ids:
        v.append(DONE, i, today.isoformat(), "expired")
    return ids


def expired(v: Vault) -> list:
    """Lines last booked as expired, in capture order; they stay findable but count neither as open nor as settled."""
    fin = done(v)
    return [r for r in lines(v) if fin.get(r[0], ("", ""))[1] == "expired"]


def promotion(v: Vault):
    """(lines promoted to a note, all lines settled: booked except wait and expired)."""
    out = [o for _, o in done(v).values() if o not in ("wait", "expired")]
    return sum(o.startswith("note:") for o in out), len(out)
