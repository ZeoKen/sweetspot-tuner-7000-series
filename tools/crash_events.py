#!/usr/bin/env python3
"""Decode the Windows crash / hang events of the last hours (Windows, no admin needed).

Use this after every unexpected reboot, black screen or driver reset during GPU work BEFORE naming a cause.
Never classify a WHEA event by its text ("Processor Core", "Cache Hierarchy Error"): a GPU that stops answering makes a
CPU core time out, and Windows reports that as a processor machine check. The MCA bank / status decide, with the same
rule the tuner uses (RDNA3AutoTuner._CPU_WDT in autotuner.py):
  WHEA fatal, MCA bank 5, extended error code 0  -> core WATCHDOG TIMEOUT = a device (the GPU) hung the system
  WHEA fatal, any other bank / code               -> real CPU machine-check fault
Kernel-Power 41, WHEA and the 6008 entry are written at the NEXT boot; the crash time is the one inside 6008.
Usage:  python tools/crash_events.py [hours]      (default 24)
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from autotuner import RDNA3AutoTuner  # noqa: E402  (the WHEA rule lives there; one rule, one place)

VERDICT = {
    "WDT": "GPU / device HANG: CPU core watchdog timeout (MCA bank 5, ext. code 0) - the GPU step running at the "
           "crash time hung the system; not a CPU fault",
    "CPU": "real CPU machine-check fault (not a watchdog timeout)",
    "WHEA": "hardware error reported (no MCA bank: PCIe / other device)",
}


def main():
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 24.0
    ps = (
        f"Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=(Get-Date).AddHours(-{hours})}} -ErrorAction SilentlyContinue | "
        "Where-Object { ($_.Id -eq 41 -and $_.ProviderName -match 'Kernel-Power') -or ($_.Id -eq 6008 -and $_.ProviderName -eq 'EventLog') "
        "-or ($_.Id -eq 1001 -and $_.ProviderName -match 'BugCheck') -or ($_.ProviderName -match 'WHEA') "
        "-or ($_.Id -eq 4101 -and $_.ProviderName -eq 'Display') -or ($_.ProviderName -match 'amdkmdag|amduw' -and $_.Level -in 1,2) } | "
        "Sort-Object TimeCreated | ForEach-Object { "
        "$k = ''; $bank = ''; $stat = ''; $apic = ''; "
        "if ($_.ProviderName -match 'WHEA') { "
        "  $d = ([xml]$_.ToXml()).Event.EventData.Data; "
        "  $bank = ($d | Where-Object { $_.Name -eq 'MCABank' }).'#text'; $stat = ($d | Where-Object { $_.Name -eq 'MciStat' }).'#text'; "
        "  $apic = ($d | Where-Object { $_.Name -eq 'ApicId' }).'#text'; "
        f"  $k = if ({RDNA3AutoTuner._CPU_WDT}) {{ 'WDT' }} elseif ({RDNA3AutoTuner._CPU_MCE}) {{ 'CPU' }} else {{ 'WHEA' }} }} "
        "elseif ($_.Id -eq 41) { $k = 'KP41:' + ('{0:X}' -f [int64]$_.Properties[0].Value) } "
        "elseif ($_.Id -eq 6008) { $k = (($_.Properties[1].Value + ' ' + $_.Properties[0].Value) -replace '[^\\x20-\\x7E]', '') } "
        "'{0:yyyy-MM-dd HH:mm:ss}|{1}|{2}|{3}|{4}|{5}|{6}|{7}' -f $_.TimeCreated, $_.Id, $_.ProviderName, $_.Level, $k, $bank, $stat, $apic }"
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
    rows = [l.split("|") for l in (res.stdout or "").splitlines() if l.count("|") == 7]
    if not rows:
        print(f"No crash, hang or driver-reset events in the last {hours:g} h.")
        return
    for t, eid, prov, level, kind, bank, stat, apic in rows:
        if prov.endswith("WHEA-Logger"):
            if level == "3":
                what = f"corrected hardware error, no crash (WHEA {eid}, bank {bank or '-'})"
            else:
                what = f"{VERDICT[kind]} [WHEA {eid}, bank {bank or '-'}, MciStat {stat or '-'}, APIC {apic or '-'}]"
        elif kind.startswith("KP41:"):
            code = kind[5:]
            what = ("Kernel-Power 41: reboot without a blue screen (hang + reset, or power loss)" if code in ("0", "")
                    else f"Kernel-Power 41 after a blue screen, stop code 0x{code}")
        elif eid == "6008":
            what = f"unexpected shutdown - the system went down at {kind} (last heartbeat, can be a few seconds early)"
        elif eid == "1001":
            what = "blue screen (BugCheck 1001)"
        elif eid == "4101":
            what = "GPU driver reset (TDR, Display 4101)"
        else:
            what = f"{prov} error {eid}"
        print(f"{t}  {what}")
    print("\nNext: match the crash time with what the GPU was doing (test, settings, setting change) and add the incident "
          "to docs/CRASH_LOG.md.")


if __name__ == "__main__":
    main()
