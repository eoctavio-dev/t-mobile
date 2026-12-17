#!/usr/bin/env python3
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

CONTROL_PLANE_URL = os.getenv("V16_CONTROL_PLANE_URL", "http://127.0.0.1:8090")
TARGET_BASE_RUNS = int(os.getenv("TARGET_BASE_RUNS", "275"))
POLL_INTERVAL_S = int(os.getenv("TRIGGER_POLL_S", "30"))
LOCK_FILE = Path("v16/state/combined_evo_factorial_enqueued.lock")

EVO_CAMPAIGN_ID = "v16_evolutionary_50k_full_seeds"
EVO_TIERS = [
    (2500,  120,  350.0),
    (5000,  150,  500.0),
    (10000, 200,  750.0),
    (15000, 250, 1000.0),
    (25000, 300, 1250.0),
    (50000, 400, 1500.0),
]

FF_CAMPAIGN_ID = "v16_full_factorial_20k"
FF_TIERS = [
    (5000,  150, 500.0),
    (10000, 200, 750.0),
    (20000, 300, 1100.0),
]


def is_base_report(p: Path) -> bool:
    stem = p.stem.replace("summary_idSeed_", "")
    return (
        stem.isdigit()
        and not stem.startswith(("91", "92", "71", "81", "61", "99", "50"))
        and not stem.endswith(("91", "92"))
    )


def count_completed_base_runs() -> int:
    return len([p for p in Path("reports").glob("summary_idSeed_??????.json") if is_base_report(p)])


def extract_full_matrix_and_seeds():
    fault_map = {
        "1": ("none", 0.0, "30:60"),
        "2": ("deterministic_cutover", 0.20, "25:55"),
        "3": ("deterministic_cutover", 0.20, "45:75"),
        "4": ("stochastic_seed", 0.20, "30:60"),
        "5": ("load_coupled", 0.20, "30:60"),
    }
    unique = {}
    for path in sorted(Path("reports").glob("summary_idSeed_??????.json")):
        stem = path.stem.replace("summary_idSeed_", "")
        if not stem.isdigit() or stem.startswith(("91", "92", "71", "81", "61", "99", "50")) or stem.endswith(("91", "92")):
            continue
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            d = json.loads(raw)
        except Exception:
            continue
        cfg = d.get("config") or d.get("experiment") or d
        if int(cfg.get("agents_count", d.get("agents_count", 0))) != 1000:
            continue
        t_shape = str(cfg.get("traffic_shape") or d.get("traffic_shape") or "uniform_steady")
        def_mode, def_rate, def_win = fault_map.get(stem[2], ("none", 0.0, "30:60"))
        f_mode = str(cfg.get("fault_mode") or d.get("fault_mode") or def_mode)
        f_rate = round(float(cfg.get("fault_rate") if cfg.get("fault_rate") is not None else (d.get("fault_rate") if d.get("fault_rate") is not None else def_rate)), 4)
        f_win = str(cfg.get("fault_window") or d.get("fault_window") or def_win)
        key = (t_shape, f_mode, f_rate, f_win)
        if key not in unique:
            unique[key] = {
                "traffic_shape": t_shape,
                "fault_mode": f_mode,
                "fault_rate": f_rate,
                "fault_window": f_win,
            }
    scenarios = [unique[k] for k in sorted(unique)]
    seeds = ["101", "202", "303", "404", "505"]
    return scenarios, seeds


