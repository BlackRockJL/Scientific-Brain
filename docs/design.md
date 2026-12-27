# Design

Why Scientific Brain is built the way it is. The user-facing description is in the [README](../README.md),
the agent contract in `src/scientific_brain/RULES.md` (`sb rules`).

## Problem

Knowledge stores maintained by an LLM agent tend to fail in three ways. They select nothing, so every session
adds notes and most are never read again. They forget nothing, so outdated and redundant notes compete with
good ones in every search. And their maintenance machinery (rules, review phases, logs) grows faster than the
knowledge it protects. What pays off is a strict schema with a checker, safe renaming, fast full-text search
and periodic checks of numbers and contradictions against the sources.

## Memory model

The design follows established findings from memory research, translated into mechanisms a small tool can
enforce:

- **Selective encoding.** Most experience is never stored; novelty and expected use gate encoding. Hence the
  rank requirement for notes and the `--why` line, and `sb new`, which writes nothing while similar notes
  exist unless it is run again with `--anyway`.
- **Complementary learning systems.** A fast store for episodes and a slow, consolidated store
  (McClelland, McNaughton & O'Reilly 1995; Kumaran, Hassabis & McClelland 2016). Hence inbox and notes, with
  promotion only during sleep.
- **Sleep consolidation and downscaling** (Klinzing, Niethard & Born 2019; Tononi & Cirelli 2014). Hence a
  periodic sleep that both consolidates and reduces.
- **Active forgetting** makes traces inaccessible rather than erasing them (Davis & Zhong 2017; Ryan &
  Frankland 2022). Hence the archive instead of deletion.
- **Use predicts need** (Anderson & Schooler 1991). Hence the usage log: what is used stays, what is not fades.
- **Spacing:** a memory retrieved shortly before it would be lost gains more stability than one retrieved again
  at once (Bjork & Bjork 1992; Cepeda et al. 2006), the model behind spaced-repetition schedulers such as FSRS
  (Ye, Su & Cao 2022). Hence one stability per note that grows with every use, and with a veto as far as vetoes held.
- **Reconsolidation:** a retrieved memory becomes open to update (Nader, Schafe & LeDoux 2000). Hence the rule
  to correct a note while it is being used.
- **Encoding specificity** (Tulving & Thomson 1973): retrieval needs a matching cue. Hence the `cue` field.
- **Limited working memory** (Cowan 2001). Hence five gists per recall.
- **Prospective memory:** the intention to think of something at the right time, which retrieval on demand cannot
  serve, because nothing prompts the search (Einstein & McDaniel 1990). Hence present lines: an ordinary inbox
  line with a deadline, which the hooks name in every session until it passes. There is one entry for new
  material; the sleep decides afterwards what the line was worth, so no second store and no question to the user.

Two findings are deliberately not over-interpreted: whether sleep prefers future-relevant memories is
contested, and the synaptic homeostasis hypothesis is debated. The tool takes only the uncontroversial part:
growth needs periodic reduction.

## Storage

- Notes are Markdown with a strict YAML subset as frontmatter, parsed by the tool. Unknown fields are errors.
- The lifecycle is the location: inbox, `notes/`, `archive/`. There is no status field.
- Archived notes carry `archived`, `archived_why` (`faded`, `superseded`, `wrong`) and, where needed,
  `archived_reason` and `superseded_by`. Without the reason, a faded but true note and a wrong one would look
  the same; restoring a `wrong` note requires `--force`.
  A note named as successor gets a full review (`successor` in the use log), and the sleep that named it cannot let it fade: a question and
  its answer once left within a second of each other.
- Inbox, inbox results, usage, renames, vetoes, sleeps, unrelated pairs, listed and verified notes are append-only TSV files under `.sb/`. Commands that
  read before they write (capture, inbox resolve, rename, archive, restore, sleep begin, baseline, verified and done,
  and the one-time migration of the snapshot) hold a lock on `.sb/lock`, so parallel sessions can append without
  losing lines, identical ones included. A `.gitignore` written by `sb init` ignores the lock file; an older one gets
  the line once, from `sb stats` or the session-start hook. `unrelated.tsv`, `listed.tsv`, `again.tsv` and `verified.tsv` carry on each row the
  number of renames so far. Only `index.sqlite` (cache), `snapshot.tsv` (content hashes of the checked notes,
  each row with the number of renames it already accounts for and the version of the hash, so a freed name keeps its
  own row and a changed hash migrates once, without making unchanged notes unchecked) and the `sleeping` marker
  (start date, shown inbox lines, planned and verified notes, each line with the renames so far) are rewritten.
  Notes and the snapshot are replaced through a temporary file, so a crash leaves the old or the new text; `sb check`
  warns about a temporary file that a killed process left behind.
- `now.tsv` (id, deadline, day written) is append-only like the other logs; the last row of an id counts. A line is
  present while its deadline lies ahead, the line is in the inbox and open; `--drop` or `--note` ends it (`--wait` does not), and a sleep leaves
  present lines out of its plan, its due check and its expiry. `now-seen/` holds one small JSON state per session
  (the lines the session was told of), swept after 7 days and ignored by git; the prompt hook compares it with
  `now.tsv` and prints only the difference, without opening the index.
- A damaged `index.sqlite` is moved to `index.sqlite.broken` and rebuilt once (message on stderr). A locked index is
  waited for (10 s), then read as it is with a warning; an index not built yet gives "database is locked".
- `sb rename` and `sb archive --fix-links` are all or nothing: if any note cannot be read or written, nothing is
  changed. `archive` and `restore` write the target before they remove the source. `archive` refuses when the slug
  is in the archive already or two notes carry it. A note starting with a byte order mark fails `check` as such.

## Search

- **Pure Python, no compiled extension.** Profiling file-based note tools shows the cost in reading and
  parsing files, not in scoring. SQLite FTS5 (in the standard library, written in C) answers from an index.
- **Incremental index.** Each call checks `notes/` and the inbox by mtime and size; the archive is rescanned
  only when the mtime of `archive/` or one of its project folders changed, so files added there by hand count.
  A new file in an already indexed vault is an import, not an edit; a rebuild (version change, `--rebuild`,
  changed `skip_sections`) still reports the changed files the old index knew.
- **Text folding** on both index and query: lower case, `ß → ss`, umlauts and `ae/oe/ue` (not after a vowel or q,
  and not at the end of a word or before a final s or d there, so `due`, `values`, `does`, `continued` stay) folded to the base vowel. A trigram tokenizer finds parts of compounds and inflected
  forms. Every term is quoted, so hyphens, `C++` or `1e-8` cannot break a query; surrounding punctuation, a
  `field:` prefix and a possessive `'s` are stripped. Hyphens and dashes count as spaces in index and query, so
  `Crank-Nicolson` and `Crank Nicolson` find each other.
- **Filler words** (about a hundred German and English ones) are dropped from queries and from the keys the
  sleep plan searches with, so they neither match nor count towards coverage.
- **Short terms.** The trigram tokenizer cannot match terms under three characters; abbreviations such as `CG`
  are matched exactly against the words of slug and `cue` in a side table and rank after the bm25 matches.
- **Skipped sections.** Headings listed in `[index] skip_sections` keep their sections out of the full text,
  e.g. legacy metadata carried over from an import.
- **Coverage threshold instead of a score floor.** FTS5 clamps the IDF of a term that occurs in more than half
  of the documents, so in small vaults bm25 scores are unusable as a cut-off. A match must contain at least half
  of the search terms; bm25 with column weights `cue > title > gist > body` only orders the matches.
  Equal ranks are ordered by slug.

## Stability

Nothing about forgetting is set by hand; the vault learns it from its own log.

Usage events, at most one per note and day (the strongest counts): creation, `show`, `restore`, editing in a work
session are full reviews, the first hit of `recall` half a one; a sleep veto weighs what vetoes have proven (below). Calls during a sleep do not count
by themselves, so maintenance cannot keep notes alive. `sb` cannot tell the sleeper from a parallel session, so the
sleep's calls are logged as sleep and `sleep done` gives `recall` and `show` back as use of the work session only for notes
that are neither named by a plan of the sleep (read after its first plan; the marker `planrow` holds the usage rows before it) nor
claimed by the sleep nor forgetting candidates (judged before anything is given back). The sleeper reads exactly those, the notes of its lists and
the candidates it is to forget, and a read there must neither keep a candidate alive nor reopen a spent veto (FB 1: a `show` of a
listed candidate counted as full use, so the note left the candidates and a second veto was taken). A read before the first plan, or of a note
outside every plan, is the user's other session (E3) and is given back. The price: a parallel session's read of a planned note
or a candidate during the sleep is lost; a lost read of a candidate shows again as a candidate in the next plan. An edit of a note the plan names lapses (taken for the
sleeper's own: verify fixes, merges, dream links), also when the main session made it. Vetoes count as they are. A marker older than a day is a forgotten one: it tags nothing and blocks nothing.
Edits found by the index sync are logged as `sync`, so that an import is not taken for use. A rename carries the
events logged before it to the new name, counted by row, so a name freed by it starts without history.

Each note has a stability `S`, the number of days it may rest unused. Replaying its events in order, the first
sets `S = S0`; every later review on a new day, of strength q, does

    S ← S · (1 + q (1 − R)),   R = 1 / (1 + t / S),   t = days since the last review

`R`, the retrievability, is 1 right after a review and 1/2 after `S` days; below 1/2 the note is a forget
candidate. Uses logged before a note's `created` date (an imported history) count; `created` itself restarts the
clock without growth, so no note is forgotten before it is `S` days old. Uses and seed rows dated after today are a wrong
clock and are left out. A review shortly before forgetting raises `S` by half, reviews in quick succession add almost nothing.
A veto is a bet that the note is still needed. Its strength q is the share of the earlier vetoes, decided before it,
after which work used the note before it was a candidate again; a veto is decided at that use (won) or once the full rest a review on the veto's day
would give runs out unused (lost); vetoed again or archived before that, the bet stays open (judged by the short rest its own
small q gave, a veto lost before any use could come, and q spiralled to 0: notes used every 50 to 60 days were archived, J_vergleich). Before any is decided a veto weighs a recall hit.
So vetoes of notes nobody needs make the next veto worth little, and one of q = 0 only restarts the rest. A half review must not cost what a later one gains: until the next full review the replay keeps the
states of the histories that skip the half reviews and grows the best of them, so one more use, or a stronger one,
never lowers `S` or `R`. With a fixed weight per event, as before, a kept note came back after a quarter of its horizon and the
same notes were judged over and over.

`S0` is learned per vault and type: the 90th percentile of the gaps between two days of real use of a note
(create, show, restore, edit, also one the index sync found, or a recall hit in a work session; vetoes only say a note
was kept, and a sync edit on or before a seed of the note belongs to its import),
since a note still in use is rarely left alone longer. Three biases are kept out. A gap counts only if it starts
more than 365 days ago, so every gap up to that length had the time to be seen; a young vault would otherwise learn
from its own short history. Each gap phases in over the following year and is capped at 365 days, so what is learned
moves smoothly once the log is a year old, and one stray old line cannot carry the vault. Each note weighs one, shared among its gaps, so much used notes do not outvote the
rest. The creation date counts as the first day only if no use came before it, so an imported history does not
count as use on the import day. The result is pulled towards 90 days with the weight of 20 notes, a type towards the
vault value in the same way (the vault value contains the type's own gaps, so in a vault of one type they count
twice and the 90 days weigh less than 20 notes), and stays within 30 to 365 days. A vault younger than a year therefore rests new notes
for 90 days, and the growth of `S` with each use does the rest.

A note that an active note (one not below 1/2) links to is no candidate: sources and basic concepts are used
through the notes that cite them, rarely on their own. Links from faded notes do not count, so a faded chain or
cycle still fades, nor do links from a note kept active only by its `baseline --seed` start use, so a seeded import
with overview notes still fades one by one.

## Sleep

The plan is computed without a model; the agent only judges. The agent works the lists in the order consolidate, verify the new and changed notes, condense, forget, the notes to
check again, dream (sections 1, 4, 2, 3, 4, 5 of the plan): new knowledge is settled before old is cleared away, and forgetting does not hurry (it makes no sleep
due and takes only the room the other work leaves), except when forgetting got nothing done last time: if none of the candidates the last
live plan listed is settled (all still candidates), they come before the other candidates and the plan marks the first `left over`, which the
sleeper settles first, before consolidate (FB 2; `.sb/forgetting.tsv`: date, slug, renames so far of the candidates the last live plan listed; the
first plan of a sleep sets the set, a later plan repeats it). Without that, forgetting under a constant flood is last in a sleep that is full
before it, in every sleep: in a flood of captures with a sleeper that stops at 25 items no candidate was archived in ten sleeps and the queue
grew from 4 to 10. Now a sleep that served none is followed by one that serves one, so forgetting is served in every second sleep at the latest;
once one is settled the order stays, so a wave of candidates (an import, a pause) takes no room from new work. Every sleep would put forgetting
before the inbox for good. The one item worked first is the one place forgetting is guaranteed in a plan, and it comes out of the inbox lines where those fill their room, so verify keeps
its own (the sleeper that always says choice, whose inbox list alone fills its capacity). The log counts it with the inbox
(`.sb/sleeping` `lead`, `leftover_parts`): the parts are worked in the order of PARTS, and upkeep progress with verify untouched would read as a sleeper that
went past verify, so the plan size would not shrink for a weak sleeper (the light-load return test). Where it is all of upkeep (one candidate) it stays
there: a sleeper that gives up on verify by choice (the replay of 28 November) would else look out of time, and the plan would shrink.

- **Consolidate:** each open inbox line with its three most similar notes; pairs of similar inbox lines mark a
  finding captured twice.
  A line is booked into a note only if the note holds at least half of its words or half of its numbers (half, as for a hit of
  `recall`), else `resolve` refuses and names what is missing; `--anyway` insists. Of 642 real bookings 12 fell below in both, two
  of them into the wrong note; the same lines against another note of the project fell below 592 times.
- **Condense:** for each note updated since the last sleep, and in turn for the others (each note on one day of a
  30-day cycle, the shortest rest a note can learn, every day since the last sleep counting, so each note is compared
  before it can fade and a pair no plan could list returns), a search with the eight rarest words of its title
  and cue. The index is asked only when some other note holds enough of these words and enough of its own title and
  cue words are in the note, both ways as coverage is measured, so the answer is the same and most notes cost a set
  lookup. A plan asks the index at most as often as it holds items, and stops one pair beyond what it could list; the
  notes it did not reach are compared first by the next plan, the longest waiting first, so a plan after a long pause
  costs what a normal one does and no note is lost. Two numbers of this search are not learned, on purpose (FB 7): the cycle of
  30 days (FLOOR, the existing lower bound of a learned rest: the windows of days tile only while the cycle stays the same, a learned cycle that
  moves would skip or repeat notes), and one question per place of the plan (a pair needs at least one and takes two places, so
  the limit lets the hit rate fall to a half; it bounds the time of a plan at Z9, which no learned size can without a clock). A pair is listed when the best other note covers at least 60 % of them, measured both ways and the smaller share
  counting (an overview note contains the words of every note it summarises), and neither links the other
  (linked parts of one topic are not duplicates), and it was not judged unrelated (`sb sleep unrelated`) lately: such a
  pair rests like a rejected dream pair.
- **Forget:** the candidates, lowest retrievability first. A veto keeps one for the strength vetoes have earned (see
  Stability). A further veto of a note that work did not use within the full rest its first veto bet on is refused: the bet was
  lost, the note is archived or kept by use. The reason must say why the note's content still holds: sb refuses a reason given before for another note (folded
  words compared; a stock sentence fits every note, so it checks none) and one that names no word of the note's own
  title or cue once links and slugs of other notes are taken out (the word of the reason has to begin with it). "The
  main note links to it" holds for every part note split off and says nothing about whether its content holds; a part
  note whose main note marks it as outdated is archived or says so in its first line. Neither test needs a number.
- **Verify:** notes not checked since they last changed, each with three nearest neighbours: a note is checked
  when the snapshot holds its content hash (ignoring the frontmatter field `verified:`, the `## Links` section and the targets of links, so a rename,
  repaired links and dream links leave a note checked; links turned into plain text by `archive --fix-links` without
  successor do count), or, never snapshotted, when its `verified` is not older than `updated`. Notes an earlier
  plan listed after their last `verified` go to the back, the longest unlisted first (`.sb/listed.tsv`), so notes that
  cannot be checked do not starve the others, while a checked note edited again keeps its place; then edited notes before never-checked ones, newer first, ties by slug. Then,
  with room left, the notes to check again: a check fades like the note, so a note whose last `verified` is older than
  its own stability comes back; with them the notes a baseline took over without a check. Each the most active first, one of each in
  turn, since faded checks keep coming in and the never checked would wait behind them for good. One the last
  finished sleep listed and left goes behind the others once (`.sb/again.tsv`), so notes nothing settles never hold the places.
  A sleep checks at most ten of them again (`RECHECKS`, decided 2026-12-27): with 54 on the list a sleeper took 17 minutes for 82 notes
  and only looked for a quote. The stock shrinks more slowly, or not at all while many checks fade; a check means something instead.
  They are set by the first plan of a sleep: a later one repeats what is left of them and adds none, else a sleeper that plans again for
  its new notes, as it is told to, finds the room filled up each time and never ends (a trial sleep of December 2026: 26, 30, 46).
  `sb stats` shows this stock, and `sb review` warns when it does not shrink. Beside the list stand at most five core notes
  (`overtaken`): notes more notes link to than a note may link itself, checked more than a week ago, with the notes of the last week
  that are close to them in rare words. A check compares a note with its sources, not with what came since, and a full note met no
  new one in a dream, so a rule 42 notes link to went on stating a value the code had given up. They are extra: no part of the plan's size. A check dates the whole
  note, so a core note is checked at its own source like any other: compared with the newer notes alone, two of two sampled kept an outdated head
  under a fresh date (trial sleep of 2026-12-27; of the ten checked again none of four sampled did). Forget candidates never: whether a note is needed comes first. Each listed note gets three
  neighbours to compare with.
  `sleep verified <slug> ... --via <source or neighbour> --quote "<number or phrase>"` names what the notes were compared with: an entry of each
  note's `sources:` (a file not listed there is refused until it is) or a neighbour that bears on it: during a sleep
  whose plan ran, one a plan of the sleep listed under the note (the marker keeps them); before a plan, a note it links
  to or that links to it. Any other note is refused, since it would let a check through that nothing backs; `.sb/verified.tsv`
  holds date, slug, that name and renames so far. sb cannot see whether a check happened, but it can see what a check found
  (FB 5): where it can read what `--via` names (a source entry that is a local text file, or a neighbour note) it wants one
  `--quote` per note, a number or phrase of the note that stands in that file or note word for word (case and white space aside, as a whole
  word or number: 3.2 is not in 13.25, a decimal comma counts as a point), and refuses a quote that is not in the note, not in the source, or shows no
  comparison (`grips`): against a note it takes a phrase of two words of its own or a number with such a word, against a file also a number of
  three digits or more, a code name, or one of `names`: a label (`thm:a2`), a class name, a path, a short code, a formula. A number of two digits stands in
  almost any file (in December 2026 38 of 138 quotes were bare numbers, and 4 of 7 sampled notes marked with one were wrong). Of 235 real checks against a neighbour 215 share such a phrase, with another note of the project
  only 67, while a bare number is shared with 190 of those and says nothing. The quote is kept in `verified.tsv`;
  naming the source alone had let a sleeper mark notes without looking (2 of 6 `verified` notes of the audit had no cover). A source sb
  cannot read (a URL, a DOI, a binary file, a talk) is a name: sb looks nothing up, but wants a quote the note states and logs it as
  `unchecked: …`. What is no file (a folder, a device, a path that is gone, the note itself) is refused, since nothing was compared with
  it: `--via /dev/null --quote x` had marked a note as checked. A file in a folder the entries name counts as a source. What stays: a phrase both texts
  hold is shared words, not proof that the figure is right; the quote makes a lazy check cost a look
  into the file, not a correct one. A note with nothing to name has to be parked instead. Once a plan of the sleep
  ran, `verified` and `unverifiable` take only notes one of its plans listed to check, new or to check again: the first plan's list and what a later plan showed, such as a note created or changed during the
  sleep (a later plan lists the notes it shows under verify in the marker). A note on no list is refused with the
  advice to plan again; before the first plan there is no list, and nothing is refused for it.
  A note that neither a source nor its neighbours can check is parked with `sleep unverifiable <slug> "reason"`
  (only a note on this sleep's verify lists that this sleep has not checked; a note to check again too, else one whose source is
  gone comes back in every sleep and is left open each time; refused while one of its `sources:`, or a word of
  one with a `/`, exists and holds something of the note, a folder by its first 200 files; `.sb/unverifiable.tsv` holds date, slug, reason, renames so far and content hash).
  Where a readable source holds no quote that could be taken, the note may be parked too (else it could neither be checked nor parked);
  the row keeps size and time of the source files, and the note returns once one changed and holds such a quote.
  It leaves the backlog, the plan, the left-over count and the plan size until its content changes, a source file
  appears, or its rest ends. The rest is that of a rejected pair (see Dream), grown only by parkings of the
  note's present content, longer for each further one; a restored note (`restore --force`) is not parked.
- **Dream:** up to five pairs of notes that are not linked yet, outside the budget so that they are
  never crowded out. Seeds are the notes new or changed since the last sleep, then the most active ones (at most
  20); for each, a search with its eight rarest words gives related notes, which are cut by the checks for
  existing links, condense pairs and near-duplicates (coverage), the link limit (two full notes; a full one still meets a note with room, which takes the link, since the core notes are the
  full ones) and locked pairs, and by one
  appearance per note and sleep. Two pairs across projects, two within one (one kind fills up for the other), and
  one far pair: a concept or derivation among the fifty most active against a finding or question of another
  project sharing at most one key word of title and cue, picked by a daily hash. The agent judges each pair and
  logs a rejection with `sleep unrelated`; the pair then rests like a note, for the vault's `S0` after one
  rejection and longer after each further one. The phase does not make a sleep due, and `sleep done` counts linked,
  rejected and open pairs. A sleep shows one set: a second plan in the same sleep repeats the pairs still open
  instead of drawing new ones, so the count is what the agent saw. Near pairs are close by construction, so the
  bar is substance, not surprise: a pair is linked when one note uses, implements, corrects, measures or
  contradicts what the other states, or both share a mechanism, quantity or method; only a shared vocabulary
  is rejected. Sleep recombines what is known; without links a note stays a filing-cabinet entry. The
  candidates are cheap and deterministic, the judgement is expensive, hence few pairs, and forgetting rejections
  with the same stability keeps the memory of them as light as the memory of notes.
- **Budget:** a plan has three parts, each with its own budget learned from `sleep.tsv`: inbox (open lines),
  verify (notes new or changed since their last check) and upkeep (forget candidates, and near-duplicate pairs at two
  items each). `sleep done` logs per part the budget the plan had, its size and the items left undone (a line not
  booked; a note not verified, parked ones out of size and left; a candidate neither archived nor vetoed; a pair that
  no archive, link, `sleep unrelated` or edit settled, an edit of a note on the verify list not counting), and the
  queues after the sleep.
- **Plan size (0.3.9):** a plan offers what the sleeper has shown it finishes. Its total is learned from the plans'
  totals of the sleeps of the last week, starting at the largest size ever confirmed that has not failed since (40 while none
  is, or if larger: a start at 40 above a confirmed size is a probe that falls back at once): failures fade with the week,
  successes stay, so neither a weak phase nor a flood leaves a ratchet. A plan finished at the total confirms it, and after as
  many confirmations in a row as needed the next plan probes higher: halfway to the smallest size known to fail, else halfway to
  the work that waited beyond the plan (at most the plan again; a row before 0.3.8 names none, and half a plan is assumed until
  a later row says otherwise). A failed probe goes back to the size last confirmed; the confirmations the next probe needs are
  what the failure cost (the confirmed size less what the probe got done) over what it would have gained (its size above the
  confirmed one), at most the plans of a week: a probe with a small gain and a loss of nearly a whole sleep is rare, a sleeper
  that got better is probed again within about a week, and a sleeper who gives up on long plans keeps about four fifths of its
  weekly throughput (Z4). A failure known before the week lasts into it, as does what probes learned, for as long as work
  waited beyond the plans (the limit binds): the week starts at the confirmed size, not again at 40. In a quiet vault, where no
  plan is bound by its limit, nothing carries over, and a weak phase leaves no ratchet. Relearning is
  quicker than learning: while the largest size ever confirmed lies above the limit and has not failed since, a probe goes
  halfway to it. Without a probe,
  failed plans on two days in a row set the total to the most either got done: one weak sleep and one weak day set
  nothing, since a sleeper's pace varies by the day. A plan fails when it is left unfinished (more than a tenth left)
  because time ran out (nothing worked after an unfinished part got done) or with one part mostly undone; a sleeper who leaves a share of one list is no overload. The
  confirmations a probe needs stay within the plans the log shows in a week, so a sleeper that got better is probed
  again within about a week. The best sleep of the week is no floor (a sleeper whose pace varies would get plans of its
  best days), and the total never grows because a backlog waits. A part (inbox, verify, upkeep) gets a limit of its own by the same rule
  when it is left mostly undone on two days in a row while a part worked after it got something done, halfway between
  the most done and the smallest failed list: that is the sleeper who went past a long list. When nothing worked after
  an unfinished part got done, time ran out, which teaches the total, not a part. A part with work that gets nothing while the parts before it are
  finished counts as stopped there: time ran out before it, a failed plan like any other (one on one day sets nothing, failed
  plans on two days in a row set the limit), unless the sleeper got less done than in an earlier sleep, which shows it had time
  left (a choice: a sleeper that skips a part, say the inbox-only import, does not make the plan shrink step by step). The
  notes to check again (the second check) are a part of their own, worked last, and out of the total and the threshold: their
  rest teaches only their own reach, learned like a part's limit, once the sleeper went into the list. A note or two left open
  is a list got through (a tenth of a list of eight is less than one note: in December 2026 single notes left open cut the lists
  from 17 to 8 while the plans had room), and a smaller half left with time to spare is no lesson; left mostly undone, or out of
  time, the list was too long. If it gave up on the
  list they made long (some of the new notes done, the word not out of time), verify learns the list's length from the
  combined list and the rechecks fill what it leaves; the total and the threshold learn nothing from it. The sleeper may say why a sleep ended
  (`sleep done --out-of-time` or `--no-out-of-time`, the last column of `sleep.tsv`, `time` or `choice`; no column when it said nothing, as in older rows); sb takes its word and guesses nothing against it, except as below. Out of time:
  every part stopped at counts as time ran out before it, at once, and a plan left undone at all fails (the tenth of tolerance is for a note skipped for a
  reason, and the word names it). With time left (a choice): no part comes from a guess to time having run out, a stopped part is no lesson, and the total fails
  only through a part passed over. A word out of time with less done than the last sleep that said so is not believed (the sleeper had time for more) and counts as a choice, so a sleeper who always says out of
  time cannot make the plan shrink step by step to what it does of one part. Without the word the rules above hold. A sleeper
  that always says choice teaches sb nothing, so its plan stays as long as it was and verify and forgetting wait while the inbox list alone fills its capacity. The notes to check again count as done once verified or archived; a parked one leaves the size.
- **When to sleep:** due after seven days when anything waits (work or forget candidates; a vault with nothing waiting does
  not sleep), or when waiting work reaches a full plan and five hours have passed, at most three times a calendar day. A
  full plan is the plan size (`due_size`: one learned size, starting each week at the size the sleeper confirmed, 40 only
  before there is one), or less what the sleeps of the week showed a sleep gets done (sleep more often, so a slow sleeper
  still keeps up; a plan the sleeper gave up on because the rechecks made the list long shows nothing of that). In a quiet
  vault nothing overrules the 40, and a weak week lowers the size no longer than a week (a threshold that only a full plan
  lifted stayed down for weeks).
  Waiting work is open inbox lines and unchecked notes; forget candidates are shown but make no sleep due, they are
  forgotten in the sleeps that come anyway, so a wave of fading notes brings no extra sleeps. Below a full plan the
  threshold falls with the time since the last sleep, down to one item after half the time a full plan takes to come in; that inflow is the median of what came
  in between two sleeps, inbox lines and notes to check only (near-duplicate pairs are found anew by every plan and are
  no inflow), so one burst does not bring small sleeps for a week. Sleep rows dated after now are a wrong clock: they
  move no weekly value (plan size, inflow, limits) while the clock is behind them.
- **Limit:** if more arrives than the sleeper manages per sleep times the sleeps the five-hour rule allows, a backlog
  cannot be avoided. sb then sleeps at every allowed chance with plans that do not shrink, and `sb review` warns.
- **Filling a plan:** the parts share the total max-min fair among their demands (the queue, at most the part's
  limit), at least one item while work waits and at least what the latest sleep got done of the part. The parts share the size the sleeper has confirmed; the span of a probe above it goes to verify first, then
  upkeep, then the inbox, so the inbox, worked first, never takes a later part's place. Room under the
  total goes item by item to the part with the most waiting work per room, within its limit, then to the notes to
  check again. Forget candidates take only the room inbox and verify leave, at least one while any wait: new work is
  settled before old is cleared away, and forgetting does not hurry (it makes no sleep due either). Inside upkeep the
  near-duplicate pairs come first, at least one while one waits (a pair costs two), and forget takes the rest; candidates the
  last plan listed and nobody settled come first among them. Oldest inbox lines first; a due line is not
  forced in, since it expires only once shown. Notes to check come longest waiting first: a new note since it was
  created, a changed one since its last check, so a note edited again and again still comes up. What does not fit is
  reported as deferred. Size and work of a sleep are those of its first plan; a later plan in the same sleep lists the
  first plan's open notes to check first, and a note verified beyond the first list counts as work done in place of one
  left on it.
- **Cut pairs:** the notes of near-duplicate pairs the budget cut, and the notes the search did not reach, are written
  to `.sb/condense.tsv` (replaced by each live plan, each with the day it was first cut) and compared again in the next
  plan, the longest waiting first, so a cut pair comes back in the next sleep instead of in its turn,
  when a newer note may already hide it.
- **Waiting lines.** A line on `--wait` leaves the plan until it is due; then it comes back once, for a
  note or a drop. So a wait costs no room in the plans before and never counts as work left undone.
- **Self-regulating period.** A sleep is due after seven days with anything waiting, or as soon as a full plan of work waits (open
  inbox lines and unchecked notes reach a full plan, less the longer the last sleep is ago) and five hours have passed since the last one, at most three
  a day. The period thus follows the inflow: a quiet week gets one sleep, a busy one several. No sleep is due while one runs; stats, hook and recall then say nothing about it.
- `sleep done` snapshots only the notes verified in this sleep, each with the hash it had when it was verified (a
  later edit stays unchecked); `sleep begin` does the same for an abandoned sleep it replaces. It keeps the old hashes of the rest, so a
  deferred note stays in the plan until a sleep verifies it. It expires due inbox lines the plan showed and
  left open, but only those the sleeper went past (it settled a line the plan listed after them; a sleeper that stopped
  before them leaves them to the next plan) (a line waits at most `inbox_wait_days` from capture; a due line cannot be put on wait again) and reports them apart from the settled ones: an expired line is neither
  settled nor promoted, stays findable (`sb inbox --expired`, `recall --inbox`), can still be settled with `sb inbox resolve`, and is listed with id and text.
  A line with an unreadable date counts as very old, so it is due. It
  warns when the inbox lines settled in the last week were promoted clearly more often than the vault's own share
  before (a week rarer than any seen on its own record), a sign that the rank filter has become too loose. A note restored from `wrong` is unchecked again, even unchanged.
- `sleep baseline` accepts every note in its current form, e.g. after importing an existing collection: it
  writes the hashes of all notes to the snapshot, so verify lists only what changes afterwards. `verified` is
  left alone and still tells which notes were never checked; no sleep is logged. It syncs the index first, and
  edits only that sync found do not count as use. With `--seed DAYS` it also
  gives every note without use one start use today in `.sb/seeds.tsv`; a sync edit of the same or an earlier day yields to it. Without it, an imported note counts only
  its `created` date and is a candidate at once when it is older than `S0`. A seed sets the stability so that
  the note rests T days, with T running from 30 to DAYS, the least recently updated note first (the file keeps the
  weight w = √((T + 1)/(H + 1)) of earlier versions, H = 90, 180 for decisions and derivations). So an import of 1000 notes with `--seed 365` brings about three forget candidates a day instead
  of all of them in the first sleep. A plain `baseline` fades an import at the pace of the plan size, or of the most a sleep ever managed if that
  is more (`usage.proven_size`), so a weak week on the import day does not slow a whole import (E2 N2: 62 archivings against 237).

## Review

`sb review` takes stock without changing anything and logs no use, so looking does not keep notes alive. The
report counts notes by project and type, real use (seeds left out, calls during a sleep only as far as
`sleep done` gives them back to the main session; `--since` cuts off older events, for example an import that
wrote its history as use), hubs, unlinked notes and links between projects.
Its fading part forecasts per month how many notes reach their threshold without further use and sets
this against what recent sleeps decided, names the learned `S0` and budget, and warns when candidates pile up
faster than sleeps settle them. A map is optional (`--map` to PNG or SVG, extra `review` with numpy and matplotlib):
an exact t-SNE of an affinity from links and TF-IDF text similarity places related notes close, colour marks
the project, shape the type, size the number of links, and opacity the days a note has left before it fades,
so forget candidates stay faint. Without the extra the report carries a Mermaid mind map instead.

## Rules and integration

The rules exist once, as package data, and `sb rules` prints them; skills and the sleep agent call it, so
rules and tool always match. The plugin ships four short skills, the `sleeper` agent and three hooks. The hooks
call `sb hook`, which is silent unless an edited note fails `check`, a sleep is due or a present line began,
changed or ended.

## Related work

No known project combines these parts. hippo-memory has two stores, a sleep command and decay for coding
sessions; its own tests found that age decay and sleep consolidation did not improve recall. Forgetting here
therefore aims at a small store and a clean search space, and its effect should be measured from the usage
log. CortexGraph promotes short-term entries into Markdown after repeated use, mnemos updates traces on
retrieval, pensyve-core implements ACT-R activation, and basic-memory and the LLM-wiki pattern maintain
Markdown knowledge bases without forgetting. Of the systems we looked at (November 2026), none proposes links
between stored notes pair by pair in a periodic pass with a model judging each pair, deliberately distant pairs
and a decaying memory of rejected pairs; A-MEM links only at insertion time, and SCM draws edges by random walks
without a judgement per pair.
