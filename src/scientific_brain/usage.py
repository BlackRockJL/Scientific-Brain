"""Usage log, renames, the stability of each note (learned from the log) and when a sleep is due."""
from __future__ import annotations

import heapq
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


def now() -> datetime:
    """The moment `stamp` writes: today with the current time to the minute (under SB_TODAY as there)."""
    if os.environ.get("SB_TODAY"):
        return datetime.fromisoformat(stamp(today()))
    return datetime.now().replace(second=0, microsecond=0)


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
RECALL = 0.5     # the first hit of recall is half a review (q); create, show and edit are full ones, a veto learns its q
PRIOR, PRIOR_N = 90.0, 20  # initial stability before the log tells, and its weight in notes
FLOOR, CEIL = 30.0, 365.0  # bounds of the learned initial stability, in days
OLD_H = {"decision": 180, "derivation": 180}  # horizons of sb <= 0.2.1 that seeds.tsv weights refer to; 90 otherwise
STRENGTH = {"create": 1.0, "show": 1.0, "edit": 1.0, "recall": RECALL}  # a veto's strength is learned (`veto_strength`)
SUCCESSOR = "successor"  # usage kind: the note took over from an archived one (`archive --superseded-by`); a full review by any caller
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


def events(v: Vault, ignore_sync: bool = False, now: date | None = None, veto=None) -> dict:
    """Current slug -> {day: strength}: the strongest review per day; only caller=work and sync count, except veto and successor.
    A veto counts with its strength in veto ((slug, day) -> q, `veto_strength`), RECALL without one; veto False leaves
    vetoes out. Sync edits (found by the index) yield to a later or same-day seed of the note; ignore_sync drops them."""
    cur, out = renamer(v), {}
    seeded = {s: d for s, (d, _) in seeds(v, now).items()}
    for i, (d, caller, kind, slug) in enumerate(v.rows("usage.tsv", 4)):
        if kind == "veto" and veto is False or kind not in ("veto", SUCCESSOR) and (kind not in STRENGTH or caller not in ("work", "sync")):
            continue
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        s = cur(slug, i, day)
        if caller == "sync" and (ignore_sync or day <= seeded.get(s, date.min)):
            continue
        days = out.setdefault(s, {})
        days[day] = max(days.get(day, 0.0), (veto or {}).get((s, day), RECALL) if kind == "veto" else STRENGTH.get(kind, 1.0))
    return out


def bet_end(rest, s: str, base: dict, day: date) -> date | None:
    """The day the bet of s's veto on day is lost unless work used s before: the end of the full rest a review on that day
    gives (uses up to then counted), None for a note not in notes/ (the bet stays open)."""
    st = rest(s, {d: q for d, q in base.get(s, {}).items() if d <= day} | {day: 1.0})
    return None if st is None else st[1] + timedelta(days=math.floor(st[0]) + 1)


def veto_spent(v: Vault, slug: str, day: date, today: date) -> bool:
    """Whether slug's veto on day has lost its bet by today (`bet_end`): a further veto is refused only then."""
    rel = v.find(slug, ("notes",))
    if not rel:
        return True
    n, sd, s0 = v.read(rel), seeds(v, today), learned(v, today)
    typ = n.get("type")
    try:
        created = date.fromisoformat(n.get("created"))
    except ValueError:
        created = day
    seed = (sd[slug][0], seed_rest(sd[slug][1], typ)) if slug in sd and sd[slug][0] <= today else None
    end = bet_end(lambda s, days: replay(days, created, s0.get(typ, s0[""]), seed), slug, events(v, now=today, veto=False), day)
    return end is not None and end <= today


