# Goals for recurring jobs

**What people see.** At first a table: what a recurring job should reach, by when, and how one knows. Later a message only when something is
late or due soon. When all goals are reached, the agent asks: "This did what it was for. Shall I stop it?"

**Why.** Recurring jobs outlive their purpose. A nightly review that nobody reads any more costs the same each night, and nobody is asked whether to end it.

**How it works.** A file `goals.md` holds a table with due date, track, goal, who, status. A script looks at it on a schedule, **without AI**, and
wakes the agent only if there is a reason: something is late, due soon or reached, or one of the jobs it started has ended.
Once nothing is open and no job runs, nobody is woken any more. `harnesses/goals` is that script. It is new: the idea ran for one agent first. A job that runs for ever, such as a backup, needs no goals.

**What went wrong**
- *Broken tables passed as "nothing to do":* an empty file, a missing date, an indented row, a row that had lost its first `|`. What can't be read must wake
  the agent to repair it. Test the script with broken files, not only with good ones.
- *The last goal was reached, and silence followed.* That is the moment of the review. Keep asking until the agent has moved the rows below `## Closed`.

**Watch out for**
- *"Check that it works" is no goal.* Write what one can look at: a number, a file, an answer from a person.
- *Who may drop a goal.* The agent may say "done" after checking; dropping one is up to the person.

**Build your own.** The table and the script fit into 150 lines. Begin with one job that has been running for too long.

**On Slack.** The same. A list or canvas in Slack looks nicer, but a file in the agent's folder can be read by the script without a token.
