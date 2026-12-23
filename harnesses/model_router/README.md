# Model router

Picks a model per session by simple rules, and writes down each choice and how it went. The page behind it: `features/model_router.md`.

```bash
echo '[{"content": "good morning", "message_id": 7, "chat_id": 1}]' | python harnesses/model_router/router.py pick opus ""   # sonnet - a short message
python harnesses/model_router/router.py ran run.jsonl ok        # after the run, with Claude Code's stream-json output
```

| Setting (environment) | Meaning |
|---|---|
| `ROUTER_DIR` | where `state.json` and `log.jsonl` go (default `data/router`) |
| `ROUTER_SMALL` | name of the small model (default `sonnet`) |
| `PLAN_TIGHT` | not empty: scheduled jobs go to the small model |
| `ROUTER_USED` | for a trial that only takes notes: what really ran |

The large model is the first argument of `pick`; the second is the session that goes on, or empty. The rules are English words at the top of the file: replace them with those of your people.

**State:** used with one agent for a short time, with a replay over a week of messages before that. Not wired into `core/manager_loop.py`.
