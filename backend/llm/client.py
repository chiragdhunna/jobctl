"""Text generation with at most one cloud attempt, then a local Ollama attempt."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from typing import Optional

from backend import config
from backend.llm.gemini_provider import GeminiProvider
from backend.llm.hosted import AnthropicProvider, HostedError, OpenAIProvider
from backend.llm.ollama_provider import OllamaError, OllamaProvider

logger = logging.getLogger("jobctl.llm")


class LLMError(RuntimeError):
    """No usable model response."""


def _validate(text: str, expect_json: bool) -> str:
    if not expect_json:
        return text
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].removeprefix("json").strip()
    try:
        if isinstance(json.loads(text), (dict, list)):
            return text
    except (ValueError, RecursionError):
        pass
    raise LLMError("Expected a JSON object or list")


class LLMClient:
    def __init__(self, provider_setting: Optional[str] = None) -> None:
        self.provider_setting = (provider_setting or config.LLM_PROVIDER).lower()
        self.gemini = GeminiProvider()
        self.ollama = OllamaProvider()
        self.hosted = {
            "gemini": self.gemini,
            "openai": OpenAIProvider(config.OPENAI_API_KEY, config.OPENAI_MODEL),
            "anthropic": AnthropicProvider(config.ANTHROPIC_API_KEY, config.ANTHROPIC_MODEL),
        }
        self._primary = self.provider_setting
        if self._primary == "auto":
            self._primary = "gemini" if self.gemini.available() else "ollama"
        self._cloud_lock = threading.Lock()
        self._retry_at = 0.0
        self._reason: Optional[str] = None
        self.last_used: Optional[str] = None

    def active_provider_name(self) -> str:
        if self._primary == "ollama" or self._retry_at > time.monotonic():
            return "ollama"
        return self._primary if self._primary in self.hosted else "invalid"

    def generate(self, prompt: str, expect_json: bool = False) -> str:
        if self.active_provider_name() == "invalid":
            raise LLMError("Invalid LLM_PROVIDER. Choose auto, ollama, gemini, openai or anthropic.")
        primary = self.hosted.get(self._primary)
        if primary:
            # Serialize cloud calls to avoid a burst on quota exhaustion.
            with self._cloud_lock:
                if time.monotonic() >= self._retry_at:
                    try:
                        text = _validate(primary.generate(prompt, expect_json), expect_json)
                    except (HostedError, LLMError) as exc:
                        wait = max(config.LLM_COOLDOWN_SECONDS, getattr(exc, "retry_after", 0))
                        self._reason = f"{primary.name} failed ({exc})"
                        self._retry_at = time.monotonic() + wait
                        logger.warning("%s. Using Ollama for %ds.", self._reason, wait)
                    else:
                        self._reason = None
                        self.last_used = primary.name
                        return text

        try:
            text = _validate(self.ollama.generate(prompt, expect_json), expect_json)
        except (OllamaError, LLMError) as exc:
            prefix = f"{self._reason}. " if self._reason else ""
            raise LLMError(f"{prefix}Ollama failed ({exc})") from None
        self.last_used = "ollama"
        return text

    def status(self) -> dict:
        """This process only. No inference, remote calls or paid probes."""
        try:
            installed = self.ollama.installed()
            local_error = None
        except OllamaError as exc:
            installed = {}
            local_error = str(exc)
        return {
            "provider_setting": self.provider_setting,
            "active_provider": self.active_provider_name(),
            "last_used": self.last_used,
            "fallback_provider": "ollama" if self._primary in self.hosted else None,
            "cooldown_seconds": max(0, math.ceil(self._retry_at - time.monotonic())),
            "fallback_reason": self._reason,
            **{
                name: {"available": p.available(), "model": p.model_name}
                for name, p in self.hosted.items()
            },
            "ollama": {
                "host": self.ollama.host, "model": self.ollama.model,
                "selected": self.ollama.selected, "installed": sorted(installed),
                "reachable": local_error is None, "error": local_error,
            },
        }


_client: Optional[LLMClient] = None
_client_lock = threading.Lock()


def get_client() -> LLMClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = LLMClient()
        return _client


def generate(prompt: str, expect_json: bool = False) -> str:
    return get_client().generate(prompt, expect_json=expect_json)
