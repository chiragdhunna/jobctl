"""Provider protocol and resource checks using fake credentials and no live generation."""

import json
from unittest.mock import Mock

import pytest
import requests

from backend import config
from backend.llm import advisor, client
from backend.llm.client import LLMClient, LLMError
from backend.llm.models import Hardware, SHORTLIST, choose_model
from backend.llm.ollama_provider import OllamaError, OllamaProvider


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setattr(config, key, "dummy")
    monkeypatch.setattr(config, "OLLAMA_HOST", "http://127.0.0.1:11434")
    monkeypatch.setattr(config, "OLLAMA_MODEL", "auto")
    monkeypatch.setattr(config, "OLLAMA_NUM_CTX", 8192)
    monkeypatch.setattr(config, "LLM_COOLDOWN_SECONDS", 300)

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected network request")

    monkeypatch.setattr(requests.Session, "request", unexpected)


def response(body, code=200, headers=None):
    reply = Mock(status_code=code, headers=headers or {})
    reply.json.return_value = body
    return reply


@pytest.mark.parametrize("provider,url,key,body", [
    ("gemini", "generativelanguage.googleapis.com", "x-goog-api-key", {
        "candidates": [{"content": {"parts": [{"text": "skipped", "thought": True}, {"text": "[]"}]},
                        "finishReason": "STOP"}],
    }),
    ("openai", "api.openai.com/v1/responses", "Authorization", {
        "status": "completed", "output": [
            {"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": "[]"}]},
        ],
    }),
    ("anthropic", "api.anthropic.com/v1/messages", "x-api-key", {
        "stop_reason": "end_turn", "content": [{"type": "text", "text": "```json\n[]\n```"}],
    }),
])
def test_hosted_adapters(monkeypatch, provider, url, key, body):
    post = Mock(return_value=response(body))
    monkeypatch.setattr(requests, "post", post)
    engine = LLMClient(provider)
    assert engine.generate("list", expect_json=True) == "[]"
    args, kwargs = post.call_args
    assert url in args[0] and "dummy" not in args[0]
    assert kwargs["headers"][key].endswith("dummy")
    assert kwargs["allow_redirects"] is False and kwargs["timeout"]
    assert engine.last_used == provider


def test_cooldown_and_recovery(monkeypatch, caplog):
    now = [0]
    monkeypatch.setattr(client.time, "monotonic", lambda: now[0])
    post = Mock(side_effect=[
        response({"message": "sensitive"}, 429, {"Retry-After": "600"}),
        response({"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "cloud"}]},
        ]}),
    ])
    monkeypatch.setattr(requests, "post", post)
    engine = LLMClient("openai")
    monkeypatch.setattr(engine.ollama, "generate", Mock(return_value="local"))
    monkeypatch.setattr(engine.ollama, "installed", lambda: {})
    assert engine.generate("sensitive") == "local"
    assert engine.active_provider_name() == "ollama"
    status = engine.status()
    assert status["cooldown_seconds"] == 600
    assert "429" in status["fallback_reason"]
    assert all(secret not in caplog.text + json.dumps(status) for secret in ("sensitive", "dummy"))
    now[0] = 599
    assert engine.generate("test") == "local" and post.call_count == 1
    now[0] = 601
    assert engine.generate("test") == "cloud" and post.call_count == 2
    assert engine.status()["fallback_reason"] is None


@pytest.mark.parametrize("provider", ["gemini", "anthropic", "openai"])
def test_failure_is_sanitized_and_uses_only_local_fallback(monkeypatch, provider, caplog):
    post = Mock(side_effect=requests.Timeout("secret"))
    monkeypatch.setattr(requests, "post", post)
    engine = LLMClient(provider)
    monkeypatch.setattr(engine.ollama, "generate", Mock(side_effect=OllamaError("offline")))
    with pytest.raises(LLMError, match="Timed out.*offline") as exc:
        engine.generate("secret")
    assert "secret" not in str(exc.value) + caplog.text
    post.assert_called_once()


def test_structured_response_validation(monkeypatch):
    post = Mock(return_value=response({
        "stop_reason": "end_turn", "content": [{"type": "text", "text": "not JSON"}],
    }))
    monkeypatch.setattr(requests, "post", post)
    engine = LLMClient("anthropic")
    monkeypatch.setattr(engine.ollama, "generate", Mock(return_value="null"))
    with pytest.raises(LLMError, match="JSON"):
        engine.generate("test", expect_json=True)
    assert engine.active_provider_name() == "ollama"


