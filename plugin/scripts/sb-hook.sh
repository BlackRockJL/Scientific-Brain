#!/bin/sh
# Forwards a Claude Code hook event (after-edit, session-start, prompt) to `sb hook`; without the CLI only session-start says so.
if ! command -v sb >/dev/null 2>&1; then
  [ "$1" = session-start ] && echo "Scientific Brain: 'sb' is not on PATH, the plugin is inactive (see README, 'Set up with your agent')."
  exit 0
fi
[ "$1" = prompt ] && { sb hook prompt 2>/dev/null; exit 0; }  # exit 2 would block the prompt (older CLI without `prompt`)
exec sb hook "$1"
