"""Small text-only adapters. Never include provider responses, prompts or keys in errors."""

from __future__ import annotations

import requests

from backend import config


class HostedError(RuntimeError):
    def __init__(self, message: str, retry_after: int = 0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class HostedProvider:
    name: str
    url: str

    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model_name = model

    def available(self) -> bool:
        return bool(self.api_key)

    def request(self, prompt: str, expect_json: bool) -> tuple[dict, dict]:
        raise NotImplementedError

    def extract(self, body: dict) -> str:
        raise NotImplementedError

    def generate(self, prompt: str, expect_json: bool = False) -> str:
        if not self.available():
            raise HostedError(f"{self.name.upper()}_API_KEY is missing")
        if expect_json:
            prompt += "\nReturn only the requested JSON value without Markdown or commentary."
        headers, payload = self.request(prompt, expect_json)
        try:
            response = requests.post(
                self.url, headers=headers, json=payload,
                timeout=(5, config.LLM_CLOUD_TIMEOUT), allow_redirects=False,
            )
        except requests.Timeout:
            raise HostedError("Timed out") from None
        except (requests.RequestException, UnicodeError):
            raise HostedError("Request failed. Check provider connectivity and credentials.") from None
        if response.status_code != 200:
            retry = response.headers.get("Retry-After", "")
            delay = int(retry) if retry.isdecimal() and len(retry) <= 6 else 0
            hint = {
                401: "Check your API key.",
                403: "Check project access.",
                404: "Check model availability.",
                429: "Rate or quota limit reached.",
            }.get(response.status_code, "")
            raise HostedError(f"HTTP {response.status_code} {hint}".strip(), delay)
        try:
            text = self.extract(response.json()).strip()
        except (KeyError, TypeError, IndexError, ValueError, AttributeError):
            raise HostedError("Unexpected response format") from None
        if not text:
            raise HostedError("No complete text response")
        return text


class OpenAIProvider(HostedProvider):
    name = "openai"
    url = "https://api.openai.com/v1/responses"

    def request(self, prompt: str, expect_json: bool) -> tuple[dict, dict]:
        return {"Authorization": f"Bearer {self.api_key}"}, {
            "model": self.model_name,
            "input": prompt,
            "store": False,
            "max_output_tokens": 4096,
        }

    def extract(self, body: dict) -> str:
        if body.get("status") != "completed":
            return ""
        return "".join(
            part["text"] for item in body["output"] if item["type"] == "message"
            for part in item["content"] if part["type"] == "output_text"
        )


class AnthropicProvider(HostedProvider):
    name = "anthropic"
    url = "https://api.anthropic.com/v1/messages"

    def request(self, prompt: str, expect_json: bool) -> tuple[dict, dict]:
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}, {
            "model": self.model_name,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 4096,
        }

    def extract(self, body: dict) -> str:
        if body.get("stop_reason") != "end_turn":
            return ""
        return "".join(part["text"] for part in body["content"] if part["type"] == "text")
