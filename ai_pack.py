"""AI test pack – the precise AI test for everybody, without Python, PyTorch or a ROCm install (v3.5.15, FP8/INT8 since v3.5.16).

The one kernel that computed wrong under undervolt in the 2026-11-22 diagnosis is PyTorch's small FP16 matrix multiply,
which runs on AMD's hipBLASLt library. This module downloads exactly the parts of AMD's official ROCm wheels that this
test needs (HIP runtime, hipBLASLt, the FP16 / FP8 / INT8 kernels for the user's GPU) from AMD's own package server into the tuner's
"ai_pack" folder. Only the needed files are fetched (HTTP range requests into the wheel archives, ~85 MB instead of
~1.3 GB); every file is CRC-checked by zipfile. Nothing is installed system-wide; "Remove" deletes the folder.
rdna4_aiprobe(.exe) then runs the test natively. Standard library only.

CLI (for testing):  python ai_pack.py --install [--gpu "AMD Radeon RX 9070 XT"] | --status | --remove
"""
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
import zipfile

ROCM_VERSION = "10.2.0"                                       # pinned: the same build every user gets (reproducible)
INDEX = "https://stable.repo.amd.com/rocm/whl-next/"          # AMD's official ROCm wheel index (TheRock)
PACK_FORMAT = 3                                               # 2: + origami.dll; 3 (v3.5.16): + FP8 / INT8 kernels
USER_AGENT = "RDNA4-SweetSpot-Tuner (AI test pack)"

# GPU name -> LLVM target. RDNA 4 is the tuned family; RDNA 3 works with the same pack format (experimental).
_ARCH = [(r"RX\s*9070", "gfx1201"), (r"RX\s*9060", "gfx1200"),
         (r"RX\s*7900|RX\s*7950", "gfx1100"), (r"RX\s*7800|RX\s*7700", "gfx1101"), (r"RX\s*7600|RX\s*7650", "gfx1102")]


def arch_for_gpu(name):
    for rx, arch in _ARCH:
        if re.search(rx, name or "", re.I):
            return arch
    return None


def pack_dir(work_dir):
    return os.path.join(work_dir, "ai_pack")


def probe_exe(work_dir):
    return os.path.join(work_dir, "rdna4_aiprobe.exe" if os.name == "nt" else "rdna4_aiprobe")


def status(work_dir):
    """{'installed': bool, 'arch', 'version', 'mb', 'probe': bool} – cheap, no network."""
    d = pack_dir(work_dir)
    st = {"installed": False, "arch": None, "version": None, "mb": 0, "probe": os.path.exists(probe_exe(work_dir))}
    try:
        with open(os.path.join(d, "pack.json"), encoding="utf-8") as f:
            m = json.load(f)
        if m.get("format") == PACK_FORMAT and all(os.path.exists(os.path.join(d, p)) for p in m.get("files", [])):
            st.update(installed=True, arch=m.get("arch"), version=m.get("rocm"), mb=m.get("mb", 0))
    except Exception:
        pass
    return st


def ready(work_dir, gpu_name=None):
    st = status(work_dir)
    if not (st["installed"] and st["probe"]):
        return False
    want = arch_for_gpu(gpu_name) if gpu_name else None
    return want is None or want == st["arch"]


# ---------------------------------------------------------------- download only what is needed from a remote zip
class _HttpRange(io.RawIOBase):
    def __init__(self, url, counter):
        self.url, self.pos, self.counter = url, 0, counter
        r = urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT}), timeout=60)
        self.size = int(r.headers["Content-Length"])
        if "bytes" not in (r.headers.get("Accept-Ranges") or ""):
            raise RuntimeError("the AMD server does not support partial downloads")

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else (self.pos + off if whence == 1 else self.size + off)
        return self.pos

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        for attempt in range(4):
            try:
                req = urllib.request.Request(self.url, headers={"User-Agent": USER_AGENT,
                                                                "Range": f"bytes={self.pos}-{self.pos + n - 1}"})
                data = urllib.request.urlopen(req, timeout=120).read()
                break
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))
        b[:len(data)] = data
        self.pos += len(data)
        self.counter[0] += len(data)
        return len(data)


