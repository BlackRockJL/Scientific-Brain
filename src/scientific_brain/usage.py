"""Usage log, renames, the stability of each note (learned from the log) and when a sleep is due."""
from __future__ import annotations

import math
import os
from datetime import date, datetime, time, timedelta

from .vault import SbError, Vault

EPS = 1e-12
SEEDS = "seeds.tsv"  # .sb/ file: date, slug, weight of the start use `sleep baseline --seed` gives imported notes


def today() -> date:
    """Today; SB_TODAY (YYYY-MM-DD, or YYYY-MM-DDTHH:MM for a time of day) overrides it for reproducible runs and tests."""
    return datetime.fromisoformat(os.environ["SB_TODAY"]).date() if os.environ.get("SB_TODAY") else date.today()


def stamp(day: date) -> str:
    """day with the current time to the minute; under SB_TODAY its time, or noon without one, so runs stay reproducible."""
    if env := os.environ.get("SB_TODAY"):
        t = datetime.fromisoformat(env).time() if "T" in env else time(12)
    else:
        t = datetime.now().time()
    return datetime.combine(day, t).isoformat(timespec="minutes")


def sleeping(v: Vault, day: date) -> bool:
    """A sleep runs: its marker is at most one day old, so a forgotten marker stops tagging work as sleep."""
    try:
        return (day - date.fromisoformat((v.sb_dir / "sleeping").read_text(encoding="utf-8").split("\n", 1)[0].strip())).days <= 1
    except (OSError, ValueError):
        return False


def log(v: Vault, kind: str, slug: str, day: date | None = None, caller: str = "work"):
    """Append an event; calls made while a sleep runs are logged as caller=sleep, edits the index sync found as sync."""
    day = day or today()
    v.append("usage.tsv", day.isoformat(), "sleep" if sleeping(v, day) else caller, kind, slug)


def log_rename(v: Vault, old: str, new: str, day: date | None = None):
    """Append old, new, date and the number of usage and seed rows so far: later rows belong to a note named old anew."""
    v.append("renames.tsv", old, new, (day or today()).isoformat(), len(v.rows("usage.tsv", 4)), len(v.rows(SEEDS, 3)))


def renames(v: Vault) -> dict:
    """Old slug -> current slug; chains and renames back are folded in order."""
    m: dict = {}
    for old, new, *_ in v.rows("renames.tsv", 5):
        m = {k: (new if x == old else x) for k, x in m.items()}
        m.pop(new, None)
        m[old] = new
    return m


def renamer(v: Vault):
    """Function (slug, row number, day, log) -> current slug; log 0 is usage.tsv, 1 is seeds.tsv. A row follows only the
    renames made after it, so a note created under a freed name keeps its events (old rows without numbers compare dates)."""
    by_old: dict = {}
    for pos, (old, new, d, *n) in enumerate(v.rows("renames.tsv", 5)):
        by_old.setdefault(old, []).append((pos, new, d, [int(x) if x.isascii() and x.isdigit() else None for x in n]))

    def current(slug, i, day, k=0):
        pos = -1
        while True:
            for p, new, d, n in by_old.get(slug, ()):
                if p > pos and (i < n[k] if n[k] is not None else day.isoformat() <= d):
                    slug, pos = new, p
                    break
            else:
                return slug
    return current


def follower(v: Vault):
    """Function (slug, n) -> current slug for a name written when renames.tsv had n rows: it follows only the renames
    after them, so a freed and reused name keeps its own entries. n None (rows of older versions) follows all renames."""
    ren, m = [r[:2] for r in v.rows("renames.tsv", 5)], renames(v)

    def current(slug, n=None):
        if n is None:
            return m.get(slug, slug)
        for old, new in ren[n:]:
            slug = new if slug == old else slug
        return slug
    return current


def count(x: str):
    """A row's renames count, or None when it has none (older versions)."""
    return int(x) if x.isascii() and x.isdigit() else None


GAIN = 1.0      # a review at R = 1/2 lengthens a note's rest by half: S *= 1 + GAIN * q * (1 - R)
RECALL = 0.5     # the first hit of recall is half a review (q); create, show, edit and veto are full ones
PRIOR, PRIOR_N = 90.0, 20  # initial stability before the log tells, and its weight in notes
FLOOR, CEIL = 30.0, 365.0  # bounds of the learned initial stability, in days
OLD_H = {"decision": 180, "derivation": 180}  # horizons of sb <= 0.2.1 that seeds.tsv weights refer to; 90 otherwise
STRENGTH = {"create": 1.0, "show": 1.0, "edit": 1.0, "veto": 1.0, "recall": RECALL}
B0, B_MIN, B_MAX = 40, 10, 200  # sleep budget: start and bounds
GAP_HOURS, WEEK = 5, 7  # a full plan of work makes a sleep due GAP_HOURS after the last one; any sleep is due after WEEK days


