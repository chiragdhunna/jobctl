"""Google Gemini via generateContent, without importing an LLM SDK."""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote

from backend import config
from backend.llm.hosted import HostedError, HostedProvider

GeminiError = HostedError  # Compatibility with existing integrations.


class GeminiProvider(HostedProvider):
    name = "gemini"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None) -> None:
        super().__init__(config.GEMINI_API_KEY if api_key is None else api_key, model or config.GEMINI_MODEL)
        model_id = quote(self.model_name.removeprefix("models/"), safe="")
        self.url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"

    def request(self, prompt: str, expect_json: bool) -> tuple[dict, dict]:
        options = {"maxOutputTokens": 4096}
        if expect_json:
            options["responseMimeType"] = "application/json"
        return {"x-goog-api-key": self.api_key}, {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": options,
        }

    def extract(self, body: dict) -> str:
        candidate = body["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            return ""
        return "".join(
            part["text"] for part in candidate["content"]["parts"]
            if "text" in part and not part.get("thought")
        )
