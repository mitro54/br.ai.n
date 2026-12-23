"""Hardware & GGUF Context Auto-Scanner (`cortex/brainstem/scanner.py`).

Inspects GPU VRAM (`nvidia-smi`), system RAM, and local GGUF headers/tensors to compute
exact KV-cache growth rates and safe `ctx_size` recommendations for both Desktop GUI
and Headless modes (across `q8_0`, `q4_0`, and `f16` KV cache quantizations).
"""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path
from typing import Any

from cortex.brainstem import host, status
from cortex.prefrontal.config import get_config
from cortex.synapses.registry import (
    discover_local_ggufs,
    expand_config_paths,
    load_models_registry,
)

# GGUF scalar metadata types -> struct format
_GGUF_SCALAR_FORMATS: dict[int, str] = {
    0: "<B",   # UINT8
    1: "<b",   # INT8
    2: "<H",   # UINT16
    3: "<h",   # INT16
    4: "<I",   # UINT32
    5: "<i",   # INT32
    6: "<f",   # FLOAT32
    7: "<?",   # BOOL
    10: "<Q",  # UINT64
    11: "<q",  # INT64
    12: "<d",  # FLOAT64
}

# Standard GGML quantization block sizes: ggml_type -> (block_elements, block_bytes)
_GGML_TYPE_SIZES: dict[int, tuple[int, int]] = {
    0: (1, 4),       # F32
    1: (1, 2),       # F16
    2: (32, 18),     # Q4_0
    3: (32, 20),     # Q4_1
    6: (32, 22),     # Q5_0
    7: (32, 24),     # Q5_1
    8: (32, 34),     # Q8_0
    9: (32, 36),     # Q8_1
    10: (256, 84),   # Q2_K
    11: (256, 110),  # Q3_K
    12: (256, 144),  # Q4_K
    13: (256, 176),  # Q5_K
    14: (256, 210),  # Q6_K
    15: (256, 292),  # Q8_K
    16: (256, 66),   # IQ2_XXS
    17: (256, 74),   # IQ2_XS
    18: (256, 98),   # IQ3_XXS
    19: (256, 50),   # IQ1_S
    20: (32, 18),    # IQ4_NL
    21: (256, 110),  # IQ3_S
    22: (256, 82),   # IQ2_S
    23: (256, 136),  # IQ4_XS
    24: (1, 1),      # I8
    25: (1, 2),      # I16
    26: (1, 4),      # I32
    27: (1, 8),      # I64
    28: (1, 8),      # F64
    29: (256, 56),   # IQ1_M
    30: (1, 2),      # BF16
    39: (32, 17),    # MXFP4
}

# Bytes per element for common llama.cpp KV cache quantizations
KV_BYTES_PER_ELEMENT: dict[str, float] = {
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 34.0 / 32.0,  # 1.0625
    "q4_0": 18.0 / 32.0,  # 0.5625
}


def read_system_ram_mb() -> dict[str, int]:
    """Read total and available host RAM in MiB from /proc/meminfo."""
    total_kb = 0
    avail_kb = 0
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
    except OSError:
        pass
    return {
        "ram_total_mb": total_kb // 1024,
        "ram_available_mb": avail_kb // 1024,
    }


