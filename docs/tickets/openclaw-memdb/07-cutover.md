# 07 Cutover (after merge, outside this repository)

- Exact edits for rule pages, job prompts, agent config and the Hermes test profile,
  with a runbook and rollback.
- Acceptance: three known facts found by `search` and returned whole by `get`; ledgers
  balance; dedup twice, second makes no change; LaunchAgent loaded; config parses;
  gateway restarts; a fresh session answers a memory question by looking it up.

Blocked by: 06.
