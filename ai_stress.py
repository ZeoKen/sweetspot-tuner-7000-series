"""KI-Stresstest für den RDNA-4-Sweet-Spot-Tuner.

Erzeugt die Last, an der zu knappe Werte in der Praxis scheitern: fast voller VRAM, FP16-Matrixrechnung wie in
Diffusions- und Sprachmodellen, Lastsprünge zwischen Leerlauf und Volllast, Video-Interpolation (FILM/RIFE-artig:
große Bilder, Bildverzerrung, viele kurze Aufträge mit Pausen) und Transfers zwischen Arbeitsspeicher und
Grafikspeicher. Jeder Schritt wird bitgenau geprüft.

Läuft mit dem ROCm-PyTorch aus der ComfyUI-Umgebung:
    venv_rocm\\Scripts\\python.exe ai_stress.py --seconds 180 --out ergebnis.json
Exit-Code: 0 = bestanden, 2 = Rechen-/Speicherfehler (instabil), 3 = Test nicht ausführbar (kein Urteil)."""
import argparse
import os
import json
import sys
import time


def _looks_integrated_name(name):
    lc = str(name or "").lower()
    if any(k in lc for k in (" rx ", "pro ", "instinct", "w7", "w6")):
        return False
    return ("radeon(tm) graphics" in lc or lc.strip() == "amd radeon graphics" or
            "vega" in lc or "780m" in lc or "890m" in lc or "680m" in lc)


