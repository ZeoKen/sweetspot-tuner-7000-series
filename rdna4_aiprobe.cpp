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
enum { HIP_R_16F = 2, HIP_R_32F = 0 };
enum { HIPBLAS_COMPUTE_32F = 2 };
enum { HIPBLAS_OP_N = 111 };
enum { HIPBLASLT_MATMUL_DESC_TRANSA = 0, HIPBLASLT_MATMUL_DESC_TRANSB = 1 };
enum { HIPBLASLT_MATMUL_PREF_MAX_WORKSPACE_BYTES = 1 };
enum { hipMemcpyHostToDevice = 1, hipMemcpyDeviceToHost = 2 };
struct LtAlgo { uint8_t data[16]; size_t max_workspace_bytes; };
struct LtHeur { LtAlgo algo; size_t workspaceSize; hipblasStatus_t state; float wavesCount; int reserved[4]; };

static hipError_t (*hipInit_)(unsigned);
static hipError_t (*hipGetDeviceCount_)(int*);
static hipError_t (*hipSetDevice_)(int);
static hipError_t (*hipDeviceGetName_)(char*, int, int);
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

static std::string esc(const std::string& s) {
    std::string o;
    for (char c : s) { if (c == '"' || c == '\\') o += '\\'; if ((unsigned char)c >= 32) o += c; }
    return o;
}
static double elapsed() { return std::chrono::duration<double>(std::chrono::steady_clock::now() - g_t0).count(); }
[[noreturn]] static void finish(int code, bool ok, const std::string& reason, long long cycles) {
    char buf[1024];
    snprintf(buf, sizeof buf, "{\"ok\": %s, \"reason\": \"%s\", \"cycles\": %lld, \"seconds\": %.1f, \"device\": \"%s\", "
             "\"engine\": \"hipBLASLt (native)\", \"vram_gb\": 0, \"checked_gb\": 0}",
             ok ? "true" : "false", esc(reason).c_str(), cycles, elapsed(), esc(g_device).c_str());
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
    std::string pack; double seconds = 60; bool info = false;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--pack" && i + 1 < argc) pack = argv[++i];
        else if (a == "--seconds" && i + 1 < argc) seconds = atof(argv[++i]);
        else if (a == "--out" && i + 1 < argc) g_out = argv[++i];
        else if (a == "--info") info = true;
    }
    if (pack.empty()) finish(3, false, "--pack missing", 0);
