"""Goals and their check-in: what wakes the agent, what doesn't, and that nothing unreadable passes for "nothing to do"."""
import datetime as dt

import pytest

from harnesses.goals import goals

NOW = dt.datetime(2026, 12, 23, 11, 30)
HEAD = "# T\n\n| Due | Track | Goal | Who | Status |\n|---|---|---|---|---|\n"


def row(day, track, goal, status="open"):
    return f"| 2026-12-{day:02} | {track} | {goal} | manager | {status} |\n"


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Runs a check-in on this table; returns the messages the agent got."""
    def go(table, *options, now=NOW, jobs=None, to=("--to", "waker")):
        (tmp_path / "goals.md").write_text(table)
        if jobs is not None:
            (tmp_path / "jobs").write_text(jobs)
            options += ("--jobs", f"cat {tmp_path / 'jobs'}")
        sent = []
        monkeypatch.setattr(goals, "wake", lambda *a: sent.append(a) or True)
        assert goals.main([str(tmp_path / "goals.md"), *to, *options], now) == 0
        assert all(a[1:] == ("waker",) for a in sent)
        return [a[0] for a in sent]
    return go


def test_names_late_soon_and_finished(run):
    [text] = run(HEAD + row(20, "A", "one") + row(26, "A", "two") + row(27, "A", "three") + row(1, "B", "four", "done")
                 + row(2, "B", "five", "dropped") + "\n## Closed\n" + row(1, "C", "six"))
    late, rest = text.split("Due by 12-26")
    assert "one" in late and "two" in rest and "three" not in text and "six" not in text
    assert rest.endswith("whether to stop: B.")


def test_soon_is_a_setting(run):
    assert "three" in run(HEAD + row(27, "A", "three"), "--soon", "4")[0]


@pytest.mark.parametrize("bad", [row(20, "A", "one", "nearly"), "| 2026-12-20 | A | open |\n", "| 2026-13-01 | A | x | me | open |\n", "| soon | A | x | me | open |\n",
                                 "|  | A | x | me | open |\n", "| - | A | x | me | open |\n", "  | 2026-13-01 | A | x | me | open |\n"])
def test_unreadable_row_wakes_the_agent(run, bad):
    assert "repair" in run(HEAD + row(1, "A", "x", "done") + bad)[0]


@pytest.mark.parametrize("text", ["", "# Goals\n", "\n## Closed\n" + HEAD + row(1, "A", "x")])
def test_a_file_without_the_table_is_not_nothing_to_do(run, text):
    assert "repair" in run(text)[0]


@pytest.mark.parametrize("line", ["  " + row(20, "A", "one"), row(20, "A", "one")[2:]])
def test_an_indented_row_or_one_without_its_first_bar_counts(run, line):
    assert "Late: 12-20 A: one" in run(HEAD + line)[0]


def test_the_last_reached_goal_still_gets_its_review(run):
    assert "whether to stop: A." in run(HEAD + row(1, "A", "x", "done"))[0]


def test_missing_table_wakes_the_agent(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(goals, "wake", lambda *a: sent.append(a[0]) or True)
    assert goals.main([str(tmp_path / "none.md"), "--to", "waker"], NOW) == 0 and "repair" in sent[0]


@pytest.mark.parametrize("table, jobs, wakes", [("", "", 0), ("\n## Closed\n" + row(1, "A", "x", "done"), "", 0), ("", "running a", 1), ("", "ended a", 1), (row(30, "A", "x"), "", 1)])
def test_stops_by_itself_when_nothing_is_left(run, table, jobs, wakes):
    assert len(run(HEAD + table, jobs=jobs)) == wakes


@pytest.mark.parametrize("hour, jobs, wakes", [(11, "running a", 0), (10, "running a", 1), (11, "", 1), (11, "running a\nended b", 1)])
def test_between_full_hours_only_with_something_to_pick_up(run, hour, jobs, wakes):
    assert len(run(HEAD + row(30, "A", "x"), "--full-hours", "2,10", now=NOW.replace(hour=hour), jobs=jobs)) == wakes


@pytest.mark.parametrize("command", ["false", "echo what", "no-such-command-here"])
def test_broken_job_list_is_not_no_jobs(run, command):
    assert "can't be listed" in run(HEAD, "--jobs", command)[0]


def test_without_a_command_it_only_prints(run, capsys):
    assert run(HEAD + row(20, "A", "one"), to=()) == [] and "Late: 12-20 A: one" in capsys.readouterr().out


def test_wake_hands_the_message_over_and_tries_again(tmp_path):
    script = tmp_path / "waker.sh"
    script.write_text('cat > "$0.got"; [ -e "$0.second" ] || { touch "$0.second"; exit 1; }')  # fails the first time
    assert goals.wake("it's; $(late)\n", f"sh {script}", waits=(0, 0))
    assert (tmp_path / "waker.sh.got").read_text() == "it's; $(late)\n"
    assert not goals.wake("x", "no-such-command-here", waits=(0, 0))
