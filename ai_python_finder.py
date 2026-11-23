"""Finds a Python with a ROCm build of PyTorch for the optional AI soak – on any PC, Windows and Linux (MIT).

Users keep PyTorch+ROCm in very different places: the system Python, conda/miniforge envs, ComfyUI (venv or the
portable "python_embeded"), Stability Matrix, SD WebUI / Forge, Ollama-adjacent tools, or any project venv.
Strategy (fast, no full-disk scan):
  1. explicit choice: --ai-python / RDNA4_AI_PYTHON
  2. last good result (ai_python.txt next to the tuner) if it still works
  3. candidates from PATH, the py launcher, conda/miniforge, user Python installs and bounded globs
     (drive roots / home, max. 3 folder levels) for venv / .venv / python_embeded / env folders
  4. cheap pre-filter: read torch/version.py next to the interpreter and keep only builds with `hip = '...'`
     (ROCm). CUDA, CPU and DirectML builds are skipped without starting a process.
  5. the best candidates are verified for real: import torch, torch.version.hip set, a GPU visible.
"""
import glob
import os
import re
import shutil
import subprocess
import sys

WIN = os.name == "nt"
PY_NAMES = ("python.exe",) if WIN else ("python3", "python")
ENV_DIRS = ("venv", ".venv", "venv_*", "env", ".env", "python_embeded", "python", "envs/*")


def _site_dirs(py):
    d = os.path.dirname(os.path.abspath(py))
    base = os.path.dirname(d) if os.path.basename(d).lower() in ("scripts", "bin") else d
    if WIN:
        yield os.path.join(base, "Lib", "site-packages")
    else:
        yield from glob.glob(os.path.join(base, "lib", "python3*", "site-packages"))
        yield from glob.glob(os.path.join(os.path.expanduser("~"), ".local", "lib", "python3*", "site-packages"))


def rocm_torch_version(py):
    """'6.4…' if torch next to this interpreter is a ROCm build, '' if it is another build, None if no torch found."""
    for sp in _site_dirs(py):
        vf = os.path.join(sp, "torch", "version.py")
        if os.path.isfile(vf):
            try:
                m = re.search(r"^hip\s*[:=][^=\n]*?=?\s*['\"]([^'\"]+)['\"]", open(vf, encoding="utf-8", errors="ignore").read(), re.M)
                return m.group(1) if m else ""
            except OSError:
                return None
    return None


def _candidates(extra_roots=()):
    seen, out = set(), []

    def add(p):
        if p and os.path.isfile(p):
            k = os.path.normcase(os.path.abspath(p))
            if k not in seen:
                seen.add(k); out.append(p)

    for n in PY_NAMES:
        add(shutil.which(n))
    add(sys.executable if not getattr(sys, "frozen", False) else None)
    if WIN:
        try:   # py launcher lists every registered Python
            r = subprocess.run(["py", "-0p"], capture_output=True, text=True, timeout=5)
            for line in r.stdout.splitlines():
                m = re.search(r"([A-Za-z]:\\.*python\.exe)", line)
                if m:
                    add(m.group(1))
        except Exception:
            pass
    home = os.path.expanduser("~")
    roots = list(extra_roots) + [home]
    if WIN:
        roots += [f"{c}:\\" for c in "CDEFGHIJ" if os.path.isdir(f"{c}:\\")]
        for c in ("miniconda3", "anaconda3", "miniforge3", "mambaforge"):
            for b in (home, os.environ.get("ProgramData", "C:\\ProgramData")):
                for p in glob.glob(os.path.join(b, c, "envs", "*", "python.exe")) + [os.path.join(b, c, "python.exe")]:
                    add(p)
        for p in glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python", "Python3*", "python.exe")):
            add(p)
    else:
        roots += ["/opt", "/srv"]
        for c in ("miniconda3", "anaconda3", "miniforge3", "mambaforge", ".conda"):
            for p in glob.glob(os.path.join(home, c, "envs", "*", "bin", "python3")) + [os.path.join(home, c, "bin", "python3")]:
                add(p)
    bin_dir = "Scripts" if WIN else "bin"
    for r in roots:
        for depth in ("", "*", os.path.join("*", "*")):
            for e in ENV_DIRS:
                base = os.path.join(r, depth, e)
                for n in PY_NAMES:
                    for p in glob.glob(os.path.join(base, bin_dir, n)) + glob.glob(os.path.join(base, n)):
                        add(p)
    return out


def verify(py, timeout=40):
    try:
        r = subprocess.run([py, "-c", "import torch,sys; ok = bool(torch.version.hip) and torch.cuda.is_available(); "
                                      "print(torch.__version__, torch.version.hip, torch.cuda.get_device_name(0) if ok else ''); sys.exit(0 if ok else 1)"],
                           capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout or r.stderr).strip()[-160:]
    except Exception as e:
        return False, str(e)


def find(work_dir, explicit=None, log=None, extra_roots=()):
    """Returns (python_path or None, description)."""
    say = log or (lambda *_: None)
    cache = os.path.join(work_dir, "ai_python.txt")
    first = [p for p in (explicit, os.environ.get("RDNA4_AI_PYTHON")) if p]
    try:
        first.append(open(cache, encoding="utf-8").read().strip())
    except OSError:
        pass
    for p in first:
        if p and os.path.isfile(p):
            ok, info = verify(p)
            if ok:
                return p, info
    rocm = [(p, v) for p in _candidates(extra_roots) for v in [rocm_torch_version(p)] if v]
    say(f"AI soak: {len(rocm)} Python installation(s) with a ROCm build of PyTorch found.")
    rocm.sort(key=lambda pv: [int(x) for x in re.findall(r"\d+", pv[1])[:2]], reverse=True)   # newest ROCm first
    for p, v in rocm[:4]:
        ok, info = verify(p)
        if ok:
            try:
                open(cache, "w", encoding="utf-8").write(p)
            except OSError:
                pass
            return p, info
        say(f"    -> {p}: not usable ({info})")
    return None, "no Python with a working ROCm build of PyTorch found (set RDNA4_AI_PYTHON to choose one)"


if __name__ == "__main__":
    print(find(os.path.dirname(os.path.abspath(__file__)), log=print))