def seeds(v: Vault, now: date | None = None) -> dict:
    """Current slug -> (day, weight) of its latest seed, the start use `sleep baseline --seed` gave an imported note.
    A seed dated after now (default today) is a wrong clock and left out, so it cannot hide an earlier one."""
    cur, out, now = renamer(v), {}, now or today()
    for i, (d, slug, x) in enumerate(v.rows(SEEDS, 3)):
        try:
            day, wt = date.fromisoformat(d), float(x)
        except ValueError:
            continue
        if not (math.isfinite(wt) and wt > 0) or day > now:
            continue
        s = cur(slug, i, day, 1)
        if s not in out or day >= out[s][0]:
            out[s] = (day, wt)
    return out


def seed_rest(weight: float, typ: str) -> float:
    """Days a seeded note rests: the seed weight w was chosen so that w^2 (H + 1) = T + 1 with the old horizon H."""
    return min(max(min(max(weight, 0.0), 1e3) ** 2 * (OLD_H.get(typ, 90) + 1) - 1, 0.0), 1e6)


def events(v: Vault, ignore_sync: bool = False, now: date | None = None) -> dict:
    """Current slug -> {day: strength}: the strongest review per day; only caller=work and sync count, except veto.
    Sync edits (found by the index) yield to a later or same-day seed of the note; ignore_sync drops them."""
    cur, out = renamer(v), {}
    seeded = {s: d for s, (d, _) in seeds(v, now).items()}
    for i, (d, caller, kind, slug) in enumerate(v.rows("usage.tsv", 4)):
        if kind not in STRENGTH or (caller not in ("work", "sync") and kind != "veto"):
            continue
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        s = cur(slug, i, day)
        if caller == "sync" and (ignore_sync or day <= seeded.get(s, date.min)):
            continue
        days = out.setdefault(s, {})
        days[day] = max(days.get(day, 0.0), STRENGTH[kind])
    return out


def replay(days: dict, start: date | None, s0: float, seed: tuple | None = None) -> tuple:
    """(S, last): stability in days and the day of the last review. The earliest of start, the reviews and the seed
    opens the history with S = s0 (a seed: S = its rest); a later start (events logged before a note's created date,
    an import's history) restarts the clock without growth, so no note is forgotten before it is S days old. Each later review on a new day
    multiplies S by 1 + GAIN * q * (1 - R), R the retrievability at that moment, so a review shortly before forgetting
    counts most and reviews in quick succession add almost nothing (spacing). A later seed restarts the clock and sets
    S to its rest; after real reviews it only raises S.
    A half review must not cost what a later one would gain by the longer rest: the states of the histories that skip
    half reviews since the last full one run along (alt), and each review grows the best of them. So one more use, or a
    stronger one, never lowers S or R. A state is dropped once the current one is at least as good after any review."""
    items = sorted(days.items())
    timeline = ([(start, "start", 1.0)] if start else []) + [(d, "review", q) for d, q in items]
    if seed:
        timeline.append((seed[0], "seed", seed[1]))
    timeline.sort(key=lambda x: (x[0], x[1] != "start", x[1] == "seed"))
    S, last, reviewed, alt = None, None, False, []

    def grow(s, t, q):
        return s * (1 + GAIN * q * (1 - retrievability(s, t)))
    for day, kind, x in timeline:
        if S is None:
            S, last, reviewed = max(x if kind == "seed" else s0, 1e-9), day, kind == "review"
        elif kind == "start":
            last, alt = max(last, day), [(s, max(lt, day)) for s, lt in alt]
        elif kind == "seed":
            S, last = max(S if reviewed else 0.0, x, 1e-9), max(last, day)
            alt = [(max(s, x), max(lt, day)) for s, lt in alt]
        elif day > last:
            new = max(grow(s, (day - lt).days, x) for s, lt in [(S, last)] + alt)
            alt = [(s, lt) for s, lt in alt + [(S, last)] if new < grow(s, (day - lt).days, 1.0)]  # not yet outgrown
            S, last, reviewed = new, day, True
    return (s0, start) if S is None else (max(S, 1e-9), last)


