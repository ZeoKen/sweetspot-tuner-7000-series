#include <iostream>
#include <string>
#include <vector>
#include <windows.h>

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

std::string EscapeJson(const char* s) {
    if (!s) return "AMD Radeon RDNA 4 GPU";
    std::string out;
    for (; *s; ++s) {
        if (*s == '"' || *s == '\\') out += '\\';
        out += *s;
    }
    return out;
}

int main(int argc, char* argv[]) {
    if (argc < 2) {
        PrintUsage();
        return 1;
    }

    ADLX_RESULT res = g_ADLXHelp.Initialize();
    if (ADLX_FAILED(res)) {
        std::cout << "{\"error\": \"ADLX initialization failed\", \"code\": " << res << "}" << std::endl;
        std::cout.flush();
        TerminateProcess(GetCurrentProcess(), 1);
    }

    int exitCode = 0;
    {
        IADLXSystem* sys = g_ADLXHelp.GetSystemServices();
        IADLXGPUListPtr gpus;
        res = sys->GetGPUs(&gpus);
        if (ADLX_FAILED(res) || gpus == nullptr || gpus->Empty()) {
            std::cout << "{\"error\": \"No AMD GPUs detected by ADLX\"}" << std::endl;
            exitCode = 1;
        } else {
            IADLXGPUPtr gpu;
            for (adlx_uint i = 0; i < gpus->Size(); ++i) {
                IADLXGPUPtr candidate;
                if (ADLX_SUCCEEDED(gpus->At(i, &candidate)) && candidate != nullptr) {
                    ADLX_GPU_TYPE gpuType = GPUTYPE_UNDEFINED;
                    candidate->Type(&gpuType);
                    if (gpuType == GPUTYPE_DISCRETE) {
                        gpu = candidate;
                        break;
                    }
                    if (gpu == nullptr) {
                        gpu = candidate;
                    }
                }
            }

            const char* rawName = nullptr;
            gpu->Name(&rawName);
            std::string gpuName = EscapeJson(rawName);

            IADLXGPUTuningServicesPtr tuningService;
            res = sys->GetGPUTuningServices(&tuningService);
            if (ADLX_FAILED(res) || tuningService == nullptr) {
                std::cout << "{\"error\": \"Failed to get ADLX GPU Tuning Services\", \"code\": " << res << "}" << std::endl;
                exitCode = 1;
            } else {
                std::string cmd = argv[1];

                if (cmd == "--status") {
                    IADLXPerformanceMonitoringServicesPtr perfService;
                    if (ADLX_SUCCEEDED(sys->GetPerformanceMonitoringServices(&perfService)) && perfService != nullptr) {
                        // Warm-up SMU 14 PMFW telemetry registers so clock & power counters are non-zero
                        IADLXGPUMetricsPtr warmupMetrics;
                        perfService->GetCurrentGPUMetrics(gpu, &warmupMetrics);
                        Sleep(90);

                        IADLXGPUMetricsPtr metrics;
                        if (ADLX_SUCCEEDED(perfService->GetCurrentGPUMetrics(gpu, &metrics)) && metrics != nullptr) {
                            adlx_double hotspot = 0.0;
                            adlx_double edgeTemp = 0.0;
                            adlx_double powerW = 0.0;
                            adlx_double tbpW = 0.0;
                            adlx_int vramClock = 0;
                            adlx_int gpuClock = 0;

                            metrics->GPUHotspotTemperature(&hotspot);
                            metrics->GPUTemperature(&edgeTemp);
                            metrics->GPUPower(&powerW);
                            metrics->GPUTotalBoardPower(&tbpW);
                            metrics->GPUVRAMClockSpeed(&vramClock);
                            metrics->GPUClockSpeed(&gpuClock);

                            double finalPower = (tbpW > powerW) ? tbpW : powerW;
                            double finalHotspot = (hotspot > 5.0) ? hotspot : edgeTemp;

                            std::cout << "{\"status\": \"ok\", \"gpu_name\": \"" << gpuName << "\""
                                      << ", \"temp_c\": " << edgeTemp
                                      << ", \"hotspot_c\": " << finalHotspot
                                      << ", \"power_w\": " << finalPower
                                      << ", \"gpu_mhz\": " << gpuClock
                                      << ", \"gfx_mhz\": " << gpuClock
                                      << ", \"vram_mhz\": " << vramClock << "}" << std::endl;
                        } else {
                            std::cout << "{\"error\": \"GetCurrentGPUMetrics failed on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetPerformanceMonitoringServices failed\"}" << std::endl;
                        exitCode = 1;
                    }
                }
                else if (cmd == "--set-uv" && argc == 3) {
                    int uvOffset = std::stoi(argv[2]);
                    IADLXInterfacePtr manualGfxIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &manualGfxIfc)) && manualGfxIfc != nullptr) {
                        IADLXManualGraphicsTuning2Ptr manualGfx(manualGfxIfc);
                        if (manualGfx != nullptr) {
                            ADLX_IntRange voltRange = {0, 0, 0};
                            manualGfx->GetGPUVoltageRange(&voltRange);
                            if (voltRange.minValue != 0 && uvOffset < voltRange.minValue) {
                                std::cout << "{\"error\": \"Voltage offset below driver minimum\", \"min_mv\": " << voltRange.minValue << "}" << std::endl;
                                exitCode = 1;
                            } else {
                                res = manualGfx->SetGPUVoltage(uvOffset);
                                if (ADLX_SUCCEEDED(res)) {
                                    std::cout << "{\"status\": \"ok\", \"applied_uv_mv\": " << uvOffset << "}" << std::endl;
                                } else {
                                    std::cout << "{\"error\": \"SetGPUVoltage rejected by driver\", \"code\": " << res << "}" << std::endl;
                                    exitCode = 1;
                                }
                            }
                        } else {
                            std::cout << "{\"error\": \"IADLXManualGraphicsTuning2 interface not supported on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetManualGFXTuning failed on " << gpuName << "\"}" << std::endl;
                        exitCode = 1;
                    }
                }
                else if (cmd == "--set-vram" && argc == 4) {
                    int vramFreq = std::stoi(argv[2]);
                    bool fastTiming = (std::stoi(argv[3]) == 1);

                    IADLXInterfacePtr manualVramIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualVRAMTuning(gpu, &manualVramIfc)) && manualVramIfc != nullptr) {
                        IADLXManualVRAMTuning2Ptr manualVram(manualVramIfc);
                        if (manualVram != nullptr) {
                            ADLX_IntRange freqRange = {0, 0, 0};
                            manualVram->GetMaxVRAMFrequencyRange(&freqRange);
                            if (freqRange.maxValue > 0 && vramFreq > freqRange.maxValue) {
                                std::cout << "{\"error\": \"VRAM clock exceeds driver maximum\", \"max_mhz\": " << freqRange.maxValue << "}" << std::endl;
                                exitCode = 1;
                            } else {
                                ADLX_MEMORYTIMING_DESCRIPTION desc = fastTiming ? MEMORYTIMING_FAST_TIMING : MEMORYTIMING_DEFAULT;
                                manualVram->SetMemoryTimingDescription(desc);
                                res = manualVram->SetMaxVRAMFrequency(vramFreq);
                                if (ADLX_SUCCEEDED(res)) {
                                    std::cout << "{\"status\": \"ok\", \"vram_mhz\": " << vramFreq << ", \"fast_timing\": " << fastTiming << "}" << std::endl;
                                } else {
                                    std::cout << "{\"error\": \"SetMaxVRAMFrequency rejected by driver\", \"code\": " << res << "}" << std::endl;
                                    exitCode = 1;
                                }
                            }
                        } else {
                            std::cout << "{\"error\": \"IADLXManualVRAMTuning2 interface not supported on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetManualVRAMTuning failed on " << gpuName << "\"}" << std::endl;
                        exitCode = 1;
                    }
                }
                else if (cmd == "--reset") {
                    res = tuningService->ResetToFactory(gpu);
                    if (ADLX_SUCCEEDED(res)) {
                        std::cout << "{\"status\": \"ok\", \"action\": \"reset_to_factory\", \"gpu_name\": \"" << gpuName << "\"}" << std::endl;
                    } else {
                        std::cout << "{\"error\": \"ResetToFactory failed\", \"code\": " << res << "}" << std::endl;
                        exitCode = 1;
                    }
                }
                else {
                    PrintUsage();
                    exitCode = 1;
                }
            }
        }
    }

    std::cout.flush();
    std::cerr.flush();
    TerminateProcess(GetCurrentProcess(), exitCode);
    return exitCode;
}