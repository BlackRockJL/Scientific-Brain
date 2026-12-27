# Scientific Brain: rules for the agent

The commands below are the whole interface; `sb <command> --help` lists their options.

The brain holds knowledge about the work: results, decisions, derivations, sources, open questions. It does
not hold instructions about how you should work; those belong in your own memory.

## Read

- Recall for technical work, not before every small task. Run `sb recall <terms>` first; run `sb show <slug>`
  only for what you need. `sb map` lists titles when you want an overview.
- A note must contain a share of at least {min_coverage} of the terms; more terms narrow the search.
  Punctuation and filler words are ignored. Terms under three characters (`CG`) match only slug and `cue`.
  Nothing is translated; try German and English.
- What the brain says is not re-derived and not asked again. "no match" means nothing is known about these terms.
- `+N archived matches` means older, forgotten notes also match; `--archive` shows them. `+N inbox matches`
  means unsorted raw lines match; `--inbox` shows only those.
- The first hit of `recall`, notes `show` opens, edits and `restore` count as used; use keeps a note from
  being archived. Do not recall to keep notes alive.

## Write

- The default for anything new is the inbox: `sb capture "one line" -s <source>`; the project comes from the
  working folder or `-p`. It prints the line's id. `sb inbox` lists open lines, `--due` those older than
  {inbox_wait_days} days; `sb inbox resolve <id> --note <slug>` (an existing note), `--drop` or `--wait` settles one.
- A note is written directly only if it has rank and you can state the rank in one line (`--why`). `sb new`
  warns once {new_per_day} notes were created today:

  | Type | Rank |
  |---|---|
  | `finding` | own result with number and condition, or a pitfall with cause and fix; `sources:` |
  | `decision` | a choice with its reason; section `## Rejected` |
  | `derivation` | own derivation or proof step that is not in a source; `sources:` |
  | `source` | a paper or document with your own assessment: what it means, where it is weak; `ref:` is a DOI or a BibTeX key of `sb.toml` |
  | `question` | an open question that something depends on; section `## Depends on` |
  | `concept` | an own definition used by at least two other notes, not textbook material |

- Never a note: conversation state, run status, logs, naming decisions, summaries without own assessment,
  anything that code, version control or a project file already records.
- `sb new` prints similar notes first; if there are any, it writes nothing (exit 2, "not written"). Extend one,
  or rerun with `--anyway` if the note has rank of its own. One note, one topic; small facts about one thing
  belong together.
- Negative results have rank: an approach that failed, with the reason, is a `finding`.
- Limits are hard: title at most {title_words} words, body at most {body_words} words, at most {links} links, one project per note.
  If a topic does not fit, the detail belongs in the source, linked with `sources:`.
- The first paragraph is the gist, shown by `recall`; it must read without the rest.
- `cue` states in one line when the note is needed; search weights it highest.
- Fill every `TODO` of a skeleton, then run `sb check`; it must pass.
- No bulk import without an explicit instruction from the user.
- Use `sb rename`, never a manual rename, so that links and `superseded_by` follow.
- `sb archive <slug> --why faded|superseded|wrong [--reason "one sentence"] [--superseded-by <slug> ...]
  [--fix-links]` moves a note out of the default search and lists the notes that still link to it. `--why` is
  always explicit. `--reason` is required for `wrong` and for `superseded` without a successor. `--fix-links` points linking notes to the first successor,
  or without one removes the `## Links` bullets and turns inline links into plain text. Archived notes show
  their reason in `show` and `recall --archive`, which marks a wrong one with `WRONG:`.
- `sb restore <slug>` brings a note back, drops the archive fields and counts as use; a note archived as `wrong`
  needs `--force`, so fix its text first.

## Present

Ask of a line: must the next session know this before it does anything, whatever the topic? Then it is pushed,
not pulled: `sb capture "<line>" --now [--until WHEN]`. WHEN is `YYYY-MM-DD` (to 23:59) or `YYYY-MM-DDTHH:MM`;
the default is 24 hours, at most {inbox_wait_days} days ahead.

