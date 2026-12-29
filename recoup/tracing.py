"""Tracing with Future AGI.

With FI_API_KEY and FI_SECRET_KEY set, every run is sent to Future AGI. The same spans are always written
to runs/<run id>/trace.jsonl as well, so a run can be inspected without an account.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from fi_instrumentation import FITracer, register
from fi_instrumentation.fi_types import ProjectType, SpanAttributes as A
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult


class _JsonLines(SpanExporter):
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def export(self, spans):
        with self.path.open("a", encoding="utf-8") as out:
            for s in spans:
                out.write(json.dumps({
                    "name": s.name, "span": f"{s.context.span_id:016x}",
                    "parent": f"{s.parent.span_id:016x}" if s.parent else None,
                    "ms": round((s.end_time - s.start_time) / 1e6), "attributes": dict(s.attributes or {}),
                }, default=str) + "\n")
        return SpanExportResult.SUCCESS


class Span:
    def __init__(self, raw):
        self.raw = raw

    def output(self, value) -> None:
        self.raw.set_attribute(A.OUTPUT_VALUE, _text(value))

    def set(self, key: str, value) -> None:
        self.raw.set_attribute(key, value)

    def guardrail(self, name: str, passed: bool, rule: str = "") -> None:
        self.set(A.GEN_AI_GUARDRAIL_NAME, name)
        self.set(A.GEN_AI_GUARDRAIL_RESULT, "passed" if passed else "blocked")
        if rule:
            self.set(A.GEN_AI_GUARDRAIL_CATEGORIES, rule)

    def llm(self, model: str, answered_by: str, usage: dict, output) -> None:
        """`usage` is the token count exactly as Claude's API reports it."""
        self.set(A.GEN_AI_REQUEST_MODEL, model)
        self.set(A.GEN_AI_RESPONSE_MODEL, answered_by)
        self.set(A.GEN_AI_PROVIDER_NAME, "anthropic")
        self.set(A.GEN_AI_USAGE_INPUT_TOKENS, usage.get("input_tokens") or 0)
        self.set(A.GEN_AI_USAGE_OUTPUT_TOKENS, usage.get("output_tokens") or 0)
        self.set(A.GEN_AI_USAGE_CACHE_READ_TOKENS, usage.get("cache_read_input_tokens") or 0)
        self.set(A.GEN_AI_USAGE_CACHE_WRITE_TOKENS, usage.get("cache_creation_input_tokens") or 0)
        self.output(output)


class Tracing:
    def __init__(self, run_dir: Path):
        self.folder = run_dir  # everything about one run is kept here
        run_dir.mkdir(parents=True, exist_ok=True)
        self.sent_to_future_agi = bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY"))
        if self.sent_to_future_agi:
            self.provider = register(project_name=os.getenv("FI_PROJECT_NAME", "recoup"),
                                     project_type=ProjectType.OBSERVE, verbose=False)
        else:
            self.provider = TracerProvider()
        self.provider.add_span_processor(SimpleSpanProcessor(_JsonLines(run_dir / "trace.jsonl")))
        self.tracer = FITracer(self.provider.get_tracer("recoup"))

    @contextmanager
    def span(self, name: str, kind: str, input=None, ago_ms: int = 0):
        """`ago_ms` is for work that has already finished in another process."""
        began = time.time_ns() - ago_ms * 1_000_000
        with self.tracer.start_as_current_span(name, fi_span_kind=kind.lower(), start_time=began) as raw:
            if input is not None:
                raw.set_attribute(A.INPUT_VALUE, _text(input))
            yield Span(raw)

    def close(self) -> None:
        self.provider.force_flush()
        self.provider.shutdown()


def _text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=lambda o: getattr(o, "type", str(o)))


def write(path: Path, data: dict) -> None:
    """Replace a file in one step, so that being killed halfway never leaves half a file."""
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(data, default=str), encoding="utf-8")
    for wait in (0.05, 0.2, 1, None):
        try:
            return os.replace(fresh, path)
        except PermissionError:  # Windows, while a virus scanner has the old file open
            if wait is None:
                raise
            time.sleep(wait)