def test_local_only_and_bad_configuration_fail_closed(monkeypatch):
    assert LLMClient("ollama").active_provider_name() == "ollama"
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    assert LLMClient("auto").active_provider_name() == "ollama"
    with pytest.raises(LLMError, match="Invalid LLM_PROVIDER"):
        LLMClient("typo").generate("private")
    with pytest.raises(OllamaError, match="OLLAMA_HOST"):
        OllamaProvider(host="https://ollama.com").generate("private")
    with pytest.raises(OllamaError, match="local"):
        OllamaProvider(model="qwen:cloud").generate("private")


@pytest.mark.parametrize("provider", ["auto", "ollama"])
def test_saved_hosted_keys_never_enable_cloud_in_local_modes(monkeypatch, provider):
    monkeypatch.setattr(config, "LLM_PROVIDER", provider)
    post = Mock(side_effect=AssertionError("Unexpected hosted request"))
    monkeypatch.setattr(requests, "post", post)
    engine = LLMClient()
    assert config.active_provider_name() == engine.active_provider_name() == "ollama"
    monkeypatch.setattr(engine.ollama, "generate", Mock(side_effect=OllamaError("offline")))
    with pytest.raises(LLMError, match="offline"):
        engine.generate("private")
    post.assert_not_called()


def test_local_alias_checked_before_prompt(monkeypatch):
    request = Mock(return_value=response({"remote_host": "https://ollama.com"}))
    monkeypatch.setattr(requests.Session, "request", request)
    with pytest.raises(OllamaError, match="Cloud-backed"):
        OllamaProvider(model="alias").generate("private")
    assert request.call_args.args[1].endswith("/show")
    assert "private" not in str(request.call_args)


def test_automatic_local_selection_never_pulls(monkeypatch):
    request = Mock(side_effect=[
        response({"models": [
            {"name": "qwen3:4b", "size": 2500000000},
            {"name": "qwen3:8b", "size": 5200000000},
            {"name": "qwen3:14b", "size": 9300000000, "remote_host": "example"},
        ]}),
        response({"models": []}),
        response({"capabilities": ["completion"]}),
        response({"response": "{}", "done": True}),
    ])
    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr("backend.llm.ollama_provider.hardware", lambda: Hardware(16, 9, 4, 4))
    engine = LLMClient("ollama")
    assert engine.generate("private", expect_json=True) == "{}"
    assert [call.args[1].split("/")[-1] for call in request.call_args_list] == ["tags", "ps", "show", "generate"]
    payload = request.call_args.kwargs["json"]
    assert payload["model"] == "qwen3:4b"
    assert payload["format"] == "json"
    assert payload["options"]["num_thread"] == config.OLLAMA_NUM_THREAD
    assert payload["think"] is False


def test_recommendation_with_memory_pressure():
    hw = Hardware(16, 2, 4, 1, 8)
    assert choose_model(SHORTLIST, hw) is None
    assert choose_model(SHORTLIST, hw, now=False) == "qwen3:4b"
    assert choose_model(SHORTLIST, Hardware(64, 30, 24, 23, 16)) == "qwen3.5:27b"
    assert choose_model({"unknown": 1}, hw) is None


def test_catalog_parsing_and_offline_fallback(monkeypatch):
    sample = """
        <a href="/library/qwen3:4b"><span>2.5GB - 2.8GB</span></a>
        <a href="/library/qwen3:1.7b">999MB</a>
        <a href="/library/injected:4b">4GB</a>
    """
    parser = advisor.TagSizes()
    parser.feed(sample)
    assert parser.sizes == {"qwen3:4b": 2.8, "qwen3:1.7b": 0.999}
    monkeypatch.setattr(advisor, "hardware", lambda: Hardware(16, 10, 4, 4, 8))
    monkeypatch.setattr(OllamaProvider, "installed", lambda self: {"qwen3:4b": 2.6})
    monkeypatch.setattr(OllamaProvider, "running_model", lambda self, installed: None)
    assert advisor.advise(offline=True)["installed_fit_now"] == "qwen3:4b"
    monkeypatch.setattr(requests, "get", Mock(side_effect=requests.Timeout))
    assert advisor.advise()["catalog"].startswith("refreshed 0/")


def test_advisor_reuses_a_loaded_model_under_memory_pressure(monkeypatch):
    tag = "qwen3:4b-instruct-2507-q4_K_M"
    monkeypatch.setattr(advisor, "hardware", lambda: Hardware(16, 1, 4, 1, 8))
    monkeypatch.setattr(OllamaProvider, "installed", lambda self: {tag: 2.5})
    monkeypatch.setattr(OllamaProvider, "_request", lambda self, endpoint: {"models": [{"name": tag}]})
    result = advisor.advise(offline=True)
    assert result["loaded"] == result["recommended"] == result["installed_fit_now"] == tag