- Examples: a machine is busy, a connection is down, only paper X today, the user is away until Friday.
- In doubt, make it present: an unneeded line costs context for one deadline, a missing one makes a session act wrongly.
- Turn "until Friday" into a date, and say in your answer what is present until when.
- The hooks name present lines in every session, and no sleep touches them. `sb now` lists them;
  `sb now <id> --until WHEN` changes the deadline, `--end` ends it. Afterwards the line is an ordinary open inbox line.
- What must hold for good is a rule (CLAUDE.md, memory), never a longer presence.
- Subagents do not see the hooks: write the present lines that concern their task into the task.

## Reconsolidate

- A retrieved note that turns out wrong or outdated is fixed in the same session, or archived (`--why wrong` or `superseded`, with `--superseded-by`). The note states the current truth; no correction banners.
- If you find a contradiction between two notes, fix the weaker one or ask the user which holds.

## Sleep

When sb says "sleep due" (work waiting a week since the last sleep, or enough of it), the main session starts the
sleep agent. It works in this order:

1. `sb sleep begin`. Edits of notes the plan names are not use, nor `sb show` and `sb recall` of them or
   of forget candidates: read notes as files. An unfinished sleep blocks a second (`--force` replaces it).
2. `sb sleep plan` prints five lists. Work new before cleanup: consolidate, verify,
   condense, forget, notes to check again, dream. Every changed note must pass `sb check`.
   - Consolidate: settle every open inbox line with `sb inbox resolve`. Extend a similar note, or create one
     only with rank, then `--note <slug>` (the note must say what the line says; `--anyway` if in
     other words); otherwise `--drop` or `--wait` (at most {inbox_wait_days} days from capture; a DUE
     line cannot wait again and expires at `sleep done`). Lines captured twice are promoted. A line marked
     "was present until" is an expired instruction: drop it unless it holds lasting knowledge. Lines marked `[present until …]` in `sb inbox` belong to no sleep: settle only the plan's lines.
   - Verify: check each listed note's main claim, then numbers, against sources and neighbours; fix or
     archive. `sb sleep verified <slug> ... --via <source|listed neighbour> --quote "<found there>"` marks a
     checked note, the quote (one per note) a phrase of two words or more that both hold
     word for word, for a file also a name or a number of three digits; only verified notes leave the list. A note no source or neighbour can check, new or
     listed to check again: `sb sleep unverifiable <slug> "reason"`.
     Fix core notes that the newer notes shown beside them have overtaken.
   - Condense: for each near-duplicate pair merge into one note and archive the other with `--why superseded
     --superseded-by`, or keep both with sharper titles and cues.
   - Forget: archive each candidate with `--why faded`, or keep it with `sb sleep veto <slug> "one sentence"`
     on why its content holds. Refused once its veto's bet is lost.
     Work candidates marked left over first.
   - Dream: link a pair (with a why) if they meet in substance, not only in words; else `sb sleep unrelated`.
3. `sb sleep done "one-line summary"` expires due inbox lines you passed over, logs the sleep, prints a summary
   and the dream count, and warns when the last week promoted inbox lines clearly more often than the vault did before. `--out-of-time`: time or context ran short, plan undone; `--no-out-of-time`: stopped with time left, or done; unsure: omit.

The plan holds about {sleep_budget} notes and inbox lines, shared by inbox,
verify, duplicates, forget last ({sleep_parts}). Work all of it, then dream; `deferred` waits for the next sleep.

## Never

- Delete a note file. Rewrite the inbox or the logs. Write outside the vault.
- Edit the index (a cache; `sb check --rebuild` rebuilds it).
- Edit `.sb/` files; only `sb` appends to them.

`sb stats`: counts and sleep state; `sb review`: an inventory.
