"""Run python -m backend.llm.advisor to size a local model without loading one."""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from html.parser import HTMLParser

import requests

from backend import config
from backend.llm.models import SHORTLIST, choose_model, hardware, working_set
from backend.llm.ollama_provider import OllamaError, OllamaProvider


class TagSizes(HTMLParser):
    """Only accept size metadata for allowlisted official tags, never commands."""

    def __init__(self) -> None:
        super().__init__()
        self.tag = ""
        self.sizes: dict[str, float] = {}

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.tag = (dict(attrs).get("href") or "").removeprefix("/library/")

    def handle_endtag(self, tag):
        if tag == "a":
            self.tag = ""

    def handle_data(self, data):
        if self.tag not in SHORTLIST:
            return
        # The library may list a size range. Use the conservative upper end.
        for number, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(GB|MB)\b", data):
            gb = float(number) / (1000 if unit == "MB" else 1)
            if 0.1 <= gb <= 100:
                self.sizes[self.tag] = max(gb, self.sizes.get(self.tag, 0))


def _refresh(family: str) -> dict[str, float]:
    try:
        response = requests.get(
            f"https://ollama.com/library/{family}/tags", timeout=(3, 5), allow_redirects=False,
        )
        if response.status_code == 200:
            parser = TagSizes()
            parser.feed(response.text)
            return {k: v for k, v in parser.sizes.items() if k.startswith(family + ":")}
    except (requests.RequestException, ValueError):
        pass
    return {}


def advise(offline: bool = False) -> dict:
    hw = hardware()
    live = {}
    if not offline:
        families = sorted({tag.split(":")[0] for tag in SHORTLIST})
        with ThreadPoolExecutor(max_workers=3) as pool:
            for result in pool.map(_refresh, families):
                live.update(result)
    local = OllamaProvider()
    loaded = None
    try:
        installed = local.installed()
        error = None
    except OllamaError as exc:
        installed, error = {}, str(exc)
    if installed:
        try:
            loaded = local.running_model(installed)
        except OllamaError:
            pass  # Older local daemons may lack /api/ps.
    sizes = {**SHORTLIST, **live, **{k: v for k, v in installed.items() if k in SHORTLIST}}
    now = loaded or choose_model(sizes, hw)
    target = choose_model(sizes, hw, now=False)
    # Prefer an installed quantization of the suggested family/size.
    for tag in installed:
        if tag not in SHORTLIST:
            continue
        if now and tag.startswith(now + "-") and choose_model({tag: installed[tag]}, hw):
            now = tag
        if target and tag.startswith(target + "-") and choose_model({tag: installed[tag]}, hw, now=False):
            target = tag
    return {
        "hardware": {k: round(v, 2) for k, v in asdict(hw).items()},
        "context_tokens": config.OLLAMA_NUM_CTX,
        "catalog": "offline" if offline else f"refreshed {len(live)}/{len(SHORTLIST)}",
        "ollama_error": error,
        "installed": sorted(installed),
        "loaded": loaded,
        "installed_fit_now": loaded or choose_model(installed, hw),
        "fit_now": now,
        "target": target,
        "recommended": now or target,
        "candidates": {
            tag: {
                "size_gb": round(size, 2), "estimated_gib": round(working_set(size), 2),
                "source": "installed" if tag in installed else "ollama.com" if tag in live else "bundled",
            } for tag, size in sizes.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Skip ollama.com. Still check the local daemon.")
    parser.add_argument("--json", action="store_true", help="Show complete machine-readable results.")
    args = parser.parse_args()
    result = advise(offline=args.offline)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    hw = result["hardware"]
    print(f"RAM available/total: {hw['available_gib']}/{hw['ram_gib']} GiB | "
          f"NVIDIA VRAM free/total: {hw['free_vram_gib']}/{hw['vram_gib']} GiB | "
          f"Logical CPUs: {hw['logical_cpus']}")
    print(f"Ollama library: {result['catalog']}. Context: {result['context_tokens']} tokens.")
    print("Local daemon:", result["ollama_error"] or f"{len(result['installed'])} local models installed.")
    print("Installed fit at current load:", result["installed_fit_now"] or "none")
    if result["loaded"]:
        print("Already loaded and reusable:", result["loaded"])
    tag = result["recommended"]
    if not tag:
        print("No suitable model in the shortlist. Try a smaller context or use non-LLM matching.")
        return
    if not result["fit_now"]:
        print("Low memory: close heavy apps before loading a model, then check again.")
    item = result["candidates"][tag]
    print(f"Suggested model: {tag} ({item['source']}, {item['size_gb']} GB, "
          f"~{item['estimated_gib']} GiB working memory).")
    if tag != result["target"]:
        print("With more free memory, also consider", result["target"])
    if tag not in result["installed"]:
        print(f"  ollama pull {tag}")
    print("Set in .env and restart the API and worker:")
    print("  OLLAMA_MODEL=auto")
    print(f"  # To pin this model instead, set OLLAMA_MODEL={tag}")
    print("Heuristic for writing and JSON extraction. Prefers GPU fit and limits CPU load.")
    print("VRAM detection uses nvidia-smi. Estimates assume unloaded models and include context headroom.")


if __name__ == "__main__":
    main()
