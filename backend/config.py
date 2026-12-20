"""Central configuration: loads environment (.env) and config/keywords.yaml.

Two layers of configuration:

1. **Environment** (secrets + provider selection) — read once at import.
2. **keywords.yaml** — the job-search defaults (roles, locations, threshold,
   platform toggles, run interval). These are the *defaults*; the ``settings``
   DB table stores runtime overrides edited from the dashboard/API.

``base_resume_data.json`` (the owner's structured resume) is also loaded here so
the scorer / resume tailor / answer generator share one accessor.
"""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Any, Dict, List

import yaml
from dotenv import load_dotenv

load_dotenv()

# --------------------------------------------------------------------------- #
# Paths                                                                        #
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent.parent  # repo root
CONFIG_DIR = BASE_DIR / "config"
KEYWORDS_PATH = CONFIG_DIR / "keywords.yaml"
BASE_RESUME_PATH = CONFIG_DIR / "base_resume_data.json"

# --------------------------------------------------------------------------- #
# Environment-backed settings                                                  #
# --------------------------------------------------------------------------- #
def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        return min(maximum, max(minimum, int(os.getenv(name) or default)))
    except ValueError:
        return default


LLM_PROVIDER = (os.getenv("LLM_PROVIDER") or "auto").strip().lower()
LLM_CLOUD_TIMEOUT = _bounded_int("LLM_CLOUD_TIMEOUT", 45, 1, 300)
LLM_COOLDOWN_SECONDS = _bounded_int("LLM_COOLDOWN_SECONDS", 300, 1, 86400)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = (os.getenv("GEMINI_MODEL") or "gemini-3.1-flash-lite").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = (os.getenv("OPENAI_MODEL") or "gpt-5.4-mini").strip()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL = (os.getenv("ANTHROPIC_MODEL") or "claude-sonnet-5-5").strip()

