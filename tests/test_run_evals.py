import json

import pytest

from evals import run_evals
from tests.scripted import Scripted


def test_one_failed_case_does_not_lose_the_others(tmp_path, monkeypatch, capsys):
    cases = {c.name: c for c in run_evals.CASES}
    order = iter(["clean", "line_math"])

    class Model(Scripted):
        def __init__(self, tracing):
            super().__init__(cases[next(order)])
            self.tracing = tracing

        def __call__(self, name, *args, **kwargs):
            if self.case.name == "line_math":
                raise RuntimeError("credit balance is too low")
            with self.tracing.span(name, "LLM") as span:
                out = super().__call__(name, *args, **kwargs)
                out.usage.input_tokens, out.usage.output_tokens = 100_000, 10_000
                out.model = "claude-haiku-5-5"
                span.llm("claude-haiku-5-5", out)
            return out

    class OneAtATime(run_evals.ThreadPoolExecutor):
        def __init__(self, _):
            super().__init__(1)

    monkeypatch.delenv("RECOUP_MODEL", raising=False)
    monkeypatch.setattr(run_evals, "Claude", Model)
    monkeypatch.setattr(run_evals, "ThreadPoolExecutor", OneAtATime)
    monkeypatch.setattr(run_evals, "OUT", tmp_path)
    monkeypatch.setattr("sys.argv", ["run_evals", "--cases", "clean,line_math"])
    run_evals.main()
    saved = json.loads((tmp_path / "agent.json").read_text())
    ok, bad = saved["cases"]
    assert ok["right"] == ok["lines"] and bad["failed"] == "RuntimeError: credit balance is too low"
    calls = len([r for r in (tmp_path / "traces/agent/clean/trace.jsonl").read_text().splitlines() if '"gen_ai.request.model"' in r])
    assert calls and ok["cost"] == pytest.approx(calls * (100_000 * 0.10 + 10_000 * 0.50) / 1e6, abs=1e-4)
    assert saved["total"]["failed"] == 1 and "FAILED" in capsys.readouterr().out
