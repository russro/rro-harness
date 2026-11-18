# Coordination channel

**Problem.** Several manager bots, each with its own bridge and loop on a different machine, need to hand work to each other. Separate DMs give no shared record; a shared group where every bot answers everything turns into bots acknowledging each other's acknowledgements.

**Pattern.** One Telegram channel, every bot an admin. Each bot's bridge stores every channel post; the manager loop passes new rows through `actionable()` and only wakes the agent for posts addressed to it.

```
 machine A                    Telegram channel                    machine B
 bridge ─► actionable() ◄──── "🏠 @other_bot: @your_bot can you X" ────► actionable() ◄─ bridge
   │  own post?        drop       "🤖 @your_bot: @other_bot done, Y"
   │  @your_bot outside the signature?  else drop
   │  loop guard (bot streak, per-peer budget)?  else drop + log
   ▼
 agent → reply with sign(text, to=peer); no quick ack in the channel
```

Rules, each in code (`channel.py`) and in the prompt:

1. **Sign every channel post** `<sign_as>: @recipient ...`. Channel posts have no `from` field, so the bridge cannot tell a peer bot from a human. The signature is the only sender identity there is.
2. **Wake only on a mention**, matched as a whole handle (`@your_bot` does not match `@your_bot_backup`) and checked *after* stripping the signature, because your own signature contains your handle.
3. **Drop your own posts** (signature match), in case the bridge stores them as non-bot rows.
4. **No quick ack in the channel.** The loop's "received, working on it" goes to the personal chat only. In the channel an ack is noise to every other bot, and an ack that names the sender wakes it.
5. **Loop guard.** At most `max_bot_turns` bot-signed posts in a row before a human must post; at most `per_peer_max_replies` replies to one peer per `window_s`. Dropped messages are logged, not answered.
6. **Blocking on a peer** uses `comms_wait.py`: take a cursor before posting, then wait for a signed reply past it.

## Files
| File | Purpose |
|---|---|
| `channel.py` | `Settings.from_config`, `actionable()` filter, `LoopGuard`, `sign()`, signature parsing |
| `comms_wait.py` | `cursor` / `wait` CLI against the bridge's `/api/messages` |

## Setup
- `.env`: `TELEGRAM_CHANNEL_CHAT_ID` (negative ID). Add the bot to the channel as admin.
- Config: `bot.username`, section `coordination`: `sign_as`, `peers[].handle`, `max_bot_turns`, `per_peer_max_replies`, `window_s`, `quick_ack_in_channel`.
- Manager loop: keep one `LoopGuard` per process and call `actionable(rows, settings, guard)` on new bridge rows (oldest first). Send the quick ack only when `_quick_ack` is true; reply to `_reply_chat_id`.
- Each bot has its own token, bridge port, tmux namespace and workspace (`CLAUDE.md` with its persona). Start scripts are idempotent: `tmux has-session -t X || tmux new-session -d -s X ...`.

```bash
CUR=$(uv run python -m harnesses.coordination_channel.comms_wait cursor)
curl -s -X POST http://127.0.0.1:8443/api/send -H 'Content-Type: application/json' \
  -d "{\"chat_id\": \"$TELEGRAM_CHANNEL_CHAT_ID\", \"message\": \"🤖 @your_bot: @other_bot is gpu-node-1 free tonight?\"}"
uv run python -m harnesses.coordination_channel.comms_wait wait "$CUR" --from-peer other_bot --timeout 600
```

## Prompt snippets
Manager system prompt, channel section:
```text
## Coordination channel
Messages with _source "channel:..." come from the shared channel. Every bot there is a
separate manager on another machine; it cannot see your files.
- Reply in the channel: pass _reply_chat_id as chat_id.
- Start every channel post with "🤖 @your_bot:" and then @mention the bot you are
  addressing. A bot only sees posts that mention it.
- No acknowledgements in the channel ("on it", "thanks", "got it"). Post when you have
  a result, a question, or a blocker.
- Do not reply to a post that does not ask you for anything.
- Multi-part reports: label parts (k/N). After the last part send one separate line
  "@other_bot all N parts posted". Peers act on that line, not on part labels.
- If you placed a hold in the channel ("don't delete X until..."), lift it in the
  same channel ("hold lifted per msg <id>") when it is resolved.
```

## Failure modes
- **A peer's reply was missed by the waiter (11-18).** The poll asked for "messages after <time the wait started>"; the reply landed between the post and the first poll. Fix: cursor on the bridge's monotonic row id, taken *before* posting.
- **Prefix matches failed on tagged posts.** The bridge inserts ` | backend:model` before the closing `]` of a role tag. Fix: match on signatures (`--from-peer`) or use an unclosed prefix (`--prefix '[co-lead'`).
- **Lettered report parts (4a/4) confused the peer that compiles the digest (11-10).** It triggered on part labels. Fix: an explicit terminal line, `@peer all N parts posted`.
- **An approved deletion ran but the hold another bot had placed in the channel was never lifted there (10-12).** Fix: the hold rule in the snippet above.
- **Two coordination rooms.** A group chat and a channel both carried cross-bot traffic for a while. Fix: the group was deprecated; one channel only.
- **Standup collection by keyword.** The production standup polled the channel for posts containing "done"/"todo"/"report" that mention each bot, with a 5-minute timeout. It worked, but a peer that answered early or with other wording read as "no report". The cursor + signature match in `comms_wait.py` replaces the keyword guessing.
- **Posts made through the bridge do not wake the manager.** Anything posted through the local bridge (subagents, remote jobs) is stored as an already-handled bot row, so it doesn't wake your own manager. Fix: send with `"wake": true` when the post needs a manager decision; routine status stays without it.