def veto_strength(v: Vault, today: date, base: dict, rest) -> dict:
    """(current slug, day) -> strength q of each veto up to today, for `replay`. A veto bets that its note is still needed:
    q is the share of the earlier vetoes, decided before it, after which work used the note before it was a candidate
    again; before the first is decided, a recall hit's (RECALL). A veto is won at the first use by work after it (base:
    `events` without vetoes), lost once the full rest a review on its day would give ran out unused (`bet_end`; rest:
    function (slug, {day: strength}) -> (S, last), None for a note not in notes/). A note vetoed again or archived before
    that leaves the bet open: a veto judged by the short rest its own small q gave would lose before any use could come,
    and q would spiral to 0. So vetoes of notes that work does not need make the next veto worth little, and a sleeper
    whose vetoes hold keeps notes longer."""
    cur, vetoes = renamer(v), {}
    for i, (d, _, kind, slug) in enumerate(v.rows("usage.tsv", 4)):
        if kind == "veto":
            try:
                day = date.fromisoformat(d)
            except ValueError:
                continue
            if day <= today:
                vetoes.setdefault(cur(slug, i, day), set()).add(day)
    out, pending, won, n = {}, [], 0, 0  # pending: heap of (day decided, won) not yet before the veto at hand
    for day, s in sorted((d, s) for s, ds in vetoes.items() for d in ds):
        while pending and pending[0][0] < day:
            won, n = won + heapq.heappop(pending)[1], n + 1
        out[s, day] = won / n if n else RECALL
        end = bet_end(rest, s, base, day)
        use = min((d for d in base.get(s, ()) if day < d <= today), default=None)
        if use is not None and (end is None or use <= end):
            heapq.heappush(pending, (use, 1))
        elif end is not None and end <= today:
            heapq.heappush(pending, (end, 0))
    return out


def replay(days: dict, start: date | None, s0: float, seed: tuple | None = None, veto: dict | None = None) -> tuple:
    """(S, last): stability in days and the day of the last review. The earliest of start, the reviews and the seed
    opens the history with S = s0 (a seed: S = its rest); a later start (events logged before a note's created date,
    an import's history) restarts the clock without growth, so no note is forgotten before it is S days old. Each later review on a new day
    multiplies S by 1 + GAIN * q * (1 - R), R the retrievability at that moment, so a review shortly before forgetting
    counts most and reviews in quick succession add almost nothing (spacing). A later seed restarts the clock and sets
    S to its rest; after real reviews it only raises S.
    A half review must not cost what a later one would gain by the longer rest: the states of the histories that skip
    half reviews since the last full one run along (alt), and each review grows the best of them. So one more use, or a
    stronger one, never lowers S or R. A state is dropped once the current one is at least as good after any review.
    A veto (days in veto, its strength there) acts only with its q: it grows S as a review of strength q does and gives
    the note the share q of that rest from the veto on, so a lost veto (q = 0) changes nothing."""
    items = sorted(days.items())
    veto = veto or {}
    timeline = ([(start, "start", 1.0)] if start else []) + [(d, "review", q) for d, q in items if not (d in veto and q <= 0)]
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
            # a veto gives the note the share q of its rest from now: it is a candidate again after q S days
            S, last, reviewed = new, (day if day not in veto else max(last, day - timedelta(days=round((1 - x) * new)))), True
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
    """(slug, type, created, R, S, last) for every note in notes/: retrievability today, stability, last review. Vetoes
    count with the strength `veto_strength` learns."""
    sd, notes, info = seeds(v, today), [], {}
    s0 = learned(v, today) if s0 is None else s0
    for rel in v.scan("notes"):
        try:
            n = v.read(rel)
            created = date.fromisoformat(n.get("created"))
        except (SbError, ValueError):
            continue
        typ = n.get("type")
        seed = (sd[n.slug][0], seed_rest(sd[n.slug][1], typ)) if n.slug in sd and sd[n.slug][0] <= today else None
        notes.append((n.slug, typ, created, seed))
        info.setdefault(n.slug, (created, s0.get(typ, s0[""]), seed))

    def rest(s, days, veto=None):
        return replay(days, *info[s], veto) if s in info else None
    base = events(v, now=today, veto=False)
    ev = {s: dict(ds) for s, ds in base.items()}
    only: dict = {}  # slug -> veto days without a stronger use, where a veto acts with its q alone
    for (s, d), q in veto_strength(v, today, base, rest).items():
        days = ev.setdefault(s, {})
        if q > days.get(d, 0.0):
            days[d] = only.setdefault(s, {})[d] = q
    out = []
    for s, typ, created, seed in notes:
        days = {d: q for d, q in ev.get(s, {}).items() if d <= today}  # a use dated ahead is a wrong clock
        S, last = replay(days, created, s0.get(typ, s0[""]), seed, only.get(s))
        out.append((s, typ, created, retrievability(S, (today - last).days), S, last))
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


PARTS = ("inbox", "verify", "upkeep")  # parts of a sleep plan, each with its own learned budget; the order a sleep works them and of ties
PART_COL = {"inbox": 11, "verify": 14, "upkeep": 17}  # sleep.tsv: 0-based column of a part's budget, size, left
QUEUE_COL = 20  # sleep.tsv: queues after the sleep (inbox, verify, forget) from here on
SKIPPED = 2  # notes a sleeper may leave open for a reason of their own without the list counting as too long (`got_through`)
HELD_COL = 23  # sleep.tsv: per part, work that waited when the plan was made and found no room in it (0.3.8)
HOT_COL = 26  # sleep.tsv: the notes the plan listed to check again, and of them not verified (0.3.9)
ENDED_COL = 28  # sleep.tsv: the sleeper's word at `sleep done`: "time" (out of time or context), "choice" (stopped or finished), or absent
SLEEP_FIELDS = 29