OLLAMA_HOST = (os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434").strip().rstrip("/")
OLLAMA_MODEL = (os.getenv("OLLAMA_MODEL") or "auto").strip()
OLLAMA_TIMEOUT = _bounded_int("OLLAMA_TIMEOUT", 180, 1, 1800)
OLLAMA_NUM_CTX = _bounded_int("OLLAMA_NUM_CTX", 8192, 2048, 131072)
OLLAMA_NUM_THREAD = _bounded_int("OLLAMA_NUM_THREAD", min(4, max(1, (os.cpu_count() or 2) // 2)), 1, 128)
LOCAL_LETTER_RANKING = os.getenv("LOCAL_LETTER_RANKING", "").strip().lower() in ("1", "true", "yes", "on")

# How many LLM "repair" passes to attempt when generated resume LaTeX fails to
# compile. Each pass is one extra LLM call (slow on CPU Ollama). If repairs
# fail, the untailored config/base_resume.tex is compiled as a fallback so a
# valid PDF is still produced.
try:
    RESUME_REPAIR_ATTEMPTS: int = int(os.getenv("RESUME_REPAIR_ATTEMPTS", "1") or 1)
except ValueError:
    RESUME_REPAIR_ATTEMPTS = 1

# Max seconds per LaTeX compiler invocation. First-ever compiles can be slow
# when MiKTeX/tectonic download missing packages on the fly.
try:
    LATEX_COMPILE_TIMEOUT: int = int(os.getenv("LATEX_COMPILE_TIMEOUT", "300") or 300)
except ValueError:
    LATEX_COMPILE_TIMEOUT = 300

# Resume strategy:
#   auto      -> LLM-tailored resume with validate/repair passes, then base
#                resume as fallback (default).
#   base_only -> skip LLM tailoring entirely; always attach the compiled
#                config/base_resume.tex. Deterministic and fast — useful while
#                running on a slow/unreliable local model.
RESUME_MODE: str = (os.getenv("RESUME_MODE") or "auto").strip().lower()

# HOW tailoring generates the document:
#   patch -> the LLM returns only content deltas (summary/skills/top bullets)
#            as small JSON; code applies them to base_resume.tex at its section
#            anchors. 5-8x faster on Ollama and structurally bulletproof.
#   full  -> the LLM writes the whole LaTeX document (the owner's rich prompt);
#            best on Gemini-class models.
#   auto  -> patch when the active provider is Ollama, full on Gemini (default).
RESUME_TAILOR_STRATEGY: str = (os.getenv("RESUME_TAILOR_STRATEGY") or "auto").strip().lower()

DB_PATH: str = os.getenv("DB_PATH", "./data/jobs.db")
BROWSER_PROFILE_DIR: str = os.getenv("BROWSER_PROFILE_DIR", "./browser_profiles/default")

# Optional Adzuna aggregator (free tier: https://developer.adzuna.com).
ADZUNA_APP_ID: str = (os.getenv("ADZUNA_APP_ID") or "").strip()
ADZUNA_APP_KEY: str = (os.getenv("ADZUNA_APP_KEY") or "").strip()

try:
    MAX_APPLICATIONS_PER_RUN: int = int(os.getenv("MAX_APPLICATIONS_PER_RUN", "10") or 10)
except ValueError:
    MAX_APPLICATIONS_PER_RUN = 10


# Only an explicit false value permits live submission. Typos stay in dry run.
AUTOMATION_DRY_RUN = os.getenv("AUTOMATION_DRY_RUN", "").strip().lower() not in ("0", "false", "no", "off")

# --------------------------------------------------------------------------- #
# Defaults                                                                     #
# --------------------------------------------------------------------------- #
DEFAULT_PLATFORM_TOGGLES: Dict[str, bool] = {
    "ashby": True,
    "greenhouse": True,
    "lever": True,
    "workday": True,
    # Web-wide public job APIs (Remotive, RemoteOK, Arbeitnow, The Muse, Adzuna)
    "web_boards": True,
}

# Independently-toggleable discovery sources (parallel to platform toggles).
# These gate the web-board + extra-ATS scrapers added in Phase 2.
DEFAULT_SOURCE_TOGGLES: Dict[str, bool] = {
    "careers": True,
    "remotive": True,
    "remoteok": True,
    "arbeitnow": True,
    "jobicy": True,
    "themuse": False,
    "adzuna": True,
    "smartrecruiters": True,
    "recruitee": True,
}

# Keys that are runtime-tunable and therefore stored in the settings table
# (overriding the keywords.yaml defaults when set).
RUNTIME_SETTING_KEYS = ("score_threshold", "platform_toggles", "source_toggles", "run_interval_minutes")

_VALID_PROVIDERS = ("auto", "gemini", "ollama", "openai", "anthropic")


# --------------------------------------------------------------------------- #
# Loaders                                                                      #
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def _parse_keywords(text: str) -> Dict[str, Any]:
    return yaml.safe_load(text) or {}


def load_keywords() -> Dict[str, Any]:
    """Reparse only when the YAML changes. Callers may modify their own copy."""
    try:
        text = KEYWORDS_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return deepcopy(_parse_keywords(text))


def load_base_resume_data() -> Dict[str, Any]:
    """Parse config/base_resume_data.json (returns {} if missing)."""
    if BASE_RESUME_PATH.exists():
        with open(BASE_RESUME_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def target_roles(profile=None) -> List[str]:
    """Use the same evidence-based titles for discovery and scoring."""
    kw = load_keywords()
    fallback = list(kw.get("target_roles", []) or [])
    if not kw.get("use_resume_roles", True):
        return fallback
    from backend.profile import role_recommendations, load_profile

    profile = load_profile() if profile is None else profile
    ranked = role_recommendations(profile)
    # A pair of incidental keywords (such as "QA" and "Playwright") isn't
    # enough to opt a software engineer into a new occupation.
    roles = [r["role"] for r in ranked if r["score"] >= 60 or len(r["evidence"]) >= 3]
    roles = roles or [r["role"] for r in ranked[:1]]
    # Include the parent role even if specializations occupy every top slot.
    # Don't expand unrelated occupations into software engineering searches.
    engineering = {"Python Backend Developer", "Java Developer", "Full Stack Developer",
                   "Frontend Developer", "Flutter Developer", "GenAI Engineer"}
    if engineering.intersection(roles) or any(
            "software engineer" in v.casefold() for v in
            [profile.get("summary", ""), profile.get("headline", ""), *roles]):
        roles = ["Software Engineer", *roles]
    if "GenAI Engineer" in roles:
        roles.append("AI Engineer")
    return list(dict.fromkeys(r for r in roles if not r.casefold().endswith((" intern", " internship")))) or fallback


def target_locations() -> List[str]:
    return list(load_keywords().get("locations", []) or [])


def exclude_companies() -> List[str]:
    return [c.lower() for c in (load_keywords().get("exclude_companies", []) or [])]


def ats_companies() -> Dict[str, list]:
    """Company slugs per ATS provider, from keywords.yaml -> ats_companies.

    Shape: {"greenhouse": [slug, ...], "lever": [...], "ashby": [...],
            "workday": [ {name, cxs_url, site_url}, ... ]}
    """
    companies = load_keywords().get("ats_companies") or {}
    return {k: list(v or []) for k, v in companies.items()}


def salary_floor_lpa() -> float:
    return float(load_keywords().get("salary_floor_lpa", 0) or 0)


def keywords_defaults() -> Dict[str, Any]:
    """Effective defaults for the runtime-tunable settings, sourced from YAML."""
    kw = load_keywords()
    platforms = kw.get("platforms") or {}
    toggles = {**DEFAULT_PLATFORM_TOGGLES, **platforms}
    return {
        "score_threshold": kw.get("score_threshold", 70),
        "platform_toggles": toggles,
        "run_interval_minutes": kw.get("run_interval_minutes", 60),
    }


def source_defaults() -> Dict[str, bool]:
    """Effective source toggles: DEFAULT_SOURCE_TOGGLES merged with keywords.yaml `sources`."""
    sources = load_keywords().get("sources") or {}
    return {**DEFAULT_SOURCE_TOGGLES, **{k: bool(v) for k, v in sources.items()}}


def outreach_settings() -> Dict[str, Any]:
    """Outreach draft generation settings (keywords.yaml `outreach` block).

    Scheduled work stops at drafts. Gmail delivery requires a separate review.
    """
    block = load_keywords().get("outreach") or {}
    return {
        "enabled": bool(block.get("enabled", False)),
        "generate_for_status": list(block.get("generate_for_status") or ["queued", "applied"]),
        "max_per_cycle": int(block.get("max_per_cycle", 5) or 5),
    }


def active_provider_name() -> str:
    """Which provider will be used *by configuration* (static, not a live check).

    Hosted inference always requires an explicit provider, even with saved keys.
    """
    if LLM_PROVIDER != "auto":
        return LLM_PROVIDER if provider_setting_is_valid() else "invalid"
    return "ollama"


def provider_setting_is_valid() -> bool:
    return LLM_PROVIDER in _VALID_PROVIDERS