def retrievability(S: float, t: float) -> float:
    """R = 1 / (1 + t / S): 1 right after a review, 1/2 when the note has rested S days."""
    return 1.0 / (1.0 + max(t, 0) / S)


def use_days(v: Vault) -> dict:
    """Current slug -> set of days with real use: create, show, edit (also one the index sync found) or a recall hit
    in a work session. Vetoes and seeds are left out: they say a note was kept, not that it was needed; so is a sync
    edit on or before a seed of the note, which belongs to its import."""
    cur, out = renamer(v), {}
    seeded = {s: d for s, (d, _) in seeds(v).items()}
    for i, (d, caller, kind, slug) in enumerate(v.rows("usage.tsv", 4)):
        if not (caller == "work" and kind in ("create", "show", "edit", "recall") or caller == "sync" and kind == "edit"):
            continue
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        s = cur(slug, i, day)
        if caller == "sync" and day <= seeded.get(s, date.min):
            continue
        out.setdefault(s, set()).add(day)
    return out


def gaps(v: Vault, today: date) -> dict:
    """Type -> [(gap in days, weight)]: gaps between consecutive real use days of a note, over notes and archive. The
    created date counts as the first day only if no use came before it. Only gaps that start more than CEIL days ago
    count, so that every gap up to CEIL had the time to be seen, and each phases in over the following CEIL days, so
    that what is learned moves smoothly once the log is a year old. A gap is capped at CEIL, so one stray old line
    cannot carry the vault. A note's gaps share the weight 1, so that much used notes do not outvote the rest."""
    used, out = use_days(v), {}
    for loc in ("notes", "archive"):
        for rel in v.scan(loc):
            try:
                n = v.read(rel)
                created = date.fromisoformat(n.get("created")) if n.get("created") else None
            except (SbError, ValueError):
                continue
            days = set(used.get(n.slug, ()))
            if created and (not days or created <= min(days)):
                days.add(created)
            ds = sorted(days)
            gs = [(min((b - a).days, CEIL), min(((today - a).days - CEIL) / CEIL, 1.0))
                  for a, b in zip(ds, ds[1:]) if (today - a).days > CEIL and b <= today]
            tot = max(1.0, sum(r for _, r in gs))  # a note weighs at most 1; dividing by at least 1 keeps phase-in steady
            out.setdefault(n.get("type"), []).extend((g, r / tot) for g, r in gs)
    return out


def learned(v: Vault, today: date) -> dict:
    """Initial stability per type, learned from the log: the weighted 90th percentile of the gaps between two real
    uses of a note (a note still in use is rarely left alone longer), pulled towards PRIOR with the weight of PRIOR_N
    notes, within FLOOR..CEIL; a type is pulled towards the vault value in the same way. Key '' holds the vault value.
    A vault with less than a year of log has no gap that counts and stays at PRIOR."""
    by_type = gaps(v, today)

    def shrink(ws, prior):
        if not ws:
            return prior
        ws, total, acc = sorted(ws), sum(w for _, w in ws), 0.0
        for g, w in ws:
            acc += w
            if acc >= 0.9 * total - EPS:
                break
        return min(max((total * g + PRIOR_N * prior) / (total + PRIOR_N), FLOOR), CEIL)
    base = shrink([x for xs in by_type.values() for x in xs], PRIOR)
    return {"": base, **{t: shrink(xs, base) for t, xs in by_type.items() if t}}


def scores(v: Vault, today: date, s0: dict | None = None) -> list:
    """(slug, type, created, R, S, last) for every note in notes/: retrievability today, stability, last review."""
    ev, sd, out = events(v, now=today), seeds(v, today), []
    s0 = learned(v, today) if s0 is None else s0
    for rel in v.scan("notes"):
        try:
            n = v.read(rel)
            created = date.fromisoformat(n.get("created"))
        except (SbError, ValueError):
            continue
        typ = n.get("type")
        seed = (sd[n.slug][0], seed_rest(sd[n.slug][1], typ)) if n.slug in sd and sd[n.slug][0] <= today else None
        days = {d: q for d, q in ev.get(n.slug, {}).items() if d <= today}  # a use dated ahead is a wrong clock
        S, last = replay(days, created, s0.get(typ, s0[""]), seed)
        out.append((n.slug, typ, created, retrievability(S, (today - last).days), S, last))
    return out


