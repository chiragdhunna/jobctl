"""Heuristics for choosing a local general-purpose text model. No network access."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from backend import config

# Ranked preference for extraction and writing within the same memory tier.
# Values are conservative download sizes (decimal GB), not benchmark results.
SHORTLIST = {
    "qwen3.5:27b": 20.0,
    "qwen3:14b": 9.3,
    "qwen3.5:9b": 7.6,
    "qwen3:8b": 5.2,
    "llama3.1:8b": 4.9,
    "qwen3.5:4b": 4.0,
    "qwen3:4b": 2.5,
    "qwen3:4b-instruct-2507-q4_K_M": 2.5,
    "qwen3.5:2b": 3.1,
    "qwen3:1.7b": 1.4,
}


@dataclass(frozen=True)
class Hardware:
    ram_gib: float
    available_gib: float
    vram_gib: float = 0
    free_vram_gib: float = 0
    logical_cpus: int = 1


def hardware() -> Hardware:
    import psutil

    ram = psutil.virtual_memory()
    total, free = 0, 0
    try:
        output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"],
            timeout=3, text=True, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # Use the card with most room. Don't assume a model can span cards.
        total, free = max(
            (tuple(map(int, row.split(","))) for row in output.splitlines()),
            key=lambda pair: pair[1],
        )
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass  # Other GPUs and unified memory systems use the RAM estimate.
    return Hardware(
        ram.total / 2**30, ram.available / 2**30,
        total / 1024, free / 1024, os.cpu_count() or 1,
    )


def working_set(size_gb: float) -> float:
    """GiB for weights plus rough runtime and context headroom."""
    return size_gb * 10**9 / 2**30 + 0.5 + 0.5 * config.OLLAMA_NUM_CTX / 8192


def choose_model(sizes: dict[str, float], hw: Hardware, *, now: bool = True) -> Optional[str]:
    """Favor GPU residency, then smaller CPU work on machines without spare VRAM."""
    ram_budget = max(0, min(hw.ram_gib * .55, hw.ram_gib - 4))
    gpu_budget = hw.vram_gib * .88
    if now:
        ram_budget = min(ram_budget, hw.available_gib - 1.5)
        gpu_budget = min(gpu_budget, hw.free_vram_gib - .25)
    # On CPU, avoid choosing a large, slow model just because it fits.
    cpu_preferred = 3.5 if hw.logical_cpus <= 4 else 5.0
    for budget in (gpu_budget, min(ram_budget, cpu_preferred), ram_budget):
        for tag in SHORTLIST:
            if tag in sizes and sizes[tag] > 0 and working_set(sizes[tag]) <= budget:
                return tag
    return None
