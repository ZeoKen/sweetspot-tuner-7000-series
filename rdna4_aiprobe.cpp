// rdna4_aiprobe – the precise AI test of the RDNA 4 Sweet-Spot Tuner, without Python or PyTorch.
//
// Why it exists: in 7 diagnosis runs on an RX 9070 XT (2026-11-22) exactly one thing computed wrong under undervolt:
// PyTorch's small FP16 matrix multiply (768x768), which runs on AMD's hipBLASLt library (-113 mV: 26/4889 wrong,
// -100 mV: ~2-6/6000, -88 mV: ~1/5000, factory 0). Exact Vulkan re-implementations of the same math stayed clean.
// This program calls the very same library directly: amdhip64 + hipBLASLt from AMD's official ROCm wheels, which the
// tuner downloads on request into its own "ai_pack" folder (ai_pack.py). Nothing is installed system-wide.
//
// Libraries are loaded at run time (LoadLibrary / dlopen), so this file needs no ROCm headers or SDK to build:
//   Windows: cl /nologo /EHsc /O2 /std:c++17 rdna4_aiprobe.cpp /Fe:rdna4_aiprobe.exe
//   Linux:   g++ -O2 -std=c++17 rdna4_aiprobe.cpp -ldl -o rdna4_aiprobe
//
// v3.5.16: besides FP16 it also runs FP8 (E4M3 in, FP16 out) and INT8 (in, INT32 out) matrices on the same matrix cores
// (RDNA 4 WMMA) - ComfyUI's newer kernels and FP8/INT8 checkpoints use those paths (suggestion from r/ROCm). A data type
// whose kernels hipBLASLt cannot find (e.g. RDNA 3 has no FP8) is skipped, FP16 is required.
// Usage: rdna4_aiprobe --pack <ai_pack dir> [--seconds 60] [--out result.json] [--info]
// Output: one JSON line {"ok":..,"reason":..,"cycles":..,"seconds":..,"device":..}; exit 0 = clean, 2 = wrong result,
//         3 = not usable (library missing, no GPU, ...). Same contract as ai_stress.py.
// License: MIT (same as the tuner).
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
typedef HMODULE lib_t;
static lib_t open_lib(const std::string& p) { return LoadLibraryExA(p.c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH); }
static void* sym(lib_t l, const char* n) { return (void*)GetProcAddress(l, n); }
static const char* SEP = "\\";
#else
#include <dlfcn.h>
typedef void* lib_t;
static lib_t open_lib(const std::string& p) { return dlopen(p.c_str(), RTLD_NOW | RTLD_GLOBAL); }
static void* sym(lib_t l, const char* n) { return dlsym(l, n); }
static const char* SEP = "/";
#endif

// ---- the few HIP / hipBLASLt declarations we need (values from hip/library_types.h, hipblas-common.h, hipblaslt.h)
typedef int hipError_t;
typedef int hipblasStatus_t;
typedef void* hipStream_t;
enum { HIP_R_32F = 0, HIP_R_16F = 2, HIP_R_8I = 3, HIP_R_32I = 10, HIP_R_8F_E4M3 = 28, HIP_R_8F_E4M3_FNUZ = 1000 };
enum { HIPBLAS_COMPUTE_32F = 2, HIPBLAS_COMPUTE_32I = 9 };
enum { HIPBLAS_OP_N = 111, HIPBLAS_OP_T = 112 };
enum { HIPBLASLT_MATMUL_DESC_TRANSA = 0, HIPBLASLT_MATMUL_DESC_TRANSB = 1 };
enum { HIPBLASLT_MATMUL_PREF_MAX_WORKSPACE_BYTES = 1 };
enum { hipMemcpyHostToDevice = 1, hipMemcpyDeviceToHost = 2 };
struct LtAlgo { uint8_t data[16]; size_t max_workspace_bytes; };
struct LtHeur { LtAlgo algo; size_t workspaceSize; hipblasStatus_t state; float wavesCount; int reserved[4]; };

