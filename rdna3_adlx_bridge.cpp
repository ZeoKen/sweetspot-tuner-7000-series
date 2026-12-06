// rdna3_adlx_bridge – ADLX command-line bridge of the RDNA 3 / RX 7000 Sweet-Spot Tuner (MIT License).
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
              << "  rdna3_adlx_bridge.exe --list-gpus\n"
              << "  rdna3_adlx_bridge.exe [--gpu <unique_id|bus:N|idx:N>] --status\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --set-uv <offset_mv>   (RDNA 3: offset from stock max voltage)\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --set-vram <freq_mhz> <fast_timing_0_or_1>\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --set-power <limit_percent>\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --get-fan\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --set-fan <zero_rpm_0_or_1> <temp:speed,temp:speed,...>\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --get-limits\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --get-applied\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --monitor <seconds> [interval_ms]\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --get-clock\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --set-clock <max_frequency_value>\n"
              << "  rdna3_adlx_bridge.exe [--gpu <id>] --reset\n";
}

static const char* GpuTypeName(ADLX_GPU_TYPE t) {
    if (t == GPUTYPE_DISCRETE) return "discrete";
    if (t == GPUTYPE_INTEGRATED) return "integrated";
    return "undefined";
}

static int PciBusFromUniqueId(adlx_int uid) {
    return (uid > 0) ? ((uid >> 8) & 0xFF) : -1;
}

