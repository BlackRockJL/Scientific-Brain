---
name: sleep
description: Use when sb prints "sleep due", or when the user asks to consolidate, clean up or maintain the Scientific Brain. Runs one sleep through the sleeper agent.
allowed-tools: Bash(sb *)
---

1. Start the `scientific-brain:sleeper` agent with the task "Run one sleep of the Scientific Brain". Do not run the sleep
   in the main conversation; it would fill the context. It works the inbox first, then verify, condense and forget,
   then the notes to check again and the dream: new knowledge before cleanup, except a forget candidate the plan marks
   `left over`, which comes first.
   The sleeper closes the sleep itself with `sb sleep done`; with `--out-of-time` it says that time or context ran short
   before the plan was done, which lets sb learn the plan size faster. The main conversation never calls `sleep done`.
2. While it runs, do not write to the vault from the main conversation.
3. Relay its one-line report to the user. If it reports deferred items or a promotion-rate warning,
   mention them in that line.
