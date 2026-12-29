"""Stop the check at any moment, in any way, and it still finishes the job without losing or repeating a finished line."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evals.cases import demo_case
from recoup import sample
from recoup.agent import Audit
from recoup.documents import Library
from recoup.engine import EngineStopped
from recoup.runs import Run
from recoup.tracing import Tracing
from tests.scripted import Scripted

RIGHT = {"subtotal": "1558.55", "dispute": "335.02", "ask": "0.00", "pay": "1223.53"}


@pytest.fixture
def papers(tmp_path):
    sample.reset(tmp_path / "suppliers")
    return Library.load(tmp_path / "suppliers" / sample.SUPPLIER)


def model():
    return Scripted(demo_case(sample.documents()))


def verdicts(events):
    return [(e["line_no"], e["claim"]) for e in events if e["type"] == "verdict"]


def never_rewrites_history(requests):
    """Claude rejects a request that changes earlier messages, so a resumed conversation may only grow."""
    bare = [[json.dumps(strip(m)) for m in r["messages"]] for r in requests]
    return all(b[:len(a)] == a for a, b in zip(bare, bare[1:]) if len(b) >= len(a))


def strip(m):
    return {"role": m["role"], "content": [{k: v for k, v in b.items() if k != "cache_control"} for b in m["content"]]}


@pytest.mark.parametrize("when, moment", [("before", "read_document"), ("after", "read_document"), ("before", "set_plan"),
                                          ("after", "set_plan"), ("before", "dispute"), ("after", "dispute"), ("before", "finish")])
def test_the_agent_process_is_killed(when, moment, papers, tmp_path):
    """Killed while a tool is being called, with its result either not yet saved or saved but never delivered."""
    claude, hits = model(), []

    class Fragile(Audit):
        def _call(self, call):
            first = call["name"] == moment and not hits
            if first:
                hits.append(1)
            if first and when == "before":
                self.engine.process.kill()
                raise EngineStopped
            text = super()._call(call)
            if first:
                self.engine.process.kill()
            return text

    events = []
    emit = lambda kind, data: events.append({"type": kind, **data})
    with pytest.raises(EngineStopped):
        Fragile(papers, "INV-2041", [], claude, Tracing(tmp_path / "run"), emit).run()
    audit = Audit(papers, "INV-2041", [], claude, Tracing(tmp_path / "run"), emit).run()
    assert audit.done and audit.result()["totals"] == RIGHT
    assert len(verdicts(events)) == len(set(verdicts(events))) == 7  # no finished line was lost, and none was done twice
    assert audit.stats["rejected"] == 0 and never_rewrites_history(claude.requests)
    assert any(e["type"] == "resumed" for e in events)


@pytest.mark.parametrize("gone", (False, True))  # True: the process is fully gone before its answer is sent, as often on Windows
def test_stop_and_continue(gone, papers, tmp_path):
    claude, run = model(), Run.create(tmp_path / "runs", papers.supplier, "INV-2041")
    emit = run.emit

    def stop_at_the_third_line(kind, data):
        emit(kind, data)
        if kind == "verdict" and data["line_no"] == 3:
            run.stop()
            if gone:
                run.audit.engine.process.wait()

    run.emit = stop_at_the_third_line
    run.begin()
    run.check(papers, [], lambda tracing: claude)
    assert run.status == "stopped" and [n for n, _ in verdicts(run.events)] == [1, 2, 3]

    again = Run.load_all(tmp_path / "runs")[0]  # as after a restart
    again.begin()
    again.check(papers, [], lambda tracing: claude)
    assert again.status == "done" and again.result["totals"] == RIGHT
    assert [n for n, _ in verdicts(again.events)] == [1, 2, 3, 4, 5, 6, 7]


def test_claude_stops_answering_halfway(papers, tmp_path):
    """No credit, no internet: the check says so, keeps its work, and carries on when asked."""
    claude, run = model(), Run.create(tmp_path / "runs", papers.supplier, "INV-2041")
    emit = run.emit

    def out_of_credit(kind, data):
        emit(kind, data)
        if kind == "verdict" and data["line_no"] == 2:
            claude.broken = "Your credit balance is too low"

    run.emit = out_of_credit
    run.begin()
    run.check(papers, [], lambda tracing: claude)
    assert run.status == "failed" and "credit balance is too low" in run.events[-1]["text"]
    claude.broken, run.emit = "", emit
    run.begin()
    run.check(papers, [], lambda tracing: claude)
    assert run.status == "done" and run.result["totals"] == RIGHT and [n for n, _ in verdicts(run.events)] == [1, 2, 3, 4, 5, 6, 7]


def test_a_crashed_agent_is_picked_up_without_being_asked(papers, tmp_path):
    run, killed = Run.create(tmp_path / "runs", papers.supplier, "INV-2041"), []
    emit = run.emit

    def crash_once(kind, data):
        emit(kind, data)
        if kind == "verdict" and not killed:
            killed.append(1)
            run.audit.engine.process.kill()

    run.emit = crash_once
    run.begin()
    run.check(papers, [], lambda tracing: model_once)
    assert run.status == "done" and run.result["totals"] == RIGHT and any(e["type"] == "interrupted" for e in run.events)


model_once = model()


def test_changed_paperwork_starts_the_check_again(papers, tmp_path):
    """Verdicts reached on the old papers must not be kept."""
    claude, events = model(), []

    class Fragile(Audit):
        def _finish(self, _):
            raise EngineStopped

    with pytest.raises(EngineStopped):
        Fragile(papers, "INV-2041", [], claude, Tracing(tmp_path / "run")).run()
    path = tmp_path / "suppliers" / sample.SUPPLIER / "email__EM-1.txt"
    path.write_text("From: supplier\nHello.\n", encoding="utf-8")
    changed = Library.load(path.parent)
    audit = Audit(changed, "INV-2041", [], claude, Tracing(tmp_path / "run"), lambda k, d: events.append(k)).run()
    assert audit.done and "restarted" in events and "resumed" not in events and events.count("verdict") == 7


def test_lost_omega_store_still_finishes(papers, tmp_path):
    """The verdicts are Recoup's own, so even without the saved conversation only the open lines are left to do."""
    claude, events = model(), []

    class Fragile(Audit):
        def _call(self, call):
            if call["input"].get("line_no") == 5:
                raise EngineStopped
            return super()._call(call)

    with pytest.raises(EngineStopped):
        Fragile(papers, "INV-2041", [], claude, Tracing(tmp_path / "run")).run()
    (tmp_path / "run" / "omega.json").unlink()
    audit = Audit(papers, "INV-2041", [], claude, Tracing(tmp_path / "run"), lambda k, d: events.append((k, d))).run()
    assert audit.done and audit.result()["totals"] == RIGHT
    assert [d["line_no"] for k, d in events if k == "verdict"] == [5, 6, 7]
    assert "partly done" in json.dumps(claude.requests[-1]["messages"])