std::string EscapeJson(const char* s) {
    if (!s) return "AMD Radeon RDNA 3 GPU";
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

    std::string gpuSpec;
    int argBase = 1;
    if (argc >= 3 && std::string(argv[1]) == "--gpu") {
        gpuSpec = argv[2];
        argBase = 3;
    }
    if (argBase >= argc) {
        PrintUsage();
        return 1;
    }
    int cmdArgc = argc - argBase;
    char** cmdArgv = argv + argBase;
    std::string cmd = cmdArgv[0];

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
        } else if (cmd == "--list-gpus") {
            std::cout << "{\"status\": \"ok\", \"gpus\": [";
            bool first = true;
            for (adlx_uint i = 0; i < gpus->Size(); ++i) {
                IADLXGPUPtr candidate;
                if (ADLX_SUCCEEDED(gpus->At(i, &candidate)) && candidate != nullptr) {
                    const char* rawName = nullptr;
                    const char* rawDevId = nullptr;
                    const char* rawPnp = nullptr;
                    ADLX_GPU_TYPE gpuType = GPUTYPE_UNDEFINED;
                    adlx_int uid = -1;
                    adlx_uint vramMb = 0;
                    candidate->Name(&rawName);
                    candidate->Type(&gpuType);
                    candidate->UniqueId(&uid);
                    candidate->TotalVRAM(&vramMb);
                    candidate->DeviceId(&rawDevId);
                    candidate->PNPString(&rawPnp);
                    if (!first) std::cout << ", ";
                    first = false;
                    std::cout << "{\"index\": " << i
                              << ", \"unique_id\": " << uid
                              << ", \"pci_bus\": " << PciBusFromUniqueId(uid)
                              << ", \"name\": \"" << EscapeJson(rawName) << "\""
                              << ", \"type\": \"" << GpuTypeName(gpuType) << "\""
                              << ", \"vram_mb\": " << vramMb
                              << ", \"device_id\": \"" << EscapeJson(rawDevId ? rawDevId : "") << "\""
                              << ", \"pnp\": \"" << EscapeJson(rawPnp ? rawPnp : "") << "\"}";
                }
            }
            std::cout << "]}" << std::endl;
        } else {
            IADLXGPUPtr gpu;
            if (!gpuSpec.empty()) {
                bool wantBus = gpuSpec.rfind("bus:", 0) == 0;
                bool wantUid = gpuSpec.rfind("uid:", 0) == 0;
                bool wantIdx = gpuSpec.rfind("idx:", 0) == 0;
                int targetVal = -1;
                try {
                    targetVal = std::stoi(wantBus || wantUid || wantIdx ? gpuSpec.substr(4) : gpuSpec);
                } catch (...) {
                    targetVal = -999999;
                }
                if (wantIdx) {
                    if (targetVal >= 0 && (adlx_uint)targetVal < gpus->Size()) {
                        gpus->At((adlx_uint)targetVal, &gpu);
                    }
                } else {
                    for (adlx_uint i = 0; i < gpus->Size(); ++i) {
                        IADLXGPUPtr candidate;
                        if (ADLX_SUCCEEDED(gpus->At(i, &candidate)) && candidate != nullptr) {
                            adlx_int uid = -1;
                            candidate->UniqueId(&uid);
                            if (wantBus) {
                                if (PciBusFromUniqueId(uid) == targetVal) { gpu = candidate; break; }
                            } else if (uid == targetVal) {
                                gpu = candidate;
                                break;
                            }
                        }
                    }
                    if (gpu == nullptr && !wantBus && !wantUid && targetVal >= 0 && (adlx_uint)targetVal < gpus->Size()) {
                        gpus->At((adlx_uint)targetVal, &gpu);
                    }
                }
                if (gpu == nullptr) {
                    std::cout << "{\"error\": \"Requested GPU not found (" << EscapeJson(gpuSpec.c_str()) << ")\"}" << std::endl;
                    exitCode = 1;
                }
            } else {
                adlx_uint bestVram = 0;
                for (adlx_uint i = 0; i < gpus->Size(); ++i) {
                    IADLXGPUPtr candidate;
                    if (ADLX_SUCCEEDED(gpus->At(i, &candidate)) && candidate != nullptr) {
                        ADLX_GPU_TYPE gpuType = GPUTYPE_UNDEFINED;
                        adlx_uint vramMb = 0;
                        candidate->Type(&gpuType);
                        candidate->TotalVRAM(&vramMb);
                        if (gpuType == GPUTYPE_DISCRETE) {
                            if (gpu == nullptr || vramMb > bestVram) {
                                gpu = candidate;
                                bestVram = vramMb;
                            }
                        } else if (gpu == nullptr) {
                            gpu = candidate;
                        }
                    }
                }
            }

            if (gpu != nullptr) {
            const char* rawName = nullptr;
            gpu->Name(&rawName);
            std::string gpuName = EscapeJson(rawName);
            adlx_int gpuUid = -1;
            gpu->UniqueId(&gpuUid);
            int gpuBus = PciBusFromUniqueId(gpuUid);

            IADLXGPUTuningServicesPtr tuningService;
            res = sys->GetGPUTuningServices(&tuningService);
            if (ADLX_FAILED(res) || tuningService == nullptr) {
                std::cout << "{\"error\": \"Failed to get ADLX GPU Tuning Services\", \"code\": " << res << "}" << std::endl;
                exitCode = 1;
            } else {
                if (cmd == "--monitor" && cmdArgc >= 2) {
                    // --monitor <seconds> [interval_ms]: one JSON line per sample (clock, voltage, power, temps) –
                    // used to compare how the GPU runs under HIP/ROCm vs. Vulkan (diag_ki_takt.py)
                    double secs = atof(cmdArgv[1]); int iv = cmdArgc >= 3 ? atoi(cmdArgv[2]) : 100;
                    if (iv < 20) iv = 20;
                    IADLXPerformanceMonitoringServicesPtr ps;
                    if (ADLX_SUCCEEDED(sys->GetPerformanceMonitoringServices(&ps)) && ps != nullptr) {
                        ULONGLONG t0 = GetTickCount64();
                        while ((GetTickCount64() - t0) < (ULONGLONG)(secs * 1000)) {
                            IADLXGPUMetricsPtr m;
                            if (ADLX_SUCCEEDED(ps->GetCurrentGPUMetrics(gpu, &m)) && m != nullptr) {
                                adlx_int clk = 0, mv = 0, vclk = 0; adlx_double pw = 0, tbp = 0, hs = 0;
                                m->GPUClockSpeed(&clk); m->GPUVoltage(&mv); m->GPUVRAMClockSpeed(&vclk);
                                m->GPUPower(&pw); m->GPUTotalBoardPower(&tbp); m->GPUHotspotTemperature(&hs);
                                std::cout << "{\"t\": " << (GetTickCount64() - t0) << ", \"mhz\": " << clk << ", \"mv\": " << mv
                                          << ", \"vram_mhz\": " << vclk << ", \"w\": " << (tbp > pw ? tbp : pw) << ", \"hotspot\": " << hs << "}" << std::endl;
                            }
                            Sleep(iv);
                        }
                    }
                }
                else if (cmd == "--status") {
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
                                      << ", \"unique_id\": " << gpuUid
                                      << ", \"pci_bus\": " << gpuBus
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
                else if (cmd == "--set-uv" && cmdArgc == 2) {
                    int uvOffset = std::stoi(cmdArgv[1]);
                    IADLXInterfacePtr manualGfxIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &manualGfxIfc)) && manualGfxIfc != nullptr) {
                        IADLXManualGraphicsTuning2Ptr manualGfx(manualGfxIfc);
                        if (manualGfx != nullptr) {
                            ADLX_IntRange voltRange = {0, 0, 0};
                            manualGfx->GetGPUVoltageRange(&voltRange);
                            if (voltRange.minValue <= 0) {
                                std::cout << "{\"error\": \"Not an RDNA 3 card (driver reports offset voltage)\"}" << std::endl;
                                exitCode = 1;
                            } else {
                                // RDNA 3: absolute max voltage. Stock = driver default (ADLX 2_1) – the range maximum
                                // is only a fallback (on some cards the default sits below the maximum).
                                int stockMv = voltRange.maxValue;
                                IADLXManualGraphicsTuning2_1Ptr gfx21v(manualGfxIfc);
                                adlx_int defMv = 0;
                                if (gfx21v != nullptr && ADLX_SUCCEEDED(gfx21v->GetGPUVoltageDefault(&defMv)) && defMv >= voltRange.minValue && defMv <= voltRange.maxValue) stockMv = defMv;
                                int targetMv = stockMv + uvOffset;
                                if (targetMv < voltRange.minValue) {
                                    std::cout << "{\"error\": \"Target voltage below driver minimum\", \"min_mv\": " << voltRange.minValue << ", \"stock_mv\": " << stockMv << "}" << std::endl;
                                    exitCode = 1;
                                } else {
                                    res = manualGfx->SetGPUVoltage(targetMv);
                                    if (ADLX_SUCCEEDED(res)) {
                                        adlx_int rb = 0;
                                        manualGfx->GetGPUVoltage(&rb);
                                        std::cout << "{\"status\": \"ok\", \"applied_uv_mv\": " << uvOffset << ", \"applied_abs_mv\": " << targetMv << ", \"stock_mv\": " << stockMv << ", \"readback_mv\": " << rb << "}" << std::endl;
                                    } else {
                                        std::cout << "{\"error\": \"SetGPUVoltage rejected by driver\", \"code\": " << res << "}" << std::endl;
                                        exitCode = 1;
                                    }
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
                else if (cmd == "--set-vram" && cmdArgc == 3) {
                    int vramFreq = std::stoi(cmdArgv[1]);
                    bool fastTiming = (std::stoi(cmdArgv[2]) == 1);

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
                                res = manualVram->SetMemoryTimingDescription(desc);
                                if (ADLX_FAILED(res)) {
                                    std::cout << "{\"error\": \"SetMemoryTimingDescription rejected by driver\", \"code\": " << res << "}" << std::endl;
                                    exitCode = 1;
                                } else {
                                    res = manualVram->SetMaxVRAMFrequency(vramFreq);
                                    if (ADLX_SUCCEEDED(res)) {
                                        std::cout << "{\"status\": \"ok\", \"vram_mhz\": " << vramFreq << ", \"fast_timing\": " << fastTiming << "}" << std::endl;
                                    } else {
                                        std::cout << "{\"error\": \"SetMaxVRAMFrequency rejected by driver\", \"code\": " << res << "}" << std::endl;
                                        exitCode = 1;
                                    }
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
                else if (cmd == "--set-power" && cmdArgc == 2) {
                    int powerPct = std::stoi(cmdArgv[1]);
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
                else if (cmd == "--get-fan" || (cmd == "--set-fan" && cmdArgc == 3)) {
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
                                std::string spec = cmdArgv[2];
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
                                        if (zeroSupported) manualFan->SetZeroRPMState(std::stoi(cmdArgv[1]) == 1);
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
                else if (cmd == "--get-limits") {
                    // Driver ranges + factory defaults, used by the tuner to (a) detect absolute-voltage RDNA 3 cards
                    // (volt min > 0), (b) take the real stock VRAM clock (idle telemetry reads ~100 MHz) and (c) never
                    // search above the driver's VRAM maximum.
                    std::cout << "{\"status\": \"ok\"";
                    IADLXInterfacePtr gIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &gIfc)) && gIfc != nullptr) {
                        IADLXManualGraphicsTuning2Ptr g2(gIfc);
                        if (g2 != nullptr) {
                            ADLX_IntRange vr = {0, 0, 0}; adlx_int vc = 0, vd = 0;
                            g2->GetGPUVoltageRange(&vr); g2->GetGPUVoltage(&vc);
                            IADLXManualGraphicsTuning2_1Ptr g21(gIfc);
                            bool hv = g21 != nullptr && ADLX_SUCCEEDED(g21->GetGPUVoltageDefault(&vd));
                            std::cout << ", \"volt_min\": " << vr.minValue << ", \"volt_max\": " << vr.maxValue << ", \"volt_cur\": " << vc
                                      << ", \"volt_default\": " << (hv ? vd : vc);
                        }
                    }
                    IADLXInterfacePtr mIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualVRAMTuning(gpu, &mIfc)) && mIfc != nullptr) {
                        IADLXManualVRAMTuning2Ptr m2(mIfc);
                        if (m2 != nullptr) {
                            ADLX_IntRange mr = {0, 0, 0}; adlx_int mc = 0, md = 0;
                            m2->GetMaxVRAMFrequencyRange(&mr); m2->GetMaxVRAMFrequency(&mc);
                            IADLXManualVRAMTuning2_1Ptr m21(mIfc);
                            bool hm = m21 != nullptr && ADLX_SUCCEEDED(m21->GetMaxVRAMFrequencyDefault(&md));
                            std::cout << ", \"vram_min\": " << mr.minValue << ", \"vram_max\": " << mr.maxValue << ", \"vram_cur\": " << mc
                                      << ", \"vram_default\": " << (hm ? md : 0);
                        }
                    }
                    IADLXInterfacePtr pIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualPowerTuning(gpu, &pIfc)) && pIfc != nullptr) {
                        IADLXManualPowerTuningPtr p(pIfc);
                        if (p != nullptr) {
                            ADLX_IntRange pr = {0, 0, 0}; adlx_int pc = 0;
                            if (ADLX_SUCCEEDED(p->GetPowerLimitRange(&pr)) && (pr.minValue != 0 || pr.maxValue != 0)) {
                                p->GetPowerLimit(&pc);
                                std::cout << ", \"power_min\": " << pr.minValue << ", \"power_max\": " << pr.maxValue
                                          << ", \"power_cur\": " << pc;
                            }
                        }
                    }
                    std::cout << "}" << std::endl;
                }
                else if (cmd == "--get-applied") {
                    // One-process readback of everything the logon script applies, so it can verify the driver state.
                    // A missing interface only omits its key.
                    std::cout << "{\"status\": \"ok\"";
                    IADLXInterfacePtr aGfxIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &aGfxIfc)) && aGfxIfc != nullptr) {
                        IADLXManualGraphicsTuning2Ptr aGfx(aGfxIfc);
                        if (aGfx != nullptr) {
                            adlx_int av = 0, af = 0;
                            if (ADLX_SUCCEEDED(aGfx->GetGPUVoltage(&av))) std::cout << ", \"volt_mv\": " << av;
                            if (ADLX_SUCCEEDED(aGfx->GetGPUMaxFrequency(&af))) std::cout << ", \"max_freq\": " << af;
                        }
                    }
                    IADLXInterfacePtr aVramIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualVRAMTuning(gpu, &aVramIfc)) && aVramIfc != nullptr) {
                        IADLXManualVRAMTuning2Ptr aVram(aVramIfc);
                        if (aVram != nullptr) {
                            adlx_int am = 0;
                            ADLX_MEMORYTIMING_DESCRIPTION ad = MEMORYTIMING_DEFAULT;
                            if (ADLX_SUCCEEDED(aVram->GetMaxVRAMFrequency(&am))) std::cout << ", \"vram_mhz\": " << am;
                            if (ADLX_SUCCEEDED(aVram->GetMemoryTimingDescription(&ad))) std::cout << ", \"fast_timing\": " << (ad == MEMORYTIMING_FAST_TIMING ? 1 : 0);
                        }
                    }
                    IADLXInterfacePtr aPowIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualPowerTuning(gpu, &aPowIfc)) && aPowIfc != nullptr) {
                        IADLXManualPowerTuningPtr aPow(aPowIfc);
                        if (aPow != nullptr) {
                            adlx_int ap = 0;
                            if (ADLX_SUCCEEDED(aPow->GetPowerLimit(&ap))) std::cout << ", \"power_pct\": " << ap;
                        }
                    }
                    std::cout << "}" << std::endl;
                }
                else if (cmd == "--get-clock" || (cmd == "--set-clock" && cmdArgc == 2)) {
                    // Boost-clock cap (Adrenalin "Max Frequency"). RDNA 3 exposes it as an absolute MHz value; the
                    // range lets the tuner verify that (a negative minimum would mean an offset-style (non-RDNA 3) card).
                    IADLXInterfacePtr manualGfxIfc;
                    if (ADLX_SUCCEEDED(tuningService->GetManualGFXTuning(gpu, &manualGfxIfc)) && manualGfxIfc != nullptr) {
                        IADLXManualGraphicsTuning2Ptr manualGfx(manualGfxIfc);
                        if (manualGfx != nullptr) {
                            ADLX_IntRange r = {0, 0, 0};
                            adlx_int cur = 0, def = 0;
                            res = manualGfx->GetGPUMaxFrequencyRange(&r);
                            manualGfx->GetGPUMaxFrequency(&cur);
                            IADLXManualGraphicsTuning2_1Ptr gfx21(manualGfxIfc);
                            bool hasDef = (gfx21 != nullptr) && ADLX_SUCCEEDED(gfx21->GetGPUMaxFrequencyDefault(&def));
                            if (!ADLX_SUCCEEDED(res)) {
                                std::cout << "{\"error\": \"Max frequency not supported\", \"code\": " << res << "}" << std::endl;
                                exitCode = 1;
                            } else if (cmd == "--get-clock") {
                                std::cout << "{\"status\": \"ok\", \"min\": " << r.minValue << ", \"max\": " << r.maxValue
                                          << ", \"step\": " << r.step << ", \"current\": " << cur
                                          << ", \"default\": " << (hasDef ? def : cur) << ", \"has_default\": " << (hasDef ? "true" : "false") << "}" << std::endl;
                            } else {
                                int v = std::stoi(cmdArgv[1]);
                                if (v < r.minValue || v > r.maxValue) {
                                    std::cout << "{\"error\": \"Max frequency outside driver range\", \"min\": " << r.minValue << ", \"max\": " << r.maxValue << "}" << std::endl;
                                    exitCode = 1;
                                } else {
                                    res = manualGfx->SetGPUMaxFrequency(v);
                                    if (ADLX_SUCCEEDED(res)) std::cout << "{\"status\": \"ok\", \"applied_max_freq\": " << v << "}" << std::endl;
                                    else { std::cout << "{\"error\": \"SetGPUMaxFrequency rejected by driver\", \"code\": " << res << "}" << std::endl; exitCode = 1; }
                                }
                            }
                        } else {
                            std::cout << "{\"error\": \"IADLXManualGraphicsTuning2 interface not supported on " << gpuName << "\"}" << std::endl;
                            exitCode = 1;
                        }
                    } else {
                        std::cout << "{\"error\": \"GetManualGFXTuning failed\"}" << std::endl;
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
    }

    std::cout.flush();
    std::cerr.flush();
    TerminateProcess(GetCurrentProcess(), exitCode);
    return exitCode;
}