"""Command line interface of `sb`."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from . import __version__, inbox, now, usage  # sleep, update, review and statistics are imported where used: the prompt hook needs none
from .index import Index, fts5_available, match_query
from .links import WHYS, archive_mark, archive_note, backlinks, rename, restore
from .schema import TYPES, check, misplaced, project_error, skeleton
from .vault import DEFAULTS, LIFECYCLE, LIMITS, LOCATIONS, SLUG, SbError, find_vault, write_new

SB_TOML = """# Scientific Brain vault configuration. Paths are relative to this file.
# projects = ["solver", "_general"]          # allowed projects; empty means any
# folder_map = { "code/solver" = "solver" }  # working folder -> project (used by capture); relative to this
#                                            # file or absolute; the longest folder containing the cwd wins
# source_roots = ["../project"]              # where `sources:` paths are resolved
# bibtex = ["refs.bib"]                      # BibTeX files for `ref:` of source notes
# [index]
# skip_sections = []                         # headings whose sections stay out of the full-text search
# [update]
# auto = true                                # each sleep updates the CLI and the plugin to the latest release tag (false or SB_NO_UPDATE=1 stops it)
# Every vault chooses what a note may hold itself: words of the title and the body, links:
[limits]
title_words = 16
body_words = 600
links = 8
# Nothing else is set here: how long notes rest and how much a sleep takes are learned from the vault's own logs.
"""


DAY = re.compile(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?")  # date.fromisoformat alone also takes 20261108 and 2026-W45-1


def _sync(v, idx, full=False):
    """Refresh the index; notes found changed on disk count as edited (usage log, caller sync)."""
    for slug in idx.refresh(full):
        usage.log(v, "edit", slug, caller="sync")
    return idx


def _vault_index(full=False):
    v = find_vault()
    return v, _sync(v, Index(v), full)


def cmd_init(a):
    root = Path(a.path).resolve()
    if (root / "sb.toml").exists():
        raise SbError(f"{root} is already a vault")
    if not fts5_available():
        raise SbError("this Python's SQLite lacks FTS5 or the trigram tokenizer (SQLite >= 3.34 is required)")
    try:
        for d in ("notes", "archive", ".sb"):
            (root / d).mkdir(parents=True, exist_ok=True)
        (root / "sb.toml").write_text(SB_TOML, encoding="utf-8")
        if not (root / ".gitignore").exists():
            (root / ".gitignore").write_text(".sb/index.sqlite*\n.sb/sleeping\n.sb/lock\n", encoding="utf-8")
    except OSError as e:
        raise SbError(f"cannot create a vault at {root}: {e.strerror or e}")
    print(f"initialised vault at {root}")


def _sleep_note(v):
    """While a sleep runs, recall and show still count as use: the sleeper reads the note files instead."""
    from . import sleep
    if sleep.running(v, usage.today()):
        print("sb: a sleep is running; this call counts as use (the sleeper reads note files)", file=sys.stderr)


def cmd_recall(a):
    from . import sleep
    v, idx = _vault_index()
    terms = [w for t in a.terms for w in t.split()]
    if match_query(terms)[0] is None:
        raise SbError("no usable search terms")
    _sleep_note(v)
    locs = ("inbox", "expired") if a.inbox else LOCATIONS if a.archive else ("notes",)
    rows, ignored = idx.search(terms, locs, a.project, a.n)
    if ignored:
        print("ignored (not searchable): " + ", ".join(ignored))
    if not rows:
        print("no match")
    for i, (slug, proj, typ, loc, title, gist, cue) in enumerate(rows):
        if loc in ("inbox", "expired"):  # title holds the capture date, cue the source
            print(f"{slug}  [inbox{' expired' * (loc == 'expired')}, {proj}, {title}]\n  {gist}" + (f"\n  source: {cue}" if cue else ""))
            continue
        arch = v.read(v.find(slug)) if loc == "archive" else None
        print(("WRONG: " if arch and arch.get("archived_why") == "wrong" else "") + f"{slug}  [{typ}, {proj}]"
              + (f" ({archive_mark(arch)})" if arch else ""))
        print(f"  {title}\n  {gist}\n  cue: {cue}")
        if loc == "notes" and i == 0:  # only the first hit of a query counts as used
            usage.log(v, "recall", slug)
    if not a.archive and not a.inbox and (n := idx.count(terms, ("archive",), a.project)):
        print(f"+{n} archived matches (use --archive)")
    if not a.inbox and (n := idx.count(terms, ("inbox", "expired"), a.project)):
        print(f"+{n} inbox matches (use --inbox)")
    if (due := sleep.due(v, idx.n_notes(), usage.today())):  # silent while a sleep runs
        print(due)


def cmd_show(a):
    v, idx = _vault_index()
    rel = v.find(a.slug)
    if not rel:
        raise SbError(f"no note '{a.slug}'")
    n = v.read(rel)
    usage.log(v, "show", n.slug)
    _sleep_note(v)
    tag = ""
    if n.location == "archive":
        tag = f" ({archive_mark(n)})"
    print(f"== {n.slug}{tag} ==\n{n.raw.rstrip()}\n--")
    if (ref := n.get("ref")):
        e = v.bib().get(ref)
        print("reference: " + (f"{e.get('title', '?')} | {e.get('author', '?')} | {e.get('year', '?')}" if e
                               else f"{ref} (no BibTeX entry)"))
    bl = backlinks(v, idx, a.slug)
    print("backlinks: " + ("; ".join(f"{s} ({t})" for s, t in bl) if bl else "none"))


def cmd_map(a):
    v, idx = _vault_index()
    rows, proj, typ = idx.listing(a.project), None, None
    for p, t, slug, title in rows:
        if p != proj:
            print(f"[{p}]")
            proj, typ = p, None
        if t != typ:
            print(f"  {t}")
            typ = t
        print(f"    {slug} - {title}")
    if not rows:
        print("(no notes)")


def cmd_new(a):
    v = find_vault()
    if a.type not in TYPES:
        raise SbError(f"unknown type '{a.type}' (one of {', '.join(TYPES)})")
    if not SLUG.match(a.slug):
        raise SbError(f"'{a.slug}' is not a valid slug (lower-case letters, digits, hyphens)")
    if (old := v.find(a.slug)):
        raise SbError(f"slug '{a.slug}' already exists at {old}")
    if (m := project_error(v, a.project)):
        raise SbError(m)
    if a.project in ("", ".", "..") or a.project.startswith(".") or "/" in a.project or "\\" in a.project:
        raise SbError(f"project '{a.project}' must be one visible folder name (no '/', no leading '.')")
    if not a.why.strip():
        raise SbError("--why must state the rank of the note")
    idx = _sync(v, Index(v))
    day = usage.today()
    if usage.creates_today(v, day) >= v.cfg["lifecycle"]["new_per_day"]:
        print(f"warning: {usage.creates_today(v, day)} notes were created today already; capture instead unless this has rank")
    rows, _ = idx.search(a.slug.split("-") + a.why.split(), LOCATIONS, None, 5)
    print("similar notes (extend one instead if it fits):" if rows else "no similar notes")
    for slug, proj, typ, loc, title, *_ in rows:
        print(f"  {slug}  [{typ}, {proj}]{' (archived)' if loc == 'archive' else ''} {title}")
    if rows and not a.anyway:  # the agent reads the similar notes before anything is written
        raise SbError("not written: similar notes exist. Extend one of them, or run the same command again with --anyway "
                      "if this note has rank of its own")
    path = v.root / "notes" / a.project / f"{a.slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        write_new(path, skeleton(a.type, a.project, a.why, day.isoformat()))  # whole or not at all, never over another note
    except FileExistsError:  # created by a parallel session since the check above
        raise SbError(f"slug '{a.slug}' already exists at {path.relative_to(v.root).as_posix()}")
    usage.log(v, "create", a.slug, day, tag=False)  # work until a sleep claims it (sleep.claimed)
    print(f"created {path.relative_to(v.root).as_posix()} - fill every TODO, then run: sb check")


def cmd_check(a):
    v, idx = _vault_index(a.rebuild)
    only = idx.unchecked() | set(misplaced(v)) if a.changed else None
    issues, n = check(v, only)
    for i in issues:
        print(i)
    bad = {i.where.rsplit(":", 1)[0] for i in issues if i.level == "error"}
    idx.mark_checked((only if only is not None else set(v.scan("notes"))) - bad)
    errs = sum(i.level == "error" for i in issues)
    print(f"checked {n} notes: {errs} errors, {len(issues) - errs} warnings")
    retired(v)
    return 1 if errs else 0


def cmd_rename(a):
    v, idx = _vault_index()
    with v.locked():  # no parallel session logs under the old name between the rename and its log row
        paths = rename(v, a.old, a.new)
        usage.log_rename(v, a.old, a.new)
    idx.update(paths)
    print(f"renamed {a.old} -> {a.new}; links rewritten in {len(paths) - 2} other notes")


def cmd_capture(a):
    v = find_vault()
    if a.until is not None and not a.now:
        raise SbError("--until needs --now")
    if a.until is not None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.until.strip()) and a.text and re.fullmatch(r"\d{1,2}:\d{2}", a.text[-1]):
        raise SbError(f"--until {a.until} is a bare date and the text ends in {a.text[-1]}: quote the time with the date, "
                      '--until "YYYY-MM-DD HH:MM", or write YYYY-MM-DDTHH:MM')
    project = a.project or inbox.project_for_cwd(v)  # a folder_map project is held to `projects` like -p
    if project != "_unsorted" and (m := project_error(v, project)):
        raise SbError(m if a.project else f"{m}; it comes from sb.toml folder_map, fix it there or give -p")
    if a.now:
        id, until = now.capture(v, " ".join(a.text), project, a.source, usage.today(), a.until)
        print(f"{id}\npresent until {now.fmt(until)}")
        return
    print(inbox.capture(v, " ".join(a.text), project, a.source, usage.today()))


def cmd_now(a):
    v = find_vault()
    if a.id is None:
        if a.until is not None or a.end:
            raise SbError("--until and --end need the id of an inbox line")
        rows = now.present(v)
        for until, (id, _, proj, src, text) in rows:
            print(f"{id}  until {now.fmt(until)}  {proj}  {text}" + (f"  ({src})" if src else ""))
        if not rows:
            print("(nothing present)")
    elif a.until is not None and a.end:
        raise SbError("--until and --end exclude each other")
    elif a.until is not None:
        print(f"{a.id}: present until {now.fmt(now.extend(v, a.id, a.until))}")
    elif a.end:
        now.end(v, a.id)
        print(f"{a.id}: no longer present")
    else:
        raise SbError("give --until WHEN or --end")


def cmd_inbox(a):
    v, day = find_vault(), usage.today()
    if a.sub == "resolve":
        if a.note is not None and not a.note.strip():
            raise SbError("--note needs the slug of an existing note")
        outcome = f"note:{a.note}" if a.note is not None else "dropped" if a.drop else "wait"
        from . import sleep
        if sleep.running(v, day) and a.id in (pres := now.present_ids(v)):  # a plan never holds a present line
            raise SbError(f"inbox line {a.id} is present until {now.fmt(pres[a.id])}; it belongs to no sleep")
        inbox.resolve(v, a.id, outcome, day, a.anyway)  # a booking other than wait closes the line, which ends its presence
        print(f"{a.id}: {outcome}")
        return
    if a.expired:
        rows = [r for r in inbox.expired(v) if not a.project or r[2] == a.project]
        for id, _, proj, src, text in rows:
            print(f"{id}  expired {inbox.done(v)[id][0]}  {proj}  {text}" + (f"  ({src})" if src else ""))
        if not rows:
            print("(no expired inbox lines)")
        return
    rows = [(r, inbox.age(r, day)) for r in inbox.open_lines(v) if not a.project or r[2] == a.project]
    rows = [x for x in rows if not a.due or x[1] > v.cfg["lifecycle"]["inbox_wait_days"]]
    pres = now.present_ids(v)
    for (id, _, proj, src, text), n in rows:
        print(f"{id}  {n}d  {proj}  {text}" + (f"  ({src})" if src else "") + (f"  [present until {now.fmt(pres[id])}]" if id in pres else ""))
    if not rows:
        print("(no open inbox lines)")


def cmd_archive(a):
    from . import sleep
    v, idx = _vault_index()
    if a.why == "faded" and (old := sleep.succeeds_now(v, a.slug)):
        raise SbError(f"{a.slug} became the successor of {old} in this sleep, so it is needed; keep it")
    dst, inc, fixed = archive_note(v, a.slug, a.why, a.reason, a.superseded_by, a.fix_links, usage.today(), idx)
    usage.log(v, "archive", a.slug)
    for s in dict.fromkeys(a.superseded_by):  # it answers for the archived note now: a full rest before it can fade
        usage.log(v, usage.SUCCESSOR, s)
    print(f"archived {a.slug} ({a.why}) -> {dst}")
    print(f"incoming links from: {', '.join(inc)}" if inc else "no incoming links")
    if inc:
        print(f"links repaired in {len(fixed)} notes" if a.fix_links else "sb check warns about them; --fix-links repairs them")


def cmd_restore(a):
    from . import sleep
    v, idx = _vault_index()
    try:
        src = v.find(a.slug, ("archive",))
        wrong = bool(src) and v.read(src).get("archived_why") == "wrong"
    except SbError:
        wrong = False
    paths = restore(v, a.slug, a.force)
    idx.update(paths)
    usage.log(v, "show", a.slug)  # taking a note back is a full review: it must not be a forget candidate at once
    if wrong:
        sleep.unverify(v, a.slug)  # a note archived as wrong is checked again, even unchanged
    print(f"restored {a.slug} -> {paths[0]}")


def retired(v):
    """Point out sb.toml settings of older versions that are no longer read."""
    if v.ignored:
        print(f"note: sb.toml sets {'; '.join(v.ignored)}; these are no longer read (sb fixes them or learns them from the logs) "
              "and can be removed")


def cmd_stats(a):
    from statistics import median

    from . import sleep
    v, idx = _vault_index()
    v.ignore_lock()
    day = usage.today()
    rows, op = idx.counts(), inbox.open_lines(v)
    where = Counter(r[0] for r in rows)
    print(f"notes: {where['notes']}, archive: {where['archive']}")
    for name, i in (("type", 2), ("project", 1)):
        print(f"by {name}: " + ", ".join(f"{k} {n}" for k, n in sorted(Counter(r[i] for r in rows if r[0] == "notes").items())))
    ages = [inbox.age(r, day) for r in op]
    print(f"inbox: {len(op)} open" + (f", oldest {max(ages)} days" if ages else ""))
    if (n := len(now.present_ids(v))):
        print(f"present: {n} (sb now)")
    p, t = inbox.promotion(v)
    print("promotion rate: " + (f"{p / t:.0%} ({p} of {t} settled)" if t else "n/a") + (f", {x} expired" if (x := len(inbox.expired(v))) else ""))
    s0 = usage.learned(v, day)
    sc = usage.scores(v, day, s0)
    st = [x[4] for x in sc]
    print("stability (days a note rests unused): " + (f"min {min(st):.0f}, median {median(st):.0f}, max {max(st):.0f}" if st else "n/a"))
    print(f"learned: a new note rests {s0[''] :.0f} days (" + ", ".join(f"{t} {x:.0f}" for t, x in sorted(s0.items()) if t)
          + f"), a sleep takes {usage.plan_size(v)} items ({usage.parts_text(v)})")
    print(f"forget candidates: {len(usage.forget_candidates(v, day, sc))}")
    print(f"new notes in the last 7 days: {sum(0 <= (day - x[2]).days < 7 for x in sc)}")
    work = sleep.backlog(v, day)
    due_at = usage.due_size(v, day)  # inbox lines and notes to check; forget candidates make no sleep due
    print(f"waiting for a sleep: {sum(work.values())} (" + ", ".join(f"{k} {x}" for k, x in work.items())
          + f"), a sleep is due at {due_at}")
    if (old := sleep.old_state(v, day, sc))["faded"] + old["never"]:  # no part of the work above: it fills the room a plan has left
        print(f"old checks: {old['faded'] + old['never']} notes to check again ({old['faded']} checked too long ago, {old['never']} never "
              f"checked), {old['done']} settled in the last {usage.WEEK} days, {old['coming']} more in the next {usage.WEEK}")
    last = usage.last_sleep(v)
    print("last sleep: " + (f"{last} ({(day - last).days} days ago)" if last else "never"))
    if sleep.stale(v, day):
        print(f"warning: the sleep marker from {sleep.started(v)} was left behind (no sleep takes that long); 'sb sleep begin' replaces it")
    if sleep.running(v, day):
        print(f"a sleep has been running since {sleep.started(v)}")
    elif (due := sleep.due(v, where["notes"], day, work)):
        print(due)
    retired(v)


def cmd_sleep(a):
    from . import sleep, update
    day = usage.today()
    if a.sub == "begin":
        v = find_vault()
        print(sleep.begin(v, day, a.force))
        for line in update.update(v):
            print(line)
        return
    if a.sub == "baseline":
        v, _ = _vault_index()  # edits the sync finds belong before the seed, not after it
        n, seeded = sleep.baseline(v, day, a.seed)
        print(f"baseline: all notes count as checked in their current form ({n} were unchecked); verified is unchanged")
        if a.seed is not None:
            print(f"seeded {seeded} notes without use; they fade one by one within {a.seed} days")
        elif seeded:
            print(f"{seeded} notes without use would fade at once; they fade one by one, as many a week as a sleep takes")
        return
    v, idx = _vault_index()
    if a.sub == "plan":
        text = sleep.plan(v, idx, day)
        if a.out:
            Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.out).write_text(text, encoding="utf-8")
            print(f"wrote {a.out}")
        else:
            print(text, end="")
    elif a.sub == "veto":
        sleep.veto(v, a.slug, a.reason, day)
        print(f"veto for {a.slug} logged")
    elif a.sub == "unrelated":
        sleep.unrelated(v, a.a, a.b, a.reason, day)
        print(f"pair {a.a} ~ {a.b} logged as unrelated; it returns after the cooldown")
    elif a.sub == "unverifiable":
        sleep.unverifiable(v, a.slug, a.reason, day)
        print(f"{a.slug} parked as unverifiable; it returns when changed or after its rest")
    elif a.sub == "verified":
        if sleep.started(v) is None:
            raise SbError("sleep verified works only during a sleep (sb sleep begin)")
        idx.update(sleep.mark_verified(v, a.slugs, day, a.via, a.quote))
        print("verified: " + ", ".join(a.slugs))
    else:
        print("\n".join(sleep.finish(v, a.summary, day, a.out_of_time)))


def cmd_hook(a):
    """Claude Code hooks: silent unless no vault is found, a sleep is due or an edited note fails `check`."""
    if a.event == "prompt":  # before any index work: this runs on every prompt
        return now.prompt()
    try:
        if a.event == "session-start":
            from . import sleep, update
            if (m := update.mismatch(os.environ.get("CLAUDE_PLUGIN_ROOT"))):
                print(m)
            try:
                v, idx = _vault_index()
            except SbError as e:
                print(f"Scientific Brain: {e} (see README, 'Where the vault lives').")
                return 0
            v.ignore_lock()
            now.session_start(v)
            n = sum(r[0] == "notes" for r in idx.counts())
            if (due := sleep.due(v, n, usage.today())):  # None while a sleep runs; a second session must not start one
                print(f"Scientific Brain: {due}. Use the sleep skill.")
            return 0
        fp = (json.load(sys.stdin).get("tool_input") or {}).get("file_path")
        if not isinstance(fp, str) or not fp or not (path := Path(fp).resolve()).is_file():
            return 0
        v = find_vault(path.parent)
        rel = path.relative_to(v.root).as_posix()
        if path.suffix != ".md" or rel.split("/")[0] not in LOCATIONS:
            return 0
    except (SbError, ValueError, OSError, IndexError, AttributeError, TypeError):
        return 0
    try:
        idx = _sync(v, Index(v))
    except (SbError, sqlite3.Error, OSError):  # an unusable index must not keep the note from being checked
        idx = None
    only = {rel}  # only the edited note; other notes' errors must not block this edit
    issues, _ = check(v, only)
    errs = [str(i) for i in issues if i.level == "error"]
    if idx:
        idx.mark_checked(only - {i.where.rsplit(":", 1)[0] for i in issues if i.level == "error"})
    if errs:
        print("sb check found errors:\n" + "\n".join(errs), file=sys.stderr)
        return 2
    return 0


def cmd_review(a):
    from . import review
    v, day = find_vault(), usage.today()
    try:
        if a.since and not DAY.fullmatch(a.since):
            raise ValueError
        since = date.fromisoformat(a.since) if a.since else None
    except ValueError:
        raise SbError(f"--since must be YYYY-MM-DD, got {a.since!r}")
    inv = review.collect(v, day, a.project, since, a.top or (6 if a.project else 3))
    image = None
    if a.map:
        m = Path(a.map)
        review.draw(v, inv, m, {x.strip() for x in (a.exclude or "").split(",") if x.strip()})
        image = os.path.relpath(m.resolve(), Path(a.out).resolve().parent) if a.out else str(m)
    text = review.report(inv, image)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {a.out}" + (f" and {a.map}" if a.map else ""))
    else:
        print(text, end="")
        if a.map:
            print(f"\nwrote {a.map}")


def cmd_rules(a):
    from importlib.resources import files
    lim = LIMITS
    try:
        v = find_vault()
        b, lim, parts = usage.plan_size(v), v.cfg["limits"], usage.parts_text(v)
    except SbError as e:
        if not str(e).startswith(("no vault found", "SB_VAULT=")):  # a broken sb.toml is reported
            raise
        b, parts = usage.B0, ", ".join(f"{k} shared" for k in usage.PARTS)  # no vault: the start value
    vals = {**lim, **LIFECYCLE, "sleep_budget": b, "sleep_parts": parts, "sleep_days": usage.WEEK, "forget_budget": b}
    text = files("scientific_brain").joinpath("RULES.md").read_text(encoding="utf-8")
    print(re.sub(r"\{(\w+)\}", lambda m: str(vals.get(m[1], m[0])), text), end="")


def count(s):
    """argparse type: an integer of at least 1."""
    try:
        n = int(s)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{s!r} is not a whole number of at least 1")
    return n


def terms_behind_dashes(args, values=("-n", "-p", "--project"), flags=("-h", "--help", "--archive", "--inbox"),
                        attached=r"-n\d+|-p.+|--project=.*", lists=(), strict=False):
    """Arguments of a command with its texts (search terms, captured text) moved behind '--' when one starts with '-'
    (-1e-8, ---, -minus), so that it is a text, not an option; the value of an option may start with '-' too (--why -bad).
    Only the options named by values (one argument), lists (arguments up to the next '-') and flags stay options;
    the defaults are those of `recall`. With strict, an unknown long option (--sorce) stays one, so argparse refuses it."""
    longs = [o for o in values + flags + lists if o.startswith("--")]
    keep, terms, dashed, i = [], [], False, 0
    while i < len(args):
        t, i = args[i], i + 1
        if t == "--":
            terms.extend(args[i:])
            dashed, i = True, len(args)
        elif t in values or len(t) > 2 and t[:2] == "--" and "=" not in t and len(
                {o for o in longs if o.startswith(t)}) == 1 and next(o for o in longs if o.startswith(t)) in values:
            x, i = args[i:i + 1], i + 1  # an unambiguous prefix of an option with a value (--proj) takes its value too
            if x and len(x[0]) > 1 and x[0][0] == "-":  # joined to the option, so that it cannot be taken for an option
                keep.append(t + "=" * (len(t) > 2) + x[0])
                dashed = True
            else:
                keep += [t] + x
        elif t in lists:
            keep.append(t)
            while i < len(args) and args[i][:1] != "-":
                keep.append(args[i])
                i += 1
        elif t in flags or re.fullmatch(attached, t) or len(t) > 2 and t[:2] == "--" and (
                any(o.startswith(t) for o in longs) or strict and re.fullmatch(r"--[A-Za-z][\w-]*(=.*)?", t)):
            keep.append(t)
        else:
            terms.append(t)
            dashed = dashed or len(t) > 1 and t[0] == "-"
    return keep + ["--"] + terms if terms else keep  # options first: argparse cannot take options between texts


HELP, NO_ATTACHED = ("-h", "--help"), "(?!)"  # a pattern nothing matches
TEXT_COMMANDS = {  # command -> options of terms_behind_dashes: the commands that take a free text
    "recall": {},
    "capture": dict(strict=True, values=("-p", "--project", "-s", "--source", "--until"), flags=HELP + ("--now",),
                    attached=r"-p.+|--(project|source|until)=.*"),  # -sigma is a text
    "new": dict(strict=True, values=("-p", "--project", "--why"), flags=HELP + ("--anyway",), attached=r"-p.+|--(project|why)=.*"),
    "archive": dict(strict=True, values=("--why", "--reason"), lists=("--superseded-by",), flags=HELP + ("--fix-links",),
                    attached=r"--(why|reason|superseded-by)=.*"),
    "sleep veto": dict(strict=True, values=(), flags=HELP, attached=NO_ATTACHED),
    "sleep unrelated": dict(strict=True, values=(), flags=HELP, attached=NO_ATTACHED),
    "sleep unverifiable": dict(strict=True, values=(), flags=HELP, attached=NO_ATTACHED),
}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="sb", description="Scientific Brain: a lean second brain for research notes.")
    p.add_argument("--version", action="version", version=f"sb {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn, help):
        sp = sub.add_parser(name, help=help)
        sp.set_defaults(fn=fn)
        return sp

    cmd("init", cmd_init, "create a vault and check FTS5").add_argument("path", nargs="?", default=".")
    sp = cmd("recall", cmd_recall, "gists of the best matches")
    sp.add_argument("terms", nargs="+")
    sp.add_argument("-n", type=count, default=5)
    sp.add_argument("-p", "--project")
    sp.add_argument("--archive", action="store_true", help="include archived notes")
    sp.add_argument("--inbox", action="store_true", help="search only the inbox lines (open, and expired ones marked)")
    cmd("show", cmd_show, "full note and backlinks").add_argument("slug")
    cmd("map", cmd_map, "titles by project and type").add_argument("project", nargs="?")
    sp = cmd("new", cmd_new, "create a note skeleton")
    sp.add_argument("type")
    sp.add_argument("slug")
    sp.add_argument("-p", "--project", required=True)
    sp.add_argument("--why", required=True, help="one line: why this note has rank")
    sp.add_argument("--anyway", action="store_true", help="write although similar notes exist (without it nothing is written then)")
    sp = cmd("check", cmd_check, "validate schema, limits, links, sources")
    sp.add_argument("--changed", action="store_true", help="only notes not checked since their last change")
    sp.add_argument("--rebuild", action="store_true", help="rebuild the whole index first, archive included")
    sp = cmd("rename", cmd_rename, "rename a note and rewrite links")
    sp.add_argument("old")
    sp.add_argument("new")
    sp = cmd("capture", cmd_capture, "append a line to the inbox")
    sp.add_argument("text", nargs="+")
    sp.add_argument("-p", "--project")
    sp.add_argument("-s", "--source", default="")
    sp.add_argument("--now", action="store_true", help="present: the hooks name the line in every session until --until (default 24 h)")
    sp.add_argument("--until", metavar="WHEN", help="with --now: YYYY-MM-DD (to 23:59), 'YYYY-MM-DD HH:MM' or YYYY-MM-DDTHH:MM, at most 30 days ahead")
    sp = cmd("now", cmd_now, "list present lines, or change one with an id and --until or --end")
    sp.add_argument("id", nargs="?")
    sp.add_argument("--until", metavar="WHEN", help="new deadline (a longer or shorter presence)")
    sp.add_argument("--end", action="store_true", help="end the presence now")
    sp = cmd("inbox", cmd_inbox, "list open inbox lines, or settle one with 'resolve'")
    sp.add_argument("--due", action="store_true", help="only lines older than inbox_wait_days")
    sp.add_argument("--expired", action="store_true", help="list the lines that expired at a sleep instead of the open ones")
    sp.add_argument("-p", "--project")
    sp = sp.add_subparsers(dest="sub").add_parser("resolve", help="settle one line")
    sp.add_argument("id")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--note", metavar="SLUG", help="promoted to this existing note")
    g.add_argument("--drop", action="store_true")
    g.add_argument("--wait", action="store_true")
    sp.add_argument("--anyway", action="store_true", help="book it although the note does not seem to say what the line says")
    sp = cmd("archive", cmd_archive, "move a note to the archive")
    sp.add_argument("slug")
    sp.add_argument("--why", required=True, choices=WHYS, help="faded: unused; superseded: replaced; wrong: found false")
    sp.add_argument("--reason", help="one sentence; required for wrong, and for superseded without --superseded-by")
    sp.add_argument("--superseded-by", nargs="+", default=[], metavar="SLUG")
    sp.add_argument("--fix-links", action="store_true", help="repair links from notes/ to the archived note")
    sp = cmd("restore", cmd_restore, "move an archived note back")
    sp.add_argument("slug")
    sp.add_argument("--force", action="store_true", help="restore a note that was archived as wrong")
    sp = cmd("sleep", cmd_sleep, "run a sleep: begin, plan, veto, unrelated, verified, unverifiable, done; baseline").add_subparsers(dest="sub", required=True)
    sp.add_parser("begin", help="start a sleep").add_argument("--force", action="store_true", help="replace a running sleep")
    sp.add_parser("plan", help="candidate lists for the five phases").add_argument("-o", "--out", help="write to this file")
    q = sp.add_parser("veto", help="keep a forget candidate")
    q.add_argument("slug")
    q.add_argument("reason")
    q = sp.add_parser("unrelated", help="judge a dream or condense pair unrelated; it is locked for a while")
    q.add_argument("a")
    q.add_argument("b")
    q.add_argument("reason")
    q = sp.add_parser("verified", help="mark notes as checked against a source or a neighbour note")
    q.add_argument("slugs", nargs="+")
    q.add_argument("--via", help="the entry of sources: or the neighbour note the notes were checked against (required)")
    q.add_argument("--quote", action="append", help="what the note states and --via holds, word for word: a phrase of two words or more, for a file also a number or code name; one per note, "
                   "in the order of the notes (needed where sb can read what --via names)")
    q = sp.add_parser("unverifiable", help="park a note no source or neighbour can check; it returns when changed or after a rest")
    q.add_argument("slug")
    q.add_argument("reason")
    q = sp.add_parser("done", help="end the sleep")
    q.add_argument("summary")
    q.add_argument("--out-of-time", action=argparse.BooleanOptionalAction, default=None,
                   help="say whether time or context ran short before the plan was done (--out-of-time), or the sleeper stopped "
                        "with time left or finished (--no-out-of-time); leave it out when unsure")
    sp.add_parser("baseline", help="accept all notes as checked in their current form, e.g. after an import").add_argument(
        "--seed", type=int, metavar="DAYS", help="give notes without use a start use, so they fade one by one within DAYS")
    cmd("stats", cmd_stats, "counts, stability, learned values, inbox, last sleep")
    sp = cmd("review", cmd_review, "read-only inventory: report and mind map")
    sp.add_argument("project", nargs="?", help="only this project; the map then groups by type")
    sp.add_argument("-o", "--out", help="write the Markdown report to this file")
    sp.add_argument("--map", help="draw a map of the notes to this .png or .svg (needs numpy and matplotlib)")
    sp.add_argument("--exclude", metavar="P1,P2", help="leave these projects off the map")
    sp.add_argument("--since", metavar="YYYY-MM-DD", help="count use only from this day on")
    sp.add_argument("--top", type=count, help="notes per group in the Mermaid mind map (default 3, 6 for one project)")
    cmd("rules", cmd_rules, "print the agent rules")
    cmd("hook", cmd_hook, "entry point for Claude Code hooks").add_argument("event", choices=("after-edit", "session-start", "prompt"))
    argv = sys.argv[1:] if argv is None else list(argv)
    for n in (1, 2):
        if (name := " ".join(argv[:n])) in TEXT_COMMANDS:
            argv = argv[:n] + terms_behind_dashes(argv[n:], **TEXT_COMMANDS[name])
            break
    if argv[:2] == ["sleep", "verified"]:  # a quote may begin with a minus: joined to its option, argparse takes it for no option
        rest, argv = argv[2:], argv[:2]
        while rest:
            x = rest.pop(0)
            if x == "--quote" and rest and rest[0].startswith("-") and rest[0].split("=")[0] not in ("--via", "--quote", "-h", "--help"):
                x = f"--quote={rest.pop(0)}"
            argv.append(x)
    a = p.parse_args(argv)
    try:
        if os.environ.get("SB_TODAY") and not DAY.fullmatch(os.environ["SB_TODAY"]):
            raise ValueError
        usage.today()
    except ValueError:
        print(f"sb: error: SB_TODAY must be YYYY-MM-DD or YYYY-MM-DDTHH:MM, got {os.environ['SB_TODAY']!r}", file=sys.stderr)
        return 2
    try:
        return a.fn(a) or 0
    except SbError as e:
        print(f"sb: error: {e}", file=sys.stderr)
        return 2
    except UnicodeError as e:
        print(f"sb: error: text that is not valid UTF-8 ({e})", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"sb: error: {e.strerror or e}" + (f": {e.filename}" if e.filename else ""), file=sys.stderr)
        return 2
    except sqlite3.Error as e:
        print(f"sb: error: database error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
