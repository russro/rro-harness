"""Stands in for an agent's command in tests: speaks the JSON lines of Claude Code or Codex, needs no network and no AI.

The prompt says what to do: SLOW waits, LIMIT/LOGIN/FAIL end that way, CHILD starts a program that ignores SIGTERM and holds the output open.
"""
import json
import os
import subprocess
import sys
import time


def say(**e):
    print(json.dumps(e), flush=True)


def claude():
    session = sys.argv[sys.argv.index("--resume") + 1] if "--resume" in sys.argv else f"new-{os.getpid()}"
    say(type="system", subtype="init", session_id=session)
    for line in sys.stdin:
        content = json.loads(line)["message"]["content"]
        text = content[0]["text"]
        say(type="user", isReplay=True, session_id=session, message={"content": content})
        if "CHILD" in text:
            subprocess.Popen(["sh", "-c", "trap '' TERM; echo $$ > child.pid; while :; do sleep 0.1; done"])
            while not os.path.exists("child.pid") or not open("child.pid").read().strip():
                time.sleep(0.01)
        if "LIMIT" in text:
            say(type="rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": 4000000000})
            say(type="result", is_error=True, api_error_status=429, result="You've hit your limit")
            sys.exit(1)
        if "LOGIN" in text:
            say(type="result", is_error=True, api_error_status=401, result="Please run /login")
            sys.exit(1)
        if "FAIL" in text:
            print("something broke", file=sys.stderr)
            sys.exit(3)
        say(type="assistant", message={"usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5},
                                       "content": [{"type": "tool_use", "name": "Bash", "input": {"description": "Look around"}}]})
        if "SLOW" in text:
            time.sleep(1)
        if "HANG" in text:
            time.sleep(60)
        say(type="result", is_error=False, result=f"did: {text.splitlines()[-1][-40:]}", modelUsage={"m": {"contextWindow": 1000}})


def codex():
    session = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else "thread-1"
    text = sys.stdin.read()
    if "LOGIN" in text:  # as codex-cli 0.180.0 does it
        sys.exit("Error: Not logged in. Run `codex login` or set CODEX_API_KEY.")
    say(type="thread.started", thread_id=session)
    say(type="turn.started")
    say(type="item.started", item={"type": "command_execution"})
    say(type="item.completed", item={"type": "agent_message", "text": "I'll look"})
    if "LIMIT" in text:
        say(type="turn.failed", error={"message": "You've hit your usage limit"})
        sys.exit(1)
    say(type="item.completed", item={"type": "agent_message", "text": f"rate limit is a topic: {text}"})
    say(type="turn.completed", usage={"input_tokens": 24763, "output_tokens": 122})


if __name__ == "__main__":
    codex() if "exec" in sys.argv else claude()
