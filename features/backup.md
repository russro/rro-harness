# Backup

**What people see.** Nothing on good nights but a line. A 🔴 when it failed, when no good one is there for 36 hours, or
when suddenly many files are gone.

**Why.** Agents delete and overwrite files. Git has the code, but not databases, data and downloads.

**How it works.** `harnesses/standup_push/restic_backup.sh`, every night by cron:
1. `backup_guard.py` compares the list of files with the last one. Many gone or shrunk: alarm, and tonight nothing old is thinned out.
2. `databases.py copy` makes complete copies of live SQLite databases.
3. restic makes an encrypted snapshot. Then old ones are thinned out, and the store is checked every week.
4. `databases.py drill` restores the copies from the newest snapshot and checks each one. Run it once a month.

**What went wrong**
- *A mirror copied the damage.* With `sync`, a file deleted here is deleted there. Use snapshots.
- *A copied database was broken*, since recent writes are in a second file. Use SQLite's own backup function.
- *A folder was in no backup at all*, and nobody knew. List what is left out, with the reason, and look at the list.
- *A backup nobody has restored* is a hope. Try it.

**Build your own.** Keep the password for the backup somewhere that isn't in the backup and isn't on that machine.

**On Slack.** Only the messages go through the chat app. Ask your company where backups may be stored.