def _select_torch_device(torch, req_pci_bus=-1, req_gpu=""):
    n = torch.cuda.device_count()
    if n < 1:
        return None, "kein GPU-Gerät in PyTorch"
    req_lc = str(req_gpu or "").lower().strip()
    cands = []
    any_bus = False
    for i in range(n):
        props = torch.cuda.get_device_properties(i)
        name = str(getattr(props, "name", "") or "")
        mem = int(getattr(props, "total_memory", 0) or 0)
        bus = getattr(props, "pci_bus_id", None)
        if bus is not None:
            try:
                bus = int(bus)
                any_bus = True
            except Exception:
                bus = None
        cands.append((i, name, bus, mem))
    if req_pci_bus >= 0 and any_bus:
        for i, name, bus, mem in cands:
            if bus == req_pci_bus:
                return i, None
        return None, f"gewählte GPU (PCI-Bus {req_pci_bus}) in PyTorch nicht sichtbar"
    best_idx, best_score, best_mem = 0, -1, -1
    for i, name, bus, mem in cands:
        score = 0 if _looks_integrated_name(name) else 100
        if req_lc and req_lc in name.lower():
            score += 200
        if score > best_score or (score == best_score and mem > best_mem):
            best_idx, best_score, best_mem = i, score, mem
    return best_idx, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=180)
    ap.add_argument("--fill", type=float, default=0.72, help="Anteil des freien VRAM, der mit Prüfmustern belegt wird")
    ap.add_argument("--out", default="")
    ap.add_argument("--pci-bus", type=int, default=-1, help="PCI-Bus-ID der Ziel-GPU (Multi-GPU-Synchronisation)")
    ap.add_argument("--gpu", default="", help="Fallback-Name der Ziel-GPU")
    a = ap.parse_args()
    res = {"ok": False, "reason": "", "cycles": 0, "vram_gb": 0.0, "checked_gb": 0.0, "seconds": 0.0}

    def finish(code):
        res["seconds"] = round(time.time() - t0, 1)
        if a.out:
            with open(a.out, "w", encoding="utf-8") as f:
                json.dump(res, f)
        print(json.dumps(res), flush=True)
        sys.exit(code)

    t0 = time.time()
    try:
        import torch
        if not torch.cuda.is_available():
            res["reason"] = "kein GPU-Gerät in PyTorch"
            finish(3)
        dev_idx, dev_err = _select_torch_device(torch, a.pci_bus, a.gpu)
        if dev_err:
            res["reason"] = dev_err
            finish(3)
        torch.cuda.set_device(dev_idx)
        dev = torch.device(f"cuda:{dev_idx}")
        free, total = torch.cuda.mem_get_info(dev_idx)
    except Exception as e:
        res["reason"] = f"PyTorch nicht nutzbar: {e}"
        finish(3)

    if os.environ.get("RDNA4_AI_PROBE") == "1":
        # Gezielte Probe (v3.5.7): Diagnose 2026-11-22 auf einer RX 9070 XT – von allen PyTorch-Kernen rechnete nur die
        # kleine FP16-Matrixmultiplikation (768x768, hipBLASLt) bei Undervolt falsch (-113 mV: 26/4889, -100 mV: 2-6/6000,
        # -88 mV: ~1/5000), Werkseinstellung fehlerfrei. Diese Probe macht nur das, ~400-mal pro Sekunde, mit
        # Synchronisierung und 2 ms Pause wie der Teillast-Schritt – viel empfindlicher als der volle Soak.
        g = torch.Generator(device="cpu").manual_seed(7)
        S = torch.randn(768, 768, generator=g).to(dev, torch.float16) * 0.05
        ref = S @ S
        # VAE-artige Faltung (Reddit: schwarze Bilder nach dem VAE-Decode in ComfyUI nur mit Undervolt)
        Fx = torch.nn.functional
        X = (torch.randn(1, 64, 128, 128, generator=g) * 0.5).to(dev, torch.float16)
        W = (torch.randn(64, 64, 3, 3, generator=g) * 0.05).to(dev, torch.float16)
        ref_c = Fx.conv2d(X, W, padding=1)
        torch.cuda.synchronize()
        n = 0
        while time.time() - t0 < a.seconds:
            conv = n % 4 == 3
            y = Fx.conv2d(X, W, padding=1) if conv else S @ S
            torch.cuda.synchronize()
            n += 1
            if not torch.equal(y, ref_c if conv else ref):
                res["cycles"] = n
                what = "VAE-Faltung" if conv else "768er-Matrix"
                res["reason"] = f"Rechenfehler {what} (Probe) nach {time.time() - t0:.1f} s / {n} Läufen"
                finish(2)
            time.sleep(0.002)
        res["ok"], res["cycles"] = True, n
        finish(0)

    CH = 64 * 1024 * 1024                      # 64 Mio. int32 = 256 MB je Block
    target = int(min(free * a.fill, total - 3.5 * 2**30))
    n_blocks = max(2, target // (CH * 4))

    def pattern(i, salt):
        # Deterministisches Muster je Block; wird später neu berechnet und bitgenau verglichen.
        x = torch.arange(CH, dtype=torch.int32, device=dev)
        return (x * 1103515245 + (i * 40503 + salt * 7919 + 12345)) ^ (x >> 7)

    try:
        with torch.no_grad():
            blocks, salt = [], 1
            try:
                for i in range(n_blocks):
                    blocks.append(pattern(i, salt))
            except RuntimeError as e:          # zu wenig Speicher ist kein Stabilitätsurteil -> mit weniger weiter
                if len(blocks) < 4:
                    res["reason"] = f"zu wenig freier VRAM für den Test ({e})"
                    finish(3)
                blocks = blocks[:-1]
                torch.cuda.empty_cache()
            res["vram_gb"] = round(len(blocks) * CH * 4 / 2**30, 1)

            g = torch.Generator(device="cpu").manual_seed(7)
            host = torch.randint(-2**31, 2**31 - 1, (96 * 1024 * 1024,), dtype=torch.int32, generator=g)   # 384 MB im RAM
            host_sum = int(host.sum(dtype=torch.int64))
            A = torch.randn(4096, 4096, generator=g).to(dev, torch.float16)
            B = torch.randn(4096, 4096, generator=g).to(dev, torch.float16) * 0.02
            Q = torch.randn(8, 1024, 512, generator=g).to(dev, torch.float16)

            def compute():
                # FP16-Matrixketten + Attention-artiger Block, wie sie in Diffusion und LLMs dominieren
                y = A
                for _ in range(6):
                    y = torch.tanh(y @ B)
                att = torch.softmax(Q @ Q.transpose(1, 2) / 22.6, dim=-1) @ Q
                return y, torch.nn.functional.layer_norm(att, att.shape[-1:])

            S = torch.randn(768, 768, generator=g).to(dev, torch.float16) * 0.05
            ref_s = torch.tanh(S @ S)

            # Video-Interpolation wie FILM/RIFE: Merkmalspyramide, Bewegungsfeld, Bildverzerrung (grid_sample).
            # Viele kurze Aufträge in 720p mit Synchronisierung dazwischen – genau diese Teillast-Spitzen mit
            # fast vollem VRAM ließen zu knappe Werte beim Rendern abstürzen, obwohl Dauerlast-Tests bestanden.
            F = torch.nn.functional
            torch.backends.cudnn.benchmark = False
            torch.backends.cudnn.deterministic = True
            H, W = 720, 1280
            fa = torch.rand(1, 3, H, W, generator=g).to(dev, torch.float16)
            fb = torch.rand(1, 3, H, W, generator=g).to(dev, torch.float16)
            w1 = (torch.randn(32, 3, 3, 3, generator=g) * 0.2).to(dev, torch.float16)
            w2 = (torch.randn(64, 32, 3, 3, generator=g) * 0.06).to(dev, torch.float16)
            w3 = (torch.randn(96, 64, 3, 3, generator=g) * 0.04).to(dev, torch.float16)
            wf = (torch.randn(2, 96, 3, 3, generator=g) * 0.02).to(dev, torch.float16)
            gy, gx = torch.meshgrid(torch.linspace(-1, 1, H, device=dev), torch.linspace(-1, 1, W, device=dev), indexing="ij")
            base_grid = torch.stack((gx, gy), -1).unsqueeze(0).to(torch.float16)

            def vfi(a_, b_):
                x = torch.cat([a_, b_], 0)
                f1 = F.leaky_relu(F.conv2d(x, w1, padding=1), 0.1)
                f2 = F.leaky_relu(F.conv2d(F.avg_pool2d(f1, 2), w2, padding=1), 0.1)
                f3 = F.leaky_relu(F.conv2d(F.avg_pool2d(f2, 2), w3, padding=1), 0.1)
                flow = torch.tanh(F.conv2d(f3[0:1] - f3[1:2], wf, padding=1))
                flow = F.interpolate(flow, size=(H, W), mode="bilinear", align_corners=False)
                grid = base_grid + flow.permute(0, 2, 3, 1) * 0.05
                warped = F.grid_sample(a_, grid, mode="bilinear", padding_mode="border", align_corners=False)
                return 0.5 * (warped + b_)

            ref_v = vfi(fa, fb)
            ref_y, ref_att = compute()
            torch.cuda.synchronize()

            while time.time() - t0 < a.seconds:
                c = res["cycles"]
                # 1) Dauerlast: Rechenergebnis muss bei jedem Durchlauf bitgleich sein
                for _ in range(10):
                    y, att = compute()
                    if not (torch.equal(y, ref_y) and torch.equal(att, ref_att)):
                        res["reason"] = f"Rechenfehler (FP16-Matrix) in Zyklus {c}"
                        finish(2)
                # 2) Lastsprünge: kurze Volllast-Stöße mit Pausen (Modell laden, Token-Erzeugung, Diffusionsschritte)
                for pause in (0.004, 0.02, 0.08, 0.25, 0.6):
                    torch.cuda.synchronize()
                    time.sleep(pause)
                    y, _ = compute()
                    if not torch.equal(y, ref_y):
                        res["reason"] = f"Rechenfehler nach Lastsprung ({pause}s Pause) in Zyklus {c}"
                        finish(2)
                # 2b) Teillast: kleine Aufgaben mit ~50 % Auslastung - hier boostet die GPU am höchsten,
                #     und zu knappe Spannung fällt zuerst auf (typischer Absturzpunkt in Spielen)
                t_part = time.time()
                while time.time() - t_part < 1.2:
                    s1 = torch.tanh(S @ S)
                    torch.cuda.synchronize()
                    if not torch.equal(s1, ref_s):
                        res["reason"] = f"Rechenfehler unter Teillast in Zyklus {c}"
                        finish(2)
                    time.sleep(0.002)
                # 2c) Video-Interpolation: Bildpaar für Bildpaar, synchronisiert, mit wechselnden kurzen Pausen
                t_vfi, k = time.time(), 0
                while time.time() - t_vfi < 2.5:
                    v = vfi(fa, fb)
                    torch.cuda.synchronize()
                    if not torch.equal(v, ref_v):
                        res["reason"] = f"Rechenfehler bei Video-Interpolation (Teillast mit Pausen) in Zyklus {c}"
                        finish(2)
                    time.sleep((0.0, 0.003, 0.012, 0.0, 0.03, 0.001)[k % 6])
                    k += 1
                # 3) RAM <-> VRAM: der Weg, auf dem Modelle geladen und ausgelagert werden
                d = host.to(dev)
                if int(d.sum(dtype=torch.int64)) != host_sum or not torch.equal(d.cpu(), host):
                    res["reason"] = f"Übertragungsfehler RAM<->VRAM in Zyklus {c}"
                    finish(2)
                del d
                # 4) Speicherprüfung: ein Teil der Blöcke wird je Zyklus neu berechnet und bitgenau verglichen,
                #    danach mit neuem Muster überschrieben (jede Zelle kippt regelmäßig)
                for k in range(4):
                    i = (c * 4 + k) % len(blocks)
                    if not torch.equal(blocks[i], pattern(i, salt)):
                        res["reason"] = f"Speicherfehler im VRAM-Block {i} (Zyklus {c})"
                        finish(2)
                    res["checked_gb"] = round(res["checked_gb"] + CH * 4 / 2**30, 1)
                if (c * 4 + 4) // len(blocks) > (c * 4) // len(blocks):      # alle Blöcke einmal geprüft -> neu beschreiben
                    salt += 1
                    for i in range(len(blocks)):
                        blocks[i] = pattern(i, salt)
                res["cycles"] = c + 1
            torch.cuda.synchronize()
    except SystemExit:
        raise
    except Exception as e:                      # Gerät verloren, Treiber-Reset, HIP-Fehler mitten im Lauf = instabil
        res["reason"] = f"Laufzeitfehler unter Last: {type(e).__name__}: {str(e)[:200]}"
        finish(2)
    res["ok"] = True
    finish(0)


if __name__ == "__main__":
    main()
