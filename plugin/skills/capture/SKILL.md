---
name: capture
description: Use when a task produced new research knowledge worth keeping, such as a measured result with its condition, a failed approach and why, a decision with its reason, a derivation, or an assessment of a paper. Also when the user says something every session must know for a while, such as a busy machine, a closed connection or "only paper X today". Decides between an inbox line, a present line and a note.
allowed-tools: Bash(sb *)
---

1. Default: `sb capture "one line: what, under which condition" -s <source path or citation key>`.
   That is enough; the next sleep decides what becomes a note.
2. If the next session must know it before it does anything, whatever the topic, add `--now`
   (`--until WHEN` for a known end, `sb rules`, section Present) and say in your answer until when it is present.
   This covers the state of machines and connections that rule 4 otherwise keeps out.
3. A note directly only if it has rank (`sb rules`, section Write) and you can state it in one line:
   `sb new <type> <slug> -p <project> --why "…"`. If similar notes exist, it prints them and writes nothing
   (exit code 2, "not written"): read them and extend one if possible; run the same command again with
   `--anyway` only if the new note has rank of its own.
   Fill every placeholder, keep the limits that `sb rules` prints (title, body, links),
   then run `sb check`.
4. Never capture conversation state, run status, logs, naming decisions or summaries without own
   assessment. No bulk import unless the user asks for it.
