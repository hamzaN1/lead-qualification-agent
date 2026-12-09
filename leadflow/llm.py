"""Minimal structured-output LLM interface.

LangGraph orchestrates; it doesn't need LangChain model wrappers. A small protocol keeps
the nodes provider-agnostic and lets tests swap in a scripted model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.prompt_tokens + other.prompt_tokens,
                     self.completion_tokens + other.completion_tokens)  # fmt: skip


class LLM(Protocol):
    name: str

    def structured(self, schema: type[T], system: str, user: str) -> tuple[T, Usage]: ...


class OpenAILLM:
    def __init__(self, api_key: str, model: str):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, timeout=60, max_retries=2)
        self.model = model
        self.name = f"openai:{model}"

    def structured(self, schema: type[T], system: str, user: str) -> tuple[T, Usage]:
        reasoning = self.model.startswith(("gpt-5", "o1", "o3", "o4"))
        resp = self.client.chat.completions.parse(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format=schema,
            **({} if reasoning else {"temperature": 0.2}),
        )
        msg = resp.choices[0].message
        if msg.parsed is None:
            raise RuntimeError(msg.refusal or "Model returned no structured output")
        u = resp.usage
        return msg.parsed, Usage(u.prompt_tokens, u.completion_tokens) if u else Usage()
