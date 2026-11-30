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


def marker(v: Vault):
    """Begin of the running sleep from its marker: the time of its `begun` line (releases after 0.3.8), else the date of its
    first line (older releases); None without marker; ValueError if unreadable."""
    try:
        lines = (v.sb_dir / "sleeping").read_text(encoding="utf-8").split("\n")
    except OSError:
        return None
    day = date.fromisoformat(lines[0].strip())
    for ln in lines[1:]:
        if ln.startswith("begun\t"):
            try:
                at = datetime.fromisoformat(ln[6:].strip())
            except ValueError:
                break
            return at if at.date() == day else day
    return day


def marker_stale(start, day: date) -> bool:
    """A marker left behind: older than GAP_HOURS, the least distance between two sleeps (E2), which no sleep takes
    (they take minutes to about an hour); a marker that far ahead of the clock is a wrong clock. A marker with a date
    only (older releases) keeps the old rule: more than a day old."""
    if isinstance(start, datetime):
        return abs(datetime.fromisoformat(stamp(day)) - start) > timedelta(hours=GAP_HOURS)
    return (day - start).days > 1


def sleeping(v: Vault, day: date) -> bool:
    """A sleep runs: its marker is there and not stale, so a forgotten marker stops tagging work as sleep."""
    try:
        start = marker(v)
    except ValueError:
        return False
    return start is not None and not marker_stale(start, day)


def log(v: Vault, kind: str, slug: str, day: date | None = None, caller: str = "work", tag: bool = True):
    """Append an event; calls made while a sleep runs are logged as caller=sleep (unless not tag: a note created
    meanwhile is work until the sleep claims it), edits the index sync found as sync."""
    day = day or today()
    v.append("usage.tsv", day.isoformat(), "sleep" if tag and sleeping(v, day) else caller, kind, slug)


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
B0, B_MIN, B_MAX = 40, 10, 200  # sleep budget: start before any sleep is logged, and the bounds of what a log can teach
GAP_HOURS, WEEK = 5, 7  # a full plan of work makes a sleep due GAP_HOURS after the last one (E2); any sleep is due after WEEK days
DAY_MAX = 3  # sleeps a calendar day at most (Z5, the user's limit)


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
    """Notes created today by work, less those a sleep claimed as its own (E3)."""
    rows = [r for r in v.rows("usage.tsv", 4) if r[0] == today.isoformat()]
    return max(sum(c == "work" and k == "create" for _, c, k, _ in rows) - sum(c == "sleep" and k == "claim" for _, c, k, _ in rows), 0)


def last_sleep_at(v: Vault, day: date | None = None) -> datetime | None:
    """End of the last sleep as local naive time; a row with a date only (before 0.2.1) counts from midnight, one with a
    zone is converted. A row after now is a clock set back: up to GAP_HOURS ahead (summer time, a clock corrected by
    hours) the sleep has just ended (E7), further ahead it is a wrong date and skipped."""
    now, best = datetime.fromisoformat(stamp(day or today())), None
    for row in v.rows("sleep.tsv", 3):  # the latest, not the last appended: a clock set back logs out of order
        try:
            at = datetime.fromisoformat(row[0])
        except ValueError:
            continue
        if at.tzinfo:
            at = at.astimezone().replace(tzinfo=None)
        if now < at <= now + timedelta(hours=GAP_HOURS):
            at = now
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
HOT_COL = 26  # sleep.tsv: the most active notes the plan listed, and of them not verified (0.3.9)
SLEEP_FIELDS = 28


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


def total(r: list):
    """(size, left) of a sleep row's plan as a whole (columns 9 and 10) without the most active notes it listed (columns
    27 and 28, 0.3.9 on), as sb <= 0.3.8 learned the total from the other work; None when unreadable."""
    if not digits(r[8], r[9]):
        return None
    n, left = int(r[8]), int(r[9])
    if digits(r[HOT_COL], r[HOT_COL + 1]):
        n, left = max(n - int(r[HOT_COL]), 0), max(left - int(r[HOT_COL + 1]), 0)
    return n, left