static hipError_t (*hipInit_)(unsigned);
static hipError_t (*hipGetDeviceCount_)(int*);
static hipError_t (*hipSetDevice_)(int);
static hipError_t (*hipDeviceGetName_)(char*, int, int);
static hipError_t (*hipDeviceGetPCIBusId_)(char*, int, int);
static hipError_t (*hipDeviceTotalMem_)(size_t*, int);
static hipError_t (*hipMalloc_)(void**, size_t);
static hipError_t (*hipFree_)(void*);
static hipError_t (*hipMemcpy_)(void*, const void*, size_t, int);
static hipError_t (*hipDeviceSynchronize_)();
static const char* (*hipGetErrorString_)(hipError_t);
static hipblasStatus_t (*ltCreate)(void**);
static hipblasStatus_t (*ltLayoutCreate)(void**, int, uint64_t, uint64_t, int64_t);
static hipblasStatus_t (*ltDescCreate)(void**, int, int);
static hipblasStatus_t (*ltDescSetAttr)(void*, int, const void*, size_t);
static hipblasStatus_t (*ltPrefCreate)(void**);
static hipblasStatus_t (*ltPrefSetAttr)(void*, int, const void*, size_t);
static hipblasStatus_t (*ltHeuristic)(void*, void*, void*, void*, void*, void*, void*, int, LtHeur*, int*);
static hipblasStatus_t (*ltMatmul)(void*, void*, const void*, const void*, void*, const void*, void*, const void*,
                                   const void*, void*, void*, void*, const LtAlgo*, void*, size_t, hipStream_t);

static std::string g_out;
static auto g_t0 = std::chrono::steady_clock::now();
static std::string g_device;
static int g_pci_bus = -1;
static std::string g_modes = "FP16";

static std::string to_lower_ascii(std::string s) {
    for (char& c : s) if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    return s;
}
static int parse_pci_bus(const char* bdf) {
    if (!bdf || !bdf[0]) return -1;
    // Format "0000:03:00.0" or "03:00.0"
    const char* c1 = strchr(bdf, ':');
    if (!c1) return -1;
    const char* c2 = strchr(c1 + 1, ':');
    const char* bus_str = c2 ? (c1 + 1) : bdf;
    char* endp = nullptr;
    long v = strtol(bus_str, &endp, 16);
    return (endp && endp != bus_str && v >= 0 && v <= 255) ? (int)v : -1;
}
static bool looks_integrated(const std::string& name) {
    std::string lc = to_lower_ascii(name);
    if (lc.find(" rx ") != std::string::npos || lc.find("pro ") != std::string::npos ||
        lc.find("instinct") != std::string::npos || lc.find("w7") != std::string::npos || lc.find("w6") != std::string::npos)
        return false;
    return lc.find("radeon(tm) graphics") != std::string::npos || lc == "amd radeon graphics" ||
           lc.find("vega") != std::string::npos || lc.find("780m") != std::string::npos || lc.find("890m") != std::string::npos;
}

static std::string esc(const std::string& s) {
    std::string o;
    for (char c : s) { if (c == '"' || c == '\\') o += '\\'; if ((unsigned char)c >= 32) o += c; }
    return o;
}
static double elapsed() { return std::chrono::duration<double>(std::chrono::steady_clock::now() - g_t0).count(); }
[[noreturn]] static void finish(int code, bool ok, const std::string& reason, long long cycles) {
    char buf[1024];
    snprintf(buf, sizeof buf, "{\"ok\": %s, \"reason\": \"%s\", \"cycles\": %lld, \"seconds\": %.1f, \"device\": \"%s\", \"pci_bus\": %d, "
             "\"engine\": \"hipBLASLt (native)\", \"modes\": \"%s\", \"vram_gb\": 0, \"checked_gb\": 0}",
             ok ? "true" : "false", esc(reason).c_str(), cycles, elapsed(), esc(g_device).c_str(), g_pci_bus, g_modes.c_str());
    printf("%s\n", buf);
    fflush(stdout);
    if (!g_out.empty()) { FILE* f = fopen(g_out.c_str(), "wb"); if (f) { fputs(buf, f); fclose(f); } }
    exit(code);
}
template <class F> static bool load(lib_t l, F& fp, const char* n) { fp = (F)sym(l, n); return fp != nullptr; }

