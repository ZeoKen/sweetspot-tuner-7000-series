#include <iostream>
#include <string>
#include <vector>
#include <windows.h>

// AMD ADLX SDK Headers (erfordert offizielles AMD ADLX SDK im Include-Pfad)
#include "SDK/ADLXHelper/Windows/Cpp/ADLXHelper.h"
#include "SDK/Include/IGPUTuning.h"
#include "SDK/Include/IGPUManualGFXTuning.h"
#include "SDK/Include/IGPUManualVRAMTuning.h"
#include "SDK/Include/IPerformanceMonitoring.h"

using namespace adlx;

ADLXHelper g_ADLXHelp;

void PrintUsage() {
    std::cout << "Usage:\n"
              << "  rdna4_adlx_bridge.exe --status\n"
              << "  rdna4_adlx_bridge.exe --set-uv <offset_mv>\n"
              << "  rdna4_adlx_bridge.exe --set-vram <freq_mhz> <fast_timing_0_or_1>\n"
              << "  rdna4_adlx_bridge.exe --reset\n";
}

int main(int argc, char* argv[]) {
    if (argc < 2) {
        PrintUsage();
        return 1;
    }

    ADLX_RESULT res = g_ADLXHelp.Initialize();
    if (ADLX_FAILED(res)) {
        std::cerr << "{\"error\": \"ADLX initialization failed\", \"code\": " << res << "}" << std::endl;
        return 1;
    }

    IADLXSystem* sys = g_ADLXHelp.GetSystemServices();
    IADLXGPUListPtr gpus;
    res = sys->GetGPUs(&gpus);
    if (ADLX_FAILED(res) || gpus->Empty()) {
        std::cerr << "{\"error\": \"No AMD GPUs detected\"}" << std::endl;
        g_ADLXHelp.Terminate();
        return 1;
    }

    IADLXGPUPtr gpu;
    gpus->At(0, &gpu); // Primäre GPU auswählen

    IADLXGPUTuningServicesPtr tuningService;
    res = sys->GetGPUTuningServices(&tuningService);
    if (ADLX_FAILED(res)) {
        std::cerr << "{\"error\": \"Failed to get GPU Tuning Services\"}" << std::endl;
        g_ADLXHelp.Terminate();
        return 1;
    }

    std::string cmd = argv[1];

    if (cmd == "--status") {
        IADLXPerformanceMonitoringServicesPtr perfService;
        if (ADLX_SUCCEEDED(sys->GetPerformanceMonitoringServices(&perfService))) {
            IADLXGPUMetricsPtr metrics;
            if (ADLX_SUCCEEDED(perfService->GetCurrentGPUMetrics(gpu, &metrics))) {
                adlx_double hotspot = 0;
                adlx_int vramClock = 0;
                adlx_int gpuClock = 0;
                metrics->GPUHotspotTemperature(&hotspot);
                metrics->GPUVRAMClockSpeed(&vramClock);
                metrics->GPUClockSpeed(&gpuClock);

                std::cout << "{\"status\": \"ok\", \"hotspot_c\": " << hotspot
                          << ", \"gpu_mhz\": " << gpuClock
                          << ", \"vram_mhz\": " << vramClock << "}" << std::endl;
            }
        }
    }
    else if (cmd == "--set-uv" && argc == 3) {
        int uvOffset = std::stoi(argv[2]); // z.B. -30 für -30mV
        IADLXInterfacePtr manualGfxIfc;
        if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &manualGfxIfc))) {
            IADLXManualGraphicsTuning2Ptr manualGfx(manualGfxIfc);
            if (manualGfx != nullptr) {
                res = manualGfx->SetGPUVoltage(uvOffset);
                if (ADLX_SUCCEEDED(res)) {
                    std::cout << "{\"status\": \"ok\", \"applied_uv_mv\": " << uvOffset << "}" << std::endl;
                } else {
                    std::cerr << "{\"error\": \"Failed to apply voltage offset\", \"code\": " << res << "}" << std::endl;
                }
            }
        }
    }
    else if (cmd == "--set-vram" && argc == 4) {
        int vramFreq = std::stoi(argv[2]);
        bool fastTiming = (std::stoi(argv[3]) == 1);

        IADLXInterfacePtr manualVramIfc;
        if (ADLX_SUCCEEDED(tuningService->GetManualVRAMTuning(gpu, &manualVramIfc))) {
            IADLXManualVRAMTuning2Ptr manualVram(manualVramIfc);
            if (manualVram != nullptr) {
                ADLX_MEMORYTIMING_DESCRIPTION desc = fastTiming ? MEMORYTIMING_FAST_TIMING : MEMORYTIMING_DEFAULT;
                manualVram->SetMemoryTimingDescription(desc);
                res = manualVram->SetMaxVRAMFrequency(vramFreq);
                if (ADLX_SUCCEEDED(res)) {
                    std::cout << "{\"status\": \"ok\", \"vram_mhz\": " << vramFreq << ", \"fast_timing\": " << fastTiming << "}" << std::endl;
                } else {
                    std::cerr << "{\"error\": \"Failed to apply VRAM settings\", \"code\": " << res << "}" << std::endl;
                }
            }
        }
    }
    else if (cmd == "--reset") {
        tuningService->ResetToFactory(gpu);
        std::cout << "{\"status\": \"ok\", \"action\": \"reset_to_factory\"}" << std::endl;
    }
    else {
        PrintUsage();
    }

    g_ADLXHelp.Terminate();
    return 0;
}