def total_budget(v: Vault) -> int:
    """Notes and inbox lines a sleep plan takes as a whole, learned from the sleeps so far (sleep.tsv: plan size, items
    left), the budget of sb <= 0.3.6. It starts at B0 and follows `step` within B_MIN..B_MAX; in rows of 0.3.8 on, a
    finished plan raises it only back up to B0. Sleeps before 0.3 logged
    no size and count not. Notes parked as unverifiable (column 11) are out of size and left, yet still fill the plan.
    `budget` takes the more of it and of what sleeps lately got done."""
    b, high = B0, None
    for r in v.rows("sleep.tsv", SLEEP_FIELDS):  # all fields: with 11, the part columns would hang on to column 11
        if not (t := total(r)) or t[0] == 0:
            continue
        new, prev = any(r[HELD_COL:HELD_COL + 3]), b  # 0.3.8 rows: a finished plan grows F only back up to B0, as
        # a due sleep always has a full plan and growing beyond would raise the threshold at every sleep
        b, high = step(b, high, t[0], t[1], int(r[10]) if digits(r[10]) else 0, B_MIN, grow=not new or b < B0)
        if new and b > prev:
            b = min(b, max(B0, B_MIN, prev))
    return b


def part_row(r: list) -> dict:
    """A sleep row's parts: part -> (size, done) of each part it logged (columns 13 to 20), 'hot': the most active notes
    the plan added beyond the parts (plan size, column 9, less the parts' sizes), which verify counts, as the sleeper reads
    them in one list with the changed notes, done only once verified (column 28; rows before 0.3.9 count them as done),
    'hot_done' of them; 'held': waiting work the plan had no room for,
    'wait': the inbox lines and notes to check it found waiting (parked ones too), 'after': those the sleep left (columns
    21 and 22). Upkeep
    stays out of wait and after: its part counts the near-duplicate pairs found anew in every plan, which are no inflow."""
    p = {k: (int(r[c + 1]), int(r[c + 1]) - min(int(r[c + 2]), int(r[c + 1])))
         for k, c in PART_COL.items() if digits(*r[c + 1:c + 3])}
    h = max(int(r[8]) - sum(x[0] for x in p.values()), 0) if len(p) == len(PARTS) and digits(r[8]) else 0
    hot_left = min(int(r[HOT_COL + 1]), h) if digits(r[HOT_COL + 1]) else 0  # rows before 0.3.9 count them all as done
    if h:
        p["verify"] = (p["verify"][0] + h, p["verify"][1] + h - hot_left)
    held = [int(x) if digits(x) else 0 for x in r[HELD_COL:HELD_COL + 3]] + [0] * 3
    logged = any(r[HELD_COL:HELD_COL + 3])  # rows before 0.3.8 log no held work
    after = int(r[QUEUE_COL]) + int(r[QUEUE_COL + 1]) if digits(*r[QUEUE_COL:QUEUE_COL + 3]) else None
    park = int(r[10]) if digits(r[10]) else 0
    return p | {"hot": h, "hot_done": h - hot_left, "held": sum(held[:3]), "held_parts": dict(zip(PARTS, held)) if logged else None, "after": after,
                "wait": p["inbox"][0] + p["verify"][0] - h + park + held[0] + held[1] if len(p) == len(PARTS) else None}


def week_parts(v: Vault) -> list:
    """`part_row` with 'at', its time, for each sleep row in the WEEK up to the latest sleep."""
    rows = sleep_rows(v)
    return [part_row(r) | {"at": at} for at, r in rows if rows[-1][0] - at <= timedelta(days=WEEK)]