def _wheel_url(package, plat):
    """Resolve the wheel URL of `package` for ROCM_VERSION from AMD's PEP 503 index (follows the redirect)."""
    req = urllib.request.Request(INDEX + package + "/", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        base, html = r.geturl(), r.read().decode("utf-8", "replace")
    names = re.findall(r'href="([^"]+\.whl)[^"]*"', html)
    pick = [n for n in names if f"-{ROCM_VERSION}-" in n and plat in n]
    if not pick:
        raise RuntimeError(f"{package} {ROCM_VERSION} for {plat} not found on the AMD server")
    return urllib.parse.urljoin(base, pick[-1])


def _selection(arch, windows):
    """Which members of which wheel. Names are relative to site-packages (same layout as a pip install)."""
    if windows:
        core = ["_rocm_sdk_core/bin/amdhip64_7.dll", "_rocm_sdk_core/bin/rocm_kpack.dll", "_rocm_sdk_core/bin/amd_comgr.dll"]
        # import chain: libhipblaslt -> libtensilelite-host -> origami -> amdhip64_7 -> rocm_kpack
        libs = ["_rocm_sdk_libraries/bin/libhipblaslt.dll", "_rocm_sdk_libraries/bin/libtensilelite-host.dll",
                "_rocm_sdk_libraries/bin/origami.dll"]
        libdir = f"_rocm_sdk_libraries/bin/hipblaslt/library/{arch}/"
    else:   # experimental: same parts from the manylinux wheels
        core = ["_rocm_sdk_core/lib/libamdhip64.so", "_rocm_sdk_core/lib/librocm_kpack.so", "_rocm_sdk_core/lib/libamd_comgr.so",
                "_rocm_sdk_core/lib/libhsa-runtime64.so", "_rocm_sdk_core/lib/rocm_sysdeps/"]
        libs = ["_rocm_sdk_libraries/lib/libhipblaslt.so", "_rocm_sdk_libraries/lib/libtensilelite-host.so",
                "_rocm_sdk_libraries/lib/liborigami.so"]
        libdir = f"_rocm_sdk_libraries/lib/hipblaslt/library/{arch}/"

    def core_pick(n):
        return any(n.startswith(p) for p in core) or ("/share/doc/" in n and "LICENSE" in n.upper())

    def libs_pick(n):
        return any(n.startswith(p) for p in libs) or ("/share/doc/hipblaslt" in n and "LICENSE" in n.upper())

    def dev_pick(n):
        if n == f"_rocm_sdk_libraries/.kpack/blas_lib_{arch}.kpack":
            return True
        if not n.startswith(libdir):
            return False
        f = n[len(libdir):]
        # FP16 in/out (HH), FP8 in / FP16 out (F8F8_HF8) and INT8 in / INT32 out (I8I8_II8) kernels + the index, transform
        # and helper files; all other data types are skipped (v3.5.16: FP8/INT8 added, ComfyUI uses them on RDNA 4)
        return ("_Type_" not in f) or f.startswith(("TensileLibrary_HH_", "TensileLibrary_F8F8_HF8_", "TensileLibrary_I8I8_II8_"))
    return [("rocm-sdk-core", core_pick), ("rocm-sdk-libraries", libs_pick), (f"rocm-sdk-device-{arch}", dev_pick)]


def install(work_dir, gpu_name, progress=None, log=print, stop=None):
    """Download + unpack. progress(fraction, text). Returns (ok, message)."""
    arch = arch_for_gpu(gpu_name)
    if not arch:
        return False, f"no AI test pack for this GPU ({gpu_name or 'unknown'}) – RX 9000 / RX 7000 only"
    windows = os.name == "nt"
    plat = "win_amd64" if windows else "manylinux"
    final, tmp = pack_dir(work_dir), pack_dir(work_dir) + ".download"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    counter, files, t0 = [0], [], time.time()

    def say(frac, text):
        if progress:
            progress(max(0.0, min(1.0, frac)), text)

    try:
        plan = []
        for i, (pkg, pick) in enumerate(_selection(arch, windows)):
            if stop and stop():
                return False, "cancelled"
            say(0.02 + 0.03 * i, f"Asking AMD's server for {pkg} {ROCM_VERSION} …")
            url = _wheel_url(pkg, plat)
            z = zipfile.ZipFile(io.BufferedReader(_HttpRange(url, counter), buffer_size=1 << 20))
            members = [m for m in z.infolist() if not m.is_dir() and pick(m.filename)]
            if not members:
                raise RuntimeError(f"{pkg}: none of the needed files found")
            plan.append((pkg, url, z, members))
        total = sum(m.compress_size for _, _, _, ms in plan for m in ms) or 1
        log(f"AI test pack: {sum(len(ms) for *_, ms in plan)} files, {total / 1e6:.0f} MB download from {INDEX} (ROCm {ROCM_VERSION}, {arch})")
        done = 0
        for _pkg, _url, z, members in plan:
            for m in members:
                if stop and stop():
                    return False, "cancelled"
                dest = os.path.join(tmp, *m.filename.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(m) as src, open(dest, "wb") as out:      # zipfile checks the CRC of every file
                    shutil.copyfileobj(src, out, 1 << 20)
                files.append(m.filename)
                done += m.compress_size
                say(0.10 + 0.88 * done / total, f"Downloading the AI test pack from AMD … {done / 1e6:.0f} / {total / 1e6:.0f} MB")
        if not windows:
            _linux_sonames(tmp)
        mb = round(sum(os.path.getsize(os.path.join(tmp, *f.split("/"))) for f in files) / 1e6)
        with open(os.path.join(tmp, "pack.json"), "w", encoding="utf-8") as f:
            json.dump({"format": PACK_FORMAT, "rocm": ROCM_VERSION, "arch": arch, "gpu": gpu_name, "source": INDEX,
                       "created": time.strftime("%Y-%m-%d %H:%M"), "mb": mb, "files": files}, f, indent=1)
        with open(os.path.join(tmp, "README.txt"), "w", encoding="utf-8") as f:
            f.write("AI test pack of the RDNA 4 Sweet-Spot Tuner.\n"
                    f"Parts of AMD's official ROCm {ROCM_VERSION} wheels (HIP runtime, hipBLASLt and its FP16 kernels for {arch}),\n"
                    f"downloaded unchanged from {INDEX}. License texts of the components are in the share/doc folders.\n"
                    "Used only by rdna4_aiprobe for the AI test. Safe to delete (the tuner can download it again).\n")
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        say(1.0, "AI test pack ready")
        return True, f"{len(files)} files, {mb} MB on disk, {counter[0] / 1e6:.0f} MB downloaded in {time.time() - t0:.0f} s"
    except Exception as e:
        return False, f"download failed: {e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _linux_sonames(root):
    """manylinux wheels ship libfoo.so.X.Y.Z – add the .so.N names the probe and the libraries look for."""
    for d, _dirs, fs in os.walk(root):
        for f in fs:
            m = re.match(r"(.+\.so)\.(\d+)(\.\d+)+$", f)
            if m:
                link = os.path.join(d, f"{m.group(1)}.{m.group(2)}")
                if not os.path.exists(link):
                    try:
                        os.symlink(f, link)
                    except OSError:
                        shutil.copy2(os.path.join(d, f), link)


def remove(work_dir):
    shutil.rmtree(pack_dir(work_dir), ignore_errors=True)
    return not os.path.exists(pack_dir(work_dir))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--gpu", default="AMD Radeon RX 9070 XT")
    ap.add_argument("--dir", default=os.path.dirname(os.path.abspath(__file__)))
    a = ap.parse_args()
    if a.install:
        ok, msg = install(a.dir, a.gpu, progress=lambda f, t: print(f"\r{int(f * 100):3d} %  {t}" + " " * 10, end="", flush=True))
        print("\n" + ("OK: " if ok else "ERROR: ") + msg)
        sys.exit(0 if ok else 1)
    if a.remove:
        print("removed" if remove(a.dir) else "could not remove")
    print(json.dumps(status(a.dir)))
