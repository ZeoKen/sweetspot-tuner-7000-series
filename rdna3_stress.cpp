// rdna3_stress – GPU stability test engine for the RDNA 3 / RX 7000 Sweet-Spot Tuner (MIT License).
//
// Goal: detect an unstable undervolt / memory clock by COUNTING WRONG RESULTS, long before a driver crash.
// Every test computes something whose result is reproducible bit for bit and re-checks it on a different part
// of the GPU ("mirror verification"). A single wrong bit = unstable.
//
// No dependencies: Vulkan is loaded at run time from the graphics driver (vulkan-1.dll).
// The Vulkan headers are vendored in third_party/vulkan (Apache-2.0 OR MIT), the shaders are pre-compiled into
// rdna3_stress_spirv.h (see shaders/compile_shaders.py). Builds with MSVC, MinGW and Clang on Windows.
//
// Usage:  rdna3_stress --test <info|selfcheck|screen|suite|alu|boost|transient|desktop|resonance|stutter|rt|vram|mat|matjump|perf>
//                      [--seconds N] [--load PCT] [--fill PCT] [--fill-gb GB] [--focus HZ] [--seed N]
//                      [--no-rt] [--no-mat] [--mat-f16] [--keep-going] [--rt-tris N] [--quiet]
// (also --test matfull: sustained FP16 matrix full load; --test gemm / gemmfull: real FP16 GEMM from VRAM on the matrix
//  cores, 768x768 with host sync + 2 ms gaps / 4096x4096 after load jumps; --no-gemm disables it;
//  --test trans / transpart / transcycle: transcendental unit (exp/log/rcp/rsq/sin/tanh) – full load, partial load
//  with 2 ms gaps, full->partial at high clock (diagnosis 2026-11-22: THIS is where AI work failed first);
//  --test gfx / gfxburst: graphics pipeline (rasterizer, ROPs/blending, textures, depth) – frame rendered twice and
//  compared bit by bit; gfxburst = game-like light frames at high clock, then sudden 'explosion' frames; --no-gfx;
//  --test aicycle: the AI soak's cycle order – full load, load jumps, THEN partial load while the clock is still high;
//  --test desktop: idle (GPU drops to its idle DPM state) -> light 60 fps frames -> occasional short spike; an undervolt
//  on RDNA 3 shifts the whole voltage/frequency curve, so this is where idle/desktop/video instability shows up)
// mat / matjump: FP16 matrix chains like AI workloads (tanh(A@B)), on the matrix cores (WMMA, VK_KHR_cooperative_matrix)
// when the driver offers them, else packed FP16 FMA. "mat" = partial load with 2 ms gaps, "matjump" = full-load bursts
// after pauses of 4..600 ms. These are the load patterns where too-low voltage shows up first in AI / video work.
// --test perf [--warmup S] [--windows N]: performance test, not a stability check – fixed game-like work per frame
// (memory-bound render pass, random memory reads, streaming reads under async FP16 matrix work, then the ALU render
// pass), score = frames/s; see t_perf. --seconds is the
// total time including the warm-up (default 5 s, at most half of it); adds a "perf" object to the JSON line.
// Output: one JSON line on stdout. Exit code: 0 = no errors, 2 = errors found, 3 = cannot run, 4 = device lost / hang.

#define VK_NO_PROTOTYPES
#include "vulkan/vulkan_core.h"
#include "rdna3_stress_spirv.h"

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

static const char* TOOL_VERSION = "1.11.0";

// ------------------------------------------------------------------------------------------------ small helpers
using Clock = std::chrono::steady_clock;
static double now_s() { return std::chrono::duration<double>(Clock::now().time_since_epoch()).count(); }
static bool g_quiet = false;
static bool g_inject = false;       // set once by --inject: the next ALU pair gets one corrupted result
static bool g_inject_rt = false, g_inject_vram = false;
static void note(const char* fmt, ...) {
    if (g_quiet) return;
    va_list ap; va_start(ap, fmt); std::vfprintf(stderr, fmt, ap); va_end(ap); std::fputc('\n', stderr);
}
static uint64_t g_rng = 0x9E3779B97F4A7C15ull;
static uint32_t rnd() { g_rng ^= g_rng << 13; g_rng ^= g_rng >> 7; g_rng ^= g_rng << 17; return (uint32_t)(g_rng >> 11); }
static double rnd01() { return (rnd() & 0xFFFFFF) / 16777216.0; }
static uint32_t gcd_u(uint32_t a, uint32_t b) { while (b) { uint32_t t = a % b; a = b; b = t; } return a; }
static uint32_t coprime_perm(uint32_t n) {           // odd multiplier, coprime with n, far from 1
    if (n <= 2) return 1;
    uint32_t p = (n / 2 + 7) | 1u;
    while (gcd_u(p, n) != 1) p += 2;
    return p % n ? p % n : 1;
}
// precise waiting: sleep for the long part, spin for the last ~1.5 ms (Windows sleep granularity is coarse)
static void wait_until(double t) {
    for (;;) {
        double left = t - now_s();
        if (left <= 0) return;
        if (left > 0.003) std::this_thread::sleep_for(std::chrono::microseconds((long long)((left - 0.0015) * 1e6)));
        else std::this_thread::yield();
    }
}

// ------------------------------------------------------------------------------------------------ Vulkan loader
#define VK_GLOBAL(X) X(vkCreateInstance) X(vkEnumerateInstanceExtensionProperties)
#define VK_INSTANCE(X) X(vkDestroyInstance) X(vkEnumeratePhysicalDevices) X(vkGetPhysicalDeviceProperties) \
    X(vkGetPhysicalDeviceProperties2) X(vkGetPhysicalDeviceMemoryProperties) X(vkGetPhysicalDeviceMemoryProperties2) \
    X(vkGetPhysicalDeviceQueueFamilyProperties) X(vkGetPhysicalDeviceFeatures2) X(vkEnumerateDeviceExtensionProperties) \
    X(vkCreateDevice) X(vkGetDeviceProcAddr)
#define VK_DEVICE(X) X(vkDestroyDevice) X(vkGetDeviceQueue) X(vkCreateBuffer) X(vkDestroyBuffer) \
    X(vkGetBufferMemoryRequirements) X(vkAllocateMemory) X(vkFreeMemory) X(vkBindBufferMemory) X(vkMapMemory) \
    X(vkCreateShaderModule) X(vkDestroyShaderModule) X(vkCreateDescriptorSetLayout) X(vkDestroyDescriptorSetLayout) \
    X(vkCreatePipelineLayout) X(vkDestroyPipelineLayout) X(vkCreateComputePipelines) X(vkDestroyPipeline) \
    X(vkCreateDescriptorPool) X(vkDestroyDescriptorPool) X(vkAllocateDescriptorSets) X(vkUpdateDescriptorSets) \
    X(vkCreateCommandPool) X(vkDestroyCommandPool) X(vkAllocateCommandBuffers) X(vkResetCommandPool) \
    X(vkBeginCommandBuffer) X(vkEndCommandBuffer) X(vkCmdBindPipeline) X(vkCmdBindDescriptorSets) \
    X(vkCmdPushConstants) X(vkCmdDispatch) X(vkCmdPipelineBarrier) X(vkCmdCopyBuffer) X(vkCmdFillBuffer) \
    X(vkCreateFence) X(vkDestroyFence) X(vkResetFences) X(vkWaitForFences) X(vkQueueSubmit) X(vkDeviceWaitIdle) \
    X(vkGetBufferDeviceAddress) X(vkCreateQueryPool) X(vkCmdResetQueryPool) X(vkCmdWriteTimestamp) X(vkGetQueryPoolResults) \
    X(vkCreateImage) X(vkGetImageMemoryRequirements) X(vkBindImageMemory) X(vkCreateImageView) X(vkCreateSampler) \
    X(vkCreateRenderPass) X(vkCreateFramebuffer) X(vkCreateGraphicsPipelines) X(vkCmdBeginRenderPass) X(vkCmdEndRenderPass) \
    X(vkCmdDraw) X(vkCmdCopyImageToBuffer) X(vkCmdCopyBufferToImage)
#define VK_RT(X) X(vkCreateAccelerationStructureKHR) X(vkDestroyAccelerationStructureKHR) \
    X(vkGetAccelerationStructureBuildSizesKHR) X(vkCmdBuildAccelerationStructuresKHR) \
    X(vkGetAccelerationStructureDeviceAddressKHR)

#define DECL(name) static PFN_##name name = nullptr;
static PFN_vkGetInstanceProcAddr vkGetInstanceProcAddr = nullptr;
VK_GLOBAL(DECL) VK_INSTANCE(DECL) VK_DEVICE(DECL) VK_RT(DECL)
#undef DECL
static PFN_vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR = nullptr;

// ------------------------------------------------------------------------------------------------ result / exit
struct Result {
    std::string test;
    bool ok = true, device_lost = false, hang = false;
    uint64_t errors = 0, checks = 0, pcie_errors = 0;
    double seconds = 0, gops = 0, vram_gbps = 0, pcie_gbps = 0, vram_gb = 0;
    std::string rt = "not-run", mat = "not-run", gemm = "not-run", gfx = "not-run", note, first_error;
    std::vector<std::pair<double, uint64_t>> bands;                 // resonance: Hz -> errors
    std::vector<std::pair<std::string, uint64_t>> parts;           // per sub-test errors
};
static Result g_res;
static std::string g_info_json, g_perf_json;

static std::string jesc(const std::string& s) {
    std::string o;
    for (char c : s) { if (c == '"' || c == '\\') { o += '\\'; o += c; } else if ((unsigned char)c < 0x20) o += ' '; else o += c; }
    return o;
}
[[noreturn]] static void finish(int code) {
    Result& r = g_res;
    std::string j = "{\"tool\":\"rdna3_stress\",\"version\":\"" + std::string(TOOL_VERSION) + "\",\"test\":\"" + jesc(r.test) + "\"";
    char buf[512];
    std::snprintf(buf, sizeof buf, ",\"ok\":%s,\"errors\":%llu,\"checks\":%llu,\"seconds\":%.2f,\"device_lost\":%s,\"hang\":%s,"
                  "\"gops\":%.3f,\"vram_gbps\":%.2f,\"vram_gb\":%.2f,\"pcie_gbps\":%.2f,\"pcie_errors\":%llu,\"rt\":\"%s\",\"mat\":\"%s\",\"gemm\":\"%s\",\"gfx\":\"%s\"",
                  r.ok ? "true" : "false", (unsigned long long)r.errors, (unsigned long long)r.checks, r.seconds,
                  r.device_lost ? "true" : "false", r.hang ? "true" : "false", r.gops, r.vram_gbps, r.vram_gb, r.pcie_gbps,
                  (unsigned long long)r.pcie_errors, r.rt.c_str(), r.mat.c_str(), r.gemm.c_str(), r.gfx.c_str());
    j += buf;
    j += ",\"parts\":{";
    for (size_t i = 0; i < r.parts.size(); ++i) j += (i ? "," : "") + std::string("\"") + jesc(r.parts[i].first) + "\":" + std::to_string(r.parts[i].second);
    j += "},\"bands\":[";
    for (size_t i = 0; i < r.bands.size(); ++i) { std::snprintf(buf, sizeof buf, "%s[%.1f,%llu]", i ? "," : "", r.bands[i].first, (unsigned long long)r.bands[i].second); j += buf; }
    j += "]";
    if (!r.first_error.empty()) j += ",\"first_error\":\"" + jesc(r.first_error) + "\"";
    if (!r.note.empty()) j += ",\"note\":\"" + jesc(r.note) + "\"";
    if (!g_info_json.empty()) j += ",\"info\":" + g_info_json;
    if (!g_perf_json.empty()) j += ",\"perf\":" + g_perf_json;
    j += "}";
    std::printf("%s\n", j.c_str());
    std::fflush(stdout);
    std::_Exit(code);                       // never run Vulkan teardown on a lost device (can hang in some drivers)
}
static void fail_init(const std::string& why) { g_res.ok = false; g_res.note = why; finish(3); }
static void check_vk(VkResult r, const char* what) {
    if (r == VK_SUCCESS) return;
    if (r == VK_ERROR_DEVICE_LOST) { g_res.ok = false; g_res.device_lost = true; g_res.note = std::string("device lost during ") + what; finish(4); }
    if (r == VK_TIMEOUT) { g_res.ok = false; g_res.hang = true; g_res.note = std::string("GPU hang (timeout) during ") + what; finish(4); }
    fail_init(std::string(what) + " failed (VkResult " + std::to_string((int)r) + ")");
}

// ------------------------------------------------------------------------------------------------ Vulkan context
struct Buf { VkBuffer b = VK_NULL_HANDLE; VkDeviceMemory m = VK_NULL_HANDLE; void* map = nullptr; VkDeviceSize size = 0; VkDeviceAddress addr = 0; };
struct Pipe { VkDescriptorSetLayout dsl = VK_NULL_HANDLE; VkPipelineLayout layout = VK_NULL_HANDLE; VkPipeline pipe = VK_NULL_HANDLE; };

struct Ctx {
    VkInstance inst = VK_NULL_HANDLE;
    VkPhysicalDevice phys = VK_NULL_HANDLE;
    VkDevice dev = VK_NULL_HANDLE;
    VkQueue queue = VK_NULL_HANDLE;
    uint32_t qfam = 0;
    VkPhysicalDeviceProperties props{};
    VkPhysicalDeviceMemoryProperties memprops{};
    bool has_rt = false, rt_supported = false, has_budget = false, has_amd_core = false;
    bool has_f16 = false, has_coop = false, has_coop16 = false, has_gemm = false, has_gfx = false, ts_ok = false;   // FP16 shaders, matrix cores (WMMA), GPU timestamps
    double ts_period_ns = 1.0;
    uint64_t ts_mask = ~0ull;
    VkQueryPool qpool = VK_NULL_HANDLE;
    uint32_t cus = 64;
    int pci_bus = -1;
    uint64_t vram_total = 0, vram_budget = 0, vram_usage = 0;
    uint32_t as_scratch_align = 256;
    VkCommandPool pool = VK_NULL_HANDLE;
    VkCommandBuffer cmd = VK_NULL_HANDLE;
    VkFence fence = VK_NULL_HANDLE;
    VkDescriptorPool dpool = VK_NULL_HANDLE;
    // second, compute-only queue (--test perf: async compute next to the graphics queue, like games use it)
    bool has_async = false, ats_ok = false;
    uint32_t aqfam = UINT32_MAX;
    uint64_t ats_mask = ~0ull;
    VkQueue aqueue = VK_NULL_HANDLE;
    VkCommandPool apool = VK_NULL_HANDLE;
    VkCommandBuffer acmd = VK_NULL_HANDLE;
    VkFence afence = VK_NULL_HANDLE;
} C;

static void* g_lib = nullptr;
static void load_vulkan() {
    g_lib = (void*)LoadLibraryA("vulkan-1.dll");
    if (!g_lib) fail_init("vulkan-1.dll not found – the AMD graphics driver ships it; please (re)install the driver");
    vkGetInstanceProcAddr = (PFN_vkGetInstanceProcAddr)(void*)GetProcAddress((HMODULE)g_lib, "vkGetInstanceProcAddr");
    if (!vkGetInstanceProcAddr) fail_init("vkGetInstanceProcAddr missing in the Vulkan loader");
#define LOADG(name) name = (PFN_##name)vkGetInstanceProcAddr(VK_NULL_HANDLE, #name);
    VK_GLOBAL(LOADG)
#undef LOADG
    if (!vkCreateInstance) fail_init("vkCreateInstance missing");
}

static bool has_ext(const std::vector<VkExtensionProperties>& v, const char* n) {
    for (auto& e : v) if (std::strcmp(e.extensionName, n) == 0) return true;
    return false;
}

static std::string to_lower_ascii(std::string s) {
    for (char& c : s) if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    return s;
}

