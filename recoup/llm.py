"""Single questions to Claude: the reviewer and the email. The investigator's own calls are made by Omega (see engine/)."""
from __future__ import annotations

import os

from .tracing import Tracing

DEFAULT_MODEL = "claude-opus-5-6"


class ModelStopped(RuntimeError):
    pass


class Claude:
    def __init__(self, tracing: Tracing, model: str | None = None, effort: str | None = None):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model or os.getenv("RECOUP_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.getenv("RECOUP_EFFORT", "medium")
        self.tracing = tracing
        self.base_url = os.getenv("ANTHROPIC_BASE_URL", "")

    def __call__(self, name: str, system: str, messages: list, schema: dict | None = None):
        config: dict = {"effort": self.effort}
        if schema:
            config["format"] = {"type": "json_schema", "schema": schema}
        extra = {}
        if "haiku" not in self.model:  # Haiku has no server-side fallback, so a declined request just stops the run
            extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        with self.tracing.span(name, "LLM", input=messages[-1]["content"]) as span:
            for _ in range(2):  # a schema failure is safe to resend once
                reply = self.client.beta.messages.create(
                    model=self.model, max_tokens=16000, system=system, messages=messages, output_config=config,
                    cache_control={"type": "ephemeral"}, **extra)
                if reply.stop_reason != "schema_enforcement_failed":
                    break
            span.llm(self.model, reply.model, reply.usage.model_dump(), [{"text": text_of(reply)}])
        if reply.stop_reason != "end_turn":
            raise ModelStopped(f"The model stopped early ({reply.stop_reason}).")
        return reply


def text_of(reply) -> str:
    return "".join(b.text for b in reply.content if b.type == "text").strip()
