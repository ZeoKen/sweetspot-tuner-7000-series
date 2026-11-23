"""Pre-flight check: finds programs that falsify GPU tuning measurements and closes them – only after the user
confirmed it. Shared by Windows (app_ui.py) and Linux (autotuner_linux.py). Standard library only."""
import os
import signal
import subprocess
import sys
import time

CREATE_NO_WINDOW = 0x08000000
VRAM_FLAG_MB = 400            # any other program holding more dedicated VRAM than this is listed too

# lower-case process name (without .exe) -> reason shown to the user
KNOWN = {
    "rtss": "RivaTuner overlay / frame limiter – throttles the test load",
    "msiafterburner": "MSI Afterburner – a second tuning tool fights over the same settings",
    "gputweak": "ASUS GPU Tweak – a second tuning tool fights over the same settings",
    "trixx": "Sapphire TriXX – a second tuning tool fights over the same settings",
    "obs64": "OBS – recording uses the video engine and VRAM bandwidth",
    "obs": "OBS – recording uses the video engine and VRAM bandwidth",
    "streamlabs obs": "Streamlabs – recording uses the video engine and VRAM bandwidth",
    "medal": "Medal – background recording",
    "gamebar": "Xbox Game Bar – overlay / background recording",
    "gamebarftserver": "Xbox Game Bar – background recording",
    "chrome": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "msedge": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "firefox": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "opera": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "brave": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "vivaldi": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "chromium": "Browser with GPU acceleration – holds VRAM and causes load spikes",
    "discord": "Discord – GPU-accelerated app, overlay",
    "wallpaper64": "Wallpaper Engine – renders on the GPU all the time",
    "wallpaper32": "Wallpaper Engine – renders on the GPU all the time",
    "lively": "Lively Wallpaper – renders on the GPU all the time",
    "ollama": "Ollama – AI model can occupy VRAM",
    "ollama app": "Ollama – AI model can occupy VRAM",
    "lm studio": "LM Studio – AI model occupies VRAM",
    "blender": "Blender – may render on the GPU",
}
NEVER = {"system", "idle", "dwm", "explorer", "csrss", "winlogon", "services", "lsass", "svchost", "smss", "wininit",
         "fontdrvhost", "sihost", "taskhostw", "ctfmon", "searchhost", "startmenuexperiencehost", "textinputhost",
         "shellexperiencehost", "applicationframehost", "runtimebroker", "rx9070xt_sweetspot_tuner", "python", "pythonw",
         "rdna4_stress", "rdna4_adlx_bridge", "xorg", "xwayland", "gnome-shell", "kwin_wayland", "kwin_x11", "plasmashell",
         "systemd", "sddm", "gdm", "radeonsoftware", "amdrsserv", "amdow", "atieclxx", "atiesrxx"}


def _norm(name):
    n = name.lower().strip()
    return n[:-4] if n.endswith(".exe") else n


def _windows_processes():
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, creationflags=CREATE_NO_WINDOW).stdout
    procs = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[1].strip('"').isdigit():
            procs.append((int(parts[1].strip('"')), parts[0].strip('"')))
    return procs


def _windows_vram_mb():
    """Dedicated VRAM per PID from the Windows GPU performance counters (built in, no tools)."""
    ps = ("$c = Get-Counter '\\GPU Process Memory(*)\\Dedicated Usage' -ErrorAction SilentlyContinue; "
          "if ($c) { $c.CounterSamples | ForEach-Object { \"$($_.InstanceName)=$([int64]$_.CookedValue)\" } }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20,
                             creationflags=CREATE_NO_WINDOW).stdout
    except Exception:
        return {}
    use = {}
    for line in out.splitlines():
        if "pid_" in line and "=" in line:
            inst, val = line.rsplit("=", 1)
            try:
                pid = int(inst.split("pid_")[1].split("_")[0])
                use[pid] = use.get(pid, 0) + int(val) // (1024 * 1024)
            except (ValueError, IndexError):
                pass
    return use


def _linux_processes():
    procs = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                procs.append((int(d), open(f"/proc/{d}/comm").read().strip()))
            except OSError:
                pass
    return procs


def _linux_vram_mb(pid):
    total = 0
    try:
        for fd in os.listdir(f"/proc/{pid}/fdinfo"):
            try:
                for line in open(f"/proc/{pid}/fdinfo/{fd}"):
                    if line.startswith("drm-memory-vram:"):
                        total += int(line.split()[1]) // 1024          # KiB -> MiB
            except (OSError, ValueError, IndexError):
                pass
    except OSError:
        pass
    return total


def scan():
    """Returns a list of dicts {pid, name, reason, vram_mb} – one entry per program (grouped by name)."""
    me = os.getpid()
    found = {}
    if os.name == "nt":
        procs = _windows_processes()
        vram = _windows_vram_mb()
    else:
        procs = _linux_processes()
        vram = {}
    for pid, name in procs:
        if pid == me:
            continue
        n = _norm(name)
        if n in NEVER:
            continue
        mb = vram.get(pid, 0) if os.name == "nt" else _linux_vram_mb(pid)
        reason = KNOWN.get(n)
        if not reason and mb >= VRAM_FLAG_MB:
            reason = f"holds {mb} MB of graphics memory"
        if not reason:
            continue
        e = found.setdefault(n, {"name": name, "reason": reason, "pids": [], "vram_mb": 0})
        e["pids"].append(pid)
        e["vram_mb"] += mb
    return sorted(found.values(), key=lambda e: -e["vram_mb"])


def close(entries, force=False, wait_s=6.0):
    """Asks the programs to close (like clicking X). force=True kills what is left. Returns names still running."""
    for e in entries:
        for pid in e["pids"]:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid)] + (["/F"] if force else []), capture_output=True,
                                   creationflags=CREATE_NO_WINDOW)
                else:
                    os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
            except Exception:
                pass
    t0 = time.time()
    left = entries
    while time.time() - t0 < wait_s:
        time.sleep(0.5)
        alive = {pid for pid, _n in (_windows_processes() if os.name == "nt" else _linux_processes())}
        left = [e for e in entries if any(p in alive for p in e["pids"])]
        if not left:
            break
    return [e["name"] for e in left]


def cli_prompt(assume_yes=False):
    """Linux / command-line flow: list, ask, close."""
    items = scan()
    if not items:
        print("[Pre-flight] No interfering programs found.")
        return True
    print("[Pre-flight] These programs falsify GPU measurements:")
    for e in items:
        print(f"   - {e['name']}: {e['reason']}" + (f" ({e['vram_mb']} MB VRAM)" if e["vram_mb"] else ""))
    ans = "y" if assume_yes else input("Close them now? Unsaved work in them may be lost. [y/N] ").strip().lower()
    if ans != "y":
        print("[Pre-flight] Continuing without closing – results may be less precise.")
        return True
    left = close(items)
    if left:
        ans = "y" if assume_yes else input(f"Still running: {', '.join(left)}. Force-close? [y/N] ").strip().lower()
        if ans == "y":
            left = close([e for e in items if e["name"] in left], force=True)
    print("[Pre-flight] Done." + (f" Still running: {', '.join(left)}" if left else ""))
    return True


if __name__ == "__main__":
    for e in scan():
        print(e)
    sys.exit(0)
