CREATE_NO_WINDOW = 0x08000000
"""Zero-Dependency Pre-Flight VRAM Check & Cleanup fuer RDNA 4 SweetSpot Tuner v2."""
import gc
import subprocess


def get_vram_usage_mb():
    """Liest die aktuelle dedizierte GPU-Speicherbelegung ueber Windows Performance Counter (MB)."""
    cmd = (
        "$c = Get-Counter '\\GPU Adapter Memory(*)\\Dedicated Usage' -ErrorAction SilentlyContinue; "
        "if ($c) { [math]::Round(($c.CounterSamples | Measure-Object CookedValue -Sum).Sum / 1MB) } else { -1 }"
    )
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=6, creationflags=CREATE_NO_WINDOW)
        val = res.stdout.strip()
        return int(val) if val.lstrip("-").isdigit() else -1
    except Exception:
        return -1


def find_gpu_heavy_processes():
    """Findet typische VRAM-Fresser im Hintergrund (ComfyUI, Ollama, Games)."""
    watch = ("ollama", "comfyui", "lmstudio", "koboldcpp", "blender", "furmark", "3dmark")
    found = []
    try:
        res = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=5, creationflags=CREATE_NO_WINDOW)
        for line in res.stdout.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if not parts:
                continue
            name = parts[0].lower()
            if any(w in name for w in watch):
                if parts[0] not in found:
                    found.append(parts[0])
    except Exception:
        pass
    return found


def run_vram_preflight(log_fn=None, warn_mb=2500):
    """Fuehrt vor Phase 0 eine VRAM-Pruefung durch und gibt freien Speicher-Status zurueck."""
    gc.collect()
    used_mb = get_vram_usage_mb()
    heavy = find_gpu_heavy_processes()
    if log_fn:
        if used_mb >= 0:
            log_fn(f"[Pre-Flight] Dedicated VRAM currently in use: {used_mb} MB")
            if used_mb > warn_mb:
                log_fn(f"[!] High VRAM usage ({used_mb} MB > {warn_mb} MB). Close browsers/AI tools for the cleanest results.")
            else:   # v3.5.9: 1.5-2 GB is normal for Windows desktop + high-res/high-refresh monitors (Reddit) - no warning
                log_fn("    (normal for the Windows desktop - no need to close anything)")
        if heavy:
            log_fn(f"[!] Background GPU/AI processes detected: {', '.join(heavy)}")
    return {"used_mb": used_mb, "heavy_procs": heavy}
