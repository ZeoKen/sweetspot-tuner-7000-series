#include <iostream>
#include <string>
#include <vector>
#include <utility>
#include <windows.h>

#include "SDK/ADLXHelper/Windows/Cpp/ADLXHelper.h"
#include "SDK/Include/IGPUTuning.h"
#include "SDK/Include/IGPUManualGFXTuning.h"
#include "SDK/Include/IGPUManualVRAMTuning.h"
#include "SDK/Include/IGPUManualPowerTuning.h"
#include "SDK/Include/IGPUManualFanTuning.h"
#include "SDK/Include/IPerformanceMonitoring.h"

using namespace adlx;

ADLXHelper g_ADLXHelp;

void PrintUsage() {
    std::cout << "Usage:\n"
              << "  rdna4_adlx_bridge.exe --status\n"
              << "  rdna4_adlx_bridge.exe --set-uv <offset_mv>\n"
              << "  rdna4_adlx_bridge.exe --set-vram <freq_mhz> <fast_timing_0_or_1>\n"
              << "  rdna4_adlx_bridge.exe --set-power <limit_percent>\n"
              << "  rdna4_adlx_bridge.exe --get-fan\n"
              << "  rdna4_adlx_bridge.exe --set-fan <zero_rpm_0_or_1> <temp:speed,temp:speed,...>\n"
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
                            adlx_int fanRpm = 0;

                            metrics->GPUHotspotTemperature(&hotspot);
                            metrics->GPUTemperature(&edgeTemp);
                            metrics->GPUPower(&powerW);
                            metrics->GPUTotalBoardPower(&tbpW);
                            metrics->GPUVRAMClockSpeed(&vramClock);
                            metrics->GPUClockSpeed(&gpuClock);
                            metrics->GPUFanSpeed(&fanRpm);

                            double finalPower = (tbpW > powerW) ? tbpW : powerW;
                            double finalHotspot = (hotspot > 5.0) ? hotspot : edgeTemp;

                            std::cout << "{\"status\": \"ok\", \"gpu_name\": \"" << gpuName << "\""
                                      << ", \"temp_c\": " << edgeTemp
                                      << ", \"hotspot_c\": " << finalHotspot
                                      << ", \"power_w\": " << finalPower
                                      << ", \"gpu_mhz\": " << gpuClock
                                      << ", \"gfx_mhz\": " << gpuClock
                                      << ", \"vram_mhz\": " << vramClock
                                      << ", \"fan_rpm\": " << fanRpm << "}" << std::endl;
                        } else {
                            std::cout << "{\"error\": \"GetCurrentGPUMetrics failed on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetPerformanceMonitoringServices failed\"}" << std::endl;
                        exitCode = 1;
                    }
                }
                else if (cmd == "--set-uv" && (argc == 3 || (argc == 4 && std::string(argv[3]) == "--legacy-abs"))) {
                    int uvOffset = std::stoi(argv[2]);
                    bool legacyAbs = (argc == 4 && std::string(argv[3]) == "--legacy-abs");
                    IADLXInterfacePtr manualGfxIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &manualGfxIfc)) && manualGfxIfc != nullptr) {
                        IADLXManualGraphicsTuning2Ptr manualGfx(manualGfxIfc);
                        if (manualGfx != nullptr) {
                            ADLX_IntRange voltRange = {0, 0, 0};
                            manualGfx->GetGPUVoltageRange(&voltRange);
                            if (legacyAbs && voltRange.minValue > 0) {
                                int stockMv = voltRange.maxValue;
                                int targetMv = stockMv + uvOffset;
                                if (targetMv < voltRange.minValue) {
                                    std::cout << "{\"error\": \"Target voltage below driver minimum\", \"min_mv\": " << voltRange.minValue << ", \"stock_mv\": " << stockMv << "}" << std::endl;
                                    exitCode = 1;
                                } else {
                                    res = manualGfx->SetGPUVoltage(targetMv);
                                    if (ADLX_SUCCEEDED(res)) {
                                        std::cout << "{\"status\": \"ok\", \"applied_uv_mv\": " << uvOffset << ", \"applied_abs_mv\": " << targetMv << ", \"stock_mv\": " << stockMv << "}" << std::endl;
                                    } else {
                                        std::cout << "{\"error\": \"SetGPUVoltage rejected by driver\", \"code\": " << res << "}" << std::endl;
                                        exitCode = 1;
                                    }
                                }
                            } else if (voltRange.minValue != 0 && uvOffset < voltRange.minValue) {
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
                else if (cmd == "--set-power" && argc == 3) {
                    int powerPct = std::stoi(argv[2]);
                    IADLXInterfacePtr manualPowerIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualPowerTuning(gpu, &manualPowerIfc)) && manualPowerIfc != nullptr) {
                        IADLXManualPowerTuningPtr manualPower(manualPowerIfc);
                        if (manualPower != nullptr) {
                            ADLX_IntRange plRange = {0, 0, 0};
                            manualPower->GetPowerLimitRange(&plRange);
                            if ((plRange.minValue != 0 || plRange.maxValue != 0) && (powerPct < plRange.minValue || powerPct > plRange.maxValue)) {
                                std::cout << "{\"error\": \"Power limit outside driver range\", \"min_pct\": " << plRange.minValue
                                          << ", \"max_pct\": " << plRange.maxValue << "}" << std::endl;
                                exitCode = 1;
                            } else {
                                res = manualPower->SetPowerLimit(powerPct);
                                if (ADLX_SUCCEEDED(res)) {
                                    std::cout << "{\"status\": \"ok\", \"power_limit_pct\": " << powerPct << "}" << std::endl;
                                } else {
                                    std::cout << "{\"error\": \"SetPowerLimit rejected by driver\", \"code\": " << res << "}" << std::endl;
                                    exitCode = 1;
                                }
                            }
                        } else {
                            std::cout << "{\"error\": \"IADLXManualPowerTuning interface not supported on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetManualPowerTuning failed on " << gpuName << "\"}" << std::endl;
                        exitCode = 1;
                    }
                }
                else if (cmd == "--get-fan" || (cmd == "--set-fan" && argc == 4)) {
                    IADLXInterfacePtr manualFanIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualFanTuning(gpu, &manualFanIfc)) && manualFanIfc != nullptr) {
                        IADLXManualFanTuningPtr manualFan(manualFanIfc);
                        IADLXManualFanTuningStateListPtr states;
                        if (manualFan != nullptr && ADLX_SUCCEEDED(manualFan->GetFanTuningStates(&states)) && states != nullptr) {
                            adlx_bool zeroSupported = false;
                            adlx_bool zeroOn = false;
                            manualFan->IsSupportedZeroRPM(&zeroSupported);
                            if (zeroSupported) manualFan->GetZeroRPMState(&zeroOn);
                            if (cmd == "--get-fan") {
                                std::cout << "{\"status\": \"ok\", \"zero_rpm\": " << (zeroOn ? 1 : 0) << ", \"curve\": [";
                                for (adlx_uint i = states->Begin(); i != states->End(); ++i) {
                                    IADLXManualFanTuningStatePtr st;
                                    adlx_int t = 0, sp = 0;
                                    if (ADLX_SUCCEEDED(states->At(i, &st)) && st != nullptr) {
                                        st->GetTemperature(&t);
                                        st->GetFanSpeed(&sp);
                                    }
                                    if (i != states->Begin()) std::cout << ", ";
                                    std::cout << "[" << t << ", " << sp << "]";
                                }
                                std::cout << "]}" << std::endl;
                            } else {
                                // Parse "temp:speed,temp:speed,..." and write it into the driver's fan states in order.
                                std::vector<std::pair<int, int>> pts;
                                std::string spec = argv[3];
                                size_t pos = 0;
                                while (pos < spec.size()) {
                                    size_t comma = spec.find(',', pos);
                                    std::string item = spec.substr(pos, comma == std::string::npos ? std::string::npos : comma - pos);
                                    size_t colon = item.find(':');
                                    if (colon != std::string::npos) {
                                        pts.push_back(std::make_pair(std::stoi(item.substr(0, colon)), std::stoi(item.substr(colon + 1))));
                                    }
                                    if (comma == std::string::npos) break;
                                    pos = comma + 1;
                                }
                                adlx_uint count = states->Size();
                                if (pts.size() != count) {
                                    std::cout << "{\"error\": \"Fan curve needs exactly " << count << " points\"}" << std::endl;
                                    exitCode = 1;
                                } else {
                                    for (adlx_uint i = 0; i < count; ++i) {
                                        IADLXManualFanTuningStatePtr st;
                                        if (ADLX_SUCCEEDED(states->At(states->Begin() + i, &st)) && st != nullptr) {
                                            st->SetTemperature(pts[i].first);
                                            st->SetFanSpeed(pts[i].second);
                                        }
                                    }
                                    adlx_int errorIndex = -1;
                                    res = manualFan->IsValidFanTuningStates(states, &errorIndex);
                                    if (ADLX_SUCCEEDED(res)) res = manualFan->SetFanTuningStates(states);
                                    if (ADLX_SUCCEEDED(res)) {
                                        if (zeroSupported) manualFan->SetZeroRPMState(std::stoi(argv[2]) == 1);
                                        std::cout << "{\"status\": \"ok\", \"fan_points\": " << count << "}" << std::endl;
                                    } else {
                                        std::cout << "{\"error\": \"Fan curve rejected by driver\", \"code\": " << res
                                                  << ", \"bad_point\": " << errorIndex << "}" << std::endl;
                                        exitCode = 1;
                                    }
                                }
                            }
                        } else {
                            std::cout << "{\"error\": \"Manual fan tuning not available on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetManualFanTuning failed on " << gpuName << "\"}" << std::endl;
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