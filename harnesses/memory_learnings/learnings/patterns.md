# Design patterns
> summary: Pointer prompt (tested 1/14 vs 10/10), stateless handoff, quick ack, response file for backup agents.
> updated: 2026-04-06

## Pointer prompt
- If the assembled prompt is over ~2 KB, write it to a file and pass only the path.
- Measured: a 14 KB inline prompt completed 1/14 tasks; a 400 B pointer prompt completed 10/10.
- The loop writes `<state_dir>/prompts/prompt_<ts>.md`; the CLI gets "Read your instructions at <path>".

## Stateless invocation + handoff
- Each invocation starts fresh (no `--continue`), so there is no conversation drift.
- Before exiting, the agent writes `<state_dir>/handoff.md`, under 10 lines:
  `status / completed / pending / context / running_agents`.
- The next prompt includes it under "Handoff from previous invocation".
- Handoff = ephemeral task state. Anything a fresh agent should know next week goes to learnings/.

## Quick ack
- Direct messages: send a one-line ack ("On it") before slow work, so the user knows the bot is alive.
- Group/channel messages: no ack, answer directly.

## Response file for the backup agent
- The backup agent writes its final reply to a file; the loop sends that file and only falls back to parsing the CLI stream when it is missing.
- Stops intermediate narration ("Let me check...", "Now I...") from leaking into Telegram.