def digits(*xs) -> bool:
    return all(x.isascii() and x.isdigit() for x in xs)


def total(r: list):
    """(size, left) of a sleep row's plan as a whole (columns 9 and 10) without the notes it listed to check again
    (columns 27 and 28, 0.3.9 on); None when unreadable."""
    if not digits(r[8], r[9]):
        return None
    n, left = int(r[8]), int(r[9])
    if digits(r[HOT_COL], r[HOT_COL + 1]):
        n, left = max(n - int(r[HOT_COL]), 0), max(left - int(r[HOT_COL + 1]), 0)
    return n, left


def part_row(r: list) -> dict:
    """A sleep row's parts: part -> (size, done) of each part it logged (columns 13 to 20), 'hot': the notes to check
    again the plan added beyond the parts (plan size, column 9, less the parts' sizes), which verify counts, as the sleeper
    reads them in one list with the changed notes, done only once verified (column 28; rows before 0.3.9 count them as done),
    'hot_done' of them, 'hot_logged': whether the row names them (`bare` splits only those off); 'held': waiting work the plan had no room for,
    'wait': the inbox lines and notes to check it found waiting (parked ones too), 'after': those the sleep left (columns
    21 and 22), 'ended': the sleeper's word at `sleep done` (column 29): True out of time or context before the plan was
    done, False it stopped with time left or finished, None it did not say (rows before it too). Upkeep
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
    ended = {"time": True, "choice": False}.get(r[ENDED_COL] if len(r) > ENDED_COL else "")
    return p | {"ended": ended, "hot": h, "hot_logged": digits(r[HOT_COL], r[HOT_COL + 1]), "hot_done": h - hot_left, "held": sum(held[:3]), "held_parts": dict(zip(PARTS, held)) if logged else None, "after": after,
                "wait": p["inbox"][0] + p["verify"][0] - h + park + held[0] + held[1] if len(p) == len(PARTS) else None}


def week_parts(v: Vault, day: date | None = None) -> list:
    """`part_row` with 'at', its time, for each sleep row in the WEEK up to the latest sleep (not after now, see
    `sleep_rows`)."""
    rows = sleep_rows(v, day)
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


def got_through(size: int, done: int) -> bool:
    """The sleeper got through a list of notes to check: a tenth left at most, or a note or two (`SKIPPED`) with more done
    than left. A tenth of a short list is less than one note, so by `unfinished` alone one note left open for a reason
    makes a list of eight too long, and the lists shrink although nothing overloads the sleeper."""
    left = size - done
    return not unfinished(size, done) or left <= SKIPPED and left < done


def too_long(size: int, done: int, ended: bool | None) -> bool:
    """A list of notes to check was more than the sleeper gets done: it did not get through, and did not say that it stopped
    with time left (ended False); left mostly undone the list was too long whatever the word."""
    return not got_through(size, done) and (ended is not False or size - done > done)


def check_list(p: dict) -> tuple:
    """(size, done, too long) of the list of notes to check of row p (a `part_row`): new and changed ones and those to check
    again, one list to the sleeper. New ones left open count as before, by `unfinished`."""
    (n, d), (q, h, hd) = p["verify"], bare(p)
    long = unfinished(*q["verify"]) or too_long(h, hd, p.get("ended")) if h else unfinished(n, d)
    return n, d, long


def longest_list(week: list) -> int | None:
    """The longest list of notes to check a sleep of the week got through, where another was too long for it; None while none
    was too long (or nothing was got through): then only the plan bounds the list."""
    lists = [check_list(p) for p in week if "verify" in p]
    return max((n for n, _, long in lists if not long), default=0) or None if any(long for *_, long in lists) else None


def learn_limit(obs, lim=None, floor: int = 1, whole: bool = False):
    """The limit of `learn_state`."""
    return learn_state(obs, lim, floor, whole)[0]


def learn_state(obs, lim=None, floor: int = 1, whole: bool = False, good=None, aim=None, mem=None) -> tuple:
    """The most items a plan offers, learned from (day, size, done, failed, held) of the plans in time order, starting from
    lim (None: no limit). A plan finished at the limit while work waited beyond it (held items) confirms it; after as many
    confirmations in a row as `need` the next plan probes higher: halfway to the smallest size known to fail, else to the
    work that waits beyond the plan (at most the plan again; a row before 0.3.8 names none, a start value: half a plan, which
    every later row overrules). A failed probe goes back to the size last confirmed; `need` is
    then what the probe cost (the confirmed size less what it got done) over what it would have gained (its size above the
    confirmed one), so a probe whose gain is small against a loss as large as a whole sleep waits until the sleeps without
    it would have made that good, yet at most the plans the log shows in a WEEK (at least one): a sleeper that got better is
    probed again within about a week. Without a probe, failed plans on two days in a row (no finished plan between) set the
    limit: one weak sleep sets nothing, nor does a weak day (a sleeper's pace varies by the day), nor a sleeper who does
    nothing of a part. Only a finished plan at the limit raises it, by those probes; one finished without work held raises
    nothing, but a failed probe then falls back no lower than it. whole (the plan total): the limit becomes
    the most a failed plan got done, so the plan is what the sleeper finishes and every part is reached (Z3, Z4). A part:
    halfway between the most done and the smallest failed list, so a sleeper whose output varies with the cost of the
    notes is not cut down to its worst sleeps. Relearning is quicker than learning: while the largest size ever confirmed
    (best) lies above the limit and has not failed itself since, a probe goes halfway to it instead.
    good: a size known to hold before obs (a start above it is a probe); aim: the start, which a probe below it goes halfway
    to as to a remembered size (the failures that set the limit below it fade). mem: what the plans before obs taught about
    probes (`high`, `need`, `run`, `seen`, `bound`: work waited beyond the last plan), read at the start and written at the
    end, so a known failure outlives the week for as long as the limit binds. Returns (limit, confirmed, best): confirmed is
    the size last confirmed when the limit is a probe above it, else the limit."""
    mem = {} if mem is None else mem
    high, strikes, need, run, fresh, seen, best = mem.get("high"), [], mem.get("need", 1), mem.get("run", 0), False, list(mem.get("seen", [])), good
    bound = mem.get("bound", False)  # good: a size known to hold
    for day, n, d, failed, full in obs:
        seen.append(day)
        if n <= 0:
            continue
        bound = bool(full)
        if not unfinished(n, d) and not failed:  # failed: a plan the sleeper said it ran out of time on fails with a tenth left too
            strikes = []
            fresh = fresh and n < lim
            if lim is not None and n >= lim and full:  # full: work waited beyond the plan, so it was the limit that bound it
                if good is not None and n > good:  # a probe held: probe sooner again
                    need = max(need // 2, 1)
                good = lim = max(lim, n)
                best = max(best or 0, n)
                high = None if high is not None and n >= high else high
                run += 1
                if run >= need:  # probe: halfway to the known failure, else back towards the best confirmed, else towards the work that waits
                    to = high if high is not None else best if best is not None and best > lim else aim if aim and aim > lim else lim + min(full, lim)
                    lim, run = max(lim + 1, (lim + to) // 2), 0
            elif lim is not None and n >= lim:  # finished without work held: no probe, yet a failed probe falls back no lower
                good = max(good or 0, n)
                best = max(best or 0, n)
        elif failed:
            best = None if best is not None and n <= best else best  # the remembered size (or less) failed itself
            if lim is not None and good is not None and n > good:  # a probe failed: back to what was confirmed
                week = max(sum((day - x).days < WEEK for x in seen), 1)  # the plans of the week up to this one
                loss, gain = max(good - d, 0), n - good
                high, lim, run, strikes = min(n, high or n), max(good, d), 0, []
                need = min(max(-(-loss // gain), 1), week)  # confirmations until the sleeps a probe would have gained make up its loss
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
    mem.update(high=high, need=need, run=run, seen=seen, bound=bound)
    return lim, (good if lim is not None and good is not None and good < lim else lim), best


def observations(rows: list) -> tuple:
    """(total, parts) from (day, `part_row`, size, done) in time order: (day, size, done, failed, held) of the whole plan
    and of each part, for `learn_limit`; held: the items that waited beyond the plan (rows before 0.3.8 log none: half a
    plan is assumed). The notes to check again (`bare`) are a part of their own, 'recheck', worked last, and out of the total:
    their rest teaches only their reach, once the sleeper went into the list, not the total, the threshold or the new notes'
    limit; a note or two left open, or a smaller half left by choice, teaches nothing (`too_long`). Unless the sleeper gave up on the list the rechecks made long (`spared`): then verify, which the sleeper reads
    with them in one list, learns the list's length. A sleep works the parts in the order of PARTS (inbox, verify, upkeep).
    A part left unfinished was passed over when a later part with work got something done: the sleeper went past the list,
    so it fails when it is left mostly undone (more left than done, something done of it). When no later part with work got
    anything done, time ran out: that teaches the total, not the part; so does the last part with work left unfinished. A
    part with work that got nothing while the parts before it are finished: the sleeper stopped there (`stopped_parts`);
    time ran out before it, which teaches the total as any failed plan does (Z3: every part is reached), unless the sleeper
    got less done than in a sleep before (a choice, no lesson). The sleeper's own word ('ended' of the row) settles what sb
    would guess: out of time (True) makes every stopped part a lesson, and a total left undone at all fails (no tolerance of
    a tenth: its word says the reason); stopped with time left or finished (False) leaves no part to a guess: a stopped
    part is no lesson, the part left unfinished with nothing later done and the last part left unfinished teach neither part
    nor total, and the total fails only through a part passed over; without the word (None) the rules above hold. A word out
    of time with less done than the last sleep that said so counts as a choice (`believed`). Only in a row with one part
    the order cannot tell: the part is passed over. The total fails when it is left unfinished and time ran out in inbox or verify or one of them is mostly
    undone, or time ran out before a part (upkeep too): upkeep left over once reached is no overload, since it takes what
    the other work leaves and does not hurry, but a plan whose upkeep is never reached is too long, so forgetting is never
    left out for good. A sleeper who leaves a share of one part (a lazy verifier) is no overload either. A row without all three parts (sb <= 0.3.6, or a part's
    fields broken) gives its total from columns 9 and 10, a failure when left unfinished."""
    tot, parts, most, pace = [], {k: [] for k in PARTS + ("recheck",)}, 0, 0
    for day, p, n, d in rows:
        ended, most = believed(p.get("ended"), d, most)  # its pace counts the rechecks too
        shown, before = d, pace
        pace = max(pace, d)
        p, h, hd = bare(p)
        n, d = n - h, d - hd
        work = [k for k in PARTS if p.get(k, (0, 0))[0] > 0]
        bad = [k for k in work if unfinished(*p[k])]
        worst = [k for k in bad if p[k][0] - p[k][1] > p[k][1] > 0]
        stopped = stopped_parts(p, ended if ended is not None or shown >= before else False)  # see `stopped_parts`
        ran_out = set()
        spared = "verify" in bad and h > 1 and ended is not True and p["verify"][1] > 0  # see `spared`
        worst = [k for k in worst if not (spared and k == "verify")]
        for k in bad:
            later = work[work.index(k) + 1:]
            if spared and k == "verify":
                continue
            if ended is False:  # it stopped with time left: no guess that time ran out
                break
            if k in stopped:
                if stopped[k]:  # time ran out before it (its word, or no word: a failed plan like any other)
                    ran_out.add(k)
            elif later and not any(p[j][1] > 0 for j in later) or not later and len(work) > 1:
                ran_out.add(k)
        held = p.get("held_parts")
        for k in work:
            if k not in ran_out:
                size, done = (p[k][0] + h, p[k][1] + hd) if spared and k == "verify" else p[k]  # the list the sleeper gave up on
                parts[k].append((day, size, done, k in worst or spared and k == "verify" and size - done > done > 0,
                                 max(size // 2, 1) if held is None else held[k]))  # held: work waiting beyond the plan (rows before 0.3.8: half a plan)
        if h and not spared:  # the notes to check again are a part of their own, worked last: their rest teaches their own reach
            parts["recheck"].append((day, h, h if got_through(h, hd) else hd,
                                     too_long(h, hd, ended) and (hd > 0 or p["verify"][1] > 0), max(h // 2, 1)))
        whole = all(k in p for k in PARTS)
        if n > 0:
            new = ran_out | set(worst)  # cleanup left over is no overload once the sleeper reached it (F4)
            if "upkeep" in new and p["upkeep"][1] > 0:
                new.discard("upkeep")
            short = bool(ended) and d < n  # its word that time ran short: the plan was too long, however little is left undone
            tot.append((day, n, d, d > 0 and (unfinished(n, d) or short) and (bool(new) or not whole),
                        max(n // 2, 1) if held is None else sum(held.values())))
    return tot, parts


def bare(p: dict) -> tuple:
    """(p without the notes to check again, how many it listed, how many of them were verified): `part_row` counts them in
    verify, where the sleeper reads them in one list, but they are worked last, after the cleanup, and are no overload of
    the new work, the total or the threshold. A row before 0.3.9 does not name them: its plan counts as it did."""
    h = p.get("hot", 0) if p.get("hot_logged", True) and all(k in p for k in PARTS) else 0
    if not h:
        return p, 0, 0
    hd = p.get("hot_done", h)
    return p | {"verify": (max(p["verify"][0] - h, 0), max(p["verify"][1] - hd, 0))}, h, hd


def spared(p: dict, ended: bool | None) -> bool:
    """The new notes to check were left unfinished, some of them done, in a plan that also listed rechecks (more than the one
    every plan may offer), and the sleeper did not say time ran out: the list was too long for it because of the rechecks, which are
    optional and come last. The verify list (new notes and rechecks, one list to the sleeper) learns its length from it, so the
    rechecks fill only what the limit leaves; the total, the threshold and the pace a sleep gets done (`managed`) do not."""
    q, h, _ = bare(p)
    return h > 1 and ended is not True and q["verify"][1] > 0 and unfinished(*q["verify"])


def believed(ended: bool | None, done: int, most: int) -> tuple:
    """(the sleeper's word, most) for a sleep that got `done` items done, where most is the most a sleep got done whose word
    out of time was believed. A sleeper out of time works at its pace, so a word out of time with less done than before
    shows it had time for more: it stopped by choice, and counts as that word (False). So a sleeper who always says out of
    time cannot make the plan shrink step by step to what it does of one part."""
    if ended and done < most:
        return False, most
    return ended, max(most, done) if ended else most


def stopped_parts(p: dict, ended: bool | None = None) -> dict:
    """Part -> whether time ran out before it, for the parts of row p (a `part_row`) that had work and got nothing done
    while every part before them in the order PARTS was finished and no part after them got anything: the sleeper stopped
    there. Out of time (True) or without its word (None) time ran out before it: a failed plan like any other, so one weak
    sleep sets nothing and failed plans on two days in a row set the limit (`learn_state`); stopped with time left (False)
    it is no lesson. `observations` and `latest_done` give a sleep without its word that got less done than an earlier one
    as False: a sleeper who did more before had time, and a part it skips by choice is no reason to shrink the plan."""
    out, before_done = {}, True
    for i, k in enumerate(PARTS):
        size, done = p.get(k, (0, 0))
        if size <= 0:
            continue
        later = any(p.get(j, (0, 0))[0] > 0 and p[j][1] > 0 for j in PARTS[i + 1:])  # the sleeper went past it
        if done == 0 and before_done and not later:
            out[k] = ended is not False
        before_done = before_done and not unfinished(size, done)
    return out


def plan_obs(v: Vault, week: list | None = None, log: list | None = None) -> tuple:
    """`observations` of the whole log, or of log ((time, row) as `sleep_rows` gives them), or of the given `week_parts`:
    the parts' sums, else the total columns."""
    rows = []
    log = sleep_rows(v) if log is None else log
    for at, p, r in ([(at, part_row(r), r) for at, r in log] if week is None else [(p["at"], p, None) for p in week]):
        if all(k in p for k in PARTS):
            rows.append((at.date(), p, sum(p[k][0] for k in PARTS), sum(p[k][1] for k in PARTS)))
        elif r is not None and digits(r[8], r[9]):
            rows.append((at.date(), p, int(r[8]), int(r[8]) - min(int(r[9]), int(r[8]))))
        else:
            rows.append((at.date(), p, 0, 0))
    return observations(rows)


def budgets(v: Vault, week: list | None = None) -> tuple:
    """(limits, C): part -> the most items a plan offers that part, learned by `learn_limit` from the part's own columns of
    sleep.tsv (size, left) over the whole log, oldest first; C = `plan_size`, the plan total."""
    out = {}
    for k, obs in plan_obs(v, week)[1].items():
        if (lim := learn_limit(obs)) is not None:
            out[k] = min(lim, B_MAX)
    return out, plan_size(v)


def plan_sizes(v: Vault, day: date | None = None) -> tuple:
    """(plan size, confirmed size). Learned by `learn_state` from the plans' totals of the WEEK up to the latest sleep (not
    after now), starting at the largest size ever confirmed that has not failed since, or B0 while none is (B0 above a
    confirmed size is a probe: if it fails, the plan goes back to that size at once). A failure the log before the week knew
    and that work still waited beyond the plans at lasts: the week starts at the confirmed size, so a sleeper below B0 does not
    lose a plan to B0 again every week, and what probes learned (`mem`) carries over. Failures that set the limit fade with
    the week, successes stay, so a weak phase or a flood leaves no ratchet: a limit failures set lapses once the week shows
    none, and in a quiet vault, where no plan is bound by its limit, nothing carries over, the start is B0 again. It grows only
    by plans finished at it and falls only on evidence of overload, so a backlog a sleep cannot work off does not make the plan
    larger, and a sleeper who gives up on long plans keeps a shorter one while it does (Z4). The best sleep of the week is no
    floor; a weak sleep alone shrinks nothing (`learn_limit` waits for failures on two days). The threshold of a due sleep is
    this size (`due_size`). confirmed: the size last confirmed while the plan size is a probe above it."""
    rows = sleep_rows(v, day)
    best = learn_state(plan_obs(v, log=rows)[0], B0, B_MIN, whole=True)[2]
    week = [(at, r) for at, r in rows if rows[-1][0] - at <= timedelta(days=WEEK)] if rows else []
    pre: dict = {}
    learn_state(plan_obs(v, log=rows[:len(rows) - len(week)])[0], B0, B_MIN, whole=True, mem=pre)  # the log before the week
    carry = pre if pre.get("bound") else {}
    start = best if best and carry.get("high") is not None else max(best or 0, B0)  # a known failure above best: no probe at B0
    lim, conf, _ = learn_state(plan_obs(v, log=week)[0], start, B_MIN, whole=True, good=best if best and best < start else None,
                               aim=start, mem=dict(carry))
    top = max(B_MAX, B0)
    return min(lim, top), min(conf, top)


def plan_size(v: Vault, day: date | None = None) -> int:
    """Items a plan offers in all (`plan_sizes`)."""
    return plan_sizes(v, day)[0]


def finished(week: list, part: str | None = None, hot: bool = True) -> int:
    """The largest plan of part (default: of all parts, without the notes to check again unless hot) a sleep of the week
    finished (at most a tenth left); 0 if none."""
    best = 0
    for p in week:
        if part and part in p or not part and all(k in p for k in PARTS):
            h, hd = (0, 0) if part or hot else (p["hot"], p.get("hot_done", p["hot"]))
            n, d = p[part] if part else (sum(p[k][0] for k in PARTS) - h, sum(p[k][1] for k in PARTS) - hd)
            best = max(best, n) if n > 0 and not unfinished(n, d) else best
    return best


def managed(week: list, f: int) -> int:
    """A full plan of work, as `sleep_due` waits for it: f (`due_size`), or what sleeps of the week showed a
    sleep gets done if less: the largest work finished by a plan that held work back, else the most work a plan left
    unfinished got done. A small plan finished says nothing: there was no more to do."""
    work = [(sum(p[k][0] for k in PARTS) - p["hot"], sum(p[k][1] for k in PARTS) - p.get("hot_done", p["hot"]), p["held"], spared(p, p.get("ended")))
            for p in week if all(k in p for k in PARTS)]
    got = max((n for n, d, h, _ in work if h and n > 0 and not unfinished(n, d)), default=0)
    got = got or max((d for n, d, _, sp in work if n > 0 and unfinished(n, d) and not sp), default=0)
    return min(f, got) if got > 0 else f


def confirmed_size(v: Vault, day: date | None = None) -> int:
    """The plan size the sleeper has confirmed (`plan_sizes`). The parts share it as they share the plan; the span of a
    probe above it goes to verify first, then upkeep, then the inbox (`sleep.plan`), so a failed probe shows where it
    hurts (verify left: time ran out) and never takes the inbox's place."""
    return plan_sizes(v, day)[1]


def due_size(v: Vault, day: date | None = None) -> int:
    """The full plan of work that makes a sleep due: the plan size (`plan_sizes`), one learned size. It starts each week
    at the size the sleeper confirmed, B0 only before there is one, and what a sleeper has proven stays while the limit binds."""
    return plan_size(v, day)


def sleep_rows(v: Vault, day: date | None = None, ahead: timedelta = timedelta(0)) -> list:
    """(time, row) of the sleep rows with a readable time up to now (the sb clock on day, default today) and ahead, oldest
    first; times with a zone in local time. A row after now is a wrong clock: it moves no weekly value (plan size, inflow,
    the parts' limits) while the clock is behind it, and the rows before it keep counting."""
    now, out = datetime.fromisoformat(stamp(day or today())) + ahead, []
    for r in v.rows("sleep.tsv", SLEEP_FIELDS):
        try:
            at = datetime.fromisoformat(r[0])
        except ValueError:
            continue
        at = at.astimezone().replace(tzinfo=None) if at.tzinfo else at
        if at <= now:
            out.append((at, r))
    return sorted(out, key=lambda x: x[0])


def done_rows(v: Vault) -> list:
    """(time, items a sleep managed) of the sleep rows up to now: the size of a plan it finished (at most a tenth left,
    columns 9 and 10), else what it did; rows without a plan are left out."""
    return [(at, n if 10 * min(left, n) <= n else n - min(left, n)) for at, r in sleep_rows(v) if (t := total(r)) for n, left in [t]]


def demonstrated(v: Vault) -> int:
    """The most a sleep managed within WEEK days up to the latest sleep (not after now); 0 without such a row. What a
    sleeper has shown, no floor of the plan (`plan_size`)."""
    rows = done_rows(v)
    if not rows:
        return 0
    last = rows[-1][0]
    return max(done for at, done in rows if (last - at).days <= WEEK)


def proven_size(v: Vault) -> int:
    """The most a sleep ever managed (the whole log up to now, `done_rows`); 0 without one. What the sleeper has shown it can
    clear, whatever a weak week made of the plan size: the pace an import fades at (`sleep.spread`) is set by it."""
    return max((done for _, done in done_rows(v)), default=0)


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
    """Part -> items the latest sleep got done of it (the notes to check again left out of verify), for `plan_parts`; none
    after a sleep that stopped before a part, or said out of time (`stopped_parts`): what the parts worked first
    got done then says the plan was too long, not what they need, and as floors it would starve the parts worked last."""
    if not week:
        return {}
    lesson, most, pace = False, 0, 0
    for p in week:
        done = sum(p[k][1] for k in PARTS if k in p)
        ended, most = believed(p.get("ended"), done, most)
        lesson = all(k in p for k in PARTS) and any(stopped_parts(bare(p)[0], ended if ended is not None or done >= pace else False).values())
        pace = max(pace, done)
    if lesson:
        return {}
    p = week[-1]
    return {k: p[k][1] - (p.get("hot_done", 0) if k == "verify" else 0) for k in PARTS if k in p}


def parts_text(v: Vault) -> str:
    """'verify at most 20' (the parts with a limit), or 'no part limited', for stats, review and rules."""
    limits, _ = budgets(v)
    return ", ".join(f"{k} at most {limits[k]}" for k in PARTS + ("recheck",) if k in limits) or "no part limited"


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
    """The 'sleep due' line, or None: never slept (with notes), last sleep over WEEK days ago with anything waiting (forget
    candidates too), or enough work waiting at least GAP_HOURS after the last sleep and with fewer than DAY_MAX sleeps today. Enough is a full plan (`managed` of
    `due_size`), less in proportion to the time since the last sleep, down to one item after half the time a full plan
    takes to come in (`inflow`), at most WEEK days: no rest waits longer than an item of a full plan waits on average, and
    none waits a week for a plan to fill. Forget candidates are no such work (work: queues by part, `sleep.backlog`): they
    are named, and forgotten in the sleeps that come anyway, so a wave of fading notes brings no extra sleeps."""
    at, why = last_sleep_at(v, today), []
    last = at.date() if at else None
    now = datetime.fromisoformat(stamp(today))
    since = now - at if at else None
    gap = (since is None or since >= timedelta(hours=GAP_HOURS)) and sum(
        t.date() == now.date() for t, _ in sleep_rows(v, today, timedelta(hours=GAP_HOURS))) < DAY_MAX
    n = sum(x for k, x in work.items() if k != "forget") if work else n_inbox
    week = week_parts(v, today)
    full, rate = managed(week, due_size(v, today)), inflow(week)
    span = timedelta(days=min(WEEK, full / rate / 2) if rate else WEEK)
    full *= max(0.0, 1 - since / span) if since else 1.0
    if last is None and n_notes:
        why.append("never slept")
    elif last and (today - last).days > WEEK and (n or work and work.get("forget")):  # the week's sleep too only when something waits (Z5)
        why.append(f"{(today - last).days} days since the last sleep")
    elif n and n >= full and gap:
        why.append(f"{n} items waiting" + (" (" + ", ".join(f"{k} {x}" for k, x in work.items() if x and k != "forget") + ")"
                                            if work else "") + (f"; {work['forget']} forget candidates" if work and work.get("forget") else ""))
    return "sleep due: " + "; ".join(why) if why else None