static uint16_t f2h(float f) {   // float -> IEEE half, round to nearest even (inputs are small, no inf/nan)
    uint32_t x; memcpy(&x, &f, 4);
    uint32_t sign = (x >> 16) & 0x8000, mant = x & 0x7fffff; int exp = (int)((x >> 23) & 0xff) - 127 + 15;
    if (exp <= 0) {
        if (exp < -10) return (uint16_t)sign;
        mant |= 0x800000; int shift = 14 - exp; uint32_t h = mant >> shift; uint32_t rem = mant & ((1u << shift) - 1), half = 1u << (shift - 1);
        if (rem > half || (rem == half && (h & 1))) h++;
        return (uint16_t)(sign | h);
    }
    if (exp >= 31) return (uint16_t)(sign | 0x7bff);
    uint32_t h = sign | ((uint32_t)exp << 10) | (mant >> 13); uint32_t rem = mant & 0x1fff;
    if (rem > 0x1000 || (rem == 0x1000 && (h & 1))) h++;
    return (uint16_t)h;
}

int main(int argc, char** argv) {
    std::string pack, only, req_gpu; double seconds = 60; bool info = false; int req_pci_bus = -1;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--pack" && i + 1 < argc) pack = argv[++i];
        else if (a == "--seconds" && i + 1 < argc) seconds = atof(argv[++i]);
        else if (a == "--out" && i + 1 < argc) g_out = argv[++i];
        else if (a == "--info") info = true;
        else if (a == "--only" && i + 1 < argc) only = argv[++i];   // e.g. --only FP16 (diagnosis: the v3.5.15 pattern)
        else if (a == "--pci-bus" && i + 1 < argc) req_pci_bus = atoi(argv[++i]);
        else if (a == "--gpu" && i + 1 < argc) req_gpu = argv[++i];
    }
    if (pack.empty()) finish(3, false, "--pack missing", 0);
#ifdef _WIN32
    {   // v3.5.16: Windows sleeps in 15.6 ms steps by default - the "2 ms pause" was really ~16 ms (62 runs/s, the GPU
        // idled at ~800 MHz, owner test 20:33: clean even at -190 mV). 1 ms timer resolution = real 2 ms pauses.
        HMODULE wm = LoadLibraryA("winmm.dll");
        typedef unsigned (__stdcall *tbp_t)(unsigned);
        tbp_t tbp = wm ? (tbp_t)GetProcAddress(wm, "timeBeginPeriod") : nullptr;
        if (tbp) tbp(1);
    }
    std::string core = pack + SEP + "_rocm_sdk_core" + SEP + "bin", libs = pack + SEP + "_rocm_sdk_libraries" + SEP + "bin";
    SetDllDirectoryA(core.c_str());   // amdhip64 loads rocm_kpack / amd_comgr from here
    lib_t hip = open_lib(core + SEP + "amdhip64_7.dll");
    if (!hip) finish(3, false, "amdhip64_7.dll not loadable from the AI test pack", 0);
    SetDllDirectoryA(libs.c_str());   // libhipblaslt -> libtensilelite-host -> origami live here
    lib_t lt = open_lib(libs + SEP + "libhipblaslt.dll");
    if (!lt) {
        DWORD err = GetLastError();
        // error 126 = a dependency is missing: the Microsoft C++ runtime is the only one outside the pack
        if (!LoadLibraryA("MSVCP140.dll") || !LoadLibraryA("VCRUNTIME140_1.dll"))
            finish(3, false, "the Microsoft Visual C++ runtime is missing - install it from https://aka.ms/vs/17/release/vc_redist.x64.exe", 0);
        finish(3, false, "libhipblaslt.dll not loadable from the AI test pack (error " + std::to_string(err) + ") - set the AI test up again", 0);
    }
#else
    std::string core = pack + SEP + "_rocm_sdk_core" + SEP + "lib", libs = pack + SEP + "_rocm_sdk_libraries" + SEP + "lib";
    lib_t hip = open_lib(core + SEP + "libamdhip64.so.7");
    if (!hip) finish(3, false, std::string("libamdhip64.so.7 not loadable: ") + dlerror(), 0);
    lib_t lt = open_lib(libs + SEP + "libhipblaslt.so.1");
    if (!lt) finish(3, false, std::string("libhipblaslt.so.1 not loadable: ") + dlerror(), 0);