def post_json(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{CONTROL_PLANE_URL}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def enqueue_in_chunks(campaign_id: str, run_mode: str, experiments: list[dict]) -> int:
    total = 0
    for i in range(0, len(experiments), 100):
        resp = post_json(
            "/v16/campaigns/enqueue",
            {
                "campaign_id": campaign_id,
                "run_mode": run_mode,
                "force_rerun": True,
                "experiments": experiments[i:i + 100],
            },
        )
        total += int(resp.get("enqueued", 0))
    return total


def build_and_enqueue_both():
    scenarios, seeds = extract_full_matrix_and_seeds()
    if len(seeds) < 5:
        seeds = ["101", "202", "303", "404", "505"]

    # 1. EVOLUTIVO (Top 3 mejores + Top 3 peores -> hasta 50,000 agentes en todas las semillas)
    print(f"[TRIGGER] Calculando ranking evolutivo sobre las {TARGET_BASE_RUNS} corridas base...")
    env = dict(os.environ)
    env["ANALYZE_ONLY"] = "1"
    subprocess.run(["python3", "scripts/run_evolutionary_15k.py"], env=env, check=True)

    sel_path = Path("reports/selection_best_worst_1k.json")
    sel = json.loads(sel_path.read_text(encoding="utf-8"))

    evo_experiments = []
    for group_code, group_key in [("91", "best"), ("92", "worst")]:
        candidates = sel.get(f"{group_key}_3_cases", sel.get(group_key, []))[:3]
        for rank_idx, item in enumerate(candidates, start=1):
            shape = str(item.get("traffic_shape", "uniform_steady"))
            fmode = str(item.get("fault_mode", "none"))
            frate = float(item.get("fault_rate", 0.0))
            fwin = str(item.get("fault_window", "30:60"))
            for tier_idx, (agents, conc, rps) in enumerate(EVO_TIERS, start=1):
                for seed_idx, seed_val in enumerate(seeds, start=1):
                    exp_id = f"{group_code}{rank_idx}{tier_idx}{seed_idx:02d}"
                    evo_experiments.append({
                        "campaign_id": EVO_CAMPAIGN_ID,
                        "experiment_id": exp_id,
                        "architecture_id": "cloud_run_hybrid_w3c",
                        "scenario_id": f"evo_{group_key}_r{rank_idx}_{shape}_{fmode}_{agents}ag",
                        "seed_id": seed_val,
                        "run_mode": "evolutionary_50k_multi_seed",
                        "agents_count": agents,
                        "concurrency": conc,
                        "target_rps": rps,
                        "traffic_shape": shape,
                        "fault_mode": fmode,
                        "fault_rate": frate,
                        "fault_window": fwin,
                        "cleanup_local_after_upload": True,
                    })

    evo_enq = enqueue_in_chunks(EVO_CAMPAIGN_ID, "evolutionary_50k_multi_seed", evo_experiments)
    print(f"[TRIGGER] Fase 1 Evolutivo encolado: {evo_enq}/{len(evo_experiments)} corridas (hasta 50,000 agentes).")

    # 2. FULL-FACTORIAL (Todos los escenarios y fallos únicos -> hasta 20,000 agentes en todas las semillas)
    ff_experiments = []
    for sc_idx, sc in enumerate(scenarios, start=1):
        for tier_idx, (agents, conc, rps) in enumerate(FF_TIERS, start=1):
            for seed_idx, seed_val in enumerate(seeds, start=1):
                exp_id = f"50{sc_idx:02d}{tier_idx}{seed_idx:02d}"
                ff_experiments.append({
                    "campaign_id": FF_CAMPAIGN_ID,
                    "experiment_id": exp_id,
                    "architecture_id": "cloud_run_hybrid_w3c",
                    "scenario_id": f"ff_{sc['traffic_shape']}_{sc['fault_mode']}_r{int(sc['fault_rate']*100)}_{agents}ag",
                    "seed_id": seed_val,
                    "run_mode": "full_factorial_20k",
                    "agents_count": agents,
                    "concurrency": conc,
                    "target_rps": rps,
                    "traffic_shape": sc["traffic_shape"],
                    "fault_mode": sc["fault_mode"],
                    "fault_rate": sc["fault_rate"],
                    "fault_window": sc["fault_window"],
                    "cleanup_local_after_upload": True,
                })

    ff_enq = enqueue_in_chunks(FF_CAMPAIGN_ID, "full_factorial_20k", ff_experiments)
    print(f"[TRIGGER] Fase 2 Full-Factorial encolado: {ff_enq}/{len(ff_experiments)} corridas (hasta 20,000 agentes).")

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOCK_FILE.write_text(json.dumps({
        "seeds": seeds,
        "unique_scenarios": len(scenarios),
        "evolutionary_50k": {"campaign_id": EVO_CAMPAIGN_ID, "total": len(evo_experiments), "enqueued": evo_enq},
        "full_factorial_20k": {"campaign_id": FF_CAMPAIGN_ID, "total": len(ff_experiments), "enqueued": ff_enq},
    }, indent=2))


def main():
    if LOCK_FILE.is_file():
        print(f"[TRIGGER] Ya existe {LOCK_FILE}; ambas campañas ya fueron encoladas.")
        return

    print(f"[TRIGGER] Vigilando progreso hacia {TARGET_BASE_RUNS} corridas base...")
    while True:
        done = count_completed_base_runs()
        print(f"[TRIGGER] Progreso base: {done} / {TARGET_BASE_RUNS}", flush=True)
        if done >= TARGET_BASE_RUNS:
            build_and_enqueue_both()
            break
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
