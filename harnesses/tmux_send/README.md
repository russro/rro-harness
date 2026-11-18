# tmux send

**Problem.** Sometimes the manager has to pass a message to an agent running
*interactively* in a tmux pane (a long-lived Claude Code session the user also types
into). `tmux send-keys` reports success whether or not the text was submitted, typed into
a permission menu, or appended to a half-written message of the user's.

**Pattern.** Read the pane before typing, type the text literally as one line, press
Enter as a separate call, then read the pane again and only report delivery if the
message shows up in the transcript and the input box is empty.

```
capture-pane -e ──► classify ──► idle / busy ──► send-keys -l "<one line>"
                      │                           sleep 1.5; send-keys Enter; sleep 5
                      ├─ unsent  → stop, ask the user (it may be their draft)
                      ├─ blocked → stop, report the menu/dialog
                      └─ unknown → stop, don't type blind
                                 capture-pane ──► verify: delivered | in_box | pasted | not_seen
                                                  in_box/pasted → Enter again (max 3)
```

## Files
| File | Purpose |
|---|---|
| `tmux_send.sh` | the recipe; exit 0 delivered, 2 refused, 3 not verified |
| `pane_state.py` | `classify` / `verify` on `capture-pane -e` output; patterns from config |

## Setup
Config `tmux_send`: `prompt_markers`, `blocked_patterns`, `placeholder_patterns`,
`busy_patterns`, `settle_s`, `verify_wait_s`, `max_enter_retries`. Defaults match Claude
Code's TUI (input box between two `───` rules, prompt `❯`). For another CLI, capture a
pane with `tmux capture-pane -e -p -t <s> | cat -v` and adjust the patterns.

```bash
bash harnesses/tmux_send/tmux_send.sh my-session "From the manager: the eval data moved to data/v2. Re-point your loader; don't touch the training config."
bash harnesses/tmux_send/tmux_send.sh my-session @msg.txt          # newlines are flattened
bash harnesses/tmux_send/tmux_send.sh my-session @msg.txt --clear  # only with the user's OK
```

Agents launched with `deploy_agent.sh` are non-interactive (`--print`); use
`deploy_agent.sh continue` for those, not this.

## Prompt snippets
Manager nudge (in `manager.nudges`):
```
Before sending text into a live agent's tmux pane, follow harnesses/tmux_send/README.md.
```
Rules the manager follows around the script:
```
- Pick the session by searching panes for the topic. More than one match or none: ask
  the user. Never guess.
- Make the message self-contained: who it's from, what to do, what not to touch.
  Several messages for one agent: combine them into one send.
- Report in one line: the session, that delivery was verified, and what the agent is
  doing now (quote the pane). Never say "sent" without the verify step.
```

## Failure modes
- **Autosuggestions mistaken for unsent text (2026-09-25).** Claude Code shows a dim
  suggestion in an empty input box. The manager treated it as pending input, which leads
  to refusing to send or wiping the box. Fix: `classify` tracks SGR dim state (`ESC[2m`) and
  ignores dim text; it needs `capture-pane -e` to see the attributes.
- **"Sent" without delivery.** `send-keys` with text types into the box and returns 0;
  the submit can be missing, or queued behind a running turn. Fix: verification is part
  of the script, and it needs both the box empty and the message's first words visible in
  the transcript.
- **Enter in the same `send-keys` call not taken as submit** by some sessions. Fix: text
  with `-l`, a pause, then `Enter` as its own call; up to 3 more Enters if the text is
  still in the box.
- **Raw newlines submitted half a message.** Fix: newlines are flattened to spaces before
  sending.
- **Long text collapsed into `[Pasted text #1 +N lines]`** and sat in the box. Fix:
  `verify` reports `pasted` and the script presses Enter again.
- **Typing into a permission menu.** Text sent while a "Do you want to proceed? ❯ 1. Yes"
  menu is up selects options. Fix: `blocked` patterns stop the send; the human answers.
- **Clobbering the user's draft.** The user may be typing into the same pane. Fix: real
  (non-dim) text in the box → refuse; `--clear` only after asking.
- **Detection is pattern-based.** A transcript line containing "Do you want to" in the
  last 15 lines reads as `blocked`. That errs toward refusing, which is the safe side.
