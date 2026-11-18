"""Agent DAG: launch agent tasks once their dependencies are done.

A node is DONE when its `done` glob (relative to project_dir) matches a file that is
at least `min_bytes` long and, if `verdict` is set, contains a line matching it.
A session exiting is never evidence of completion.

A node is DEPLOYED once its marker exists: <state_dir>/agent_dag/<dag name>/<node>.deployed
(written after deploy_agent.sh returns 0). Markers are what stop a node launching twice.

    uv run python -m harnesses.agent_dag.dag validate SPEC
    uv run python -m harnesses.agent_dag.dag status   SPEC          # JSON per node
    uv run python -m harnesses.agent_dag.dag scan     SPEC [--launch]
    uv run python -m harnesses.agent_dag.dag watchdog SPEC          # prints alerts, exit 3 if any
    uv run python -m harnesses.agent_dag.dag watchdog SPEC --once-per-day   # only alerts not sent today
    uv run python -m harnesses.agent_dag.dag reset    SPEC NODE     # delete marker → relaunchable
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import yaml

from core import config

DEFAULTS = {
    "deploy_script": "harnesses/deploy_agent/deploy_agent.sh",
    "capacity": 2,
    "max_launches_per_tick": 2,
    "grace_s": 180,
    "max_hours": 24,
}


def settings() -> dict:
    return {**DEFAULTS, **(config.get("agent_dag") or {})}


# --------------------------------------------------------------------------- spec


@dataclass
class Node:
    id: str
    role: str
    briefing: str
    done: str
    depends_on: list[str] = field(default_factory=list)
    verdict: str | None = None
    min_bytes: int = 1
    max_hours: float | None = None
    backend: str | None = None
    model: str | None = None


@dataclass
class Dag:
    name: str
    project_dir: Path
    nodes: dict[str, Node]
    capacity: int | None = None
    project: str = ""  # name used in tmux session names; default: project_dir's basename

    def __post_init__(self):
        self.project = self.project or self.project_dir.name


class DagError(ValueError):
    pass


def parse(spec: dict) -> Dag:
    if not spec.get("name") or not spec.get("nodes"):
        raise DagError("spec needs `name` and `nodes`")
    nodes: dict[str, Node] = {}
    for raw in spec["nodes"]:
        raw = dict(raw)
        raw.setdefault("role", raw.get("id"))
        try:
            n = Node(**raw)
        except TypeError as e:
            raise DagError(f"bad node {raw.get('id')!r}: {e}") from e
        if n.id in nodes:
            raise DagError(f"duplicate node id {n.id!r}")
        nodes[n.id] = n
    for n in nodes.values():
        missing = [d for d in n.depends_on if d not in nodes]
        if missing:
            raise DagError(f"node {n.id!r} depends on unknown {missing}")
    cycle = find_cycle({n.id: n.depends_on for n in nodes.values()})
    if cycle:
        raise DagError("cycle: " + " -> ".join(cycle))
    return Dag(spec["name"], config.resolve_path(spec.get("project_dir", ".")), nodes, spec.get("capacity"),
               spec.get("project", ""))


def load(path: Path) -> Dag:
    return parse(yaml.safe_load(Path(path).read_text()))


def find_cycle(deps: dict[str, list[str]]) -> list[str] | None:
    """Return one cycle as [a, b, ..., a], or None. Iterative DFS, three colours."""
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in deps:
        if color[root] != WHITE:
            continue
        stack: list[tuple[str, int]] = [(root, 0)]
        path: list[str] = []
        while stack:
            node, i = stack.pop()
            if i == 0:
                color[node] = GREY
                path.append(node)
            kids = deps.get(node, [])
            if i < len(kids):
                stack.append((node, i + 1))
                kid = kids[i]
                if color.get(kid) == GREY:
                    return path[path.index(kid):] + [kid]
                if color.get(kid) == WHITE:
                    stack.append((kid, 0))
            else:
                color[node] = BLACK
                path.pop()
    return None


def topo_order(dag: Dag) -> list[str]:
    order, seen = [], set()

    def visit(nid: str) -> None:
        if nid in seen:
            return
        seen.add(nid)
        for d in dag.nodes[nid].depends_on:
            visit(d)
        order.append(nid)

    for nid in dag.nodes:
        visit(nid)
    return order


# --------------------------------------------------------------------------- state


@dataclass
class NodeState:
    id: str
    done: bool
    deployed: bool
    running: bool
    deployed_age_s: float | None
    done_file: str | None
    ready: bool = False
    silent_failure: bool = False
    stuck: bool = False


def marker_dir(dag: Dag) -> Path:
    return config.path("state_dir", "state") / "agent_dag" / dag.name


def is_done(dag: Dag, node: Node) -> str | None:
    """Path of the file that proves `node` finished, else None."""
    for p in sorted(dag.project_dir.glob(node.done)):
        if not p.is_file() or p.stat().st_size < node.min_bytes:
            continue
        if node.verdict and not re.search(node.verdict, p.read_text(errors="replace"), re.M):
            continue
        return str(p)
    return None


def tmux_running(prefix: str) -> bool:
    """True if a tmux session named <prefix>* has a live agent process (not a bare shell)."""
    out = subprocess.run(["tmux", "ls", "-F", "#{session_name}"], capture_output=True, text=True).stdout
    for s in out.split():
        if not s.startswith(prefix):
            continue
        pane = subprocess.run(["tmux", "list-panes", "-t", s, "-F", "#{pane_pid} #{pane_current_command}"],
                              capture_output=True, text=True).stdout.split()
        if len(pane) < 2:
            continue
        pid, cmd = pane[0], pane[1]
        if cmd not in {"bash", "sh", "zsh", "fish"}:
            return True
        if subprocess.run(["pgrep", "-P", pid], capture_output=True).returncode == 0:
            return True
    return False


def session_prefix(dag: Dag, node: Node) -> str:
    return f"{config.get('deploy.session_prefix', 'agt')}-{dag.project}-{node.role}-"


def compute_states(dag: Dag, running: Callable[[Dag, Node], bool] | None = None,
                   now: float | None = None, cfg: dict | None = None) -> dict[str, NodeState]:
    cfg = cfg or settings()
    now = time.time() if now is None else now
    running = running or (lambda d, n: tmux_running(session_prefix(d, n)))
    mdir = marker_dir(dag)
    states: dict[str, NodeState] = {}
    for nid in topo_order(dag):
        node = dag.nodes[nid]
        marker = mdir / f"{nid}.deployed"
        done_file = is_done(dag, node)
        deployed = marker.exists()
        age = now - marker.stat().st_mtime if deployed else None
        st = NodeState(nid, done_file is not None, deployed, deployed and not done_file and running(dag, node),
                       age, done_file)
        st.ready = (not st.done and not st.deployed
                    and all(states[d].done for d in node.depends_on))
        past_grace = age is not None and age > cfg["grace_s"]
        st.silent_failure = st.deployed and not st.done and not st.running and past_grace
        max_h = node.max_hours or cfg["max_hours"]
        st.stuck = st.running and age is not None and age > max_h * 3600
        states[nid] = st
    return states


def ready_nodes(states: dict[str, NodeState]) -> list[str]:
    return [nid for nid, s in states.items() if s.ready]


def launch_plan(dag: Dag, states: dict[str, NodeState], cfg: dict | None = None) -> list[str]:
    """Ready nodes to launch now, bounded by capacity and per-tick cap."""
    cfg = cfg or settings()
    cap = dag.capacity or cfg["capacity"]
    n_running = sum(s.running for s in states.values())
    room = max(0, min(cap - n_running, cfg["max_launches_per_tick"]))
    return ready_nodes(states)[:room]


# --------------------------------------------------------------------------- actions


def launch(dag: Dag, nid: str, cfg: dict, log) -> bool:
    node = dag.nodes[nid]
    script = config.resolve_path(cfg["deploy_script"])
    briefing = dag.project_dir / node.briefing
    if not briefing.is_file():
        log.error(f"{nid}: briefing missing: {briefing}")
        return False
    # deploy_agent.sh deploy <project> <role> @<task file> --dir <project dir> [--backend B] [--model M]
    cmd = ["bash", str(script), "deploy", dag.project, node.role, f"@{briefing}", "--dir", str(dag.project_dir)]
    cmd += ["--backend", node.backend] if node.backend else []
    cmd += ["--model", node.model] if node.model else []
    log.info(f"launch {nid}: {' '.join(cmd)}")
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        log.error(f"{nid}: deploy_agent.sh exited {rc}; no marker written")
        return False
    mdir = marker_dir(dag)
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{nid}.deployed").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()))
    return True


def keyed_alerts(dag: Dag, states: dict[str, NodeState]) -> list[tuple[str, str]]:
    """(dedupe key, text). The key is node + kind only: the text carries the age, which
    changes every tick, so it must not be part of the key."""
    out = []
    for nid, s in states.items():
        if s.silent_failure:
            out.append((f"{nid}.silent", f"[agent-dag {dag.name}] {nid}: session gone, no done file "
                        f"({dag.nodes[nid].done}). Check the agent log; `dag reset` to relaunch."))
        if s.stuck:
            out.append((f"{nid}.stuck",
                        f"[agent-dag {dag.name}] {nid}: running {s.deployed_age_s / 3600:.1f}h, over its limit."))
    return out


def alerts(dag: Dag, states: dict[str, NodeState]) -> list[str]:
    return [text for _, text in keyed_alerts(dag, states)]


def unsent_today(dag: Dag, states: dict[str, NodeState], today: str | None = None) -> list[str]:
    """Alerts not yet sent today (one per node per kind per day); records them as sent."""
    today = today or time.strftime("%Y-%m-%d")
    mdir = marker_dir(dag)
    mdir.mkdir(parents=True, exist_ok=True)
    out = []
    for key, text in keyed_alerts(dag, states):
        flag = mdir / f".alerted_{today}_{key}"
        if not flag.exists():
            flag.touch()
            out.append(text)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["validate", "status", "scan", "watchdog", "reset"])
    ap.add_argument("spec", type=Path)
    ap.add_argument("node", nargs="?")
    ap.add_argument("--launch", action="store_true", help="scan: actually call deploy_agent.sh")
    ap.add_argument("--once-per-day", action="store_true",
                    help="watchdog: print only alerts not already printed today (node + kind)")
    a = ap.parse_args(argv)

    from core.log import setup
    log = setup("agent_dag")
    try:
        dag = load(a.spec)
    except DagError as e:
        print(f"invalid DAG: {e}", file=sys.stderr)
        return 2
    if a.cmd == "validate":
        print(f"ok: {len(dag.nodes)} nodes, order: {' '.join(topo_order(dag))}")
        return 0
    if a.cmd == "reset":
        if a.node not in dag.nodes:
            print(f"unknown node {a.node!r}", file=sys.stderr)
            return 2
        (marker_dir(dag) / f"{a.node}.deployed").unlink(missing_ok=True)
        log.info(f"reset {a.node}")
        return 0

    cfg = settings()
    states = compute_states(dag, cfg=cfg)
    if a.cmd == "status":
        print(json.dumps([asdict(s) for s in states.values()], indent=1))
        return 0
    if a.cmd == "watchdog":
        lines = unsent_today(dag, states) if a.once_per_day else alerts(dag, states)
        print("\n".join(lines))
        return 3 if lines else 0
    plan = launch_plan(dag, states, cfg)
    done = sum(s.done for s in states.values())
    log.info(f"{dag.name}: {done}/{len(states)} done, running={[n for n, s in states.items() if s.running]}, "
             f"ready={ready_nodes(states)}, plan={plan}")
    if not a.launch:
        print(" ".join(plan))
        return 0
    launched = [nid for nid in plan if launch(dag, nid, cfg, log)]
    print(" ".join(launched))
    return 0 if len(launched) == len(plan) else 1


if __name__ == "__main__":
    raise SystemExit(main())