#ifdef _WIN32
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
    bool okl = load(lt, ltCreate, "hipblasLtCreate") && load(lt, ltLayoutCreate, "hipblasLtMatrixLayoutCreate") &&
               load(lt, ltDescCreate, "hipblasLtMatmulDescCreate") && load(lt, ltDescSetAttr, "hipblasLtMatmulDescSetAttribute") &&
               load(lt, ltPrefCreate, "hipblasLtMatmulPreferenceCreate") && load(lt, ltPrefSetAttr, "hipblasLtMatmulPreferenceSetAttribute") &&
               load(lt, ltHeuristic, "hipblasLtMatmulAlgoGetHeuristic") && load(lt, ltMatmul, "hipblasLtMatmul");
    if (!okh || !okl) finish(3, false, "a HIP / hipBLASLt function is missing in the AI test pack", 0);

    int n = 0;
    if (hipInit_(0) != 0 || hipGetDeviceCount_(&n) != 0 || n < 1) finish(3, false, "no AMD GPU visible to HIP", 0);
    hipSetDevice_(0);
    char name[256] = {0};
    hipDeviceGetName_(name, sizeof name, 0);
    g_device = name;

    // Same data as ai_stress.py's probe: 768x768 FP16, values ~N(0,1)*0.05, D = S x S (alpha 1, beta 0, FP32 accumulate)
    const int N = 768;
    const size_t bytes = (size_t)N * N * 2, ws_bytes = 32ull << 20;
    std::vector<uint16_t> host(N * N);
    uint64_t s = 7;
    for (auto& h : host) {   // Box-Muller from a fixed LCG – deterministic, no <random> differences between compilers
        s = s * 6364136223846793005ULL + 1442695040888963407ULL; double u1 = ((s >> 11) + 1.0) / 9007199254740993.0;
        s = s * 6364136223846793005ULL + 1442695040888963407ULL; double u2 = (s >> 11) / 9007199254740992.0;
        h = f2h((float)(sqrt(-2.0 * log(u1)) * cos(6.283185307179586 * u2) * 0.05));
    }
    void *dS = nullptr, *dD = nullptr, *dW = nullptr;
    if (hipMalloc_(&dS, bytes) || hipMalloc_(&dD, bytes) || hipMalloc_(&dW, ws_bytes)) finish(3, false, "hipMalloc failed", 0);
    hipMemcpy_(dS, host.data(), bytes, hipMemcpyHostToDevice);

    void *h = nullptr, *desc = nullptr, *la = nullptr, *pref = nullptr;
    if (ltCreate(&h)) finish(3, false, "hipblasLtCreate failed (kernel library for this GPU missing?)", 0);
    if (ltDescCreate(&desc, HIPBLAS_COMPUTE_32F, HIP_R_32F) || ltLayoutCreate(&la, HIP_R_16F, N, N, N) || ltPrefCreate(&pref))
        finish(3, false, "hipBLASLt descriptor setup failed", 0);
    int32_t op = HIPBLAS_OP_N;
    ltDescSetAttr(desc, HIPBLASLT_MATMUL_DESC_TRANSA, &op, sizeof op);
    ltDescSetAttr(desc, HIPBLASLT_MATMUL_DESC_TRANSB, &op, sizeof op);
    uint64_t ws = ws_bytes;
    ltPrefSetAttr(pref, HIPBLASLT_MATMUL_PREF_MAX_WORKSPACE_BYTES, &ws, sizeof ws);
    LtHeur heur[4]; memset(heur, 0, sizeof heur);
    int found = 0;
    if (ltHeuristic(h, desc, la, la, la, la, pref, 1, heur, &found) || found < 1)
        finish(3, false, "hipBLASLt found no FP16 kernel for this GPU (pack incomplete or GPU not supported)", 0);
    float alpha = 1.0f, beta = 0.0f;
    auto run = [&]() -> int {
        int st = ltMatmul(h, desc, &alpha, dS, la, dS, la, &beta, dD, la, dD, la, &heur[0].algo, dW, ws_bytes, nullptr);
        if (st) return st;
        return hipDeviceSynchronize_() ? -1 : 0;
    };
    if (run() != 0) finish(3, false, "hipBLASLt matmul failed at the first run", 0);
    std::vector<uint16_t> ref(N * N), out(N * N);
    hipMemcpy_(ref.data(), dD, bytes, hipMemcpyDeviceToHost);
    bool nonzero = false;
    for (auto v : ref) if (v & 0x7fff) { nonzero = true; break; }
    if (!nonzero) finish(3, false, "the reference result is all zero – the library did not compute", 0);
    if (info) finish(0, true, "AI test pack works (hipBLASLt FP16 768x768)", 1);

    // ~400 runs/s with sync + copy back + 2 ms pause, exactly like the PyTorch probe (partial load = boost jumps)
    long long cycles = 1;
    while (elapsed() < seconds) {
        int st = run();
        if (st != 0) finish(2, false, "hipBLASLt matmul error " + std::to_string(st) + " after " + std::to_string(cycles) + " runs (driver reset?)", cycles);
        hipMemcpy_(out.data(), dD, bytes, hipMemcpyDeviceToHost);
        cycles++;
        if (memcmp(out.data(), ref.data(), bytes) != 0) {
            size_t bad = 0;
            for (size_t i = 0; i < out.size(); i++) bad += out[i] != ref[i];
            char r[200];
            snprintf(r, sizeof r, "wrong result in the 768 FP16 matrix (hipBLASLt) after %.1f s / %lld runs (%zu of %zu values)",
                     elapsed(), cycles, bad, out.size());
            finish(2, false, r, cycles);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    finish(0, true, "", cycles);
}