def forget_candidates(v: Vault, today: date, sc=None) -> list:
    """(slug, type, R, S) of notes/ whose retrievability fell below 1/2, lowest R first. A note an active note links to
    is in use through it; links from faded notes protect nothing, so faded chains and cycles still fade, nor do links
    from a note kept active only by its seed, so an import with overview notes still fades one by one."""
    sc = scores(v, today) if sc is None else sc
    low = {s: (t, r, S) for s, t, _, r, S, _ in sc if r < 0.5 - EPS}
    used = set()
    if low:  # events() drops index-found edits up to a note's seed day, so an import is no use, a later hand edit is
        ev, sd = events(v, now=today), seeds(v, today)
    for rel in v.scan("notes") if low else ():
        try:
            n = v.read(rel)
        except SbError:
            continue
        if n.slug not in low and (n.slug not in sd or any(d <= today for d in ev.get(n.slug, ()))):
            used.update(n.targets)
    return sorted(((s, t, r, S) for s, (t, r, S) in low.items() if s not in used), key=lambda x: (x[2], x[0]))


def active(x) -> tuple:
    """Sort key over scores rows, most active first: highest retrievability, then highest stability."""
    return -x[3], -x[4], x[0]


def fade_day(S: float, last: date, today: date) -> date:
    """First day on which a note with stability S, last reviewed on last, falls below R = 1/2 without further use."""
    return max(today, last + timedelta(days=math.floor(S) + 1))


def creates_today(v: Vault, today: date) -> int:
    return sum(d == today.isoformat() and c == "work" and k == "create" for d, c, k, _ in v.rows("usage.tsv", 4))


def last_sleep_at(v: Vault, day: date | None = None) -> datetime | None:
    """End of the last sleep as local naive time; a row with a date only (before 0.2.1) counts from midnight, one with a
    zone is converted, one after now (a wrong clock) is skipped."""
    now, best = datetime.fromisoformat(stamp(day or today())), None
    for row in v.rows("sleep.tsv", 3):  # the latest, not the last appended: a clock set back logs out of order
        try:
            at = datetime.fromisoformat(row[0])
        except ValueError:
            continue
        if at.tzinfo:
            at = at.astimezone().replace(tzinfo=None)
        if at <= now and (best is None or at > best):
            best = at
    return best


def last_sleep(v: Vault) -> date | None:
    at = last_sleep_at(v)
    return at.date() if at else None


PARTS = ("inbox", "verify", "upkeep")  # parts of a sleep plan, each with its own learned budget; also the order of ties
PART_COL = {"inbox": 11, "verify": 14, "upkeep": 17}  # sleep.tsv: 0-based column of a part's budget, size, left
QUEUE_COL = 20  # sleep.tsv: queues after the sleep (inbox, verify, forget) from here on
HELD_COL = 23  # sleep.tsv: per part, work that waited when the plan was made and found no room in it (0.3.8)
SLEEP_FIELDS = 26


def digits(*xs) -> bool:
    return all(x.isascii() and x.isdigit() for x in xs)


