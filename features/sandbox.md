# A sandbox for each agent

**What people see.** Nothing. If something is out of reach, their agent says what it would need.

**Why.** Whoever can write to an agent has a shell with its rights. If agents belong to different people, one must not read another's files, by accident or because a
web page told it to.

**How it works.** On Linux, `bwrap`: the agent sees its own folder, the shared code read-only, the system's programs, and a home folder and `/tmp` of its own. Not the others'
files or processes, no cron, docker or sudo. Memory and processors are limited by a systemd slice. Local ports are closed except a short list.
Everything of the agent runs in there: bridge, loop, background jobs. If a part can't be set up, nothing starts.

**What went wrong**
- *Something outside ran what the agent can write.* A cron job that calls a script in the agent's folder undoes the sandbox. Run it inside too.
- *Links.* What the agent leaves for the outside can be a link or a pipe that never ends. Open such files with care: no links, no waiting.
- *One login for all.* A token inside the sandbox can be read by the agent. Give it one that you can revoke alone.
- *A shared repository brings everything along.* A partial clone that leaves out other people's folders fetches them after all as soon as git compares files: `git log -p`, `git grep` on a commit, `git diff --stat`, and a plain `git pull` for its summary (`git config merge.stat false` stops that one). What a machine must not have belongs in a repository of its own.
- *Local services without a password*, a model server or a database, are open to everybody who reaches the port.

**Build your own.** Start with a user account per agent; that is most of it. Test by trying to break out: read a neighbour's file, see its processes, call its port.

**On Slack.** The same. A company will have a platform for this: ask before you build one.
