"""A small client for any OpenAI-compatible chat completions endpoint.

The same code talks to:
  * OpenAI                    LLM_BASE_URL=https://api.openai.com/v1
  * Ollama on a laptop        LLM_BASE_URL=http://localhost:11434/v1
  * vLLM on our GPU servers   LLM_BASE_URL=http://gpu-01:8000/v1

Every response is validated against a Pydantic model. If validation fails we send the
error back once and ask for a corrected answer; if that fails too, the caller gets an
LLMError and falls back to a safe path. Nothing downstream ever sees unvalidated output.
"""

from __future__ import annotations

import copy
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import Settings

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# JSON Schema keywords that some servers reject in strict structured-output mode.
# Pydantic still enforces them after the response comes back.
_UNSUPPORTED_KEYWORDS = {"title", "default", "minLength", "maxLength", "maxItems", "minItems"}


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult(Generic[T]):
    value: T
    raw: str
    latency_ms: int
    attempts: int


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = copy.deepcopy(model.model_json_schema())

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in list(node):
                if key in _UNSUPPORTED_KEYWORDS:
                    node.pop(key)
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    return schema


class OpenAICompatClient:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.BaseTransport | None = None,
        backoff_s: float = 0.5,
    ):
        self.model = settings.llm_model
        self.backoff_s = backoff_s
        self.json_mode = settings.llm_json_mode
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
        self._http = httpx.Client(
            base_url=settings.llm_base_url.rstrip("/"),
            headers=headers,
            timeout=settings.llm_timeout_s,
            transport=transport,
        )

    def _post(self, messages: list[dict[str, str]], schema: type[BaseModel]) -> str:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0}
        if self.json_mode == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": True,
                    "schema": strict_json_schema(schema),
                },
            }
        elif self.json_mode == "json_object":
            body["response_format"] = {"type": "json_object"}

        # Retry transport problems and rate limits only. A completion is read-only, so
        # retrying it can't cause a side effect.
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                resp = self._http.post("/chat/completions", json=body)
            except httpx.TransportError as exc:
                last_error = exc
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()["choices"][0]["message"]["content"] or ""
                    except (KeyError, IndexError, ValueError) as exc:
                        raise LLMError(f"Unexpected response shape: {resp.text[:300]}") from exc
                if resp.status_code not in (429, 500, 502, 503, 504):
                    raise LLMError(f"LLM call failed: HTTP {resp.status_code} {resp.text[:300]}")
                last_error = LLMError(f"HTTP {resp.status_code}")
            time.sleep(self.backoff_s * 2**attempt)
        raise LLMError(f"LLM unavailable after retries: {last_error}")

    def complete_json(self, system: str, user: str, schema: type[T]) -> LLMResult[T]:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        started = time.perf_counter()
        for attempt in (1, 2):
            raw = self._post(messages, schema)
            try:
                value = schema.model_validate_json(_strip_code_fence(raw))
            except ValidationError as exc:
                log.warning("LLM output failed validation (attempt %s): %s", attempt, exc)
                messages += [
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": "That response did not match the required JSON schema: "
                        f"{_short_errors(exc)}. Reply again with only the corrected JSON.",
                    },
                ]
                continue
            latency = int((time.perf_counter() - started) * 1000)
            return LLMResult(value=value, raw=raw, latency_ms=latency, attempts=attempt)
        raise LLMError("LLM output failed schema validation twice")


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]
        t = t.rsplit("```", 1)[0]
    return t.strip()


def _short_errors(exc: ValidationError) -> str:
    return json.dumps(
        [{"field": ".".join(map(str, e["loc"])), "error": e["msg"]} for e in exc.errors()[:5]]
    )