#endif
    bool okh = load(hip, hipInit_, "hipInit") && load(hip, hipGetDeviceCount_, "hipGetDeviceCount") && load(hip, hipSetDevice_, "hipSetDevice") &&
               load(hip, hipDeviceGetName_, "hipDeviceGetName") && load(hip, hipMalloc_, "hipMalloc") && load(hip, hipFree_, "hipFree") &&
               load(hip, hipMemcpy_, "hipMemcpy") && load(hip, hipDeviceSynchronize_, "hipDeviceSynchronize") &&
               load(hip, hipGetErrorString_, "hipGetErrorString");
    load(hip, hipDeviceGetPCIBusId_, "hipDeviceGetPCIBusId");
    load(hip, hipDeviceTotalMem_, "hipDeviceTotalMem");
    bool okl = load(lt, ltCreate, "hipblasLtCreate") && load(lt, ltLayoutCreate, "hipblasLtMatrixLayoutCreate") &&
               load(lt, ltDescCreate, "hipblasLtMatmulDescCreate") && load(lt, ltDescSetAttr, "hipblasLtMatmulDescSetAttribute") &&
               load(lt, ltPrefCreate, "hipblasLtMatmulPreferenceCreate") && load(lt, ltPrefSetAttr, "hipblasLtMatmulPreferenceSetAttribute") &&
               load(lt, ltHeuristic, "hipblasLtMatmulAlgoGetHeuristic") && load(lt, ltMatmul, "hipblasLtMatmul");
    if (!okh || !okl) finish(3, false, "a HIP / hipBLASLt function is missing in the AI test pack", 0);

    int n = 0;
    if (hipInit_(0) != 0 || hipGetDeviceCount_(&n) != 0 || n < 1) finish(3, false, "no AMD GPU visible to HIP", 0);
    int best_dev = -1, best_score = -1, best_bus = -1;
    size_t best_mem = 0;
    std::string req_gpu_lc = to_lower_ascii(req_gpu);
    for (int d = 0; d < n; d++) {
        char dname[256] = {0};
        hipDeviceGetName_(dname, sizeof dname, d);
        int bus = -1;
        if (hipDeviceGetPCIBusId_) {
            char bdf[64] = {0};
            if (hipDeviceGetPCIBusId_(bdf, sizeof bdf, d) == 0) bus = parse_pci_bus(bdf);
        }
        size_t mem = 0;
        if (hipDeviceTotalMem_) hipDeviceTotalMem_(&mem, d);
        if (req_pci_bus >= 0) {
            if (bus == req_pci_bus) { best_dev = d; best_bus = bus; break; }
            continue;
        }
        int score = looks_integrated(dname) ? 0 : 100;
        if (!req_gpu_lc.empty() && to_lower_ascii(dname).find(req_gpu_lc) != std::string::npos) score += 200;
        if (score > best_score || (score == best_score && mem > best_mem)) {
            best_dev = d; best_score = score; best_bus = bus; best_mem = mem;
        }
    }
    if (best_dev < 0) finish(3, false, "requested GPU (PCI bus " + std::to_string(req_pci_bus) + ") not visible to HIP", 0);
    hipSetDevice_(best_dev);
    char name[256] = {0};
    hipDeviceGetName_(name, sizeof name, best_dev);
    g_device = name;
    g_pci_bus = best_bus;

    // One "case" per data type. Same shape as ai_stress.py's probe: 768x768, D = S x S (alpha 1, beta 0).
    const int N = 768;
    const size_t ws_bytes = 32ull << 20;
    void* dW = nullptr;
    if (hipMalloc_(&dW, ws_bytes)) finish(3, false, "hipMalloc failed", 0);
    void* h = nullptr;
    if (ltCreate(&h)) finish(3, false, "hipblasLtCreate failed (kernel library for this GPU missing?)", 0);
    uint64_t ws = ws_bytes;

    struct Case {
        std::string name; size_t in_sz, out_sz; void *dS = nullptr, *dD = nullptr, *desc = nullptr, *la = nullptr, *ld = nullptr;
        LtHeur heur[1]; std::vector<uint8_t> ref, out; std::vector<void*> ring; int dim = 768; bool ok = false; float af = 1, bf = 0; int32_t ai = 1, bi = 0; bool int_scale = false;
    };
    std::vector<Case> cases;
    uint64_t s = 7;
    auto lcg = [&]() { s = s * 6364136223846793005ULL + 1442695040888963407ULL; return s; };
    // try one configuration: in/out types, compute/scale type, op of A/B; true if hipBLASLt has a kernel and it computes
    auto setup = [&](Case& c, const std::vector<uint8_t>& host, int tin, int tout, int comp, int scale, int opa, int opb) -> bool {
        const int D = c.dim;
        if (!c.dS) { if (hipMalloc_(&c.dS, (size_t)D * D * c.in_sz) || hipMalloc_(&c.dD, (size_t)D * D * c.out_sz)) return false;
                     hipMemcpy_(c.dS, host.data(), host.size(), hipMemcpyHostToDevice); }
        void *desc = nullptr, *la = nullptr, *ld = nullptr, *pref = nullptr;
        if (ltDescCreate(&desc, comp, scale) || ltLayoutCreate(&la, tin, D, D, D) || ltLayoutCreate(&ld, tout, D, D, D) || ltPrefCreate(&pref))
            return false;
        ltDescSetAttr(desc, HIPBLASLT_MATMUL_DESC_TRANSA, &opa, sizeof opa);
        ltDescSetAttr(desc, HIPBLASLT_MATMUL_DESC_TRANSB, &opb, sizeof opb);
        ltPrefSetAttr(pref, HIPBLASLT_MATMUL_PREF_MAX_WORKSPACE_BYTES, &ws, sizeof ws);
        memset(c.heur, 0, sizeof c.heur);
        int found = 0;
        if (ltHeuristic(h, desc, la, la, ld, ld, pref, 1, c.heur, &found) || found < 1) return false;
        c.desc = desc; c.la = la; c.ld = ld; c.int_scale = (scale == HIP_R_32I);
        return true;
    };
    auto enqueue = [&](Case& c, void* d) -> int {
        const void* a = c.int_scale ? (const void*)&c.ai : (const void*)&c.af;
        const void* b = c.int_scale ? (const void*)&c.bi : (const void*)&c.bf;
        return ltMatmul(h, c.desc, a, c.dS, c.la, c.dS, c.la, b, d, c.ld, d, c.ld, &c.heur[0].algo, dW, ws_bytes, nullptr);
    };
    auto run = [&](Case& c) -> int {
        int st = enqueue(c, c.dD);
        if (st) return st;
        return hipDeviceSynchronize_() ? -1 : 0;
    };
    auto first = [&](Case& c) -> bool {   // first run = reference; must not be all zero
        if (run(c) != 0) return false;
        size_t ob = (size_t)c.dim * c.dim * c.out_sz;
        c.ref.resize(ob); c.out.resize(ob);
        hipMemcpy_(c.ref.data(), c.dD, ob, hipMemcpyDeviceToHost);
        for (auto v : c.ref) if (v) return true;
        return false;
    };
    const int OPS[2][2] = {{HIPBLAS_OP_N, HIPBLAS_OP_N}, {HIPBLAS_OP_T, HIPBLAS_OP_N}};

    {   // FP16 in / FP16 out, FP32 accumulate: values ~N(0,1)*0.05 (Box-Muller from a fixed LCG) - required
        Case c; c.name = "FP16"; c.in_sz = 2; c.out_sz = 2;
        std::vector<uint8_t> host((size_t)N * N * 2);
        for (size_t k = 0; k < (size_t)N * N; k++) {
            double u1 = ((lcg() >> 11) + 1.0) / 9007199254740993.0, u2 = (lcg() >> 11) / 9007199254740992.0;
            uint16_t v = f2h((float)(sqrt(-2.0 * log(u1)) * cos(6.283185307179586 * u2) * 0.05));
            memcpy(&host[k * 2], &v, 2);
        }
        bool ok = false;
        for (auto& o : OPS) if (setup(c, host, HIP_R_16F, HIP_R_16F, HIPBLAS_COMPUTE_32F, HIP_R_32F, o[0], o[1])) { ok = true; break; }
        if (!ok) finish(3, false, "hipBLASLt found no FP16 kernel for this GPU (pack incomplete or GPU not supported)", 0);
        if (!first(c)) finish(3, false, "hipBLASLt FP16 matmul failed at the first run", 0);
        cases.push_back(std::move(c));
    }
    {   // FP8 E4M3 in / FP16 out, FP32 accumulate: |x| in [1/16, 1.9], random sign - never NaN (0x7F/0xFF) or Inf
        Case c; c.name = "FP8"; c.in_sz = 1; c.out_sz = 2;
        std::vector<uint8_t> host((size_t)N * N);
        for (auto& b : host) { uint64_t r = lcg() >> 33; b = (uint8_t)(((r & 1) << 7) | ((3 + (r >> 1) % 5) << 3) | ((r >> 4) & 7)); }
        bool ok = false;
        for (int t : {HIP_R_8F_E4M3, HIP_R_8F_E4M3_FNUZ}) { for (auto& o : OPS) if (setup(c, host, t, HIP_R_16F, HIPBLAS_COMPUTE_32F, HIP_R_32F, o[0], o[1])) { ok = true; break; } if (ok) break; }
        if (ok && first(c)) cases.push_back(std::move(c));
    }
    {   // INT8 in / INT32 out, INT32 accumulate: values -8..7
        Case c; c.name = "INT8"; c.in_sz = 1; c.out_sz = 4;
        std::vector<uint8_t> host((size_t)N * N);
        for (auto& b : host) b = (uint8_t)(int8_t)((int)((lcg() >> 33) % 16) - 8);
        bool ok = false;
        for (int sc : {HIP_R_32I, HIP_R_32F}) { for (auto& o : OPS) if (setup(c, host, HIP_R_8I, HIP_R_32I, HIPBLAS_COMPUTE_32I, sc, o[0], o[1])) { ok = true; break; } if (ok) break; }
        if (ok && first(c)) cases.push_back(std::move(c));
    }
    if (!only.empty()) { std::vector<Case> keep; for (auto& c : cases) if (c.name == only) keep.push_back(std::move(c)); if (!keep.empty()) cases.swap(keep); }
    g_modes.clear();
    for (auto& c : cases) g_modes += (g_modes.empty() ? "" : "+") + c.name;
    if (info) finish(0, true, "AI test pack works (hipBLASLt " + g_modes + " 768x768)", 1);

    // Heavy load for the bursts (v3.5.16): 4096x4096 FP16 matmuls (~0.14 TFLOP each) - the 768 matmul is too small to
    // make the GPU boost (owner test 20:43: 2.2-2.4 GHz / ~50 W with 768 bursts, clean down to -190 mV).
    Case big; big.name = "FP16 4096"; big.in_sz = 2; big.out_sz = 2; big.dim = 4096;
    bool big_ok = false;
    {
        std::vector<uint8_t> host((size_t)4096 * 4096 * 2);
        uint64_t s2 = 11;
        for (size_t k = 0; k < (size_t)4096 * 4096; k++) {
            s2 = s2 * 6364136223846793005ULL + 1442695040888963407ULL; double u1 = ((s2 >> 11) + 1.0) / 9007199254740993.0;
            s2 = s2 * 6364136223846793005ULL + 1442695040888963407ULL; double u2 = (s2 >> 11) / 9007199254740992.0;
            uint16_t v = f2h((float)(sqrt(-2.0 * log(u1)) * cos(6.283185307179586 * u2) * 0.05));
            memcpy(&host[k * 2], &v, 2);
        }
        for (auto& o : OPS) if (setup(big, host, HIP_R_16F, HIP_R_16F, HIPBLAS_COMPUTE_32F, HIP_R_32F, o[0], o[1])) { big_ok = true; break; }
        if (big_ok) big_ok = first(big);
    }

    // Load pattern (v3.5.16). Owner tests 2026-11-25: with one tiny matmul + "2 ms" pause (really 16 ms on Windows)
    // the GPU sat at ~800 MHz and nothing failed even at -190 mV; the same pattern failed at -113 mV earlier that day,
    // when something else kept the clocks up. Undervolt errors need HIGH clocks, so every second now has
    //   0.30 s heavy burst: 4096x4096 FP16 matmuls back to back (GPU to full boost), last result compared
    //        (fallback without the 4096 kernel: 96 768-matmuls into 8 buffers, all compared),
    //   0.70 s partial load: one matmul, copy back, compare, 2 ms pause - the boost-jump pattern that exposed the error;
    //   every 5th second the partial-load part runs FP8 / INT8 instead of FP16.
    {
        Case& c = cases[0];
        size_t ob = (size_t)N * N * c.out_sz;
        for (int k = 0; k < 8; k++) { void* d = nullptr; if (hipMalloc_(&d, ob)) break; c.ring.push_back(d); }
    }
    long long cycles = 1;
    size_t rr = 0;
    auto check = [&](Case& c, const uint8_t* got, const char* phase) {
        if (memcmp(got, c.ref.data(), c.ref.size()) == 0) return;
        size_t bad = 0, n = c.ref.size() / c.out_sz;
        for (size_t i = 0; i < n; i++) bad += memcmp(got + i * c.out_sz, &c.ref[i * c.out_sz], c.out_sz) != 0;
        char r[240];
        snprintf(r, sizeof r, "wrong result in the 768 %s matrix (hipBLASLt, %s) after %.1f s / %lld runs (%zu of %zu values)",
                 c.name.c_str(), phase, elapsed(), cycles, bad, n);
        finish(2, false, r, cycles);
    };
    std::vector<uint8_t> tmp;
    (void)big_ok;
    while (elapsed() < seconds) {
        double t = elapsed(), frac = t - floor(t);
        if (frac < 0.30) {                                   // heavy burst: GPU to full boost
            if (big_ok) {
                int k = 0;
                while (elapsed() - t < 0.30 && elapsed() < seconds) {
                    for (int q = 0; q < 4; q++) {
                        int st = enqueue(big, big.dD);
                        if (st) finish(2, false, "hipBLASLt FP16 4096 matmul error " + std::to_string(st) + " (driver reset?)", cycles);
                    }
                    if (hipDeviceSynchronize_()) finish(2, false, "GPU error during a load burst (driver reset?)", cycles);
                    k += 4;
                }
                tmp.resize(big.ref.size());
                hipMemcpy_(tmp.data(), big.dD, tmp.size(), hipMemcpyDeviceToHost);
                check(big, tmp.data(), "load burst");
                cycles += k;
            } else if (!cases[0].ring.empty()) {
                Case& c = cases[0];
                for (int k = 0; k < 96; k++) {
                    int st = enqueue(c, c.ring[k % c.ring.size()]);
                    if (st) finish(2, false, "hipBLASLt FP16 matmul error " + std::to_string(st) + " in a load burst (driver reset?)", cycles);
                }
                if (hipDeviceSynchronize_()) finish(2, false, "GPU error after a load burst (driver reset?)", cycles);
                tmp.resize(c.ref.size());
                for (void* d : c.ring) { hipMemcpy_(tmp.data(), d, tmp.size(), hipMemcpyDeviceToHost); check(c, tmp.data(), "load burst"); }
                cycles += 96;
            }
            continue;
        }
        bool other = cases.size() > 1 && ((long long)floor(t)) % 5 == 4;
        Case& c = other ? cases[1 + (rr++ % (cases.size() - 1))] : cases[0];
        int st = run(c);
        if (st != 0) finish(2, false, "hipBLASLt " + c.name + " matmul error " + std::to_string(st) + " after " + std::to_string(cycles) + " runs (driver reset?)", cycles);
        hipMemcpy_(c.out.data(), c.dD, c.out.size(), hipMemcpyDeviceToHost);
        check(c, c.out.data(), "partial load");
        cycles++;
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    finish(0, true, "", cycles);
}
