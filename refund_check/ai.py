"""The only place that talks to a language model.

AI is used for exactly two jobs (spec, ground rules):
  read  - message text -> fixed JSON fields
  write - facts from the record -> a draft reply
Rules decide everything else. Every call is logged to logs/ai_calls.jsonl.

The backend is a free local model served by Ollama. Tests use ScriptedClient, so they run
without a model.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import config


class AIUnavailable(RuntimeError):
    """The model can't be reached (Ollama not running, model not downloaded, timeout)."""


@dataclass
class AIReply:
    text: str            # raw text the model returned
    data: dict | None    # parsed JSON when a schema was requested and parsing worked
    error: str | None    # why parsing failed, if it did


class AIClient:
    """Interface: one call, optionally constrained to a JSON schema."""
    model = "unknown"

    def _call(self, system: str, user: str, schema: dict | None, max_tokens: int) -> str:
        raise NotImplementedError

    def available(self) -> tuple[bool, str]:
        return True, f"AI model {self.model} is ready."

    def ask(self, task: str, system: str, user: str, schema: dict | None = None,
            max_tokens: int = 500, log_file: Path | None = None) -> AIReply:
        started = time.monotonic()
        text, error, data = "", None, None
        try:
            text = self._call(system, user, schema, max_tokens)
        except AIUnavailable as exc:
            error = str(exc)
            _log(log_file, task, self.model, system, user, schema, text, error, started)
            raise
        if schema is not None:
            try:
                data = json.loads(text)
                if not isinstance(data, dict):
                    data, error = None, "model did not return a JSON object"
            except (json.JSONDecodeError, TypeError) as exc:
                error = f"invalid JSON: {exc}"
        _log(log_file, task, self.model, system, user, schema, text, error, started)
        return AIReply(text=text, data=data, error=error)


def _log(log_file, task, model, system, user, schema, output, error, started) -> None:
    path = Path(log_file or config.AI_LOG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "task": task, "model": model,
        "input": {"system": system, "user": user, "schema": schema},
        "output": output, "error": error,
        "seconds": round(time.monotonic() - started, 2),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


class OllamaClient(AIClient):
    """Local model through Ollama. Temperature 0 so the same input gives the same output."""

    def __init__(self, model: str = config.MODEL_NAME, host: str = config.OLLAMA_HOST,
                 timeout: float = config.AI_TIMEOUT_SECONDS):
        import ollama  # imported here so the rules core never needs it
        self.model = model
        self._client = ollama.Client(host=host, timeout=timeout)
        self._errors = (ollama.ResponseError, ConnectionError, TimeoutError, OSError)

    def _call(self, system: str, user: str, schema: dict | None, max_tokens: int) -> str:
        try:
            response = self._client.chat(
                model=self.model,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                format=schema,
                think=False,  # plain answer; the rules do the reasoning
                # Output cap: a small model can otherwise ramble until the timeout
                options={"temperature": 0, "seed": 7, "num_predict": max_tokens},
            )
        except self._errors as exc:
            raise AIUnavailable(
                f"The local AI model isn't available ({exc}). Start Ollama and run "
                f"'ollama pull {self.model}'.") from exc
        except Exception as exc:  # httpx timeouts and similar from inside the client
            raise AIUnavailable(f"The local AI model didn't answer ({exc}).") from exc
        return response.message.content or ""

    def available(self) -> tuple[bool, str]:
        try:
            names = {m.model for m in self._client.list().models}
        except Exception as exc:
            return False, f"Ollama is not running ({exc})."
        if not any(n == self.model or n.split(":")[0] == self.model for n in names):
            return False, f"Model {self.model} is not downloaded. Run: ollama pull {self.model}"
        return True, f"Local model {self.model} is ready."


class ScriptedClient(AIClient):
    """For tests: returns prepared answers in order, and records what it was asked."""
    model = "scripted-test-model"

    def __init__(self, *answers: str | dict):
        self.answers = list(answers)
        self.calls: list[dict] = []

    def _call(self, system: str, user: str, schema: dict | None, max_tokens: int) -> str:
        self.calls.append({"system": system, "user": user, "schema": schema})
        if not self.answers:
            raise AIUnavailable("ScriptedClient has no answers left")
        answer = self.answers.pop(0)
        return json.dumps(answer) if isinstance(answer, dict) else answer


def strict_schema(schema: dict) -> dict:
    """Groq's strict mode wants additionalProperties: false and every property required,
    and has no minItems/maxItems. Our own rules validate the answer anyway."""
    out = {k: v for k, v in schema.items() if k not in ("minItems", "maxItems")}
    if out.get("type") == "object" and "properties" in out:
        out["properties"] = {k: strict_schema(v) for k, v in out["properties"].items()}
        out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    if isinstance(out.get("items"), dict):
        out["items"] = strict_schema(out["items"])
    return out


class GroqClient(AIClient):
    """Hosted model on Groq's free tier. Needs GROQ_API_KEY (free, from console.groq.com)."""

    def __init__(self, model: str = config.GROQ_MODEL, api_key: str | None = None,
                 timeout: float = 60):
        import groq  # imported here so the rules core never needs it
        self.model = model
        self._groq = groq
        key = api_key or config.secret("GROQ_API_KEY")
        self._client = groq.Groq(api_key=key, timeout=timeout, max_retries=4) if key else None

    def _call(self, system: str, user: str, schema: dict | None, max_tokens: int) -> str:
        if self._client is None:
            raise AIUnavailable("No GROQ_API_KEY is set for the hosted AI.")
        kwargs = {}
        if schema is not None:
            kwargs["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "answer", "strict": True, "schema": strict_schema(schema)}}
        g = self._groq
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                temperature=0, seed=7,
                include_reasoning=False, reasoning_effort="low",
                # reasoning tokens count towards this cap, so leave room for them
                max_completion_tokens=max_tokens + 1500,
                **kwargs,
            )
        except g.RateLimitError as exc:
            raise AIUnavailable("The free AI quota is used up for now (Groq rate limit). "
                                "Try again in a minute, or tomorrow if the daily limit "
                                "was reached.") from exc
        except g.AuthenticationError as exc:
            raise AIUnavailable("The GROQ_API_KEY was rejected.") from exc
        except (g.APIConnectionError, g.APITimeoutError) as exc:
            raise AIUnavailable(f"Couldn't reach the hosted AI ({exc}).") from exc
        except g.BadRequestError as exc:
            # e.g. the model couldn't produce JSON matching the schema
            return f"(model error: {exc.message})"
        except g.APIStatusError as exc:
            raise AIUnavailable(f"The hosted AI returned an error ({exc.status_code}).") from exc
        return response.choices[0].message.content or ""

    def available(self) -> tuple[bool, str]:
        if self._client is None:
            return False, "No GROQ_API_KEY is set, so the hosted AI is off."
        return True, (f"AI model {self.model} on Groq's free tier (about 100 AI calls a day "
                      "for everyone using this copy).")


def default_client() -> AIClient:
    if config.AI_BACKEND == "groq":
        return GroqClient()
    return OllamaClient()