def _find_gguf_shards(first_shard: Path) -> list[Path]:
    """Locate all split shards belonging to a GGUF file."""
    match = re.match(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", first_shard.name, re.IGNORECASE)
    if not match:
        return [first_shard] if first_shard.is_file() else []
    prefix, _idx, total_str = match.groups()
    total = int(total_str)
    shards = []
    for i in range(1, total + 1):
        candidate = first_shard.parent / f"{prefix}-{i:05d}-of-{total_str}.gguf"
        if candidate.is_file():
            shards.append(candidate)
    return shards or ([first_shard] if first_shard.is_file() else [])


def _read_single_gguf_header(path: Path) -> tuple[dict[str, Any], list[tuple[str, int]]]:
    """Parse GGUF KV metadata and tensor (name, byte_size) pairs from a single shard."""
    kv: dict[str, Any] = {}
    tensors: list[tuple[str, int]] = []

    with path.open("rb") as f:
        header = f.read(24)
        if len(header) < 24:
            raise ValueError(f"File too small to be GGUF: {path}")
        magic, _ver, n_tensors, n_kv = struct.unpack("<4sIQQ", header)
        if magic != b"GGUF":
            raise ValueError(f"Invalid GGUF magic in {path}")

        def read_str() -> str:
            raw_len = f.read(8)
            n = struct.unpack("<Q", raw_len)[0]
            return f.read(n).decode("utf-8", errors="replace")

        def skip_or_read_val(vtype: int, keep: bool = True) -> Any:
            if vtype == 8:  # STRING
                n = struct.unpack("<Q", f.read(8))[0]
                if keep and n <= 1024:
                    return f.read(n).decode("utf-8", errors="replace")
                f.seek(n, os.SEEK_CUR)
                return None
            if vtype == 9:  # ARRAY
                elem_type, count = struct.unpack("<IQ", f.read(12))
                if keep and count <= 256 and elem_type != 8:
                    return [skip_or_read_val(elem_type, keep=True) for _ in range(count)]
                if elem_type in _GGUF_SCALAR_FORMATS:
                    f.seek(count * struct.calcsize(_GGUF_SCALAR_FORMATS[elem_type]), os.SEEK_CUR)
                else:
                    for _ in range(count):
                        skip_or_read_val(elem_type, keep=False)
                return None
            fmt = _GGUF_SCALAR_FORMATS[vtype]
            raw = f.read(struct.calcsize(fmt))
            return struct.unpack(fmt, raw)[0] if keep else None

        interesting_fragments = (
            "general.architecture",
            "block_count",
            "context_length",
            "head_count",
            "key_length",
            "value_length",
            "recurrent_layers",
            "full_attention_interval",
            "indexer",
        )

        for _ in range(n_kv):
            key = read_str()
            vtype = struct.unpack("<I", f.read(4))[0]
            keep = any(frag in key for frag in interesting_fragments)
            val = skip_or_read_val(vtype, keep=keep)
            if keep and val is not None:
                kv[key] = val

        for _ in range(n_tensors):
            t_name = read_str()
            n_dims = struct.unpack("<I", f.read(4))[0]
            dims = struct.unpack(f"<{n_dims}Q", f.read(8 * n_dims)) if n_dims else ()
            t_type, _offset = struct.unpack("<IQ", f.read(12))
            n_elems = 1
            for d in dims:
                n_elems *= d
            blk_elems, blk_bytes = _GGML_TYPE_SIZES.get(t_type, (1, 2))
            byte_size = int((n_elems + blk_elems - 1) // blk_elems) * blk_bytes
            tensors.append((t_name, byte_size))

    return kv, tensors


def parse_gguf_metadata(model_path: str | Path, extra_args: list[str] | None = None) -> dict[str, Any]:
    """Parse GGUF architecture, GPU vs CPU weight footprint, and KV cache sizing."""
    path = Path(os.path.expanduser(str(model_path)))
    shards = _find_gguf_shards(path)
    if not shards:
        raise FileNotFoundError(f"GGUF model not found: {path}")

    kv, first_tensors = _read_single_gguf_header(shards[0])
    all_tensors = list(first_tensors)
    for extra_shard in shards[1:]:
        _, shard_tensors = _read_single_gguf_header(extra_shard)
        all_tensors.extend(shard_tensors)

    # Identify regex patterns offloaded to CPU via `-ot <pattern>=CPU`
    args = list(extra_args or [])
    cpu_override_patterns: list[re.Pattern[str]] = []
    for idx, tok in enumerate(args):
        if tok in ("-ot", "--override-tensor") and idx + 1 < len(args):
            spec = args[idx + 1]
            for entry in spec.split(","):
                if "=" in entry:
                    pat, target = entry.split("=", 1)
                    if target.strip().upper() == "CPU":
                        try:
                            cpu_override_patterns.append(re.compile(pat.strip()))
                        except re.error:
                            pass

    gpu_bytes = 0
    cpu_bytes = 0
    for t_name, t_bytes in all_tensors:
        if any(pat.search(t_name) for pat in cpu_override_patterns):
            cpu_bytes += t_bytes
        else:
            gpu_bytes += t_bytes

    # Account for optional multimodal projector (`--mmproj`) on CPU vs GPU
    mmproj_bytes = 0
    mmproj_on_cpu = "--no-mmproj-offload" in args
    for idx, tok in enumerate(args):
        if tok == "--mmproj" and idx + 1 < len(args):
            mp = Path(os.path.expanduser(args[idx + 1]))
            if mp.is_file():
                mmproj_bytes = mp.stat().st_size
                if mmproj_on_cpu:
                    cpu_bytes += mmproj_bytes
                else:
                    gpu_bytes += mmproj_bytes
            break

    total_disk_bytes = sum(s.stat().st_size for s in shards) + mmproj_bytes
    arch = str(kv.get("general.architecture", "llama"))
    block_count = int(kv.get(f"{arch}.block_count", 32))
    context_length = int(kv.get(f"{arch}.context_length", 131072))
    head_count_kv = int(kv.get(f"{arch}.attention.head_count_kv", kv.get(f"{arch}.attention.head_count", 8)))
    key_length = int(kv.get(f"{arch}.attention.key_length", 128))
    value_length = int(kv.get(f"{arch}.attention.value_length", key_length))

    # Count full-attention layers (hybrid SSM/DeltaNet models only allocate KV on non-recurrent layers)
    recurrent_layers = kv.get(f"{arch}.attention.recurrent_layers")
    full_attn_interval = kv.get(f"{arch}.full_attention_interval")
    if isinstance(recurrent_layers, list) and recurrent_layers:
        full_attention_layers = sum(1 for is_rec in recurrent_layers if not is_rec)
        recurrent_layer_count = sum(1 for is_rec in recurrent_layers if is_rec)
    elif isinstance(full_attn_interval, int) and full_attn_interval > 1:
        full_attention_layers = max(1, block_count // full_attn_interval)
        recurrent_layer_count = block_count - full_attention_layers
    else:
        full_attention_layers = block_count
        recurrent_layer_count = 0

    # Sparse attention Lightning/DSA indexer key cache (e.g. Qwen4 `qwen4exp` & DeepSeek MLA)
    indexer_heads = int(kv.get(f"{arch}.attention.indexer.head_count", 0))
    indexer_key_len = int(kv.get(f"{arch}.attention.indexer.key_length", 0))
    indexer_elems_per_layer = indexer_heads * indexer_key_len

    # MTP speculative draft adds a lightweight extra draft KV context when enabled
    uses_mtp = "--spec-type" in args and "draft-mtp" in args
    effective_kv_layers = full_attention_layers + (1 if uses_mtp else 0)

    kv_elems_per_token_per_layer = (
        (head_count_kv * key_length) + (head_count_kv * value_length) + (indexer_elems_per_layer // 2)
    )
    kv_mib_per_1k: dict[str, float] = {}
    for q_name, bpe in KV_BYTES_PER_ELEMENT.items():
        bytes_per_1k = 1024 * effective_kv_layers * kv_elems_per_token_per_layer * bpe
        kv_mib_per_1k[q_name] = round(bytes_per_1k / (1024 * 1024), 2)

    return {
        "architecture": arch,
        "shards": len(shards),
        "disk_size_mb": round(total_disk_bytes / (1024 * 1024)),
        "gpu_weights_mb": round(gpu_bytes / (1024 * 1024)),
        "cpu_offloaded_mb": round(cpu_bytes / (1024 * 1024)),
        "mmproj_mb": round(mmproj_bytes / (1024 * 1024)),
        "mmproj_on_cpu": mmproj_on_cpu,
        "block_count": block_count,
        "full_attention_layers": full_attention_layers,
        "recurrent_layers": recurrent_layer_count,
        "head_count_kv": head_count_kv,
        "key_length": key_length,
        "value_length": value_length,
        "max_context_length": context_length,
        "uses_mtp": uses_mtp,
        "kv_mib_per_1k_tokens": kv_mib_per_1k,
    }


def _snap_context_size(raw_tokens: int, max_tokens: int) -> int:
    """Snap raw token budget down to clean power/step boundaries (min 4096)."""
    clamped = min(raw_tokens, max_tokens)
    if clamped < 4096:
        return 4096
    if clamped >= 65536:
        return (clamped // 16384) * 16384
    if clamped >= 16384:
        return (clamped // 8192) * 8192
    return (clamped // 4096) * 4096


def recommend_context_budgets(
    gguf_info: dict[str, Any],
    vram_total_mb: int,
    gui_overhead_mb: int = 1600,
    comfy_idle_mb: int = 0,
    safety_margin_mb: int = 450,
    live_vram_used_mb: int | None = None,
) -> dict[str, Any]:
    """Compute recommended `ctx_size` for Desktop GUI vs Headless modes across KV quants."""
    # Fixed non-KV VRAM overhead calibrated on RTX 4090 / llama.cpp CUDA:
    # CUDA context reserve (~250 MiB) + compute graph/recurrent state (~850 MiB).
    driver_reserve_mb = 250
    compute_and_rs_mb = 850
    gpu_weights_mb = int(gguf_info.get("gpu_weights_mb", 0))
    max_ctx = int(gguf_info.get("max_context_length", 131072))
    kv_rates = gguf_info.get("kv_mib_per_1k_tokens", {})

    def _for_budget(avail_vram_mb: int) -> dict[str, Any]:
        kv_budget_mb = max(0, avail_vram_mb - gpu_weights_mb - compute_and_rs_mb - safety_margin_mb)
        per_quant: dict[str, int] = {}
        for q_name in ("q8_0", "q4_0", "f16"):
            rate = float(kv_rates.get(q_name, 0.0))
            if rate <= 0 or kv_budget_mb <= 0:
                per_quant[q_name] = 4096
            else:
                raw_tokens = int((kv_budget_mb / rate) * 1024)
                per_quant[q_name] = _snap_context_size(raw_tokens, max_ctx)
        return {
            "usable_vram_mb": avail_vram_mb,
            "kv_budget_mb": kv_budget_mb,
            "recommended_ctx": per_quant,
        }

    headless_usable = max(0, vram_total_mb - driver_reserve_mb - comfy_idle_mb)
    # When idle desktop VRAM is directly measured (no LLM currently loaded), use the real measured desktop footprint
    # instead of double-counting driver_reserve + fixed gui_overhead_mb.
    if live_vram_used_mb is not None and 0 < live_vram_used_mb < 4096:
        desktop_usable = max(0, vram_total_mb - max(live_vram_used_mb, 600) - comfy_idle_mb)
    else:
        desktop_usable = max(0, headless_usable - gui_overhead_mb)

    return {
        "headless": _for_budget(headless_usable),
        "desktop_gui": _for_budget(desktop_usable),
    }


async def scan_hardware_and_models() -> dict[str, Any]:
    """Run a full hardware + GGUF model scan and return context recommendations."""
    cfg = get_config()
    gpu_info = await status.query_gpu_metrics()
    gui_info = await host.get_gui_status()
    ram_info = read_system_ram_mb()

    vram_total_mb = gpu_info["vram_total_mb"] if gpu_info else 0
    live_vram_used_mb = int(gpu_info["vram_used_mb"]) if gpu_info and "vram_used_mb" in gpu_info else None
    gui_overhead = cfg.hardware.gui_vram_overhead_mb
    safety_margin = cfg.hardware.vram_safety_margin_mb

    registry = load_models_registry()
    model_reports: list[dict[str, Any]] = []

    # 1. Configured presets
    for preset_name, raw_preset in registry.get("presets", {}).items():
        if not isinstance(raw_preset, dict):
            continue
        preset = expand_config_paths(raw_preset)
        if preset.get("provider", "llamacpp") != "llamacpp":
            continue
        model_path = preset.get("model", "")
        entry: dict[str, Any] = {
            "name": preset_name,
            "model_path": model_path,
            "current_ctx_size": int(preset.get("ctx_size", cfg.hardware.expert_ctx)),
        }
        try:
            gguf_info = parse_gguf_metadata(model_path, preset.get("args"))
            entry["gguf"] = gguf_info
            if vram_total_mb > 0:
                entry["recommendations"] = recommend_context_budgets(
                    gguf_info,
                    vram_total_mb=vram_total_mb,
                    gui_overhead_mb=gui_overhead,
                    safety_margin_mb=safety_margin,
                    live_vram_used_mb=live_vram_used_mb,
                )
        except (OSError, ValueError) as e:
            entry["error"] = str(e)
        model_reports.append(entry)

    # 2. Auto-discovered standalone GGUFs
    for label, gcfg in discover_local_ggufs(registry).items():
        entry = {
            "name": label,
            "model_path": gcfg.get("model", ""),
            "current_ctx_size": int(gcfg.get("ctx_size", cfg.hardware.expert_ctx)),
        }
        try:
            gguf_info = parse_gguf_metadata(gcfg["model"], gcfg.get("args"))
            entry["gguf"] = gguf_info
            if vram_total_mb > 0:
                entry["recommendations"] = recommend_context_budgets(
                    gguf_info,
                    vram_total_mb=vram_total_mb,
                    gui_overhead_mb=gui_overhead,
                    safety_margin_mb=safety_margin,
                    live_vram_used_mb=live_vram_used_mb,
                )
        except (OSError, ValueError) as e:
            entry["error"] = str(e)
        model_reports.append(entry)

    return {
        "gpu": gpu_info,
        "gui": gui_info,
        "ram": ram_info,
        "models": model_reports,
    }


def format_scan_markdown(report: dict[str, Any]) -> str:
    """Format a hardware scan report cleanly for `!scan` chat replies."""
    lines = ["🔬 **br.ai.n Hardware & Context Auto-Scan**\n"]
    gpu = report.get("gpu")
    if gpu:
        lines.append(
            f"- **GPU:** `{gpu['name']}` - `{gpu['vram_used_mb']} / {gpu['vram_total_mb']} MiB` "
            f"used (`{gpu['vram_free_mb']} MiB` free, {gpu['temperature_c']}°C)"
        )
    else:
        lines.append("- **GPU:** Not detected (`nvidia-smi` unavailable)")

    gui = report.get("gui") or {}
    lines.append(f"- **Display Mode:** `{gui.get('mode', 'unknown')}` (`gdm3` running: `{gui.get('gui_running', False)}`)")

    ram = report.get("ram") or {}
    if ram.get("ram_total_mb"):
        lines.append(f"- **System RAM:** `{ram['ram_available_mb']} MiB` available / `{ram['ram_total_mb']} MiB` total")

    models = report.get("models") or []
    if models:
        lines.append("\n**Recommended `ctx_size` per Model:**")
        lines.append("| Model | Current `ctx` | GPU Weights | Desktop GUI (`q8_0` / `q4_0`) | Headless (`q8_0` / `q4_0`) |")
        lines.append("| :--- | :---: | :---: | :---: | :---: |")
        for m in models:
            if "error" in m:
                lines.append(f"| `{m['name']}` | `{m['current_ctx_size']}` | - | Error: {m['error']} | - |")
                continue
            g = m.get("gguf", {})
            rec = m.get("recommendations", {})
            desk = rec.get("desktop_gui", {}).get("recommended_ctx", {})
            head = rec.get("headless", {}).get("recommended_ctx", {})
            lines.append(
                f"| `{m['name']}` | `{m['current_ctx_size']}` | `{g.get('gpu_weights_mb', 0)} MiB` "
                f"(CPU: `{g.get('cpu_offloaded_mb', 0)} MiB`) | "
                f"`{desk.get('q8_0', '-')}` / `{desk.get('q4_0', '-')}` | "
                f"`{head.get('q8_0', '-')}` / `{head.get('q4_0', '-')}` |"
            )

    return "\n".join(lines)