def step(b: int, high, size: int, left: int, extra: int, floor: int, logged=None, grow=True):
    """One sleep of the learning rule: (budget, known limit) after a plan of size items (extra: parked ones that filled
    it) with left of them undone, planned with budget logged (default b). A plan smaller than its budget says nothing.
    More than a tenth left of a full plan sets the budget to what was done and marks the size as a limit (only when what
    was done reaches floor: a smaller limit says nothing); at most a tenth left grows it by a quarter, at least by one,
    but only halfway towards a known limit, which rises by one per sleep once the budget is just below it. Without
    grow a finished plan keeps the budget."""
    b = b if logged is None else logged
    left = min(left, size)
    full = size + extra >= b
    if left * 10 > size:
        if full:  # only a plan the budget filled tells the budget is too large
            high, b = (size if size - left >= floor else None), size - left
    elif full and grow:
        nb = max(round(b * 1.25), b + 1)
        if high is not None:
            if b >= high - 1:
                high += 1
            nb = min(nb, (b + high) // 2)
        b = max(nb, b)
    return min(max(b, floor), B_MAX), high


def total_budget(v: Vault) -> int:
    """Notes and inbox lines a sleep plan takes as a whole, learned from the sleeps so far (sleep.tsv: plan size, items
    left), the budget of sb <= 0.3.6. It starts at B0 and follows `step` within B_MIN..B_MAX; in rows of 0.3.8 on, a
    finished plan raises it only back up to B0. Sleeps before 0.3 logged
    no size and count not. Notes parked as unverifiable (column 11) are out of size and left, yet still fill the plan.
    `budget` takes the more of it and of what sleeps lately got done."""
    b, high = B0, None
    for r in v.rows("sleep.tsv", SLEEP_FIELDS):  # all fields: with 11, the part columns would hang on to column 11
        if not digits(*r[8:10]) or int(r[8]) == 0:
            continue
        new, prev = any(r[HELD_COL:HELD_COL + 3]), b  # 0.3.8 rows: a finished plan grows F only back up to B0, as
        # a due sleep always has a full plan and growing beyond would raise the threshold at every sleep
        b, high = step(b, high, int(r[8]), int(r[9]), int(r[10]) if digits(r[10]) else 0, B_MIN, grow=not new or b < B0)
        if new and b > prev:
            b = min(b, max(B0, B_MIN, prev))
    return b


def budgets(v: Vault) -> tuple:
    """(learned, C): part -> budget for each part learned from its own columns of sleep.tsv, and C = `budget(v)`, the
    capacity the parts not learned yet share. A part budget never falls, and rises only on evidence: a sleep that
    finished its part (at most a tenth left) while work of that part waited without room (columns 24 to 26; in 0.3.7
    rows the queue after the sleep) sets the budget to what it did plus that work, so the next plan can take it all. A
    sleep that left its part unfinished keeps the budget (or what it did, if more): offering more would not help it.
    A part is learned from its first plan that its budget bound, or that held work back or left some; it starts at the
    budget it had if that bound, else at what the plan gave it. A plan gives a part at most its queue."""
    rows, out = v.rows("sleep.tsv", SLEEP_FIELDS), {}
    for i, k in enumerate(PARTS):
        c, b = PART_COL[k], None
        for r in rows:
            if not digits(*r[c:c + 3]) or int(r[c + 1]) == 0:
                continue
            logged, size, left = int(r[c]), int(r[c + 1]), min(int(r[c + 2]), int(r[c + 1]))
            held = r[HELD_COL + i] if r[HELD_COL + i] else r[QUEUE_COL + i]  # 0.3.7 rows (no column): the queue after
            held = int(held) if digits(held) else 0
            extra = int(r[10]) if k == "verify" and digits(r[10]) else 0
            bound = size + extra >= logged
            if b is None:
                if not bound and not held and not left:  # a plan its budget did not bind, nothing held or left: says nothing
                    continue
                b = logged if bound else size
            b = max(b, size - left + held) if left * 10 <= size else max(b, size - left)
            out[k] = b = min(max(b, 1), B_MAX)
    return out, budget(v)


def budget(v: Vault) -> int:
    """Capacity of a plan, as the parts not learned yet share it and stats and rules show it: the total budget F, or
    the most a sleep managed in the week up to the latest sleep, or the plan of the latest sleep if it left work,
    whichever is most: one weak sleep does not shrink the next plans. A plan may be larger, as each part with waiting work keeps its own learned room (`plan_parts`). When a
    sleep is due depends on F alone (`sleep_due`)."""
    f = total_budget(v)
    sized = [r for _, r in sleep_rows(v) if digits(r[8], r[9])]
    held = int(sized[-1][8]) if sized and 10 * min(int(sized[-1][9]), int(sized[-1][8])) > int(sized[-1][8]) else 0
    return min(max(f, demonstrated(v), held), max(B_MAX, f))  # held: a sleep that left work gets its plan again


def sleep_rows(v: Vault) -> list:
    """(time, row) of the sleep rows with a readable time, oldest first; times with a zone in local time."""
    out = []
    for r in v.rows("sleep.tsv", SLEEP_FIELDS):
        try:
            at = datetime.fromisoformat(r[0])
        except ValueError:
            continue
        out.append((at.astimezone().replace(tzinfo=None) if at.tzinfo else at, r))
    return sorted(out, key=lambda x: x[0])


def demonstrated(v: Vault) -> int:
    """The most a sleep managed within WEEK days up to the latest sleep: the size of a plan it finished (at most a tenth
    left, columns 9 and 10), else what it did; 0 without such a row. It depends on the log alone, not on today."""
    rows = [(at, n if 10 * min(int(r[9]), n) <= n else n - min(int(r[9]), n))
            for at, r in sleep_rows(v) if digits(r[8], r[9]) for n in [int(r[8])]]
    if not rows:
        return 0
    last = rows[-1][0]
    return max(done for at, done in rows if (last - at).days <= WEEK)


def plan_parts(learned: dict, f: int, queue: dict) -> tuple:
    """(room per part, plan total) for queues of waiting items per part. A learned part gets its budget, at most its
    queue; a part not learned yet its max-min fair share of F among all parts' demands, at least one item while work
    waits, so it is learned and can grow. The total is F, or more when the parts' rooms add up to more; room under it
    goes by spill. No part ever takes another's room, and a learned part without work holds none."""
    demand = {k: min(learned[k], queue[k]) if k in learned else queue[k] for k in PARTS}
    share = fair(f, demand)
    room = {k: demand[k] if k in learned else max(share[k], 1 if queue[k] else 0) for k in PARTS}
    if sum(room.values()) > B_MAX:
        room = fair(B_MAX, room)
    return room, min(max(f, sum(room.values())), max(B_MAX, f))


def parts_text(v: Vault) -> str:
    """'inbox 10, verify 8, upkeep shared' for stats, review and rules."""
    learned, _ = budgets(v)
    return ", ".join(f"{k} {learned[k]}" if k in learned else f"{k} shared" for k in PARTS)


def queue_growth(v: Vault, day: date) -> list:
    """(part, queue a week ago, queue now, items the last sleep did) for each part whose queue after the sleeps
    (sleep.tsv columns 21 to 23: inbox, verify, forget) grew over the last WEEK days and is now longer than what the
    latest sleep got done for that part (size minus left, columns 13 and 14, 16 and 17, 19 and 20): the part falls
    behind. A learned budget would not do: a part may get more room by spill, or have none learned yet. The latest row
    is compared with the latest one at least WEEK days older."""
    rows = []
    for r in v.rows("sleep.tsv", SLEEP_FIELDS):
        try:
            at = date.fromisoformat(r[0][:10])
        except ValueError:
            continue
        if at <= day and digits(*r[QUEUE_COL:QUEUE_COL + 3]):
            rows.append((at, [int(x) for x in r[QUEUE_COL:QUEUE_COL + 3]], r))
    if not rows:
        return []
    rows.sort(key=lambda x: x[0])
    now_at, now, last = rows[-1]
    old = [q for at, q, _ in rows if (now_at - at).days >= WEEK]
    if not old:
        return []
    took = {k: max(int(last[c + 1]) - int(last[c + 2]), 0) if digits(last[c + 1], last[c + 2]) else 0
            for k, c in PART_COL.items()}
    return [(k, old[-1][i], now[i], took[k]) for i, k in enumerate(PARTS) if now[i] > old[-1][i] and now[i] > took[k]]


def fair(total: int, queues: dict) -> dict:
    """Split total max-min fair among the queues (water filling): each gets min(queue, fair share), what a short queue
    leaves goes to the others; integer remainders go in the order of the dict."""
    out, left, open_ = {k: 0 for k in queues}, total, [k for k in queues if queues[k] > 0]
    while left > 0 and open_:
        share = left // len(open_)
        if share == 0:
            for k in open_[:left]:
                out[k] += 1
            break
        nxt = []
        for k in open_:
            add = min(share, queues[k] - out[k])
            out[k] += add
            left -= add
            if out[k] < queues[k]:
                nxt.append(k)
        open_ = nxt
    return out


def sleep_due(v: Vault, n_notes: int, n_inbox: int, today: date, work: dict | None = None) -> str | None:
    """The 'sleep due' line, or None: never slept (with notes), last sleep over WEEK days ago, or a full plan of work
    waiting at least GAP_HOURS after the last sleep. A full plan here is the total budget F: it falls when a sleep
    leaves work (sleep more often, so no backlog builds up) and grows when sleeps finish their plans (sleep less
    often, in larger batches). Plans themselves never shrink while work waits (`budgets`)."""
    at, why = last_sleep_at(v, today), []
    last = at.date() if at else None
    gap = at is None or datetime.fromisoformat(stamp(today)) - at >= timedelta(hours=GAP_HOURS)
    n = sum(work.values()) if work else n_inbox
    if last is None and n_notes:
        why.append("never slept")
    elif last and (today - last).days > WEEK:
        why.append(f"{(today - last).days} days since the last sleep")
    elif n >= total_budget(v) and gap:
        why.append(f"{n} items waiting" + (" (" + ", ".join(f"{k} {x}" for k, x in work.items() if x) + ")" if work else ""))
    return "sleep due: " + "; ".join(why) if why else None