def test_the_whole_program_is_killed_and_started_again(tmp_path):
    """The judges' test: a real process, killed for real, then the same command once more."""
    sample.reset(tmp_path / "suppliers")
    claude = model()
    env = os.environ | {"ANTHROPIC_BASE_URL": claude.base_url, "ANTHROPIC_API_KEY": "not-a-real-key", "PYTHONUNBUFFERED": "1",
                        "PYTHONPATH": str(Path(__file__).parent.parent), "PYTHONUTF8": "1"}
    env.pop("FI_API_KEY", None)
    command = [sys.executable, "-m", "recoup", "audit", str(tmp_path / "suppliers" / sample.SUPPLIER), "INV-2041"]
    first = subprocess.Popen(command, cwd=tmp_path, env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    seen = []
    for row in first.stdout:
        seen.append(row)
        if "line 3" in row:
            first.kill()
            break
    first.wait()
    second = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "RESUMED" in second.stdout and "dispute 335.02" in second.stdout
    saved = Run.load_all(tmp_path / "workspace" / "runs")
    log = saved[0].events
    kept, at = next((e["verdicts"], i) for i, e in enumerate(log) if e["type"] == "resumed")
    assert len(saved) == 1 and [v["line_no"] for v in kept] + [n for n, _ in verdicts(log[at:])] == [1, 2, 3, 4, 5, 6, 7]
