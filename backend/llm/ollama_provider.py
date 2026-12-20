"""Local Ollama generation. Runtime selection reads installed models only."""

from __future__ import annotations

import re
import threading
from typing import Optional

import requests

from backend import config
from backend.llm.models import SHORTLIST, choose_model, hardware

_LOCAL_HOST = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\]|host\.docker\.internal)(?::\d{1,5})?", re.I)
_GENERATION = threading.Lock()


class OllamaError(RuntimeError):
    """A safe, actionable message for the dashboard."""


class OllamaUnavailableError(OllamaError):
    """The local daemon is unreachable."""


def local_host():
    """Resolve an explicitly requested local Ollama process, never a network scan."""
    import psutil

    default = "http://127.0.0.1:11434"
    ports = set()
    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").casefold() not in ("ollama", "ollama.exe"):
            continue
        try:
            for conn in process.net_connections(kind="tcp"):
                if conn.status == psutil.CONN_LISTEN and conn.laddr.ip == "127.0.0.1":
                    ports.add(conn.laddr.port)
        except (psutil.Error, OSError):
            continue
    if len(ports) == 1:
        return f"http://127.0.0.1:{ports.pop()}"
    return default


class OllamaProvider:
    name = "ollama"

    def __init__(
        self, host: Optional[str] = None, model: Optional[str] = None, timeout: Optional[int] = None,
    ) -> None:
        host = (host or config.OLLAMA_HOST).rstrip("/")
        self._discover = host == "auto"
        if self._discover:
            host = local_host()
        if "://" not in host:
            host = "http://" + host
        self.host = host if _LOCAL_HOST.fullmatch(host) else ""
        self.model = model or config.OLLAMA_MODEL
        self.selected: Optional[str] = None
        self.timeout = timeout if timeout is not None else config.OLLAMA_TIMEOUT

    def _request(self, endpoint: str, payload: Optional[dict] = None, timeout: float = 2) -> dict:
        if not self.host:
            raise OllamaError("Use a local OLLAMA_HOST such as http://127.0.0.1:11434")
        try:
            with requests.Session() as session:
                session.trust_env = False  # Never route local prompts through a proxy.
                response = session.request(
                    "POST" if payload is not None else "GET",
                    f"{self.host}/api/{endpoint}", json=payload,
                    timeout=(0.3 if endpoint == "tags" else 1, timeout), allow_redirects=False,
                )
        except requests.Timeout:
            if endpoint != "generate":
                raise OllamaUnavailableError("No response from Ollama. Check 'ollama serve'.") from None
            raise OllamaError(f"Ollama timed out after {timeout}s. Try a smaller model.") from None
        except requests.RequestException:
            raise OllamaUnavailableError("Start Ollama with 'ollama serve'.") from None
        if response.status_code == 404:
            self.selected = None
            raise OllamaError("Model or endpoint missing. Check 'ollama list' and OLLAMA_MODEL.")
        if response.status_code != 200:
            raise OllamaError(f"Ollama returned HTTP {response.status_code}. Check daemon logs.")
        try:
            data = response.json()
        except ValueError:
            raise OllamaError("Invalid Ollama response") from None
        if not isinstance(data, dict) or "error" in data:
            raise OllamaError("Ollama request failed. Check the selected model and available RAM.")
        return data

    def installed(self) -> dict[str, float]:
        """Installed local model names mapped to actual decimal GB on disk."""
        if self._discover:
            # A separately managed Windows daemon may change ports after restart.
            self.host = local_host()
        models = self._request("tags", timeout=1).get("models")
        if not isinstance(models, list):
            raise OllamaError("Invalid Ollama model list")
        return {
            row["name"]: row["size"] / 10**9
            for row in models
            if isinstance(row, dict) and isinstance(row.get("name"), str)
            and isinstance(row.get("size"), (float, int)) and row["size"] > 0
            and not row.get("remote_host") and not row.get("remote_model")
            and "cloud" not in row["name"].lower()
        }

    def is_reachable(self) -> bool:
        try:
            self.installed()
            return True
        except OllamaError:
            return False

    def available(self) -> bool:
        return self.is_reachable()

    def running_model(self, installed: dict[str, float]) -> Optional[str]:
        """Reuse the model already in memory instead of budgeting for a second copy."""
        rows = self._request("ps").get("models") or []
        if isinstance(rows, list):
            loaded = [row.get("name") for row in rows if isinstance(row, dict)]
            return next((tag for tag in SHORTLIST if tag in installed and tag in loaded), None)
        return None

    def _select(self) -> str:
        if self.model != "auto":
            if self._discover:
                self.host = local_host()
            if "cloud" in self.model.lower():
                raise OllamaError("Choose a local OLLAMA_MODEL tag.")
            return self.model
        installed = self.installed()
        if not SHORTLIST.keys() & installed.keys():
            raise OllamaError(
                "No supported model installed. Run 'python -m backend.llm.advisor' or pin OLLAMA_MODEL."
            )
        selected = self.running_model(installed) or choose_model(installed, hardware())
        if not selected:
            raise OllamaError(
                "Insufficient free memory for automatic selection. Close heavy apps and run "
                "'python -m backend.llm.advisor'."
            )
        return selected

    def generate(self, prompt: str, expect_json: bool = False) -> str:
        if len(prompt) > config.OLLAMA_NUM_CTX * 4:
            raise OllamaError("Prompt likely exceeds OLLAMA_NUM_CTX. Shorten it or increase the context.")
        if not _GENERATION.acquire(timeout=self.timeout):
            raise OllamaError("Another local generation is still running.")
        try:
            tag = self._select()
            # A local alias can refer to a cloud-backed model. Check before sending text.
            details = self._request("show", {"model": tag}, timeout=5)
            if details.get("remote_host") or details.get("remote_model"):
                raise OllamaError("Cloud-backed Ollama models are disabled. Choose a local model.")
            self.selected = tag
            payload = {
                "model": tag, "prompt": prompt, "stream": False, "think": False,
                "options": {
                    "num_ctx": config.OLLAMA_NUM_CTX, "num_thread": config.OLLAMA_NUM_THREAD,
                    "num_predict": min(1536 if expect_json else 4096, config.OLLAMA_NUM_CTX // 2),
                    "temperature": 0 if expect_json else 0.35,
                },
            }
            if expect_json:
                payload["format"] = "json"
            data = self._request("generate", payload, self.timeout)
        finally:
            _GENERATION.release()
        text = data.get("response")
        if data.get("done_reason") == "length" or not data.get("done"):
            raise OllamaError("Ollama returned an incomplete answer. Shorten the prompt.")
        if not isinstance(text, str) or not text.strip():
            raise OllamaError("Ollama returned an empty response")
        return text.strip()