def inflow(week: list) -> float:
    """Inbox lines and notes to check that came in per day: for each two sleeps in turn of the week, what the later plan
    found waiting beyond what the earlier sleep left, per day between them; the median of these rates, so one burst does not
    count as the usual inflow for a week (Z5). 0 while the week has fewer than two such sleeps."""
    xs = [p for p in week if p["wait"] is not None and p["after"] is not None]
    rates = sorted(max(b["wait"] - a["after"], 0) / ((b["at"] - a["at"]) / timedelta(days=1))
                   for a, b in zip(xs, xs[1:]) if b["at"] > a["at"])
    return (rates[(len(rates) - 1) // 2] + rates[len(rates) // 2]) / 2 if rates else 0.0


def unfinished(size: int, done: int) -> bool:
    """More than a tenth left: the rule of sb 0.3.6, so a note or two skipped for a reason does not count as overload."""
    return (size - done) * 10 > size


def learn_limit(obs, lim=None, floor: int = 1, whole: bool = False):
    """The most items a plan offers, learned from (day, size, done, failed, full) of the plans in time order, starting from
    lim (None: no limit). A plan finished at the limit while work waited beyond it (full) confirms it; after as many
    confirmations in a row as `need` the next plan probes higher: halfway to the smallest size known to fail, a quarter more while none is known. A failed probe goes
    back to the size last confirmed and doubles `need`, so probes above a known failure grow rare instead of failing again
    and again. Without a probe, failed plans on two days in a row (no finished plan between) set the limit: one weak sleep
    sets nothing, nor does a weak day (a sleeper's pace varies by the day), nor a sleeper who does nothing of a part.
    Nothing is forgotten with time: only a finished plan at the limit raises it. whole (the plan total): the limit becomes
    the most a failed plan got done, so the plan is what the sleeper finishes and every part is reached (Z3, Z4). A part:
    halfway between the most done and the smallest failed list, so a sleeper whose output varies with the cost of the
    notes is not cut down to its worst sleeps."""
    good, high, strikes, need, run, fresh = None, None, [], 1, 0, False
    for day, n, d, failed, full in obs:
        if n <= 0:
            continue
        if not unfinished(n, d):
            strikes = []
            fresh = fresh and n < lim
            if lim is not None and n >= lim and full:  # full: work waited beyond the plan, so it was the limit that bound it
                if good is not None and n > good:  # a probe held: probe sooner again
                    need = max(need // 2, 1)
                good = lim = max(lim, n)
                high = None if high is not None and n >= high else high
                run += 1
                if run >= need:  # probe: halfway to the known failure, else a quarter more (as `step` grows F)
                    lim, run = grown(lim) if high is None else max(lim + 1, (lim + high) // 2), 0
        elif failed:
            if lim is not None and good is not None and n > good:  # a probe failed: back to what was confirmed
                high, lim, need, run, strikes = min(n, high or n), max(good, d), need * 2, 0, []
            elif fresh and n <= lim:  # a limit set by failures failed at once: down again, without waiting a day
                high = min(high or n, n)
                lim, strikes = max(d if whole else (d + n) // 2, floor), []
            else:  # a smaller list that got as much done or more stays evidence; one a longer list outdid does not
                strikes = [x for x in strikes if x[1] >= n or x[2] >= d] + [(day, n, d)]
                if len({x[0] for x in strikes}) >= 2:
                    high = min([high or n] + [m for _, m, _ in strikes])
                    most = max(e for _, _, e in strikes)
                    new = max(most if whole else (most + high) // 2, floor)
                    lim, good, fresh = new if lim is None else min(lim, new), None, True
                    strikes, run = [], 0
        else:
            strikes = []  # no overload: a part more done than left, or a plan with one part left by a share
    return lim


def observations(rows: list) -> tuple:
    """(total, parts) from (day, `part_row`, size, done) in time order: (day, size, done, failed, full) of the whole plan
    and of each part, for `learn_limit`; full: work was held back (rows before 0.3.8 log none and count as full). A part fails when it is left mostly undone (more left than done), something done of it,
    unless several parts were left unfinished: then time ran out, which teaches the total, not a part. The total fails when
    it is left unfinished with several parts unfinished or one mostly undone; a sleeper who leaves a share of one part
    (a lazy verifier) is no overload. A row without all three parts (sb <= 0.3.6, or a part's fields broken) gives its
    total from columns 9 and 10, a failure when left unfinished."""
    tot, parts = [], {k: [] for k in PARTS}
    for day, p, n, d in rows:
        bad = [k for k in PARTS if p.get(k, (0, 0))[0] > 0 and unfinished(*p[k])]
        worst = [k for k in bad if p[k][0] - p[k][1] > p[k][1] > 0]
        held = p.get("held_parts")
        for k in PARTS:
            if p.get(k, (0, 0))[0] > 0 and not (k in bad and len(bad) > 1):
                parts[k].append((day, *p[k], k in worst, held is None or held[k] > 0))
        whole = all(k in p for k in PARTS)
        if n > 0:
            tot.append((day, n, d, d > 0 and unfinished(n, d) and (len(bad) > 1 or bool(worst) or not whole),
                        held is None or sum(held.values()) > 0))
    return tot, parts


def plan_obs(v: Vault, week: list | None = None) -> tuple:
    """`observations` of the whole log (or of the given `week_parts`): the parts' sums, else the total columns."""
    rows = []
    for at, p, r in ([(at, part_row(r), r) for at, r in sleep_rows(v)] if week is None else [(p["at"], p, None) for p in week]):
        if all(k in p for k in PARTS):
            rows.append((at.date(), p, sum(p[k][0] for k in PARTS), sum(p[k][1] for k in PARTS)))
        elif r is not None and digits(r[8], r[9]):
            rows.append((at.date(), p, int(r[8]), int(r[8]) - min(int(r[9]), int(r[8]))))
        else:
            rows.append((at.date(), p, 0, 0))
    return observations(rows)


def budgets(v: Vault, week: list | None = None) -> tuple:
    """(limits, C): part -> the most items a plan offers that part, learned by `learn_limit` from the part's own columns of
    sleep.tsv (size, left) over the whole log, oldest first; C = `budget(v)`, the capacity of sb 0.3.8, kept for `stats`
    of old logs and for spreading an import (`sleep.spread`). The plan total is `plan_size`."""
    out = {}
    for k, obs in plan_obs(v, week)[1].items():
        if (lim := learn_limit(obs)) is not None:
            out[k] = min(lim, B_MAX)
    return out, budget(v)


def plan_size(v: Vault) -> int:
    """Items a plan offers in all: learned by `learn_limit` from the plans' totals over the whole log, starting at B0, and
    at least what a sleep of the week got done (`demonstrated`), so a weak sleep does not shrink the plan below what a
    strong one managed. It grows only by plans finished at it and falls only on evidence of overload, so a backlog a sleep
    cannot work off does not make the plan larger, and a sleeper who gives up on a long plan gets a shorter one (Z4)."""
    lim = learn_limit(plan_obs(v)[0], B0, B_MIN, whole=True)
    return min(max(lim, demonstrated(v)), max(B_MAX, B0))


def finished(week: list, part: str | None = None, hot: bool = True) -> int:
    """The largest plan of part (default: of all parts, without the most active notes unless hot) a sleep of the week
    finished (at most a tenth left); 0 if none."""
    best = 0
    for p in week:
        if part and part in p or not part and all(k in p for k in PARTS):
            h, hd = (0, 0) if part or hot else (p["hot"], p.get("hot_done", p["hot"]))
            n, d = p[part] if part else (sum(p[k][0] for k in PARTS) - h, sum(p[k][1] for k in PARTS) - hd)
            best = max(best, n) if n > 0 and not unfinished(n, d) else best
    return best


def grown(n: int) -> int:
    """A quarter more than n, at least one more: the probe after a plan finished at its limit. The quarter is the growth of
    sb <= 0.3.6 (`step`); a log rarely holds enough probes to learn a rate of its own."""
    return max(round(n * 1.25), n + 1)


def managed(week: list, f: int) -> int:
    """A full plan of work, as `sleep_due` waits for it: the total budget F, or what sleeps of the week showed a sleep
    gets done if less: the largest work finished by a plan that held work back, else the most work a plan left
    unfinished got done. A small plan finished says nothing: there was no more to do. F falls when a sleep leaves work
    and grows when sleeps finish full plans."""
    work = [(sum(p[k][0] for k in PARTS) - p["hot"], sum(p[k][1] for k in PARTS) - p.get("hot_done", p["hot"]), p["held"])
            for p in week if all(k in p for k in PARTS)]
    got = max((n for n, d, h in work if h and n > 0 and not unfinished(n, d)), default=0)
    got = got or max((d for n, d, _ in work if n > 0 and unfinished(n, d)), default=0)
    return min(f, got) if got > 0 else f


def budget(v: Vault) -> int:
    """Capacity of a plan, shared by its parts and shown by stats and rules: the total budget F, or the most a sleep
    managed in the week up to the latest sleep, or the plan of the latest sleep if it left work, or the latest finished
    plan with the work it held back (columns 24 to 26), whichever is most: a weak sleep does not shrink the next plans,
    and a sleeper that finishes takes a backlog at once. What a part cannot take is its own limit (`budgets`); what the
    parts share fairly is what the sleeper has shown (`shown`). When a sleep is due depends on F (`sleep_due`)."""
    f = total_budget(v)
    sized = [(t, r) for _, r in sleep_rows(v) if (t := total(r))]
    n, left = (sized[-1][0][0], min(sized[-1][0][1], sized[-1][0][0])) if sized else (0, 0)
    held = n if 10 * left > n else 0  # a sleep that left work gets its plan again
    done = [(t, r) for t, r in sized if 10 * min(t[1], t[0]) <= t[0]]  # the latest finished plan takes what it held back
    more = done[-1][0][0] + sum(int(x) for x in done[-1][1][HELD_COL:HELD_COL + 3] if digits(x)) if done else 0
    return min(max(f, demonstrated(v), held, more), max(B_MAX, f))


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
    rows = [(at, n if 10 * min(left, n) <= n else n - min(left, n)) for at, r in sleep_rows(v) if (t := total(r)) for n, left in [t]]
    if not rows:
        return 0
    last = rows[-1][0]
    return max(done for at, done in rows if (last - at).days <= WEEK)


def plan_parts(limits: dict, c: int, queue: dict, got: dict | None = None) -> tuple:
    """(room per part, plan total) for queues of waiting items per part: the max-min fair split of the plan size c
    (`plan_size`) among the parts' demands (the queue, at most the part's limit), at least one item for each part with
    work, so a flood in one part never takes the others' room, and at least what the latest sleep got done of it (got),
    so a weak sleep never makes a part's room smaller than what the sleeper just managed. The total is c, or more by
    these floors."""
    demand = {p: min(limits.get(p, queue[p]), queue[p]) for p in PARTS}
    room = {p: max(x, 1 if demand[p] else 0, min((got or {}).get(p, 0), demand[p])) for p, x in fair(c, demand).items()}
    return room, max(c, sum(room.values()))


def latest_done(week: list) -> dict:
    """Part -> items the latest sleep got done of it (the most active notes left out of verify), for `plan_parts`."""
    if not week:
        return {}
    p = week[-1]
    return {k: p[k][1] - (p.get("hot_done", 0) if k == "verify" else 0) for k in PARTS if k in p}


def parts_text(v: Vault) -> str:
    """'verify at most 20' (the parts with a limit), or 'no part limited', for stats, review and rules."""
    limits, _ = budgets(v)
    return ", ".join(f"{k} at most {limits[k]}" for k in PARTS if k in limits) or "no part limited"


def queue_growth(v: Vault, day: date) -> list:
    """(part, queue a week ago, queue now, items the last sleep did) for each part whose queue after the sleeps
    (sleep.tsv columns 21 to 23: inbox, verify, forget) grew over the last WEEK days and is now longer than what the
    latest sleep got done for that part (size minus left, columns 13 and 14, 16 and 17, 19 and 20): the part falls
    behind. A limit would not do: a part may get more room from the fair split, or have no limit. The latest row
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
    """The 'sleep due' line, or None: never slept (with notes), last sleep over WEEK days ago, or enough work waiting at
    least GAP_HOURS after the last sleep and with fewer than DAY_MAX sleeps today. Enough is a full plan (`managed`), less
    in proportion to the time since the last sleep, down to one item after half the time a full plan takes to come in
    (`inflow`), at most WEEK days: no rest waits longer than an item of a full plan waits on average, and none waits a week
    for a plan to fill."""
    at, why = last_sleep_at(v, today), []
    last = at.date() if at else None
    now = datetime.fromisoformat(stamp(today))
    since = now - at if at else None
    gap = (since is None or since >= timedelta(hours=GAP_HOURS)) and sum(
        t.date() == now.date() and t <= now + timedelta(hours=GAP_HOURS) for t, _ in sleep_rows(v)) < DAY_MAX
    n = sum(work.values()) if work else n_inbox
    week = week_parts(v)
    full, rate = managed(week, total_budget(v)), inflow(week)
    span = timedelta(days=min(WEEK, full / rate / 2) if rate else WEEK)
    full *= max(0.0, 1 - since / span) if since else 1.0
    if last is None and n_notes:
        why.append("never slept")
    elif last and (today - last).days > WEEK:
        why.append(f"{(today - last).days} days since the last sleep")
    elif n and n >= full and gap:
        why.append(f"{n} items waiting" + (" (" + ", ".join(f"{k} {x}" for k, x in work.items() if x) + ")" if work else ""))
    return "sleep due: " + "; ".join(why) if why else None
