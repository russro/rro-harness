import os
import time

import pytest
import yaml

from harnesses.agent_dag import dag as D


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"state_dir": str(tmp_path / "state"), "log_dir": str(tmp_path / "logs")}))
    monkeypatch.setenv("RROH_CONFIG", str(cfg))
    proj = tmp_path / "my-project"
    (proj / "briefings").mkdir(parents=True)
    (proj / "results").mkdir()
    return proj


def spec(proj, **extra):
    return {
        "name": "t",
        "project_dir": str(proj),
        "nodes": [
            {"id": "a", "briefing": "briefings/a.md", "done": "results/A.md"},
            {"id": "b", "briefing": "briefings/b.md", "done": "results/B.md", "depends_on": ["a"],
             "verdict": "^VERDICT:"},
            {"id": "c", "briefing": "briefings/c.md", "done": "results/C*.md", "depends_on": ["a"]},
            {"id": "d", "briefing": "briefings/d.md", "done": "results/D.md", "depends_on": ["b", "c"]},
        ],
        **extra,
    }


CFG = {**D.DEFAULTS, "grace_s": 60, "max_hours": 1}
never = lambda d, n: False  # noqa: E731


def test_cycle_detected():
    assert D.find_cycle({"a": ["b"], "b": ["c"], "c": ["a"]}) == ["a", "b", "c", "a"]
    assert D.find_cycle({"a": ["a"]}) == ["a", "a"]
    assert D.find_cycle({"a": [], "b": ["a"], "c": ["a", "b"]}) is None


def test_parse_rejects_bad_specs(env):
    s = spec(env)
    s["nodes"][0]["depends_on"] = ["d"]
    with pytest.raises(D.DagError, match="cycle"):
        D.parse(s)
    s = spec(env)
    s["nodes"][1]["depends_on"] = ["nope"]
    with pytest.raises(D.DagError, match="unknown"):
        D.parse(s)
    s = spec(env)
    s["nodes"][0]["typo_key"] = 1
    with pytest.raises(D.DagError, match="bad node"):
        D.parse(s)


def test_ready_follows_deps_and_done_rules(env):
    dag = D.parse(spec(env))
    st = D.compute_states(dag, running=never, cfg=CFG)
    assert D.ready_nodes(st) == ["a"]

    (env / "results/A.md").write_text("done")
    st = D.compute_states(dag, running=never, cfg=CFG)
    assert sorted(D.ready_nodes(st)) == ["b", "c"]

    # b's file exists but has no VERDICT line yet (partial write): not done
    (env / "results/B.md").write_text("halfway through\n")
    (env / "results/C_final.md").write_text("ok")
    st = D.compute_states(dag, running=never, cfg=CFG)
    assert not st["b"].done and st["c"].done
    assert "d" not in D.ready_nodes(st)

    (env / "results/B.md").write_text("result\nVERDICT: pass\n")
    st = D.compute_states(dag, running=never, cfg=CFG)
    assert D.ready_nodes(st) == ["d"]


def test_marker_blocks_relaunch_and_capacity(env):
    dag = D.parse(spec(env, capacity=1))
    (env / "results/A.md").write_text("done")
    st = D.compute_states(dag, running=never, cfg=CFG)
    assert D.launch_plan(dag, st, CFG) == ["b"]  # capacity 1

    mdir = D.marker_dir(dag)
    mdir.mkdir(parents=True)
    (mdir / "b.deployed").write_text("x")
    st = D.compute_states(dag, running=lambda d, n: n.id == "b", cfg=CFG)
    assert st["b"].running and not st["b"].ready
    assert D.launch_plan(dag, st, CFG) == []  # b holds the only slot


def test_silent_failure_and_stuck(env):
    dag = D.parse(spec(env))
    mdir = D.marker_dir(dag)
    mdir.mkdir(parents=True)
    m = mdir / "a.deployed"
    m.write_text("x")
    old = time.time() - 2 * 3600
    os.utime(m, (old, old))

    st = D.compute_states(dag, running=never, cfg=CFG)
    assert st["a"].silent_failure and not st["a"].stuck
    st = D.compute_states(dag, running=lambda d, n: True, cfg=CFG)
    assert st["a"].stuck and not st["a"].silent_failure
    assert len(D.alerts(dag, st)) == 1

    # audit #19: the age in the text changes every tick; dedupe on node + kind + date
    assert len(D.unsent_today(dag, st, today="2026-01-01")) == 1
    os.utime(m, (old - 360, old - 360))  # 0.1h older: different text
    st = D.compute_states(dag, running=lambda d, n: True, cfg=CFG)
    assert D.unsent_today(dag, st, today="2026-01-01") == []
    assert len(D.unsent_today(dag, st, today="2026-01-02")) == 1

    # within the grace window a missing session is not yet a failure
    m.touch()
    st = D.compute_states(dag, running=never, cfg=CFG)
    assert not st["a"].silent_failure


def test_launch_writes_marker_only_on_success(env, tmp_path):
    from loguru import logger
    dag = D.parse(spec(env))
    (env / "briefings/a.md").write_text("task")
    calls = tmp_path / "calls.txt"
    ok = tmp_path / "ok.sh"
    ok.write_text(f'echo "$@" >> {calls}\n')
    bad = tmp_path / "bad.sh"
    bad.write_text("exit 1\n")

    assert not D.launch(dag, "a", {**CFG, "deploy_script": str(bad)}, logger)
    assert not (D.marker_dir(dag) / "a.deployed").exists()
    assert D.launch(dag, "a", {**CFG, "deploy_script": str(ok)}, logger)
    assert (D.marker_dir(dag) / "a.deployed").exists()
    assert calls.read_text().split() == ["deploy", "my-project", "a", f"@{env / 'briefings/a.md'}", "--dir", str(env)]


def test_example_spec_is_valid():
    D.load(D.config.REPO_ROOT / "harnesses/agent_dag/example_dag.yaml")
