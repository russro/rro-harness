# What was tested, and how

Read this before you rely on something. "Stand-in" means that our tests play the other side as its documentation describes it.

| Part | State | Tested with |
|---|---|---|
| `engine/` queue, workers, sessions, retries, limits | working implementation, new, not in daily use | Tests on Linux; processes killed at five points of a job |
| `agents/process.py`, `Tree`: a stop ends everything a run has started | working implementation | Real processes on Linux and on GitHub's Macs; the real Claude Code on Linux only. Limits: top of the file |
| `ClaudeAgent` | working implementation | Real Claude Code 2.1.354 on Linux: session, message during a run, refused command, handover, Stop. Limit and login: stand-in |
| Cancel, voice, private answers, to-dos | working implementation, new | Tests with a chat in memory, also across restarts. To-do and private answer: real Claude Code. No real recording |
| `engine/routines.py` | working implementation, new | Tests: due once, outage, change of the clocks, broken file, checks that hang. A briefing by the real Claude Code. Not yet run for days |
| `CodexAgent` | implementation from documentation | Stand-in. The real codex-cli 0.180.0 accepts the command line, new and `resume`, up to its login check. **Never with a login**, so its events are untested |
| `chat/slack_app.py` | implementation from documentation | Stand-in only. **Never on a real workspace** |
| `chat/discord_app.py` | the same | Stand-in only. No edits, deletions or catching up yet |
| `chat/spare.py`, `chat/outgoing.py` | working implementation | Tests |
| `examples/minimal_bot.py` | **an example**, to read | Tests |
| Telegram core (`core/`) | in daily use where it comes from | See README.md |
| macOS | see below | GitHub runs the tests of `engine/`, `agents/` and `chat/` on macOS with each push. No real agent, Slack, launchd or sleep there |

## To try on a real Slack workspace
In a test channel, in this order. Each line names what we assumed.
1. A message, an answer, 👀 and ✅. Bolt acknowledges events by itself.
2. Bold text, a list, a table and a code block over 12,000 characters. The `markdown` block takes them, also together with buttons.
3. The status while it counts, then a question whose buttons go away. `chat.update` may replace a message that has a `markdown` block. If Slack answers `block_mismatch`, the older
   block is used, and the log says so.
4. Stop by button and by word, during a command that runs long.
5. Edit and delete a message before it is worked on, and during a run.
6. Turn the network off, write two messages, one of them in a thread, edit an older one, turn it on. Everything arrives within seconds after the connection is back.
   This rests on the `hello` that Slack sends on each new connection, and on `latest_reply` in the history.
7. Let it run for a day: Slack renews connections every few hours.
8. A picture and a file, both ways. `files.upload` doesn't say which message it became.
9. Four long jobs at once: does the status still count, or does the log speak of `ratelimited`?

10. Write in the channel and in a thread: each answer comes where the question was. Stop is in the channel for the first.
11. With a long job running in one thread, write in the channel: Cancel appears after a few seconds, takes back only that message, and the job goes on.
12. A recording made in Slack: its text reaches the agent (`voice: true`). Then say only "stop" during a job.
13. Ask for something private in a channel: it arrives as a direct message. Then without the scope `im:write`: the channel gets a note, not the content.
14. "Remind me to ...": `Saved as #1` appears. Restart the engine; the next briefing has it.
15. A routine a few minutes from now; `python -m engine --routines` shows `latest ok`. Stop the engine over its time and start it again: it is made up for once.

## To try on a Mac
1. `uv run pytest -q tests/test_engine.py tests/test_engine_people.py tests/test_stream_agents.py tests/test_process_tree.py tests/test_slack_catch_up.py`
2. Stop during a job that has started a program of its own; then `ps` must not show it. Also with a background job (`sleep 600 &`) from a command that is already over.
3. `kill -9` on the engine during a job, start it again: the old agent ends, the job starts again.
4. Close the lid for an hour with a job running, and with messages written meanwhile.
5. Start it with launchd (below), log out and in, restart the Mac.

Not tried by us. A LaunchAgent runs only while the person is logged in, and launchd gives it a short `PATH`, so name the folder of the agent's command:
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.example.rro-engine</string>
  <key>ProgramArguments</key><array>
    <string>/path/to/uv</string><string>run</string><string>--extra</string><string>slack</string>
    <string>python</string><string>-m</string><string>engine</string>
  </array>
  <key>WorkingDirectory</key><string>/path/to/rro-harness</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ExitTimeOut</key><integer>30</integer>
</dict></plist>
```
`ExitTimeOut` leaves time to end the agents properly. There is no memory limit on a Mac (`harnesses/mem_guard` needs systemd): keep `max_jobs` at 2 or 3.