static void create_context(bool want_rt, int req_pci_bus = -1, const std::string& req_gpu_name = "", bool want_async = false) {
    VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.pApplicationName = "rdna3_stress"; app.apiVersion = VK_API_VERSION_1_2;
    VkInstanceCreateInfo ici{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ici.pApplicationInfo = &app;
    check_vk(vkCreateInstance(&ici, nullptr, &C.inst), "vkCreateInstance");
#define LOADI(name) name = (PFN_##name)vkGetInstanceProcAddr(C.inst, #name);
    VK_INSTANCE(LOADI)
#undef LOADI
    uint32_t n = 0;
    vkEnumeratePhysicalDevices(C.inst, &n, nullptr);
    if (!n) fail_init("no Vulkan GPU found");
    std::vector<VkPhysicalDevice> pds(n);
    vkEnumeratePhysicalDevices(C.inst, &n, pds.data());
    std::string want_name_lc = to_lower_ascii(req_gpu_name);
    // Query PCI bus per device: VK_EXT_pci_bus_info or AMD Windows deviceUUID (bytes [4]=bus when driverUUID=="AMD-WIN-DRV")
    struct DevCand { VkPhysicalDeviceProperties p{}; int bus = -1; uint64_t vram = 0; };
    std::vector<DevCand> cands(n);
    bool any_bus = false;
    for (uint32_t i = 0; i < n; ++i) {
        vkGetPhysicalDeviceProperties(pds[i], &cands[i].p);
        uint32_t dne = 0;
        vkEnumerateDeviceExtensionProperties(pds[i], nullptr, &dne, nullptr);
        std::vector<VkExtensionProperties> dexts(dne);
        if (dne) vkEnumerateDeviceExtensionProperties(pds[i], nullptr, &dne, dexts.data());
        if (vkGetPhysicalDeviceProperties2) {
            if (has_ext(dexts, VK_EXT_PCI_BUS_INFO_EXTENSION_NAME)) {
                VkPhysicalDevicePCIBusInfoPropertiesEXT pci{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PCI_BUS_INFO_PROPERTIES_EXT};
                VkPhysicalDeviceProperties2 p2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
                p2.pNext = &pci;
                vkGetPhysicalDeviceProperties2(pds[i], &p2);
                cands[i].bus = (int)pci.pciBus;
            } else {
                VkPhysicalDeviceIDProperties idp{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ID_PROPERTIES};
                VkPhysicalDeviceProperties2 p2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
                p2.pNext = &idp;
                vkGetPhysicalDeviceProperties2(pds[i], &p2);
                if (std::memcmp(idp.driverUUID, "AMD-WIN-DRV", 11) == 0) {
                    bool tail_zero = true;
                    for (int k = 7; k < 16; ++k) if (idp.deviceUUID[k] != 0) { tail_zero = false; break; }
                    if (tail_zero) cands[i].bus = (int)idp.deviceUUID[4];
                }
            }
        }
        if (cands[i].bus >= 0) any_bus = true;
        VkPhysicalDeviceMemoryProperties mp{};
        vkGetPhysicalDeviceMemoryProperties(pds[i], &mp);
        for (uint32_t h = 0; h < mp.memoryHeapCount; ++h)
            if (mp.memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT) cands[i].vram += mp.memoryHeaps[h].size;
    }
    // prefer requested PCI bus (multi-GPU sync), then requested GPU name, else AMD discrete GPU (largest VRAM tie-break)
    int best = -1, best_score = -1, best_bus = -1;
    uint64_t best_vram = 0;
    for (uint32_t i = 0; i < n; ++i) {
        const auto& p = cands[i].p;
        int bus = cands[i].bus;
        uint64_t vram = cands[i].vram;
        if (req_pci_bus >= 0 && any_bus) {
            if (bus != req_pci_bus) continue;
            int score = (p.vendorID == 0x1002 ? 4 : 0) + (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ? 2 : 0) + (p.apiVersion >= VK_API_VERSION_1_2 ? 1 : 0);
            if (score > best_score || (score == best_score && vram > best_vram)) { best = (int)i; best_score = score; best_bus = bus; best_vram = vram; }
            continue;
        }
        int score = (p.vendorID == 0x1002 ? 4 : 0) + (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ? 2 : 0) + (p.apiVersion >= VK_API_VERSION_1_2 ? 1 : 0);
        if (!want_name_lc.empty() && to_lower_ascii(p.deviceName).find(want_name_lc) != std::string::npos) score += 16;
        if (score > best_score || (score == best_score && vram > best_vram)) { best = (int)i; best_score = score; best_bus = bus; best_vram = vram; }
    }
    if (best < 0) fail_init("no Vulkan GPU found on PCI bus " + std::to_string(req_pci_bus));
    C.phys = pds[best];
    C.pci_bus = best_bus;
    vkGetPhysicalDeviceProperties(C.phys, &C.props);
    if (C.props.apiVersion < VK_API_VERSION_1_2) fail_init("GPU driver supports only Vulkan < 1.2");

    uint32_t ne = 0;
    vkEnumerateDeviceExtensionProperties(C.phys, nullptr, &ne, nullptr);
    std::vector<VkExtensionProperties> exts(ne);
    vkEnumerateDeviceExtensionProperties(C.phys, nullptr, &ne, exts.data());
    C.has_budget = has_ext(exts, VK_EXT_MEMORY_BUDGET_EXTENSION_NAME);
    C.has_amd_core = has_ext(exts, VK_AMD_SHADER_CORE_PROPERTIES_EXTENSION_NAME);
    bool rt_exts = has_ext(exts, VK_KHR_ACCELERATION_STRUCTURE_EXTENSION_NAME) && has_ext(exts, VK_KHR_RAY_QUERY_EXTENSION_NAME) &&
                   has_ext(exts, VK_KHR_DEFERRED_HOST_OPERATIONS_EXTENSION_NAME);
    bool coop_ext = has_ext(exts, VK_KHR_COOPERATIVE_MATRIX_EXTENSION_NAME);

    VkPhysicalDeviceRayQueryFeaturesKHR rqf{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_QUERY_FEATURES_KHR};
    VkPhysicalDeviceAccelerationStructureFeaturesKHR asf{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR};
    VkPhysicalDeviceVulkan12Features v12{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
    VkPhysicalDeviceFeatures2 f2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2};
    VkPhysicalDeviceVulkan11Features v11{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES};
    VkPhysicalDeviceCooperativeMatrixFeaturesKHR cmf{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_COOPERATIVE_MATRIX_FEATURES_KHR};
    f2.pNext = &v11; v11.pNext = &v12;
    { void** ft = &v12.pNext;
      if (rt_exts) { *ft = &asf; asf.pNext = &rqf; ft = &rqf.pNext; }
      if (coop_ext) { *ft = &cmf; ft = &cmf.pNext; } }
    vkGetPhysicalDeviceFeatures2(C.phys, &f2);
    C.rt_supported = rt_exts && asf.accelerationStructure && rqf.rayQuery && v12.bufferDeviceAddress;
    C.has_rt = want_rt && C.rt_supported;
    C.has_f16 = v12.shaderFloat16 == VK_TRUE;
    // matrix cores: need a 16x16x16 FP16 x FP16 -> FP32 subgroup-scope configuration (RDNA3/4 WMMA)
    if (coop_ext && cmf.cooperativeMatrix && v12.vulkanMemoryModel && C.has_f16) {
        vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR = (PFN_vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR)
            vkGetInstanceProcAddr(C.inst, "vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR");
        uint32_t nc = 0;
        if (vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR && vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR(C.phys, &nc, nullptr) == VK_SUCCESS && nc) {
            std::vector<VkCooperativeMatrixPropertiesKHR> cp(nc, {VK_STRUCTURE_TYPE_COOPERATIVE_MATRIX_PROPERTIES_KHR});
            vkGetPhysicalDeviceCooperativeMatrixPropertiesKHR(C.phys, &nc, cp.data());
            for (auto& q : cp)
                if (q.MSize == 16 && q.NSize == 16 && q.KSize == 16 && q.AType == VK_COMPONENT_TYPE_FLOAT16_KHR && q.BType == VK_COMPONENT_TYPE_FLOAT16_KHR &&
                    q.CType == VK_COMPONENT_TYPE_FLOAT32_KHR && q.ResultType == VK_COMPONENT_TYPE_FLOAT32_KHR && q.scope == VK_SCOPE_SUBGROUP_KHR) C.has_coop = true;
            for (auto& q : cp)
                if (q.MSize == 16 && q.NSize == 16 && q.KSize == 16 && q.AType == VK_COMPONENT_TYPE_FLOAT16_KHR && q.BType == VK_COMPONENT_TYPE_FLOAT16_KHR &&
                    q.CType == VK_COMPONENT_TYPE_FLOAT16_KHR && q.ResultType == VK_COMPONENT_TYPE_FLOAT16_KHR && q.scope == VK_SCOPE_SUBGROUP_KHR) C.has_coop16 = true;
        }
    }
    C.has_gemm = C.has_coop && v11.storageBuffer16BitAccess;     // GEMM reads FP16 straight from storage buffers

    // properties: CU count (AMD), AS scratch alignment
    VkPhysicalDeviceShaderCorePropertiesAMD amd{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_CORE_PROPERTIES_AMD};
    VkPhysicalDeviceAccelerationStructurePropertiesKHR asp{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_PROPERTIES_KHR};
    VkPhysicalDeviceProperties2 p2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
    void** tail = &p2.pNext;
    if (C.has_amd_core) { *tail = &amd; tail = &amd.pNext; }
    if (C.has_rt) { *tail = &asp; tail = &asp.pNext; }
    vkGetPhysicalDeviceProperties2(C.phys, &p2);
    if (C.has_amd_core && amd.shaderEngineCount) C.cus = amd.shaderEngineCount * amd.shaderArraysPerEngineCount * amd.computeUnitsPerShaderArray;
    if (C.has_rt && asp.minAccelerationStructureScratchOffsetAlignment) C.as_scratch_align = asp.minAccelerationStructureScratchOffsetAlignment;
    if (C.cus < 4 || C.cus > 512) C.cus = 64;

    // memory + budget
    VkPhysicalDeviceMemoryBudgetPropertiesEXT bud{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT};
    VkPhysicalDeviceMemoryProperties2 mp2{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2};
    if (C.has_budget) mp2.pNext = &bud;
    vkGetPhysicalDeviceMemoryProperties2(C.phys, &mp2);
    C.memprops = mp2.memoryProperties;
    for (uint32_t h = 0; h < C.memprops.memoryHeapCount; ++h) {
        if (!(C.memprops.memoryHeaps[h].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)) continue;
        if (C.memprops.memoryHeaps[h].size > C.vram_total) {
            C.vram_total = C.memprops.memoryHeaps[h].size;
            C.vram_budget = C.has_budget ? bud.heapBudget[h] : C.vram_total * 8 / 10;
            C.vram_usage = C.has_budget ? bud.heapUsage[h] : 0;
        }
    }

    // queue: first family with compute
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(C.phys, &nq, nullptr);
    std::vector<VkQueueFamilyProperties> qf(nq);
    vkGetPhysicalDeviceQueueFamilyProperties(C.phys, &nq, qf.data());
    C.qfam = UINT32_MAX;
    const VkQueueFlags gc = VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT;     // graphics + compute (graphics test needs both)
    for (uint32_t i = 0; i < nq; ++i) if ((qf[i].queueFlags & gc) == gc) { C.qfam = i; break; }
    if (C.qfam == UINT32_MAX) for (uint32_t i = 0; i < nq; ++i) if (qf[i].queueFlags & VK_QUEUE_COMPUTE_BIT) { C.qfam = i; break; }
    if (C.qfam != UINT32_MAX) C.has_gfx = (qf[C.qfam].queueFlags & VK_QUEUE_GRAPHICS_BIT) != 0;
    if (C.qfam == UINT32_MAX) fail_init("no compute queue");
    C.ts_ok = qf[C.qfam].timestampValidBits >= 32 && C.props.limits.timestampPeriod > 0;
    C.ts_period_ns = C.props.limits.timestampPeriod;
    if (C.ts_ok && qf[C.qfam].timestampValidBits < 64) C.ts_mask = (1ull << qf[C.qfam].timestampValidBits) - 1;
    if (want_async)
        for (uint32_t i = 0; i < nq; ++i)
            if (i != C.qfam && (qf[i].queueFlags & VK_QUEUE_COMPUTE_BIT) && !(qf[i].queueFlags & VK_QUEUE_GRAPHICS_BIT)) { C.aqfam = i; break; }
    if (C.aqfam != UINT32_MAX) {
        C.ats_ok = qf[C.aqfam].timestampValidBits >= 32 && C.props.limits.timestampPeriod > 0;
        if (C.ats_ok && qf[C.aqfam].timestampValidBits < 64) C.ats_mask = (1ull << qf[C.aqfam].timestampValidBits) - 1;
    }

    float prio = 1.0f;
    VkDeviceQueueCreateInfo qcis[2]{{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO}, {VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO}};
    qcis[0].queueFamilyIndex = C.qfam; qcis[0].queueCount = 1; qcis[0].pQueuePriorities = &prio;
    qcis[1].queueFamilyIndex = C.aqfam; qcis[1].queueCount = 1; qcis[1].pQueuePriorities = &prio;
    std::vector<const char*> en;
    if (C.has_budget) en.push_back(VK_EXT_MEMORY_BUDGET_EXTENSION_NAME);
    VkPhysicalDeviceVulkan12Features e12{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
    VkPhysicalDeviceAccelerationStructureFeaturesKHR eas{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ACCELERATION_STRUCTURE_FEATURES_KHR};
    VkPhysicalDeviceRayQueryFeaturesKHR erq{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_RAY_QUERY_FEATURES_KHR};
    VkPhysicalDeviceCooperativeMatrixFeaturesKHR ecm{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_COOPERATIVE_MATRIX_FEATURES_KHR};
    VkPhysicalDeviceVulkan11Features e11{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES};
    e11.storageBuffer16BitAccess = C.has_gemm ? VK_TRUE : VK_FALSE;
    e11.pNext = &e12;
    e12.bufferDeviceAddress = v12.bufferDeviceAddress;
    e12.shaderFloat16 = C.has_f16 ? VK_TRUE : VK_FALSE;
    { void** et = &e12.pNext;
      if (C.has_rt) {
          en.push_back(VK_KHR_ACCELERATION_STRUCTURE_EXTENSION_NAME);
          en.push_back(VK_KHR_RAY_QUERY_EXTENSION_NAME);
          en.push_back(VK_KHR_DEFERRED_HOST_OPERATIONS_EXTENSION_NAME);
          eas.accelerationStructure = VK_TRUE; erq.rayQuery = VK_TRUE;
          *et = &eas; eas.pNext = &erq; et = &erq.pNext;
      }
      if (C.has_coop) {
          en.push_back(VK_KHR_COOPERATIVE_MATRIX_EXTENSION_NAME);
          ecm.cooperativeMatrix = VK_TRUE; e12.vulkanMemoryModel = VK_TRUE;
          *et = &ecm; et = &ecm.pNext;
      } }
    VkDeviceCreateInfo dci{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dci.pNext = &e11;
    dci.queueCreateInfoCount = C.aqfam != UINT32_MAX ? 2 : 1; dci.pQueueCreateInfos = qcis;
    dci.enabledExtensionCount = (uint32_t)en.size(); dci.ppEnabledExtensionNames = en.data();
    VkResult rd = vkCreateDevice(C.phys, &dci, nullptr, &C.dev);
    if (rd != VK_SUCCESS && C.has_coop) {          // optional matrix cores must never cost the whole test: retry without
        note("device creation with cooperative matrix failed (VkResult %d) - retrying without matrix cores", (int)rd);
        C.has_coop = false; C.has_gemm = false; en.pop_back(); e12.vulkanMemoryModel = VK_FALSE; e11.storageBuffer16BitAccess = VK_FALSE;
        if (C.has_rt) erq.pNext = nullptr; else e12.pNext = nullptr;      // ecm was the last link of the chain
        dci.enabledExtensionCount = (uint32_t)en.size(); dci.ppEnabledExtensionNames = en.data();
        rd = vkCreateDevice(C.phys, &dci, nullptr, &C.dev);
    }
    check_vk(rd, "vkCreateDevice");
#define LOADD(name) name = (PFN_##name)vkGetDeviceProcAddr(C.dev, #name);
    VK_DEVICE(LOADD)
    if (C.has_rt) { VK_RT(LOADD) }
#undef LOADD
    vkGetDeviceQueue(C.dev, C.qfam, 0, &C.queue);
    if (C.aqfam != UINT32_MAX) {
        vkGetDeviceQueue(C.dev, C.aqfam, 0, &C.aqueue);
        VkCommandPoolCreateInfo api{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
        api.queueFamilyIndex = C.aqfam;
        check_vk(vkCreateCommandPool(C.dev, &api, nullptr, &C.apool), "vkCreateCommandPool (async)");
        VkCommandBufferAllocateInfo aai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
        aai.commandPool = C.apool; aai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY; aai.commandBufferCount = 1;
        check_vk(vkAllocateCommandBuffers(C.dev, &aai, &C.acmd), "vkAllocateCommandBuffers (async)");
        VkFenceCreateInfo afi{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        check_vk(vkCreateFence(C.dev, &afi, nullptr, &C.afence), "vkCreateFence (async)");
        C.has_async = true;
    }

    VkCommandPoolCreateInfo cpi{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    cpi.queueFamilyIndex = C.qfam;
    check_vk(vkCreateCommandPool(C.dev, &cpi, nullptr, &C.pool), "vkCreateCommandPool");
    VkCommandBufferAllocateInfo cai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    cai.commandPool = C.pool; cai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY; cai.commandBufferCount = 1;
    check_vk(vkAllocateCommandBuffers(C.dev, &cai, &C.cmd), "vkAllocateCommandBuffers");
    VkFenceCreateInfo fci{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    check_vk(vkCreateFence(C.dev, &fci, nullptr, &C.fence), "vkCreateFence");
    VkDescriptorPoolSize ps[2] = {{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 600}, {VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, 4}};
    VkDescriptorPoolCreateInfo dpi{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
    dpi.maxSets = 300; dpi.poolSizeCount = C.has_rt ? 2 : 1; dpi.pPoolSizes = ps;
    check_vk(vkCreateDescriptorPool(C.dev, &dpi, nullptr, &C.dpool), "vkCreateDescriptorPool");
    if (C.ts_ok) {
        VkQueryPoolCreateInfo qpi{VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
        qpi.queryType = VK_QUERY_TYPE_TIMESTAMP; qpi.queryCount = 2;
        if (vkCreateQueryPool(C.dev, &qpi, nullptr, &C.qpool) != VK_SUCCESS) C.ts_ok = false;
    }
}

static uint32_t find_mem(uint32_t bits, VkMemoryPropertyFlags want, VkMemoryPropertyFlags avoid = 0) {
    for (uint32_t i = 0; i < C.memprops.memoryTypeCount; ++i)
        if ((bits & (1u << i)) && (C.memprops.memoryTypes[i].propertyFlags & want) == want && !(C.memprops.memoryTypes[i].propertyFlags & avoid)) return i;
    for (uint32_t i = 0; i < C.memprops.memoryTypeCount; ++i)
        if ((bits & (1u << i)) && (C.memprops.memoryTypes[i].propertyFlags & want) == want) return i;
    return UINT32_MAX;
}

// returns false (instead of exiting) if the allocation fails – used by the VRAM filler
static bool make_buffer(Buf& out, VkDeviceSize size, VkBufferUsageFlags usage, bool host, bool soft = false) {
    bool bda = (usage & VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT) != 0;
    VkBufferCreateInfo bi{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    bi.size = size; bi.usage = usage; bi.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
    VkResult r = vkCreateBuffer(C.dev, &bi, nullptr, &out.b);
    if (r != VK_SUCCESS) { if (soft) return false; check_vk(r, "vkCreateBuffer"); }
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(C.dev, out.b, &req);
    uint32_t type = host ? find_mem(req.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)
                         : find_mem(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT);
    if (type == UINT32_MAX) { if (soft) { vkDestroyBuffer(C.dev, out.b, nullptr); return false; } fail_init("no suitable memory type"); }
    VkMemoryAllocateFlagsInfo fl{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO};
    fl.flags = VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT;
    VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.pNext = bda ? &fl : nullptr; ai.allocationSize = req.size; ai.memoryTypeIndex = type;
    r = vkAllocateMemory(C.dev, &ai, nullptr, &out.m);
    if (r != VK_SUCCESS) { vkDestroyBuffer(C.dev, out.b, nullptr); out.b = VK_NULL_HANDLE; if (soft) return false; check_vk(r, "vkAllocateMemory"); }
    check_vk(vkBindBufferMemory(C.dev, out.b, out.m, 0), "vkBindBufferMemory");
    if (host) check_vk(vkMapMemory(C.dev, out.m, 0, VK_WHOLE_SIZE, 0, &out.map), "vkMapMemory");
    out.size = size;
    if (bda) { VkBufferDeviceAddressInfo dai{VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO}; dai.buffer = out.b; out.addr = vkGetBufferDeviceAddress(C.dev, &dai); }
    return true;
}

// soft = true: a shader the driver rejects returns a Pipe with pipe == VK_NULL_HANDLE instead of exiting (optional engines)
static Pipe make_pipe(const uint32_t* code, size_t bytes, const std::vector<VkDescriptorType>& binds, bool soft = false) {
    Pipe p;
    std::vector<VkDescriptorSetLayoutBinding> lb;
    for (uint32_t i = 0; i < binds.size(); ++i) lb.push_back({i, binds[i], 1, VK_SHADER_STAGE_COMPUTE_BIT, nullptr});
    VkDescriptorSetLayoutCreateInfo li{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    li.bindingCount = (uint32_t)lb.size(); li.pBindings = lb.data();
    check_vk(vkCreateDescriptorSetLayout(C.dev, &li, nullptr, &p.dsl), "vkCreateDescriptorSetLayout");
    VkPushConstantRange pcr{VK_SHADER_STAGE_COMPUTE_BIT, 0, 32};
    VkPipelineLayoutCreateInfo pli{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    pli.setLayoutCount = 1; pli.pSetLayouts = &p.dsl; pli.pushConstantRangeCount = 1; pli.pPushConstantRanges = &pcr;
    check_vk(vkCreatePipelineLayout(C.dev, &pli, nullptr, &p.layout), "vkCreatePipelineLayout");
    VkShaderModuleCreateInfo smi{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    smi.codeSize = bytes; smi.pCode = code;
    VkShaderModule sm;
    VkResult rs = vkCreateShaderModule(C.dev, &smi, nullptr, &sm);
    if (rs != VK_SUCCESS && soft) return p;
    check_vk(rs, "vkCreateShaderModule");
    VkComputePipelineCreateInfo cpi{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
    cpi.stage = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_COMPUTE_BIT, sm, "main", nullptr};
    cpi.layout = p.layout;
    VkResult rp = vkCreateComputePipelines(C.dev, VK_NULL_HANDLE, 1, &cpi, nullptr, &p.pipe);
    vkDestroyShaderModule(C.dev, sm, nullptr);
    if (rp != VK_SUCCESS && soft) { p.pipe = VK_NULL_HANDLE; return p; }
    check_vk(rp, "vkCreateComputePipelines");
    return p;
}
static VkDescriptorSet make_set(const Pipe& p, const std::vector<VkBuffer>& bufs, VkAccelerationStructureKHR as = VK_NULL_HANDLE) {
    VkDescriptorSetAllocateInfo ai{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
    ai.descriptorPool = C.dpool; ai.descriptorSetCount = 1; ai.pSetLayouts = &p.dsl;
    VkDescriptorSet s; check_vk(vkAllocateDescriptorSets(C.dev, &ai, &s), "vkAllocateDescriptorSets");
    std::vector<VkDescriptorBufferInfo> bi(bufs.size());
    std::vector<VkWriteDescriptorSet> w;
    uint32_t binding = 0;
    VkWriteDescriptorSetAccelerationStructureKHR wa{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET_ACCELERATION_STRUCTURE_KHR};
    if (as) {
        wa.accelerationStructureCount = 1; wa.pAccelerationStructures = &as;
        VkWriteDescriptorSet x{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET};
        x.pNext = &wa; x.dstSet = s; x.dstBinding = binding++; x.descriptorCount = 1; x.descriptorType = VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR;
        w.push_back(x);
    }
    for (size_t i = 0; i < bufs.size(); ++i) {
        bi[i] = {bufs[i], 0, VK_WHOLE_SIZE};
        VkWriteDescriptorSet x{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET};
        x.dstSet = s; x.dstBinding = binding++; x.descriptorCount = 1; x.descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER; x.pBufferInfo = &bi[i];
        w.push_back(x);
    }
    vkUpdateDescriptorSets(C.dev, (uint32_t)w.size(), w.data(), 0, nullptr);
    return s;
}

static double g_fence_timeout_s = 12.0;     // a dispatch never takes this long -> the GPU hangs
static void begin() {
    check_vk(vkResetCommandPool(C.dev, C.pool, 0), "vkResetCommandPool");
    VkCommandBufferBeginInfo bi{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    bi.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    check_vk(vkBeginCommandBuffer(C.cmd, &bi), "vkBeginCommandBuffer");
}
static void barrier(VkPipelineStageFlags src = VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_TRANSFER_BIT,
                    VkPipelineStageFlags dst = VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_TRANSFER_BIT) {
    VkMemoryBarrier mb{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
    mb.srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_TRANSFER_WRITE_BIT;
    mb.dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_TRANSFER_WRITE_BIT | VK_ACCESS_HOST_READ_BIT;
    vkCmdPipelineBarrier(C.cmd, src, dst, 0, 1, &mb, 0, nullptr, 0, nullptr);
}
static double submit_wait(const char* what) {        // returns wall time in seconds
    barrier(VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT);
    check_vk(vkEndCommandBuffer(C.cmd), "vkEndCommandBuffer");
    VkSubmitInfo si{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    si.commandBufferCount = 1; si.pCommandBuffers = &C.cmd;
    check_vk(vkResetFences(C.dev, 1, &C.fence), "vkResetFences");
    double t0 = now_s();
    check_vk(vkQueueSubmit(C.queue, 1, &si, C.fence), what);
    check_vk(vkWaitForFences(C.dev, 1, &C.fence, VK_TRUE, (uint64_t)(g_fence_timeout_s * 1e9)), what);
    return now_s() - t0;
}
struct PC8 { uint32_t v[8]; };
static void push(const Pipe& p, const PC8& pc) { vkCmdPushConstants(C.cmd, p.layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, 32, pc.v); }

// ------------------------------------------------------------------------------------------------ ALU engine
struct Alu {
    Pipe p; Buf out, err; VkDescriptorSet set{};
    uint32_t full_groups = 0;
    double ns_per_iter_group = 0;          // calibrated GPU time per (iteration x wave of groups)
    uint64_t done_ops = 0;                 // iterations * invocations (work counter for --test alu / gops)
    uint32_t seed = 1;
    void init(const uint32_t* code = SPV_ALU, size_t bytes = SPV_ALU_SIZE) {   // same engine, other shader (trans.comp)
        p = make_pipe(code, bytes, {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER});
        full_groups = C.cus * 8;                                 // enough waves to fill every CU twice over
        make_buffer(out, (VkDeviceSize)full_groups * 256 * 8, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, false);
        make_buffer(err, 64, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        std::memset(err.map, 0, 64);
        set = make_set(p, {out.b, err.b});
        seed = rnd() | 1u;
    }
    uint32_t errors() const { return ((volatile uint32_t*)err.map)[0]; }
    uint32_t checks() const { return ((volatile uint32_t*)err.map)[2]; }
    uint32_t first() const { return ((volatile uint32_t*)err.map)[1]; }
    // record one write+verify pair; groups = load, iters = duration
    void record(uint32_t groups, uint32_t iters) {
        groups = std::max(1u, std::min(groups, full_groups));
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.layout, 0, 1, &set, 0, nullptr);
        seed = seed * 747796405u + 2891336453u;
        PC8 pc{{seed, iters, 0, groups, coprime_perm(groups), rnd() % groups, 0, 0}};
        push(p, pc); vkCmdDispatch(C.cmd, groups, 1, 1);
        barrier();
        if (g_inject) { vkCmdFillBuffer(C.cmd, out.b, (VkDeviceSize)(rnd() % (groups * 256)) * 8, 8, 0xDEADBEEFu); barrier(); g_inject = false; }
        pc.v[2] = 1; push(p, pc); vkCmdDispatch(C.cmd, groups, 1, 1);
        barrier();
        done_ops += (uint64_t)groups * 256 * iters;
    }
    double run(uint32_t groups, uint32_t iters, const char* what = "alu") { begin(); record(groups, iters); return submit_wait(what); }
    // iterations needed so that one write+verify pair at `groups` takes ~ms milliseconds
    uint32_t iters_for(uint32_t groups, double ms) {
        if (ns_per_iter_group <= 0) calibrate();
        double waves = std::max(1.0, std::ceil((double)groups / (C.cus * 2.0)));    // ~2 resident groups/CU at full rate
        double it = ms * 1e6 / (ns_per_iter_group * waves * 2.0);
        return (uint32_t)std::max(8.0, std::min(it, 2000000.0));
    }
    void calibrate() {
        uint32_t g = C.cus * 2;
        run(g, 64, "alu calibrate");                       // warm-up / pipeline upload
        double t1 = run(g, 256, "alu calibrate");
        double t2 = run(g, 1280, "alu calibrate");
        double per = (t2 - t1) / 1024.0 / 2.0;            // seconds per iteration per pass
        if (per <= 0) per = t2 / 1280.0 / 2.0;
        ns_per_iter_group = std::max(0.05, per * 1e9);
        note("calibrated: %.2f ns per iteration (CUs=%u)", ns_per_iter_group, C.cus);
    }
};

// ------------------------------------------------------------------------------------------------ FP16 matrix engine
// AI / video workloads (PyTorch, ComfyUI, LLMs) run FP16 matrix chains on the matrix cores. A voltage that is fine for
// shaders and RT can still corrupt these results, especially at partial load with tiny gaps, where the GPU boosts
// highest. Mat reproduces exactly that, mirror-verified like the ALU engine (see shaders/mat_coop.comp).
static bool g_inject_mat = false;
struct Mat {
    Pipe p; Buf out, err; VkDescriptorSet set{};
    bool ready = false, coop = false;
    uint32_t full_groups = 0, seed = 3;
    double ns_per_iter = 0;                // calibrated GPU time per iteration at C.cus workgroups
    uint32_t errors() const { return ready ? ((volatile uint32_t*)err.map)[0] : 0; }
    uint32_t checks() const { return ready ? ((volatile uint32_t*)err.map)[2] : 0; }
    uint32_t first() const { return ((volatile uint32_t*)err.map)[1]; }
    bool init(bool allow_coop) {
        if (!C.has_f16) return false;
        std::vector<VkDescriptorType> b{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER};
        if (allow_coop && C.has_coop) { p = make_pipe(SPV_MAT_COOP, SPV_MAT_COOP_SIZE, b, true); coop = p.pipe != VK_NULL_HANDLE; }
        if (!coop) p = make_pipe(SPV_MAT_F16, SPV_MAT_F16_SIZE, b, true);
        if (p.pipe == VK_NULL_HANDLE) return false;
        full_groups = C.cus * 16;                     // v1.1.1: full occupancy (was cus*4 = too light)
        make_buffer(out, (VkDeviceSize)full_groups * 8 * 64 * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, false);
        make_buffer(err, 64, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        std::memset(err.map, 0, 64);
        set = make_set(p, {out.b, err.b});
        seed = rnd() | 1u;
        ready = true;
        return true;
    }
    void record(uint32_t groups, uint32_t iters) {
        groups = std::max(1u, std::min(groups, full_groups));
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.layout, 0, 1, &set, 0, nullptr);
        seed = seed * 747796405u + 2891336453u;
        PC8 pc{{seed, iters, 0, groups, coprime_perm(groups), rnd() % groups, 0, 0}};
        push(p, pc); vkCmdDispatch(C.cmd, groups, 1, 1);
        barrier();
        if (g_inject_mat) { vkCmdFillBuffer(C.cmd, out.b, (VkDeviceSize)(rnd() % groups) * 64 * 4, 4, 0xDEADBEEFu); barrier(); g_inject_mat = false; }
        pc.v[2] = 1; push(p, pc); vkCmdDispatch(C.cmd, groups, 1, 1);
        barrier();
    }
    double run(uint32_t groups, uint32_t iters, const char* what) { begin(); record(groups, iters); return submit_wait(what); }
    uint32_t iters_for(uint32_t groups, double ms) {
        double waves = std::max(1.0, (double)groups / (C.cus * 8.0));
        double it = ms * 1e6 / (ns_per_iter * waves * 2.0);
        return (uint32_t)std::max(1.0, std::min(it, 200000.0));
    }
    void calibrate() {
        uint32_t g = C.cus * 8;
        run(g, 8, "matrix calibrate");
        double t1 = run(g, 16, "matrix calibrate");
        double t2 = run(g, 80, "matrix calibrate");
        double per = (t2 - t1) / 64.0 / 2.0;
        if (per <= 0) per = t2 / 80.0 / 2.0;
        ns_per_iter = std::max(1.0, per * 1e9);
        note("matrix engine (%s): %.0f ns per iteration", coop ? "WMMA" : "FP16 FMA", ns_per_iter);
    }
};

// ------------------------------------------------------------------------------------------------ FP16 GEMM engine
// Real matrix multiply from VRAM (shaders/gemm.comp), like PyTorch's S @ S. Two sizes: 768 (the AI soak's partial-load
// check) and 4096 (its full-load chain). Each run is compared bit for bit with the first result of the same size.
static bool g_inject_gemm = false;
static int g_gemm_v = -1;            // --gemm-variant N: only this 768 variant (diagnosis); -1 = rotate
struct Gemm {
    struct Size { uint32_t n = 0; Buf a, b, c, ref; VkDescriptorSet set{}; float sa = 0, sb = 0; Pipe* pp = nullptr; const char* name = ""; };
    // 768 in up to 4 variants (FP32 acc, B col-major, FP16 acc, both) – PyTorch's small GEMMs failed, see gemm.comp
    Pipe pv[4]; Buf err; Size smv[4], lg; int nsm = 0, rot = 0; bool ready = false;
    Size& pick_small() { return smv[g_gemm_v >= 0 ? g_gemm_v % nsm : (rot++ % nsm)]; }
    uint32_t errors() const { return ready ? ((volatile uint32_t*)err.map)[0] : 0; }
    uint32_t checks() const { return ready ? ((volatile uint32_t*)err.map)[2] : 0; }
    uint32_t first() const { return ((volatile uint32_t*)err.map)[1]; }
    void pcs(const Size& z, uint32_t mode, uint32_t seed) {
        PC8 pc{{z.n, mode, seed, 0, 0, 0, 0, 0}};
        std::memcpy(&pc.v[4], &z.sa, 4); std::memcpy(&pc.v[5], &z.sb, 4);
        push(*z.pp, pc);
    }
    void gemm(Size& z) {
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, z.pp->pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, z.pp->layout, 0, 1, &z.set, 0, nullptr);
        pcs(z, 1, 0);
        vkCmdDispatch(C.cmd, std::min<uint32_t>((z.n / 16) * (z.n / 16), 65535u), 1, 1);   // grid-stride loop in the shader
        barrier();
    }
    void compare(Size& z) {
        pcs(z, 2, 0);
        vkCmdDispatch(C.cmd, C.cus * 8, 1, 1);
        barrier();
    }
    bool make(Size& z, uint32_t n, float sa, float sb, uint32_t seed, Pipe* pp, const char* name) {
        z.n = n; z.sa = sa; z.sb = sb; z.pp = pp; z.name = name;
        VkBufferUsageFlags u = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        VkDeviceSize e = (VkDeviceSize)n * n;
        if (!make_buffer(z.a, e * 2, u, false, true) || !make_buffer(z.b, e * 2, u, false, true) ||
            !make_buffer(z.c, e * 4, u, false, true) || !make_buffer(z.ref, e * 4, u, false, true)) return false;
        z.set = make_set(*pp, {z.a.b, z.b.b, z.c.b, z.ref.b, err.b});
        begin();
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pp->pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pp->layout, 0, 1, &z.set, 0, nullptr);
        pcs(z, 0, seed); vkCmdDispatch(C.cmd, C.cus * 8, 1, 1); barrier();
        gemm(z);
        VkBufferCopy cp{0, 0, e * 4};
        vkCmdCopyBuffer(C.cmd, z.c.b, z.ref.b, 1, &cp);
        barrier();
        submit_wait("gemm reference");
        return true;
    }
    bool init() {
        if (!C.has_gemm) return false;
        std::vector<VkDescriptorType> bt(5, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER);
        pv[0] = make_pipe(SPV_GEMM, SPV_GEMM_SIZE, bt, true);
        if (pv[0].pipe == VK_NULL_HANDLE) return false;
        pv[1] = make_pipe(SPV_GEMM_T, SPV_GEMM_T_SIZE, bt, true);
        if (C.has_coop16) { pv[2] = make_pipe(SPV_GEMM_H, SPV_GEMM_H_SIZE, bt, true); pv[3] = make_pipe(SPV_GEMM_HT, SPV_GEMM_HT_SIZE, bt, true); }
        make_buffer(err, 64, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        std::memset(err.map, 0, 64); ((uint32_t*)err.map)[1] = 0xFFFFFFFFu;
        uint32_t seed = rnd();
        // scales like ai_stress.py: S = randn*0.05 (768); A = randn, B = randn*0.02 (4096); uniform(-1,1) has std 0.577
        static const char* names[4] = {"FP32 acc", "B column-major", "FP16 acc", "FP16 acc + B col-major"};
        for (int v = 0; v < 4; ++v)
            if (pv[v].pipe != VK_NULL_HANDLE && make(smv[nsm], 768, 0.087f, 0.087f, seed + v, &pv[v], names[v])) nsm++;
        if (nsm == 0 || !make(lg, 4096, 1.7f, 0.035f, seed ^ 0x5bd1e995u, &pv[0], "FP32 acc")) return false;
        note("gemm variants (768): %d", nsm);
        ready = true;
        return true;
    }
    const char* fail_name = nullptr; uint32_t fail_n = 0;
    double run(Size& z, const char* what) {
        uint32_t e0 = errors();
        begin(); gemm(z);
        if (g_inject_gemm) { vkCmdFillBuffer(C.cmd, z.c.b, (VkDeviceSize)(rnd() % (z.n * z.n)) * 4, 4, 0x3F800001u); barrier(); g_inject_gemm = false; }
        compare(z);
        double t = submit_wait(what);
        if (errors() > e0 && !fail_name) { fail_name = z.name; fail_n = z.n; }
        return t;
    }
};

// ------------------------------------------------------------------------------------------------ graphics engine
// Games crash where compute tests stay clean (Reddit, v3.4.8: Stellar Blade, R6 Siege, Fortnite) – they use the
// graphics pipeline: rasterizer, ROPs/blending, texture units, depth. Gfx renders an "explosion" of big overlapping
// textured particles into an FP16 target, renders the SAME frame a second time and compares both images bit by bit
// (Vulkan keeps primitive order for blending, so a healthy GPU gives identical bits).
static bool g_inject_gfx = false;
struct Gfx {
    // v1.10 (owner 2026-12-07): 720p (was 1440p since v1.7). The stability tests calibrate their particle count by time
    // (quads_for), so their load stays; the perf test sets a fixed particle count for this size.
    static const uint32_t W = 1280, H = 720;
    VkImage col[2]{}, dep[2]{}, tex{}; VkImageView vcol[2]{}, vdep[2]{}, vtex{};
    VkSampler samp{}; VkRenderPass rp{}; VkFramebuffer fb[2]{}; VkDescriptorSetLayout dsl{}; VkPipelineLayout pl{};
    VkPipeline pipe{}; VkDescriptorPool dp{}; VkDescriptorSet set{};
    Pipe cmpP; VkDescriptorSet cmpSet{}; Buf out[2], err, nomem;
    bool ready = false, rt = false; uint32_t seed = 11, mem_flags = 0; double ns_per_quad = 0;
    // perf test only: dependent reads per pixel from a large node table (shaders/perf_mem.comp layout, binding 2).
    // bind_mem returns the flags for it (bit 2 on, bits 8..15 reads per pixel, bits 16..20 log2(nodes)); they act while
    // the caller puts them into mem_flags. Stability tests keep mem_flags = 0.
    uint32_t bind_mem(VkBuffer b, uint32_t node_bits, uint32_t reads) {
        VkDescriptorBufferInfo bi{b, 0, VK_WHOLE_SIZE};
        VkWriteDescriptorSet w{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET};
        w.dstSet = set; w.dstBinding = 2; w.descriptorCount = 1; w.descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER; w.pBufferInfo = &bi;
        vkUpdateDescriptorSets(C.dev, 1, &w, 0, nullptr);
        return reads ? (4u | (std::min(reads, 255u) << 8) | (node_bits << 16)) : 0u;
    }
    uint32_t errors() const { return ready ? ((volatile uint32_t*)err.map)[0] : 0; }
    uint32_t checks() const { return ready ? ((volatile uint32_t*)err.map)[2] : 0; }
    uint32_t first() const { return ((volatile uint32_t*)err.map)[1]; }
    static bool image(VkImage& img, VkImageView& view, VkFormat f, VkImageUsageFlags u, uint32_t w, uint32_t h, uint32_t mips, VkImageAspectFlags asp) {
        VkImageCreateInfo ii{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
        ii.imageType = VK_IMAGE_TYPE_2D; ii.format = f; ii.extent = {w, h, 1}; ii.mipLevels = mips; ii.arrayLayers = 1;
        ii.samples = VK_SAMPLE_COUNT_1_BIT; ii.tiling = VK_IMAGE_TILING_OPTIMAL; ii.usage = u; ii.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
        if (vkCreateImage(C.dev, &ii, nullptr, &img) != VK_SUCCESS) return false;
        VkMemoryRequirements req; vkGetImageMemoryRequirements(C.dev, img, &req);
        VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
        ai.allocationSize = req.size; ai.memoryTypeIndex = find_mem(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
        VkDeviceMemory m;
        if (ai.memoryTypeIndex == UINT32_MAX || vkAllocateMemory(C.dev, &ai, nullptr, &m) != VK_SUCCESS) return false;
        if (vkBindImageMemory(C.dev, img, m, 0) != VK_SUCCESS) return false;
        VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vi.image = img; vi.viewType = VK_IMAGE_VIEW_TYPE_2D; vi.format = f; vi.subresourceRange = {asp, 0, mips, 0, 1};
        return vkCreateImageView(C.dev, &vi, nullptr, &view) == VK_SUCCESS;
    }
    static void img_barrier(VkImage img, VkImageLayout from, VkImageLayout to, VkAccessFlags sa, VkAccessFlags da,
                            VkPipelineStageFlags ss, VkPipelineStageFlags ds, uint32_t mips) {
        VkImageMemoryBarrier b{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER};
        b.oldLayout = from; b.newLayout = to; b.srcAccessMask = sa; b.dstAccessMask = da;
        b.srcQueueFamilyIndex = b.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED; b.image = img;
        b.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, mips, 0, 1};
        vkCmdPipelineBarrier(C.cmd, ss, ds, 0, 0, nullptr, 0, nullptr, 1, &b);
    }
    static VkShaderModule module(const uint32_t* code, size_t bytes) {
        VkShaderModuleCreateInfo smi{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
        smi.codeSize = bytes; smi.pCode = code;
        VkShaderModule m = VK_NULL_HANDLE;
        return vkCreateShaderModule(C.dev, &smi, nullptr, &m) == VK_SUCCESS ? m : VK_NULL_HANDLE;
    }
    bool init(VkAccelerationStructureKHR tlas) {
        if (!C.has_gfx) return false;
        rt = tlas != VK_NULL_HANDLE;
        const VkFormat CF = VK_FORMAT_R16G16B16A16_SFLOAT, DF = VK_FORMAT_D32_SFLOAT, TF = VK_FORMAT_R8G8B8A8_UNORM;
        const uint32_t MIPS = 6;
        for (int i = 0; i < 2; ++i)
            if (!image(col[i], vcol[i], CF, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT, W, H, 1, VK_IMAGE_ASPECT_COLOR_BIT) ||
                !image(dep[i], vdep[i], DF, VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT, W, H, 1, VK_IMAGE_ASPECT_DEPTH_BIT)) return false;
        if (!image(tex, vtex, TF, VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, 1024, 1024, MIPS, VK_IMAGE_ASPECT_COLOR_BIT)) return false;
        // texture: deterministic noise, every mip level filled from the same staging data
        Buf st;
        if (!make_buffer(st, 1024 * 1024 * 4, VK_BUFFER_USAGE_TRANSFER_SRC_BIT, true, true)) return false;
        uint32_t* px = (uint32_t*)st.map;
        for (uint32_t i = 0; i < 1024 * 1024; ++i) { uint32_t v = i * 2654435761u; v ^= v >> 15; v *= 0x2C1B3C6Du; v ^= v >> 12; px[i] = v | 0xFF000000u; }
        begin();
        img_barrier(tex, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 0, VK_ACCESS_TRANSFER_WRITE_BIT,
                    VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, MIPS);
        for (uint32_t l = 0; l < MIPS; ++l) {
            VkBufferImageCopy r{};
            r.bufferRowLength = 1024; r.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, l, 0, 1}; r.imageExtent = {1024u >> l, 1024u >> l, 1};
            vkCmdCopyBufferToImage(C.cmd, st.b, tex, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &r);
        }
        img_barrier(tex, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL, VK_ACCESS_TRANSFER_WRITE_BIT,
                    VK_ACCESS_SHADER_READ_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, MIPS);
        submit_wait("gfx texture upload");
        VkSamplerCreateInfo si{VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO};
        si.magFilter = si.minFilter = VK_FILTER_LINEAR; si.mipmapMode = VK_SAMPLER_MIPMAP_MODE_LINEAR;
        si.addressModeU = si.addressModeV = si.addressModeW = VK_SAMPLER_ADDRESS_MODE_REPEAT; si.maxLod = (float)MIPS;
        if (vkCreateSampler(C.dev, &si, nullptr, &samp) != VK_SUCCESS) return false;
        // render pass: clear, draw, keep colour for the copy
        VkAttachmentDescription at[2]{};
        at[0].format = CF; at[0].samples = VK_SAMPLE_COUNT_1_BIT; at[0].loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR; at[0].storeOp = VK_ATTACHMENT_STORE_OP_STORE;
        at[0].stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE; at[0].stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE;
        at[0].initialLayout = VK_IMAGE_LAYOUT_UNDEFINED; at[0].finalLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        at[1] = at[0]; at[1].format = DF; at[1].storeOp = VK_ATTACHMENT_STORE_OP_DONT_CARE; at[1].finalLayout = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL;
        VkAttachmentReference cr{0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL}, dr{1, VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL};
        VkSubpassDescription sp{}; sp.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS; sp.colorAttachmentCount = 1; sp.pColorAttachments = &cr; sp.pDepthStencilAttachment = &dr;
        VkSubpassDependency dep2[2]{};
        dep2[0].srcSubpass = VK_SUBPASS_EXTERNAL; dep2[0].dstSubpass = 0;
        dep2[0].srcStageMask = VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_LATE_FRAGMENT_TESTS_BIT;
        dep2[0].dstStageMask = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT | VK_PIPELINE_STAGE_EARLY_FRAGMENT_TESTS_BIT;
        dep2[0].srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT;
        dep2[0].dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_READ_BIT;
        dep2[1].srcSubpass = 0; dep2[1].dstSubpass = VK_SUBPASS_EXTERNAL;
        dep2[1].srcStageMask = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT; dep2[1].dstStageMask = VK_PIPELINE_STAGE_TRANSFER_BIT;
        dep2[1].srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT; dep2[1].dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
        VkRenderPassCreateInfo rpi{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
        rpi.attachmentCount = 2; rpi.pAttachments = at; rpi.subpassCount = 1; rpi.pSubpasses = &sp; rpi.dependencyCount = 2; rpi.pDependencies = dep2;
        if (vkCreateRenderPass(C.dev, &rpi, nullptr, &rp) != VK_SUCCESS) return false;
        for (int i = 0; i < 2; ++i) {
            VkImageView v[2] = {vcol[i], vdep[i]};
            VkFramebufferCreateInfo fi{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
            fi.renderPass = rp; fi.attachmentCount = 2; fi.pAttachments = v; fi.width = W; fi.height = H; fi.layers = 1;
            if (vkCreateFramebuffer(C.dev, &fi, nullptr, &fb[i]) != VK_SUCCESS) return false;
        }
        // descriptors (own pool): 0 texture, 1 TLAS (ray queries), 2 node table of the perf test (a small dummy otherwise)
        std::vector<VkDescriptorSetLayoutBinding> lb{{0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, nullptr},
                                                     {2, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, nullptr}};
        if (rt) lb.push_back({1, VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, 1, VK_SHADER_STAGE_FRAGMENT_BIT, nullptr});
        VkDescriptorSetLayoutCreateInfo li{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO}; li.bindingCount = (uint32_t)lb.size(); li.pBindings = lb.data();
        if (vkCreateDescriptorSetLayout(C.dev, &li, nullptr, &dsl) != VK_SUCCESS) return false;
        VkDescriptorPoolSize ps[3] = {{VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 2}, {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 2}, {VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, 2}};
        VkDescriptorPoolCreateInfo dpi{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO}; dpi.maxSets = 2; dpi.poolSizeCount = rt ? 3 : 2; dpi.pPoolSizes = ps;
        if (vkCreateDescriptorPool(C.dev, &dpi, nullptr, &dp) != VK_SUCCESS) return false;
        VkDescriptorSetAllocateInfo sai{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO}; sai.descriptorPool = dp; sai.descriptorSetCount = 1; sai.pSetLayouts = &dsl;
        if (vkAllocateDescriptorSets(C.dev, &sai, &set) != VK_SUCCESS) return false;
        if (!make_buffer(nomem, 256, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, false, true)) return false;
        VkDescriptorImageInfo dii{samp, vtex, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
        VkDescriptorBufferInfo dbi{nomem.b, 0, VK_WHOLE_SIZE};
        VkWriteDescriptorSet w[3]{{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET}, {VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET}, {VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET}};
        w[0].dstSet = set; w[0].descriptorCount = 1; w[0].descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER; w[0].pImageInfo = &dii;
        w[1].dstSet = set; w[1].dstBinding = 2; w[1].descriptorCount = 1; w[1].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER; w[1].pBufferInfo = &dbi;
        VkWriteDescriptorSetAccelerationStructureKHR wa{VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET_ACCELERATION_STRUCTURE_KHR};
        wa.accelerationStructureCount = 1; wa.pAccelerationStructures = &tlas;
        w[2].pNext = &wa; w[2].dstSet = set; w[2].dstBinding = 1; w[2].descriptorCount = 1; w[2].descriptorType = VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR;
        vkUpdateDescriptorSets(C.dev, rt ? 3 : 2, w, 0, nullptr);
        VkPushConstantRange pcr{VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT, 0, 16};
        VkPipelineLayoutCreateInfo pli{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
        pli.setLayoutCount = 1; pli.pSetLayouts = &dsl; pli.pushConstantRangeCount = 1; pli.pPushConstantRanges = &pcr;
        if (vkCreatePipelineLayout(C.dev, &pli, nullptr, &pl) != VK_SUCCESS) return false;
        VkShaderModule vs = module(SPV_GFX_VERT, SPV_GFX_VERT_SIZE), fs = rt ? module(SPV_GFX_FRAG_RT, SPV_GFX_FRAG_RT_SIZE) : module(SPV_GFX_FRAG, SPV_GFX_FRAG_SIZE);
        if (!vs || !fs) return false;
        VkPipelineShaderStageCreateInfo stg[2] = {{VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_VERTEX_BIT, vs, "main", nullptr},
                                                  {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_FRAGMENT_BIT, fs, "main", nullptr}};
        VkPipelineVertexInputStateCreateInfo vin{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
        VkPipelineInputAssemblyStateCreateInfo ia{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO}; ia.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
        VkViewport vp{0, 0, (float)W, (float)H, 0, 1}; VkRect2D sc{{0, 0}, {W, H}};
        VkPipelineViewportStateCreateInfo vps{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO}; vps.viewportCount = 1; vps.pViewports = &vp; vps.scissorCount = 1; vps.pScissors = &sc;
        VkPipelineRasterizationStateCreateInfo rs{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
        rs.polygonMode = VK_POLYGON_MODE_FILL; rs.cullMode = VK_CULL_MODE_NONE; rs.frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE; rs.lineWidth = 1.0f;
        VkPipelineMultisampleStateCreateInfo ms{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO}; ms.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
        VkPipelineDepthStencilStateCreateInfo ds{VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO};
        ds.depthTestEnable = VK_TRUE; ds.depthWriteEnable = VK_TRUE; ds.depthCompareOp = VK_COMPARE_OP_LESS_OR_EQUAL;
        VkPipelineColorBlendAttachmentState cb{};
        cb.blendEnable = VK_TRUE; cb.srcColorBlendFactor = cb.dstColorBlendFactor = VK_BLEND_FACTOR_ONE; cb.colorBlendOp = VK_BLEND_OP_ADD;
        cb.srcAlphaBlendFactor = cb.dstAlphaBlendFactor = VK_BLEND_FACTOR_ONE; cb.alphaBlendOp = VK_BLEND_OP_ADD; cb.colorWriteMask = 0xF;
        VkPipelineColorBlendStateCreateInfo cbs{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO}; cbs.attachmentCount = 1; cbs.pAttachments = &cb;
        VkGraphicsPipelineCreateInfo gp{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
        gp.stageCount = 2; gp.pStages = stg; gp.pVertexInputState = &vin; gp.pInputAssemblyState = &ia; gp.pViewportState = &vps;
        gp.pRasterizationState = &rs; gp.pMultisampleState = &ms; gp.pDepthStencilState = &ds; gp.pColorBlendState = &cbs;
        gp.layout = pl; gp.renderPass = rp; gp.subpass = 0;
        VkResult r = vkCreateGraphicsPipelines(C.dev, VK_NULL_HANDLE, 1, &gp, nullptr, &pipe);
        vkDestroyShaderModule(C.dev, vs, nullptr); vkDestroyShaderModule(C.dev, fs, nullptr);
        if (r != VK_SUCCESS) return false;
        VkBufferUsageFlags u = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        if (!make_buffer(out[0], (VkDeviceSize)W * H * 8, u, false, true) || !make_buffer(out[1], (VkDeviceSize)W * H * 8, u, false, true)) return false;
        make_buffer(err, 64, u, true);
        std::memset(err.map, 0, 64); ((uint32_t*)err.map)[1] = 0xFFFFFFFFu;
        cmpP = make_pipe(SPV_CMP, SPV_CMP_SIZE, {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER}, true);
        if (cmpP.pipe == VK_NULL_HANDLE) return false;
        cmpSet = make_set(cmpP, {out[0].b, out[1].b, err.b});
        seed = rnd() | 1u;
        ready = true;
        return true;
    }
    void frame(int i, uint32_t quads, uint32_t iters) {
        VkClearValue cv[2]; cv[0].color = {{0, 0, 0, 0}}; cv[1].depthStencil = {1.0f, 0};
        VkRenderPassBeginInfo rb{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
        rb.renderPass = rp; rb.framebuffer = fb[i]; rb.renderArea = {{0, 0}, {W, H}}; rb.clearValueCount = 2; rb.pClearValues = cv;
        vkCmdBeginRenderPass(C.cmd, &rb, VK_SUBPASS_CONTENTS_INLINE);
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pl, 0, 1, &set, 0, nullptr);
        uint32_t pc[4] = {seed, quads, iters, (rt ? 2u : 0u) | mem_flags};    // particles (+ ray query / memory reads per pixel)
        vkCmdPushConstants(C.cmd, pl, VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT, 0, 16, pc);
        vkCmdDraw(C.cmd, quads * 6, 1, 0, 0);
        uint32_t pt[4] = {seed ^ 0xA5A5A5A5u, quads * 8, 2, 1u};              // tiny triangles: rasterizer / geometry load
        vkCmdPushConstants(C.cmd, pl, VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT, 0, 16, pt);
        vkCmdDraw(C.cmd, quads * 8 * 6, 1, 0, 0);
        vkCmdEndRenderPass(C.cmd);
        VkBufferImageCopy r{}; r.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}; r.imageExtent = {W, H, 1};
        vkCmdCopyImageToBuffer(C.cmd, col[i], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, out[i].b, 1, &r);
    }
    void record(uint32_t quads, uint32_t iters) {          // the same frame twice + compare
        seed = seed * 747796405u + 2891336453u;
        frame(0, quads, iters);
        frame(1, quads, iters);
        barrier(VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_TRANSFER_BIT);
        if (g_inject_gfx) { vkCmdFillBuffer(C.cmd, out[1].b, (VkDeviceSize)(rnd() % (W * H)) * 8, 4, 0x3C003C01u); barrier(); g_inject_gfx = false; }
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, cmpP.pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, cmpP.layout, 0, 1, &cmpSet, 0, nullptr);
        PC8 pc{{W * H * 2, 0, 0, 0, 0, 0, 0, 0}};
        push(cmpP, pc);
        vkCmdDispatch(C.cmd, C.cus * 4, 1, 1);
        barrier();
    }
    double run(uint32_t quads, uint32_t iters, const char* what) { begin(); record(quads, iters); return submit_wait(what); }
    uint32_t quads_for(double ms) {
        double q = ms * 1e6 / std::max(1.0, ns_per_quad) / 2.0;
        return (uint32_t)std::max(16.0, std::min(q, 400000.0));
    }
    void calibrate() {
        // small steps first: with ray queries per pixel one frame of 9216 particles can be very slow on weak GPUs
        double t0 = run(16, 4, "gfx calibrate");
        if (rt && t0 > 0.5) {                                   // ray queries far too slow here (software / weak GPU): raster only
            rt = false;
            note("graphics engine: ray queries too slow on this GPU (%.2f s for 16 particles) – raster only", t0);
            run(16, 4, "gfx calibrate");
        }
        run(32, 4, "gfx calibrate");
        double t1 = run(64, 8, "gfx calibrate");
        double t2 = run(320, 8, "gfx calibrate");
        double per = (t2 - t1) / 256.0 / 2.0;
        if (per <= 0) per = t2 / 320.0 / 2.0;
        ns_per_quad = std::max(1.0, per * 1e9);
        note("graphics engine: %.0f ns per particle (%ux%u, %s)", ns_per_quad, W, H, rt ? "with ray queries" : "raster only");
    }
};

// ------------------------------------------------------------------------------------------------ RT engine
struct Rt {
    Pipe p; Buf out, err, verts, blas_buf, tlas_buf, inst, scratch;
    VkAccelerationStructureKHR blas = VK_NULL_HANDLE, tlas = VK_NULL_HANDLE;
    VkDescriptorSet set{};
    uint32_t n = 0, seed = 7, bounces = 4;
    bool ready = false;
    uint32_t errors() const { return ((volatile uint32_t*)err.map)[0]; }
    uint32_t checks() const { return ((volatile uint32_t*)err.map)[2]; }
    uint32_t first() const { return ((volatile uint32_t*)err.map)[1]; }
    bool init(uint32_t tris) {
        if (!C.has_rt) return false;
        p = make_pipe(SPV_RT, SPV_RT_SIZE, {VK_DESCRIPTOR_TYPE_ACCELERATION_STRUCTURE_KHR, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER});
        // deterministic random triangle soup in a unit cube (incoherent rays, deep BVH)
        uint64_t keep = g_rng; g_rng = 0x1234567ull;
        std::vector<float> v((size_t)tris * 9);
        for (uint32_t t = 0; t < tris; ++t) {
            float cx = (float)rnd01(), cy = (float)rnd01(), cz = (float)rnd01(), s = 0.004f + 0.02f * (float)rnd01();
            for (int k = 0; k < 3; ++k) {
                v[(size_t)t * 9 + k * 3 + 0] = cx + s * (float)(rnd01() - 0.5);
                v[(size_t)t * 9 + k * 3 + 1] = cy + s * (float)(rnd01() - 0.5);
                v[(size_t)t * 9 + k * 3 + 2] = cz + s * (float)(rnd01() - 0.5);
            }
        }
        g_rng = keep;
        VkBufferUsageFlags geo = VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT | VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_BUILD_INPUT_READ_ONLY_BIT_KHR | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;
        make_buffer(verts, v.size() * 4, geo, true);
        std::memcpy(verts.map, v.data(), v.size() * 4);

        VkAccelerationStructureGeometryKHR g{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_KHR};
        g.geometryType = VK_GEOMETRY_TYPE_TRIANGLES_KHR; g.flags = VK_GEOMETRY_OPAQUE_BIT_KHR;
        g.geometry.triangles = {VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_TRIANGLES_DATA_KHR};
        g.geometry.triangles.vertexFormat = VK_FORMAT_R32G32B32_SFLOAT;
        g.geometry.triangles.vertexData.deviceAddress = verts.addr;
        g.geometry.triangles.vertexStride = 12;
        g.geometry.triangles.maxVertex = tris * 3 - 1;
        g.geometry.triangles.indexType = VK_INDEX_TYPE_NONE_KHR;
        VkAccelerationStructureBuildGeometryInfoKHR bi{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_GEOMETRY_INFO_KHR};
        bi.type = VK_ACCELERATION_STRUCTURE_TYPE_BOTTOM_LEVEL_KHR; bi.flags = VK_BUILD_ACCELERATION_STRUCTURE_PREFER_FAST_TRACE_BIT_KHR;
        bi.mode = VK_BUILD_ACCELERATION_STRUCTURE_MODE_BUILD_KHR; bi.geometryCount = 1; bi.pGeometries = &g;
        VkAccelerationStructureBuildSizesInfoKHR sz{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_SIZES_INFO_KHR};
        vkGetAccelerationStructureBuildSizesKHR(C.dev, VK_ACCELERATION_STRUCTURE_BUILD_TYPE_DEVICE_KHR, &bi, &tris, &sz);
        make_buffer(blas_buf, sz.accelerationStructureSize, VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_STORAGE_BIT_KHR | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT, false);
        VkAccelerationStructureCreateInfoKHR ci{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_CREATE_INFO_KHR};
        ci.buffer = blas_buf.b; ci.size = sz.accelerationStructureSize; ci.type = VK_ACCELERATION_STRUCTURE_TYPE_BOTTOM_LEVEL_KHR;
        check_vk(vkCreateAccelerationStructureKHR(C.dev, &ci, nullptr, &blas), "create BLAS");
        VkDeviceSize scratch_size = sz.buildScratchSize + C.as_scratch_align;

        // 64 instances in a 4x4x4 grid, each slightly rotated around z
        std::vector<VkAccelerationStructureInstanceKHR> ins(64);
        VkAccelerationStructureDeviceAddressInfoKHR dai{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_DEVICE_ADDRESS_INFO_KHR};
        dai.accelerationStructure = blas;
        VkDeviceAddress blas_addr = vkGetAccelerationStructureDeviceAddressKHR(C.dev, &dai);
        for (uint32_t i = 0; i < 64; ++i) {
            float a = 0.35f * (float)i, c = std::cos(a), s = std::sin(a);
            VkAccelerationStructureInstanceKHR& x = ins[i];
            std::memset(&x, 0, sizeof x);
            float m[3][4] = {{c, -s, 0, (float)(i % 4)}, {s, c, 0, (float)((i / 4) % 4)}, {0, 0, 1, (float)(i / 16)}};
            std::memcpy(x.transform.matrix, m, sizeof m);
            x.instanceCustomIndex = i; x.mask = 0xFF; x.flags = VK_GEOMETRY_INSTANCE_TRIANGLE_FACING_CULL_DISABLE_BIT_KHR;
            x.accelerationStructureReference = blas_addr;
        }
        make_buffer(inst, ins.size() * sizeof(VkAccelerationStructureInstanceKHR), geo, true);
        std::memcpy(inst.map, ins.data(), ins.size() * sizeof(VkAccelerationStructureInstanceKHR));
        VkAccelerationStructureGeometryKHR tg{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_KHR};
        tg.geometryType = VK_GEOMETRY_TYPE_INSTANCES_KHR;
        tg.geometry.instances = {VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_GEOMETRY_INSTANCES_DATA_KHR};
        tg.geometry.instances.data.deviceAddress = inst.addr;
        VkAccelerationStructureBuildGeometryInfoKHR tbi{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_GEOMETRY_INFO_KHR};
        tbi.type = VK_ACCELERATION_STRUCTURE_TYPE_TOP_LEVEL_KHR; tbi.flags = VK_BUILD_ACCELERATION_STRUCTURE_PREFER_FAST_TRACE_BIT_KHR;
        tbi.mode = VK_BUILD_ACCELERATION_STRUCTURE_MODE_BUILD_KHR; tbi.geometryCount = 1; tbi.pGeometries = &tg;
        uint32_t ninst = 64;
        VkAccelerationStructureBuildSizesInfoKHR tsz{VK_STRUCTURE_TYPE_ACCELERATION_STRUCTURE_BUILD_SIZES_INFO_KHR};
        vkGetAccelerationStructureBuildSizesKHR(C.dev, VK_ACCELERATION_STRUCTURE_BUILD_TYPE_DEVICE_KHR, &tbi, &ninst, &tsz);
        make_buffer(tlas_buf, tsz.accelerationStructureSize, VK_BUFFER_USAGE_ACCELERATION_STRUCTURE_STORAGE_BIT_KHR | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT, false);
        ci.buffer = tlas_buf.b; ci.size = tsz.accelerationStructureSize; ci.type = VK_ACCELERATION_STRUCTURE_TYPE_TOP_LEVEL_KHR;
        check_vk(vkCreateAccelerationStructureKHR(C.dev, &ci, nullptr, &tlas), "create TLAS");
        scratch_size = std::max(scratch_size, tsz.buildScratchSize + C.as_scratch_align);
        make_buffer(scratch, scratch_size, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT, false);
        VkDeviceAddress sa = (scratch.addr + C.as_scratch_align - 1) & ~(VkDeviceAddress)(C.as_scratch_align - 1);

        begin();
        bi.dstAccelerationStructure = blas; bi.scratchData.deviceAddress = sa;
        VkAccelerationStructureBuildRangeInfoKHR br{tris, 0, 0, 0};
        const VkAccelerationStructureBuildRangeInfoKHR* pbr = &br;
        vkCmdBuildAccelerationStructuresKHR(C.cmd, 1, &bi, &pbr);
        VkMemoryBarrier mb{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
        mb.srcAccessMask = VK_ACCESS_ACCELERATION_STRUCTURE_WRITE_BIT_KHR; mb.dstAccessMask = VK_ACCESS_ACCELERATION_STRUCTURE_READ_BIT_KHR | VK_ACCESS_ACCELERATION_STRUCTURE_WRITE_BIT_KHR;
        vkCmdPipelineBarrier(C.cmd, VK_PIPELINE_STAGE_ACCELERATION_STRUCTURE_BUILD_BIT_KHR, VK_PIPELINE_STAGE_ACCELERATION_STRUCTURE_BUILD_BIT_KHR, 0, 1, &mb, 0, nullptr, 0, nullptr);
        tbi.dstAccelerationStructure = tlas; tbi.scratchData.deviceAddress = sa;
        VkAccelerationStructureBuildRangeInfoKHR tr{ninst, 0, 0, 0};
        const VkAccelerationStructureBuildRangeInfoKHR* ptr = &tr;
        vkCmdBuildAccelerationStructuresKHR(C.cmd, 1, &tbi, &ptr);
        mb.dstAccessMask = VK_ACCESS_ACCELERATION_STRUCTURE_READ_BIT_KHR;
        vkCmdPipelineBarrier(C.cmd, VK_PIPELINE_STAGE_ACCELERATION_STRUCTURE_BUILD_BIT_KHR, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &mb, 0, nullptr, 0, nullptr);
        submit_wait("acceleration structure build");

        n = C.cus * 1024;                                    // 16 waves of 64 per CU
        make_buffer(out, (VkDeviceSize)n * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, false);
        make_buffer(err, 64, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        std::memset(err.map, 0, 64);
        set = make_set(p, {out.b, err.b}, tlas);
        seed = rnd() | 1u;
        ready = true;
        return true;
    }
    void record(uint32_t count) {
        count = std::max(64u, std::min(count, n));
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.layout, 0, 1, &set, 0, nullptr);
        seed = seed * 747796405u + 2891336453u;
        PC8 pc{{seed, bounces, 0, count, coprime_perm(count), rnd() % count, 0, 0}};
        uint32_t groups = (count + 63) / 64;
        push(p, pc); vkCmdDispatch(C.cmd, groups, 1, 1);
        barrier();
        if (g_inject_rt) { vkCmdFillBuffer(C.cmd, out.b, (VkDeviceSize)(rnd() % count) * 4, 4, 0xDEADBEEFu); barrier(); g_inject_rt = false; }
        pc.v[2] = 1; push(p, pc); vkCmdDispatch(C.cmd, groups, 1, 1);
        barrier();
    }
};

// ------------------------------------------------------------------------------------------------ VRAM engine
struct Vram {
    Pipe p; Buf err, stage_a, stage_b;
    std::vector<Buf> chunks; std::vector<VkDescriptorSet> sets;
    VkDeviceSize chunk_bytes = 256ull << 20;
    double bytes_moved = 0, gpu_time = 0;
    std::vector<double> bw;                // pure-read bandwidth samples (GB/s), GPU-timed when timestamps exist
    uint32_t errors() const { return ((volatile uint32_t*)err.map)[0]; }
    uint32_t first() const { return ((volatile uint32_t*)err.map)[1]; }
    uint32_t xorbits() const { return ((volatile uint32_t*)err.map)[3]; }
    void init(double fill_pct, double fill_gb) {
        p = make_pipe(SPV_VRAM, SPV_VRAM_SIZE, {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER});
        make_buffer(err, 64, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        std::memset(err.map, 0, 64); ((uint32_t*)err.map)[1] = 0xFFFFFFFFu;
        uint64_t free_b = C.vram_budget > C.vram_usage ? C.vram_budget - C.vram_usage : C.vram_total / 2;
        uint64_t want = fill_gb > 0 ? (uint64_t)(fill_gb * 1073741824.0) : (uint64_t)(free_b * (fill_pct / 100.0));
        uint64_t reserve = 400ull << 20;                     // leave room for the desktop + our other buffers
        if (want + reserve > free_b) want = free_b > reserve ? free_b - reserve : free_b / 2;
        if (want < chunk_bytes) chunk_bytes = std::max<VkDeviceSize>(16ull << 20, want & ~((16ull << 20) - 1));
        while ((uint64_t)chunks.size() * chunk_bytes + chunk_bytes <= want && chunks.size() < 256) {
            Buf b;
            if (!make_buffer(b, chunk_bytes, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, false, true)) break;
            chunks.push_back(b);
        }
        if (chunks.empty()) fail_init("could not allocate any VRAM for the memory test");
        for (auto& c : chunks) sets.push_back(make_set(p, {c.b, err.b}));
        VkDeviceSize sb = std::min<VkDeviceSize>(32ull << 20, chunk_bytes);
        make_buffer(stage_a, sb, VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        make_buffer(stage_b, sb, VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        g_res.vram_gb = chunks.size() * (double)chunk_bytes / 1073741824.0;
        note("VRAM test: %zu x %llu MB = %.2f GB (budget %.2f GB, in use %.2f GB)", chunks.size(), (unsigned long long)(chunk_bytes >> 20),
             g_res.vram_gb, C.vram_budget / 1073741824.0, C.vram_usage / 1073741824.0);
    }
    void pass(uint32_t op, uint32_t pattern, uint32_t seed, Alu* heat, uint32_t heat_iters) {
        begin();
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
        uint32_t words = (uint32_t)(chunk_bytes / 4);
        uint32_t groups = C.cus * 4;
        for (size_t i = 0; i < chunks.size(); ++i) {
            vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
            vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.layout, 0, 1, &sets[i], 0, nullptr);
            PC8 pc{{words, pattern, seed, op, (uint32_t)i, 0, 0, 0}};
            push(p, pc);
            vkCmdDispatch(C.cmd, groups, 1, 1);
            if (heat && (i % 4) == 3) heat->record(C.cus * 8, heat_iters);   // v1.3.1: hotter (was every 8th chunk, cus*4 – ~45 W)
        }
        barrier();
        gpu_time += submit_wait("vram pass");
        bytes_moved += (double)chunks.size() * chunk_bytes * (op == 0 ? 1.0 : (op == 2 ? 2.0 : 1.0));
    }
    // Bandwidth of one verify-only pass (op 1, nothing else in the command buffer), timed on the GPU itself.
    // v3.5.0 divided by the wall time of the heated passes (ALU heat dispatches + submit latency included), which
    // made the number noisy and produced false "knees" in the VRAM search.
    double read_bw(uint32_t pattern, uint32_t seed) {
        begin();
        if (C.ts_ok) { vkCmdResetQueryPool(C.cmd, C.qpool, 0, 2); vkCmdWriteTimestamp(C.cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, C.qpool, 0); }
        uint32_t words = (uint32_t)(chunk_bytes / 4);
        for (size_t i = 0; i < chunks.size(); ++i) {
            vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
            vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.layout, 0, 1, &sets[i], 0, nullptr);
            PC8 pc{{words, pattern, seed, 1, (uint32_t)i, 0, 0, 0}};
            push(p, pc);
            vkCmdDispatch(C.cmd, C.cus * 8, 1, 1);
        }
        if (C.ts_ok) vkCmdWriteTimestamp(C.cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, C.qpool, 1);
        double t = submit_wait("vram bandwidth");
        if (C.ts_ok) {
            uint64_t q[2] = {0, 0};
            if (vkGetQueryPoolResults(C.dev, C.qpool, 0, 2, sizeof q, q, 8, VK_QUERY_RESULT_64_BIT) == VK_SUCCESS) {
                uint64_t d = (q[1] - q[0]) & C.ts_mask;
                if (d) t = d * C.ts_period_ns * 1e-9;
            }
        }
        double gbps = (double)chunks.size() * chunk_bytes / std::max(1e-6, t) / 1e9;
        bw.push_back(gbps);
        return gbps;
    }
    double median_bw() const {
        if (bw.empty()) return 0;
        std::vector<double> v(bw.begin() + (bw.size() > 2 ? 1 : 0), bw.end());   // first sample = warm-up
        std::sort(v.begin(), v.end());
        return v[v.size() / 2];
    }
    // PCIe round trip: host -> VRAM -> host, compared on the CPU (texture streaming path)
    uint64_t pcie_check(double& gbps) {
        uint32_t* a = (uint32_t*)stage_a.map; uint32_t* b = (uint32_t*)stage_b.map;
        size_t words = (size_t)(stage_a.size / 4);
        uint32_t s = rnd();
        for (size_t i = 0; i < words; ++i) { s ^= s << 13; s ^= s >> 17; s ^= s << 5; a[i] = s; }
        std::memset(b, 0, stage_b.size);
        begin();
        VkBufferCopy cp{0, 0, stage_a.size};
        vkCmdCopyBuffer(C.cmd, stage_a.b, chunks[0].b, 1, &cp);
        barrier();
        vkCmdCopyBuffer(C.cmd, chunks[0].b, stage_b.b, 1, &cp);
        double t = submit_wait("pcie copy");
        gbps = 2.0 * stage_a.size / std::max(1e-6, t) / 1e9;
        uint64_t bad = 0;
        for (size_t i = 0; i < words; ++i) bad += (a[i] != b[i]);
        return bad;
    }
};

// ------------------------------------------------------------------------------------------------ test drivers
struct Opts {
    std::string test = "selfcheck";
    std::string gpu_name;
    int pci_bus = -1;
    double seconds = 10, load = 100, fill = 85, fill_gb = 0, focus = 0, warmup = 5, windows = 3;
    bool rt = true, mat = true, mat_f16 = false, gemm = true, gfx = true, hold = false, keep_going = false, inject = false, hot = false;
    uint32_t rt_tris = 300000;
};
static Opts O;
static Alu A; static Alu T; static Rt R; static Vram V; static Mat M; static Gemm G; static Gfx X;   // X = graphics pipeline   // T = transcendental unit
static bool g_vram_ready = false;

static uint64_t total_errors() { return (uint64_t)A.errors() + (R.ready ? R.errors() : 0) + (g_vram_ready ? V.errors() : 0) + M.errors() + G.errors() + T.errors() + X.errors() + g_res.pcie_errors; }
static bool should_stop(double t_end) { return now_s() >= t_end || (!O.keep_going && total_errors() > 0); }

static uint32_t groups_for(double load_pct) { return std::max(1u, (uint32_t)std::lround(A.full_groups * std::max(0.5, std::min(100.0, load_pct)) / 100.0)); }

// steady load: write+verify pairs of ~burst_ms at the requested load
static void t_steady(double seconds, double load_pct, double burst_ms = 40) {
    // three write+verify pairs per submit: the queue never drains between pairs, so the load is really continuous
    uint32_t g = groups_for(load_pct), it = A.iters_for(g, burst_ms / 3.0);
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) { begin(); for (int k = 0; k < 3; ++k) A.record(g, it); submit_wait("steady load"); }
}
// Transcendental unit (shaders/trans.comp). Under undervolt a single FP16 4096 matmul
// never failed in thousands of runs, but tanh(S @ S) and tanh chains produced random wrong values in 1-2 % of runs. The
// matrix cores were fine – the exp/rcp path behind tanh was not, and none of the earlier tests used it.
static void t_trans(double seconds) {                          // sustained full load, queue never drains
    uint32_t it = T.iters_for(T.full_groups, 8);
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) { begin(); for (int k = 0; k < 3; ++k) T.record(T.full_groups, it); submit_wait("trans full load"); }
}
static void t_trans_part(double seconds) {                     // like tanh(S@S) + sync + 2 ms sleep
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        uint32_t g = C.cus * (1 + rnd() % 4);
        T.run(g, T.iters_for(g, 0.05 + 0.25 * rnd01()), "trans partial load");
        wait_until(now_s() + 0.0015 + 0.001 * rnd01());
    }
}
static void t_trans_cycle(double seconds) {                    // full load 0.6 s -> partial 1.2 s while the clock is high
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        t_trans(std::min(0.6, std::max(0.0, t_end - now_s())));
        t_trans_part(std::min(1.2, std::max(0.0, t_end - now_s())));
    }
}
// FP16 matrix chains at partial load: very short jobs spread over ALL CUs (2..8 workgroups per CU, 30..200 us) with
// ~2 ms gaps – the pattern of the AI soak check "Teillast" (tanh(S@S) 768x768, synchronize, 2 ms sleep), which failed
// first in real runs. v1.1.0 used few workgroups and 0.3..1.5 ms jobs and did not reproduce it.
static void t_mat_part(double seconds) {
    if (!M.ready) return;
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        uint32_t g = C.cus * (2 + rnd() % 7);
        M.run(g, M.iters_for(g, 0.03 + 0.17 * rnd01()), "matrix partial load");
        wait_until(now_s() + 0.0015 + 0.001 * rnd01());
    }
}
// FP16 GEMM 768x768 from VRAM, host sync after every multiply, ~2 ms sleep: a literal copy of the AI soak's
// "Teillast" check (tanh(S @ S), torch.cuda.synchronize(), time.sleep(0.002)), which failed at -92 mV in real runs
// while every in-register test passed down to -125 mV.
static void t_gemm_part(double seconds) {
    if (!G.ready) return;
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) { G.run(G.pick_small(), "gemm partial load"); wait_until(now_s() + 0.002); }
}
// v1.5: S @ S at 768 like PyTorch's partial-load check, all variants in turn, sync + ~2 ms after each – THE load that
// failed in diag_kern (26/4889 wrong at -113 mV, 1/4892 at -88 mV) while everything else stayed clean.
static void t_gemm_small(double seconds) {
    if (!G.ready) { t_trans_part(seconds); return; }
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) { G.run(G.pick_small(), "gemm 768"); wait_until(now_s() + 0.0015 + 0.001 * rnd01()); }
}
// FP16 GEMM 4096x4096 bursts after pauses of 4..600 ms (model load / token generation / diffusion steps)
static void t_gemm_full(double seconds) {
    if (!G.ready) return;
    static const double pauses[] = {0.004, 0.02, 0.6, 0.004, 0.08, 0.01, 0.25, 0.04};
    double t_end = now_s() + seconds;
    for (int k = 0; !should_stop(t_end); ++k) {
        for (int b = 0; b < 4 && !should_stop(t_end); ++b) G.run(G.lg, "gemm full load");
        wait_until(std::min(t_end, now_s() + pauses[k % 8]));
    }
}
// The AI soak's cycle, in its order: (1) heavy FP16 matrix chains, (2) load jumps after 4..600 ms pauses, (3) partial
// load (768x768 GEMM, sync, 2 ms) – reached while the GPU is still at its full-load boost clock and voltage is
// stepping down, (4) short in-register matrix bursts. Real logs (v3.5.3): the GEMM partial-load test alone ran at
// 384 MHz / 52 W (the GPU never left idle clocks), and the AI soak failed in exactly step (3) of its first cycles.
static void t_ai_cycle(double seconds) {
    double t_end = now_s() + seconds;
    static const double pauses[] = {0.004, 0.02, 0.08, 0.25, 0.6};
    while (!should_stop(t_end)) {
        double h_end = std::min(t_end, now_s() + 0.6);                                    // (1) heavy
        while (now_s() < h_end && !should_stop(t_end)) {
            if (G.ready) G.run(G.lg, "ai cycle heavy");
            else if (M.ready) { begin(); for (int k = 0; k < 3; ++k) M.record(M.full_groups, M.iters_for(M.full_groups, 8)); submit_wait("ai cycle heavy"); }
            else A.run(A.full_groups, A.iters_for(A.full_groups, 20), "ai cycle heavy");
        }
        for (double p : pauses) {                                                        // (2) load jumps
            if (should_stop(t_end)) break;
            wait_until(std::min(t_end, now_s() + p));
            if (G.ready) G.run(G.lg, "ai cycle jump");
            else if (M.ready) M.run(M.full_groups, M.iters_for(M.full_groups, 8), "ai cycle jump");
            else A.run(A.full_groups, A.iters_for(A.full_groups, 8), "ai cycle jump");
        }
        double p_end = std::min(t_end, now_s() + 1.2);                                    // (3) partial load, clock still high
        while (now_s() < p_end && !should_stop(t_end)) {
            if (G.ready) G.run(G.pick_small(), "ai cycle partial");
            else if (M.ready) { uint32_t g = C.cus * (2 + rnd() % 7); M.run(g, M.iters_for(g, 0.03 + 0.17 * rnd01()), "ai cycle partial"); }
            else A.run(C.cus, A.iters_for(C.cus, 0.2), "ai cycle partial");
            wait_until(now_s() + 0.002);
        }
        double m_end = std::min(t_end, now_s() + 0.4);                                    // (4) short bursts with gaps
        while (now_s() < m_end && !should_stop(t_end)) {
            if (M.ready) { uint32_t g = C.cus * 4; M.run(g, M.iters_for(g, 0.5), "ai cycle bursts"); }
            else A.run(C.cus * 2, A.iters_for(C.cus * 2, 0.5), "ai cycle bursts");
            wait_until(now_s() + 0.001 + 0.004 * rnd01());
        }
    }
}
// graphics pipeline, sustained: frame pairs of ~14 ms back to back
static void t_gfx(double seconds) {
    if (!X.ready) return;
    // v1.6.1: 3 frame pairs per submit (the queue never drains) and 3x longer pixel shaders – v1.6.0 reached only
    // 125-156 W on an earlier card (the GPU waited for the CPU after every pair)
    uint32_t q = X.quads_for(10);
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) { begin(); for (int k = 0; k < 3; ++k) X.record(q, 24); submit_wait("gfx full load"); }
}
// game-like: light frames at ~150 fps (high boost clock, like menus/cutscenes), then a sudden "explosion" of heavy
// frames without gaps (Reddit: Stellar Blade hangs at the last explosion of the intro, R6 on load into a map)
static void t_gfx_burst(double seconds) {
    if (!X.ready) return;
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        double l_end = std::min(t_end, now_s() + 0.25 + 0.5 * rnd01());
        // v1.7.1: light frames back to back like a menu at uncapped fps – keeps the boost clock high (with 5 ms gaps the
        // GPU dropped to ~1600 MHz and the "explosion" never hit a card at full boost)
        while (now_s() < l_end && !should_stop(t_end)) X.run(X.quads_for(0.4), 4, "gfx light frame");
        double h_end = std::min(t_end, now_s() + 0.15 + 0.35 * rnd01());
        while (now_s() < h_end && !should_stop(t_end)) {
            begin(); for (int k = 0; k < 2; ++k) X.record(X.quads_for(8 + 6 * rnd01()), 16 + rnd() % 16); submit_wait("gfx explosion");
        }
    }
}
// sustained FP16 matrix full load (AI soak check "FP16-Matrix": 4096x4096 chains), 3 pairs per submit, no gaps
static void t_mat_full(double seconds) {
    if (!M.ready) return;
    uint32_t gf = M.full_groups, it = M.iters_for(gf, 8);
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) { begin(); for (int k = 0; k < 3; ++k) M.record(gf, it); submit_wait("matrix full load"); }
}
// FP16 matrix load jumps: idle for 4..600 ms (model load, token generation, diffusion steps), then full-load bursts
static void t_mat_jump(double seconds) {
    if (!M.ready) return;
    static const double pauses[] = {0.004, 0.02, 0.08, 0.004, 0.25, 0.01, 0.6, 0.04};
    double t_end = now_s() + seconds;
    uint32_t gf = M.full_groups;
    for (int k = 0; !should_stop(t_end); ++k) {
        wait_until(std::min(t_end, now_s() + pauses[k % 8]));
        for (int b = 0; b < 3 && !should_stop(t_end); ++b) M.run(gf, M.iters_for(gf, 6 + 10 * rnd01()), "matrix load jump");
    }
}
// boost trap: light load lets the GPU climb to its highest clock bin (where undervolts usually fail);
// short full-load slams from that state reproduce menu -> gameplay / cutscene transitions.
static void t_boost(double seconds) {
    uint32_t gl = std::max(1u, C.cus / 8), it_l = A.iters_for(gl, 60);
    uint32_t gf = A.full_groups, it_f = A.iters_for(gf, 4);
    double t_end = now_s() + seconds, next_slam = now_s() + 1.2;
    while (!should_stop(t_end)) {
        A.run(gl, it_l, "boost (light load)");
        if (now_s() >= next_slam) { A.run(gf, it_f, "boost slam"); next_slam = now_s() + 0.8 + rnd01(); }
    }
}
// transients: idle gap -> full-load burst, random lengths; sometimes a burst of tiny "shader compile" dispatches
static void t_transient(double seconds) {
    uint32_t gf = A.full_groups, gs = 1;
    uint32_t it_s = A.iters_for(gs, 0.3);
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        wait_until(now_s() + 0.001 + 0.039 * rnd01());
        A.run(gf, A.iters_for(gf, 2 + 28 * rnd01()), "transient burst");
        if (rnd() % 5 == 0) {                                  // stutter: many tiny dispatches with micro pauses
            for (int k = 0; k < 30 && !should_stop(t_end); ++k) { A.run(gs, it_s, "stutter"); wait_until(now_s() + 0.0005); }
        }
    }
}
// desktop / light load: real idle gaps (GPU falls back to its idle DPM state), light 60 fps frames, occasional spikes
static void t_desktop(double seconds) {
    double t_end = now_s() + seconds;
    uint32_t gl = std::max(1u, C.cus / 16);
    int k = 0;
    while (!should_stop(t_end)) {
        wait_until(std::min(t_end, now_s() + 0.3 + 2.2 * rnd01()));                         // idle
        double l_end = std::min(t_end, now_s() + 0.4 + 1.1 * rnd01());                      // light phase
        while (now_s() < l_end && !should_stop(t_end)) {
            if (X.ready) X.run(X.quads_for(0.2), 2, "desktop frame");
            else A.run(gl, A.iters_for(gl, 1), "desktop frame");
            wait_until(now_s() + 0.0167);
        }
        if (k++ % 4 == 3) {                                                                 // short spike
            double s_end = std::min(t_end, now_s() + 0.15 + 0.25 * rnd01());
            while (now_s() < s_end && !should_stop(t_end)) {
                if (X.ready) X.run(X.quads_for(8), 16, "desktop spike");
                else A.run(A.full_groups, A.iters_for(A.full_groups, 8), "desktop spike");
            }
        }
    }
}
static void t_stutter(double seconds) {
    uint32_t it_s = A.iters_for(1, 0.3), gf = A.full_groups;
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        for (int k = 0; k < 40 && !should_stop(t_end); ++k) { A.run(1 + rnd() % 4, it_s, "stutter"); wait_until(now_s() + 0.0003 + 0.001 * rnd01()); }
        A.run(gf, A.iters_for(gf, 8), "stutter slam");
    }
}
// resonance sweep: square-wave load at 5..500 Hz; the power delivery droops most at its resonance frequency
static void t_resonance(double seconds) {
    std::vector<double> freqs;
    if (O.focus > 0) { freqs = {O.focus * 0.8, O.focus, O.focus * 1.25}; }
    else for (int i = 0; i < 16; ++i) freqs.push_back(5.0 * std::pow(100.0, i / 15.0));     // 5 .. 500 Hz
    double per_band = std::max(0.15, seconds / freqs.size());
    uint32_t gf = A.full_groups;
    double t_end = now_s() + seconds;
    for (double f : freqs) {
        if (should_stop(t_end)) break;
        uint64_t e0 = A.errors();
        double half = 0.5 / f, band_end = std::min(t_end, now_s() + per_band);
        uint32_t it = A.iters_for(gf, std::max(0.25, half * 1000.0 * 0.8));
        while (now_s() < band_end && !should_stop(t_end)) {
            double t0 = now_s();
            A.run(gf, it, "resonance");
            wait_until(t0 + 2 * half);
        }
        g_res.bands.push_back({f, (uint64_t)A.errors() - e0});
    }
}
static void t_rt(double seconds) {
    if (!R.ready) return;
    double t_end = now_s() + seconds;
    while (!should_stop(t_end)) {
        begin(); R.record(R.n); submit_wait("ray tracing");
        // mixed frame: RT + a short shading-like ALU burst, then a tiny gap (frame pacing)
        begin(); A.record(A.full_groups / 2, A.iters_for(A.full_groups / 2, 3)); submit_wait("rt shading");
        wait_until(now_s() + 0.002 * rnd01());
    }
}
static void t_gfx(double seconds);
static uint64_t g_heat_err = 0;     // wrong results found by the heater inside t_vram (reported as their own part)
static void t_vram(double seconds, bool heat) {
    if (!g_vram_ready) { V.init(O.fill, O.fill_gb); g_vram_ready = true; }
    double t_end = now_s() + seconds;
    // v1.8: real heat. Real logs showed the VRAM steps at ~45 W (cold memory) – the edge found cold was not clean hot
    // (warm bandwidth fell 665 -> 656 GB/s). After every pattern cycle the graphics engine runs at the board power limit
    // for as long as the cycle took (~50 % duty): core, board and the memory (FP16 render targets + copies) stay hot.
    uint32_t heat_it = heat ? A.iters_for(C.cus * 8, 6) : 0;
    uint32_t pattern = rnd() % 4;
    while (!should_stop(t_end)) {
        double c0 = now_s();
        uint32_t seed = rnd();
        V.pass(0, pattern, seed, heat ? &A : nullptr, heat_it);
        if (g_inject_vram) {                         // developer self-test: flip one stored word
            begin(); vkCmdFillBuffer(C.cmd, V.chunks.back().b, (V.chunk_bytes / 2) & ~3ull, 4, 0x0F0F0F0Fu); submit_wait("inject"); g_inject_vram = false;
        }
        V.read_bw(pattern, seed);                    // pure read (also verifies P) – the bandwidth number
        V.pass(2, pattern, seed, heat ? &A : nullptr, heat_it);
        V.pass(3, pattern, seed, nullptr, 0);
        double gb = 0; g_res.pcie_errors += V.pcie_check(gb);
        g_res.pcie_gbps = std::max(g_res.pcie_gbps, gb);
        pattern = (pattern + 1) % 4;
        if (heat && !should_stop(t_end)) {
            // heater time = duration of the pattern cycle (>= 0.3 s): ~50 % duty at a sub-second period, far below the
            // thermal time constant, so temperature and board power stay at the hot plateau for the whole test.
            double cyc = now_s() - c0;
            double hs = std::min(std::max(cyc, 0.3), std::max(0.0, t_end - now_s()));
            uint64_t h0 = total_errors();
            if (X.ready) t_gfx(hs); else t_steady(hs, 100);
            g_heat_err += total_errors() - h0;
        }
    }
    g_res.vram_gbps = V.median_bw();
}

// ------------------------------------------------------------------------------------------------ performance test
// --test perf: not a stability check – a fixed amount of game-like work per "frame", timed, so two runs (factory vs
// tuned, power limit A vs B, Fast Timing on/off) compare 1:1. The tuner's GFLOPS probe runs from registers at the
// boost-clock cap (owner's RX 7800 XT at -130 mV: 2698 MHz, 208 W) – blind to the power limit and the memory timings.
// Each frame runs on the graphics queue, with FP16 matrix work on the async compute queue under the memory part:
//  1. render, memory pass: the graphics engine (720p), every pixel does 4 dependent reads from the 1 GB node table with
//     a short ALU chain between them that picks the next address – like a game shader's dependent texture / G-buffer
//     fetches
//  2. chase: dependent random 128-byte reads over 1 GB (16x the Infinity Cache) – row activations
//  3. stream: coalesced reads of the same 1 GB – bandwidth, memory clock
//  4. render, ALU pass: the same engine (4 texture taps, long ALU loop, FP16 blending, frame copy + compare), alone on
//     the GPU at the end of the frame – the power-limited part: follows clock, voltage and power limit
// Fast Timing speeds up the memory itself by ~4 % (owner's RX 7800 XT, -103 mV / 2588 MHz: random reads +3.8 %, random
// read-modify-write +3.9 %, single-chain latency +1.6 %, streaming +0.4 %), so the frame's Fast Timing gain is ~4 % x
// its memory-bound share – and memory-bound time is time the power limit does not act on.
// Why this order (v3, owner's RX 7800 XT at -103 mV / 2583 MHz Fast Timing, board limit ~242 W at 0 %): the power limit
// only acts when the board AVERAGE reaches it. Each part alone: ALU pass 242 W, power-limited (+10 % = +3.5 %); matrix
// 236 W at the clock ceiling; memory parts 221 W. v2 ran the ALU pass first, under the matrix: the two only take turns
// on the CUs (no overlap), the memory parts ran half uncovered, the frame averaged 230 W and the power limit never acted
// (+5 % = +0.1 %, +10 % = +0.4 %, also with a 5x longer ALU pass: ~220 W). Under the memory parts the matrix overlaps
// well (the memory waves leave the CUs idle) and lifts them to the limit; the ALU pass then runs alone, at the limit.
// Measured (v2 -> v3): +5 % power +0.1 -> +1.0 %, +10 % +0.4 -> +1.1 %, -10 % -2.1 -> -2.9 %, Fast Timing +2.3 -> +1.6 %,
// max clock +200 MHz +0.1 -> -0.3 % (Steel Nomad: +1.2 / +1.5 / -3.5 %, Fast Timing +4.4 %; Cyberpunk 2077: -10 %
// -2.4 %, Fast Timing +2.6 %). The matrix work must stay about as long as the memory part: longer, it runs into the ALU
// pass and takes turns with it (170 iterations: -10 % -5.3 %); shorter, the memory part is uncovered again.
// The work per frame is fixed (only scaled by the CU count, which never changes for a card): no calibration, so the
// score of one run never depends on the clock state at its start. Bump PERF_VERSION whenever a constant changes.
static const int PERF_VERSION = 3;
static const uint32_t PERF_QUADS = 12000, PERF_GFX_ITERS = 480;                 // render ALU pass: particles, ALU loop
static const uint32_t PERF_MQUADS = 1000, PERF_MITERS = 6, PERF_GFX_READS = 4;  // render memory pass: particles, ALU per read, reads
static const uint32_t PERF_MAT_ITERS = 120, PERF_MAT_REPS = 3;                  // async FP16 matrix: iterations x write+verify pairs
static const uint32_t PERF_CHASE_STEPS = 128, PERF_STREAM_PASSES = 1;           // memory: reads per chain, full-buffer passes
static uint32_t g_perf_gfx_flags = 0;                                           // Gfx flags of the memory pass (bind_mem)

struct PerfMem {
    Pipe p; Buf mem, sink; VkDescriptorSet set{};
    uint32_t nodes = 0, bits = 0, chase_groups = 0, stream_groups = 0;
    bool ready = false;
    void dispatch(uint32_t mode, uint32_t steps, uint32_t groups) {
        vkCmdBindPipeline(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.pipe);
        vkCmdBindDescriptorSets(C.cmd, VK_PIPELINE_BIND_POINT_COMPUTE, p.layout, 0, 1, &set, 0, nullptr);
        push(p, PC8{{nodes, steps, mode, bits, 0, 0, 0, 0}});
        vkCmdDispatch(C.cmd, groups, 1, 1);
    }
    bool init() {
        p = make_pipe(SPV_PERF_MEM, SPV_PERF_MEM_SIZE, {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER}, true);
        if (p.pipe == VK_NULL_HANDLE) return false;
        for (bits = 23; bits >= 21; --bits)          // 1 GB of 128-byte nodes; 512 / 256 MB when VRAM is short (reported)
            if (make_buffer(mem, (VkDeviceSize)128 << bits, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, false, true)) break;
        if (bits < 21) return false;
        nodes = 1u << bits;
        make_buffer(sink, 4096, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, false);
        set = make_set(p, {mem.b, sink.b, mem.b});
        chase_groups = C.cus * 16;
        stream_groups = C.cus * 8;
        begin(); dispatch(0, 0, C.cus * 16); submit_wait("perf memory init");
        ready = true;
        return true;
    }
    double mb() const { return (double)nodes * 128 / 1048576.0; }
    double chase_reads() const { return (double)chase_groups * 256 * PERF_CHASE_STEPS; }
    double stream_bytes() const { return (double)nodes * 128 * PERF_STREAM_PASSES; }
};
static PerfMem PM;

struct PerfTs {                                 // GPU timestamps: graphics queue 0 start, 1 memory render, 2 chase, 3 stream, 4 ALU render; async 0..1
    VkQueryPool g = VK_NULL_HANDLE, a = VK_NULL_HANDLE;
    void init() {
        VkQueryPoolCreateInfo qpi{VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
        qpi.queryType = VK_QUERY_TYPE_TIMESTAMP; qpi.queryCount = 5;
        if (C.ts_ok && vkCreateQueryPool(C.dev, &qpi, nullptr, &g) != VK_SUCCESS) g = VK_NULL_HANDLE;
        qpi.queryCount = 2;
        if (C.has_async && C.ats_ok && vkCreateQueryPool(C.dev, &qpi, nullptr, &a) != VK_SUCCESS) a = VK_NULL_HANDLE;
    }
    static void ts(VkQueryPool q, uint32_t i, VkPipelineStageFlagBits st) { if (q) vkCmdWriteTimestamp(C.cmd, st, q, i); }
    static bool read(VkQueryPool q, uint32_t n, uint64_t* out) {
        return q && vkGetQueryPoolResults(C.dev, q, 0, n, n * 8, out, 8, VK_QUERY_RESULT_64_BIT) == VK_SUCCESS;
    }
    static double ms(uint64_t a, uint64_t b, uint64_t mask) { return ((b - a) & mask) * C.ts_period_ns * 1e-6; }
};
static PerfTs PT;

struct PerfFrame { double wall_ms = 0, render_ms = 0, mat_ms = 0, chase_ms = 0, stream_ms = 0; };

static void abegin() {
    check_vk(vkResetCommandPool(C.dev, C.apool, 0), "vkResetCommandPool (async)");
    VkCommandBufferBeginInfo bi{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    bi.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    check_vk(vkBeginCommandBuffer(C.acmd, &bi), "vkBeginCommandBuffer (async)");
}
static void perf_mat_work() {                   // records into C.cmd (the caller swaps in the async buffer)
    for (uint32_t k = 0; k < PERF_MAT_REPS; ++k) M.record(M.full_groups, PERF_MAT_ITERS);
}
// One frame = ONE submit per queue. Graphics queue: the memory parts (render memory pass, random reads, streaming
// reads), then the render ALU pass. Async compute queue: FP16 matrix work under the memory parts. First version:
// render (+ matrix) and memory as two submits – the memory part (~5 ms of low power) let the board-power average stay
// below the limit and the render part boosted through it: -103 mV, +10 % power limit = +0.1 % (render alone, same
// values: +15 % = +4.4 %). Games keep the board near the limit for the whole frame; the matrix work running under the
// memory parts does the same here.
static PerfFrame perf_frame() {
    PerfFrame f;
    bool async = M.ready && C.has_async;
    begin();
    if (PT.g) vkCmdResetQueryPool(C.cmd, PT.g, 0, 5);
    PerfTs::ts(PT.g, 0, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT);
    X.mem_flags = g_perf_gfx_flags;
    X.record(PERF_MQUADS, PERF_MITERS);                      // render memory pass
    X.mem_flags = 0;
    if (M.ready && !async) perf_mat_work();                   // no async queue: the matrix work runs after the render memory pass
    PerfTs::ts(PT.g, 1, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);
    PM.dispatch(1, PERF_CHASE_STEPS, PM.chase_groups);
    barrier();
    PerfTs::ts(PT.g, 2, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);
    PM.dispatch(2, PERF_STREAM_PASSES, PM.stream_groups);
    barrier();
    PerfTs::ts(PT.g, 3, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);
    X.record(PERF_QUADS, PERF_GFX_ITERS);                    // render ALU pass
    PerfTs::ts(PT.g, 4, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);
    check_vk(vkEndCommandBuffer(C.cmd), "vkEndCommandBuffer");
    if (async) {
        abegin();
        std::swap(C.cmd, C.acmd);                              // the engines record into C.cmd
        if (PT.a) vkCmdResetQueryPool(C.cmd, PT.a, 0, 2);
        PerfTs::ts(PT.a, 0, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT);
        perf_mat_work();
        PerfTs::ts(PT.a, 1, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);
        barrier(VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT);
        check_vk(vkEndCommandBuffer(C.cmd), "vkEndCommandBuffer (async)");
        std::swap(C.cmd, C.acmd);
    }
    VkSubmitInfo si{VK_STRUCTURE_TYPE_SUBMIT_INFO}; si.commandBufferCount = 1; si.pCommandBuffers = &C.cmd;
    VkSubmitInfo sa{VK_STRUCTURE_TYPE_SUBMIT_INFO}; sa.commandBufferCount = 1; sa.pCommandBuffers = &C.acmd;
    check_vk(vkResetFences(C.dev, 1, &C.fence), "vkResetFences");
    if (async) check_vk(vkResetFences(C.dev, 1, &C.afence), "vkResetFences (async)");
    double t0 = now_s();
    check_vk(vkQueueSubmit(C.queue, 1, &si, C.fence), "perf frame");
    if (async) check_vk(vkQueueSubmit(C.aqueue, 1, &sa, C.afence), "perf async matrix");
    check_vk(vkWaitForFences(C.dev, 1, &C.fence, VK_TRUE, (uint64_t)(g_fence_timeout_s * 1e9)), "perf frame");
    if (async) check_vk(vkWaitForFences(C.dev, 1, &C.afence, VK_TRUE, (uint64_t)(g_fence_timeout_s * 1e9)), "perf async matrix");
    f.wall_ms = (now_s() - t0) * 1e3;
    uint64_t q[5], qa[2];
    if (PerfTs::read(PT.g, 5, q)) {
        f.render_ms = PerfTs::ms(q[0], q[1], C.ts_mask) + PerfTs::ms(q[3], q[4], C.ts_mask);   // both render passes
        f.chase_ms = PerfTs::ms(q[1], q[2], C.ts_mask);
        f.stream_ms = PerfTs::ms(q[2], q[3], C.ts_mask);
    }
    if (async && PerfTs::read(PT.a, 2, qa)) f.mat_ms = PerfTs::ms(qa[0], qa[1], C.ats_mask);
    return f;
}
static double median_of(std::vector<double> v) {
    if (v.empty()) return 0;
    std::sort(v.begin(), v.end());
    size_t n = v.size();
    return n % 2 ? v[n / 2] : 0.5 * (v[n / 2 - 1] + v[n / 2]);
}
// warm-up (not counted), then `windows` equal measuring windows; score = median window frame rate
static void t_perf(double seconds) {
    double warm = std::min(O.warmup, seconds * 0.5);
    double t_warm = now_s() + warm;
    while (now_s() < t_warm && !should_stop(t_warm)) perf_frame();
    int nw = std::max(1, (int)O.windows);
    double win = std::max(0.5, (seconds - warm) / nw);
    std::vector<double> fps;
    PerfFrame sum; uint64_t frames = 0;
    for (int w = 0; w < nw && (O.keep_going || total_errors() == 0); ++w) {
        double t_end = now_s() + win, wall = 0; uint64_t n = 0;
        while (!should_stop(t_end) || n == 0) {
            PerfFrame f = perf_frame();
            wall += f.wall_ms; ++n;
            sum.wall_ms += f.wall_ms; sum.render_ms += f.render_ms; sum.mat_ms += f.mat_ms;
            sum.chase_ms += f.chase_ms; sum.stream_ms += f.stream_ms;
            if (total_errors() && !O.keep_going) break;
        }
        fps.push_back(1000.0 * n / std::max(1e-6, wall));
        frames += n;
    }
    double nf = (double)std::max<uint64_t>(1, frames);
    double score = median_of(fps);
    double lo = fps.empty() ? 0 : *std::min_element(fps.begin(), fps.end()), hi = fps.empty() ? 0 : *std::max_element(fps.begin(), fps.end());
    double chase_ms = sum.chase_ms / nf, stream_ms = sum.stream_ms / nf;
    std::string ws;
    for (size_t i = 0; i < fps.size(); ++i) { char b[32]; std::snprintf(b, sizeof b, "%s%.3f", i ? "," : "", fps[i]); ws += b; }
    char b[1024];
    std::snprintf(b, sizeof b, "{\"version\":%d,\"score\":%.3f,\"spread_pct\":%.3f,\"windows\":[%s],\"frames\":%llu,\"warmup_s\":%.1f,"
                  "\"frame_ms\":%.3f,\"render_ms\":%.3f,\"mat_ms\":%.3f,\"chase_ms\":%.3f,\"stream_ms\":%.3f,"
                  "\"chase_mreads\":%.1f,\"stream_gbps\":%.1f,\"mem_mb\":%.0f,\"async\":%s,\"mat\":%s,\"timestamps\":%s}",
                  PERF_VERSION, score, score > 0 ? (hi - lo) / score * 100.0 : 0.0, ws.c_str(), (unsigned long long)frames, warm,
                  sum.wall_ms / nf, sum.render_ms / nf, sum.mat_ms / nf, chase_ms, stream_ms,
                  chase_ms > 0 ? PM.chase_reads() / (chase_ms * 1e-3) / 1e6 : 0.0, stream_ms > 0 ? PM.stream_bytes() / (stream_ms * 1e-3) / 1e9 : 0.0,
                  PM.mb(), (M.ready && C.has_async) ? "true" : "false", M.ready ? "true" : "false", PT.g ? "true" : "false");
    g_perf_json = b;
}

// ------------------------------------------------------------------------------------------------ main
static void info_json() {
    char b[1024];
    std::snprintf(b, sizeof b, "{\"gpu\":\"%s\",\"vendor\":%u,\"device_id\":%u,\"pci_bus\":%d,\"driver\":%u,\"api\":\"%u.%u.%u\",\"cus\":%u,"
                  "\"cus_exact\":%s,\"vram_total_gb\":%.2f,\"vram_budget_gb\":%.2f,\"vram_used_gb\":%.2f,\"ray_query\":%s,"
                  "\"fp16\":%s,\"matrix_cores\":%s,\"gemm\":%s,\"gpu_timestamps\":%s}",
                  jesc(C.props.deviceName).c_str(), C.props.vendorID, C.props.deviceID, C.pci_bus, C.props.driverVersion,
                  VK_API_VERSION_MAJOR(C.props.apiVersion), VK_API_VERSION_MINOR(C.props.apiVersion), VK_API_VERSION_PATCH(C.props.apiVersion),
                  C.cus, C.has_amd_core ? "true" : "false", C.vram_total / 1073741824.0, C.vram_budget / 1073741824.0,
                  C.vram_usage / 1073741824.0, C.rt_supported ? "true" : "false", C.has_f16 ? "true" : "false",
                  C.has_coop ? "true" : "false", C.has_gemm ? "true" : "false", C.ts_ok ? "true" : "false");
    g_info_json = b;
}

int main(int argc, char** argv) {
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto val = [&](double& d) { if (i + 1 < argc) d = std::atof(argv[++i]); };
        if (a == "--test" && i + 1 < argc) O.test = argv[++i];
        else if (a == "--seconds") val(O.seconds);
        else if (a == "--load") val(O.load);
        else if (a == "--fill") val(O.fill);
        else if (a == "--fill-gb") val(O.fill_gb);
        else if (a == "--focus") val(O.focus);
        else if (a == "--seed" && i + 1 < argc) g_rng ^= std::strtoull(argv[++i], nullptr, 10) * 0x9E3779B97F4A7C15ull;
        else if (a == "--rt-tris" && i + 1 < argc) O.rt_tris = (uint32_t)std::max(1000L, std::atol(argv[++i]));
        else if (a == "--no-rt") O.rt = false;
        else if (a == "--no-mat") O.mat = false;
        else if (a == "--mat-f16") O.mat_f16 = true;
        else if (a == "--no-gemm") O.gemm = false;
        else if (a == "--hold") O.hold = true;
        else if (a == "--hot") O.hot = true;
        else if (a == "--warmup") val(O.warmup);
        else if (a == "--windows") val(O.windows);
        else if (a == "--no-gfx") O.gfx = false;
        else if (a == "--gemm-variant" && i + 1 < argc) g_gemm_v = std::atoi(argv[++i]);   // 0 FP32, 1 B-col, 2 FP16 acc, 3 both          // keep --fill % of VRAM allocated during the test (like the AI soak)      // force the FP16-FMA matrix path (no matrix cores)
        else if (a == "--keep-going") O.keep_going = true;
        else if (a == "--pci-bus" && i + 1 < argc) O.pci_bus = std::atoi(argv[++i]);
        else if (a == "--gpu-name" && i + 1 < argc) O.gpu_name = argv[++i];
        else if (a == "--inject") O.inject = true;      // developer self-test: proves that a corrupted result is detected
        else if (a == "--quiet") g_quiet = true;
        else if (a == "--help" || a == "-h") {
            std::printf("rdna3_stress %s – see the header of rdna3_stress.cpp for usage\n", TOOL_VERSION);
            return 0;
        }
    }
    g_res.test = O.test;
    g_rng ^= (uint64_t)std::chrono::high_resolution_clock::now().time_since_epoch().count();
    for (int k = 0; k < 8; ++k) rnd();

    load_vulkan();
    bool need_rt = O.rt && (O.test == "rt" || O.test == "gfx" || O.test == "gfxburst" || O.test == "screen" || O.test == "suite" || O.test == "selfcheck" || O.test == "info");
    bool perf = O.test == "perf";
    create_context(need_rt, O.pci_bus, O.gpu_name, perf);
    info_json();
    g_res.rt = !O.rt ? "disabled" : (!C.rt_supported ? "unsupported" : (need_rt ? "ready" : "not-run"));
    if (O.test == "info") finish(0);

    double t0 = now_s();
    A.init();
    A.calibrate();
    T.init(SPV_TRANS, SPV_TRANS_SIZE);
    T.calibrate();
    g_inject = O.inject && (O.test == "alu" || O.test == "trans" || O.test == "transpart" || O.test == "transcycle" || O.test == "boost" || O.test == "screen" || O.test == "suite" || O.test == "selfcheck");
    g_inject_rt = O.inject && O.test == "rt";
    g_inject_vram = O.inject && O.test == "vram";
    bool need_mat = O.mat && (O.test == "mat" || O.test == "matjump" || O.test == "matfull" || O.test == "aicycle" || O.test == "screen" || O.test == "suite" || O.test == "selfcheck");
    if (!O.mat) g_res.mat = "disabled";
    else if (need_mat) {
        if (M.init(!O.mat_f16)) { M.calibrate(); g_res.mat = M.coop ? "wmma" : "fp16"; }
        else g_res.mat = C.has_f16 ? "unsupported" : "no-fp16";
    } else if (perf) {          // fixed work, no calibration: the buffers are first used on the async compute queue
        g_res.mat = M.init(!O.mat_f16) ? (M.coop ? "wmma" : "fp16") : (C.has_f16 ? "unsupported" : "no-fp16");
    }
    g_inject_mat = O.inject && (O.test == "mat" || O.test == "matjump" || O.test == "matfull");   // after calibration, like the ALU inject
    bool need_gemm = O.gemm && (O.test == "gemm" || O.test == "gemmsmall" || O.test == "gemmfull" || O.test == "aicycle" || O.test == "screen" || O.test == "suite" || O.test == "selfcheck");
    if (!O.gemm) g_res.gemm = "disabled";
    else if (need_gemm) g_res.gemm = G.init() ? "ok" : "unsupported";
    g_inject_gemm = O.inject && (O.test == "gemm" || O.test == "gemmsmall" || O.test == "gemmfull");
    if (need_rt && C.has_rt) {
        if (!R.init(O.rt_tris)) g_res.rt = "unsupported";
        else g_res.rt = "ok";
    }
    bool need_gfx = O.gfx && (O.hot || perf || O.test == "gfx" || O.test == "gfxburst" || O.test == "vram" || O.test == "screen" || O.test == "suite" || O.test == "selfcheck");
    if (!O.gfx) g_res.gfx = "disabled";
    else if (need_gfx) {
        if (X.init(R.ready ? R.tlas : VK_NULL_HANDLE)) { if (!perf) X.calibrate(); g_res.gfx = "ok"; }
        else g_res.gfx = C.has_gfx ? "unsupported" : "no-graphics-queue";
    }
    g_inject_gfx = O.inject && (O.test == "gfx" || O.test == "gfxburst");

    // v1.8.1 --hot: light/transient parts are interleaved with full graphics load at the power limit (itself a checked
    // game-like test), so the die, board and memory stay hot DURING the test and not only before it (owner 2026-11-23:
    // "the tests still run at 50 degC hotspot"). The light phase directly after the heavy phase is also the moment the
    // boost clock jumps highest on a hot chip. Cycle tests get longer slices so their own cycle is not cut.
    auto part = [&](const char* name, double secs, auto fn) {
        uint64_t e0 = total_errors();
        std::string n = name;
        bool heavy = n == "gfx" || n == "alu" || n == "vram" || n == "matfull" || n == "gemmfull" || n == "trans" || n == "desktop";
        if (!O.hot || heavy) {
            uint64_t h0 = g_heat_err;
            fn(secs);
            uint64_t he = g_heat_err - h0;          // errors of the heater inside the VRAM test belong to the graphics test
            g_res.parts.push_back({name, total_errors() - e0 - he});
            if (he) g_res.parts.push_back({X.ready ? "gfx" : "alu", he});
            return;
        }
        bool cyc = n == "aicycle" || n == "transcycle" || n == "gfxburst";
        double tc = cyc ? 2.0 : 0.5, hc = cyc ? 1.2 : 0.5, end = now_s() + secs;
        uint64_t heat_err = 0;
        while (now_s() < end && (O.keep_going || total_errors() == 0)) {
            fn(std::min(tc, end - now_s()));
            if (now_s() >= end || (!O.keep_going && total_errors())) break;
            uint64_t h0 = total_errors();
            double hs = std::min(hc, end - now_s());
            if (X.ready) t_gfx(hs); else t_steady(hs, 100);
            heat_err += total_errors() - h0;
        }
        g_res.parts.push_back({name, total_errors() - e0 - heat_err});
        if (heat_err) g_res.parts.push_back({X.ready ? "gfx" : "alu", heat_err});
    };
    const std::string& t = O.test;
    double s = O.seconds;
    if (t == "alu") part("alu", s, [](double x) { t_steady(x, O.load); });
    else if (t == "boost") part("boost", s, t_boost);
    else if (t == "transient") part("transient", s, t_transient);
    else if (t == "desktop") part("desktop", s, t_desktop);
    else if (t == "stutter") part("stutter", s, t_stutter);
    else if (t == "resonance") part("resonance", s, t_resonance);
    else if (t == "rt") { if (!R.ready) { g_res.ok = false; g_res.note = "ray tracing not supported by this GPU/driver"; finish(3); } part("rt", s, t_rt); }
    else if (t == "vram") part("vram", s, [](double x) { t_vram(x, true); });
    else if (t == "gfx" || t == "gfxburst") {
        if (!X.ready) { g_res.ok = false; g_res.note = "graphics test not available (" + g_res.gfx + ")"; finish(3); }
        if (t == "gfx") part("gfx", s, t_gfx); else part("gfxburst", s, t_gfx_burst);
    }
    else if (t == "perf") {
        if (!X.ready) { g_res.ok = false; g_res.note = "performance test needs the graphics pipeline (" + g_res.gfx + ")"; finish(3); }
        if (!PM.init()) { g_res.ok = false; g_res.note = "performance test: no VRAM for the 256 MB memory part"; finish(3); }
        PT.init();
        g_perf_gfx_flags = X.bind_mem(PM.mem.b, PM.bits, PERF_GFX_READS);
        part("perf", s, t_perf);
    }
    else if (t == "gemmsmall") part("gemmsmall", s, t_gemm_small);
    else if (t == "trans") part("trans", s, t_trans);
    else if (t == "transpart") part("transpart", s, t_trans_part);
    else if (t == "transcycle") part("transcycle", s, t_trans_cycle);
    else if (t == "aicycle") {
        if (O.hold && !g_vram_ready) { V.init(O.fill, O.fill_gb); g_vram_ready = true; }
        part("aicycle", s, t_ai_cycle);
    }
    else if (t == "gemm" || t == "gemmfull") {
        if (!G.ready) { g_res.ok = false; g_res.note = "FP16 GEMM test needs matrix cores + 16-bit storage (" + g_res.gemm + ")"; finish(3); }
        if (t == "gemm") part("gemm", s, t_gemm_part); else part("gemmfull", s, t_gemm_full);
    } else if (t == "mat" || t == "matjump" || t == "matfull") {
        if (!M.ready) { g_res.ok = false; g_res.note = "FP16 matrix test not supported by this GPU/driver (" + g_res.mat + ")"; finish(3); }
        if (t == "mat") part("mat", s, t_mat_part); else if (t == "matfull") part("matfull", s, t_mat_full); else part("matjump", s, t_mat_jump);
    } else if (t == "screen") {                 // short, hard, fail-fast – used for the voltage search
        // v1.1: FP16 matrix partial load + load jumps take ~1/3 of the screen. In v3.5.0 the screen (boost / resonance /
        // RT / transient) passed down to -125 mV while the AI soak failed up to -98 mV on the same card.
        struct P { const char* n; double w; void (*fn)(double); bool on; };
        // v1.2: GEMM-from-VRAM partial load (literal copy of the AI check that failed) gets the biggest share
        // v1.3: the AI-soak cycle (full load -> jumps -> partial load at high clock) first and with half of the time
        // v1.4: transcendental unit first (the only native load that matches where AI work failed), then aicycle
        // v1.5: the 768 GEMM (all variants) – the only native load matching where AI work failed – gets 40 %
        // v1.6: graphics pipeline (game crashes) gets 30 %, the compute/AI parts share the rest
        P ps[] = {{"gfxburst", 0.22, t_gfx_burst, X.ready}, {"gfx", 0.08, t_gfx, X.ready}, {"gemmsmall", 0.14, t_gemm_small, true},
                  {"aicycle", 0.12, t_ai_cycle, true}, {"transcycle", 0.08, t_trans_cycle, true}, {"boost", 0.10, t_boost, true},
                  {"resonance", 0.07, t_resonance, true}, {"rt", 0.07, t_rt, R.ready}, {"matjump", 0.06, t_mat_jump, M.ready},
                  {"transient", 0.06, t_transient, true}};
        double wsum = 0;
        for (auto& x : ps) if (x.on) wsum += x.w;
        for (auto& x : ps) if (x.on && (O.keep_going || total_errors() == 0)) part(x.n, s * x.w / wsum, x.fn);
    } else if (t == "suite" || t == "selfcheck") {   // everything, time-sliced – used for hardening
        double slice = t == "selfcheck" ? s / 24.0 : std::max(4.0, s / 48.0);
        double t_end = now_s() + s;
        int k = 0;
        while (now_s() < t_end && (O.keep_going || total_errors() == 0)) {
            double left = std::min(slice, t_end - now_s());
            switch (k++ % 25) {   // aicycle gets 3 of 15 slices (it found nothing alone at idle clocks)
                case 0: part("boost", left, t_boost); break;
                case 1: part("transient", left, t_transient); break;
                case 2: part("resonance", left, t_resonance); break;
                case 3: if (R.ready) part("rt", left, t_rt); else part("alu", left, [](double x) { t_steady(x, 100); }); break;
                case 4: part("vram", left, [](double x) { t_vram(x, true); }); break;
                case 5: part("stutter", left, t_stutter); break;
                case 6: part("alu", left, [](double x) { t_steady(x, 100); }); break;
                case 7: if (M.ready) part("mat", left, t_mat_part); else part("boost", left, t_boost); break;
                case 8: if (M.ready) part("matjump", left, t_mat_jump); else part("transient", left, t_transient); break;
                case 9: if (M.ready) part("matfull", left, t_mat_full); else part("alu", left, [](double x) { t_steady(x, 100); }); break;
                case 10: if (G.ready) part("gemm", left, t_gemm_part); else part("boost", left, t_boost); break;
                case 11: if (G.ready) part("gemmfull", left, t_gemm_full); else part("transient", left, t_transient); break;
                case 12: case 13: case 14: part("aicycle", left, t_ai_cycle); break;
                case 15: case 16: part("transcycle", left, t_trans_cycle); break;
                case 17: part("trans", left, t_trans); break;
                case 18: case 19: case 20: part("gemmsmall", left, t_gemm_small); break;
                case 21: case 22: if (X.ready) part("gfxburst", left, t_gfx_burst); else part("boost", left, t_boost); break;
                case 23: if (X.ready) part("gfx", left, t_gfx); else part("transient", left, t_transient); break;
                case 24: part("desktop", left, t_desktop); break;
            }
        }
    } else fail_init("unknown --test " + t);

    g_res.seconds = now_s() - t0;
    g_res.errors = total_errors();
    g_res.checks = A.checks() + T.checks() + X.checks() + (R.ready ? R.checks() : 0) + M.checks() + G.checks();
    g_res.gops = A.done_ops / std::max(1e-6, g_res.seconds) / 1e9;
    if (g_res.errors) {
        g_res.ok = false;
        char b[256];
        if (X.errors()) std::snprintf(b, sizeof b, "graphics mismatch (same frame rendered twice differs, first word %u)", X.first());
        else if (T.errors()) std::snprintf(b, sizeof b, "transcendental-unit mismatch (exp/log/rcp/sin/tanh, first block %u)", T.first() / 256);
        else if (A.errors()) std::snprintf(b, sizeof b, "compute mismatch (first block %u)", A.first() / 256);
        else if (G.errors()) std::snprintf(b, sizeof b, "FP16 GEMM mismatch (%ux%u, %s, first word %u)", G.fail_n, G.fail_n, G.fail_name ? G.fail_name : "?", G.first());
        else if (M.errors()) std::snprintf(b, sizeof b, "FP16 matrix mismatch (%s, first tile %u)", M.coop ? "WMMA" : "FP16 FMA", M.first());
        else if (R.ready && R.errors()) std::snprintf(b, sizeof b, "ray tracing mismatch (first ray %u)", R.first());
        else if (g_vram_ready && V.errors()) std::snprintf(b, sizeof b, "VRAM bit errors (first word %u, bits 0x%08x)", V.first(), V.xorbits());
        else std::snprintf(b, sizeof b, "PCIe transfer mismatch");
        g_res.first_error = b;
        finish(2);
    }
    finish(0);
}
