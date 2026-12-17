#!/usr/bin/env python3
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

TIERS_15K = [
    {"agents": 2500, "concurrency": 80, "rps": 250},
    {"agents": 5000, "concurrency": 120, "rps": 400},
    {"agents": 10000, "concurrency": 180, "rps": 650},
    {"agents": 15000, "concurrency": 240, "rps": 900},
]

FAULT_INDEX_MAP = {
    "1": ("none", "0.0", "30:60"),
    "2": ("deterministic_cutover", "0.20", "25:55"),
    "3": ("deterministic_cutover", "0.20", "45:75"),
    "4": ("stochastic_seed", "0.20", "30:60"),
    "5": ("load_coupled", "0.20", "30:60"),
}


def infer_fault_from_filename(path: Path, data: dict):
    if "fault_mode" in data:
        return (
            data["fault_mode"],
            str(data.get("fault_rate", "0.0")),
            str(data.get("fault_window", "30:60")),
        )
    stem = path.stem.replace("summary_idSeed_", "")
    if len(stem) == 6 and stem[2] in FAULT_INDEX_MAP:
        return FAULT_INDEX_MAP[stem[2]]
    return ("none", "0.0", "30:60")


def load_1k_summaries(reports_dir: Path):
    groups = defaultdict(list)
    for path in sorted(reports_dir.glob("summary_idSeed_*.json")):
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            data = json.loads(raw)
        except Exception:
            continue
        stem = path.stem.replace("summary_idSeed_", "")
        if (
            int(data.get("agents_count", 0)) != 1000
            or len(stem) != 6
            or not stem.isdigit()
        ):
            continue
        fmode, frate, fwin = infer_fault_from_filename(path, data)
        key = (
            data.get("traffic_shape", "uniform_steady"),
            fmode,
            frate,
            fwin,
        )
        groups[key].append(data)
    return groups


def score_group(runs):
    total_req = sum(r.get("requests", 0) for r in runs) or 1
    accepted = sum(r.get("accepted", 0) for r in runs)
    success_rate = accepted / total_req
    avg_p50 = sum(float(r.get("http_p50_ms") or 0.0) for r in runs) / len(runs)
    avg_p95 = sum(float(r.get("http_p95_ms") or 0.0) for r in runs) / len(runs)
    avg_p99 = sum(float(r.get("http_p99_ms") or 0.0) for r in runs) / len(runs)
    avg_corr = sum(float(r.get("correlation_rate") or 0.0) for r in runs) / len(runs)

    resilience_score = (
        (success_rate * 100.0)
        + (avg_corr * 25.0)
        - (avg_p95 / 1000.0)
        - (avg_p99 / 2000.0)
    )
    return {
        "runs": len(runs),
        "success_rate": round(success_rate, 4),
        "avg_correlation_rate": round(avg_corr, 4),
        "avg_http_p50_ms": round(avg_p50, 2),
        "avg_http_p95_ms": round(avg_p95, 2),
        "avg_http_p99_ms": round(avg_p99, 2),
        "resilience_score": round(resilience_score, 3),
        "sample_seed": int(runs[0].get("seed", 101)),
    }


def main():
    reports_dir = Path("reports")
    groups = load_1k_summaries(reports_dir)
    if not groups:
        print(
            "ERROR: No se encontraron resúmenes de 1,000 agentes en reports/summary_idSeed_*.json",
            file=sys.stderr,
        )
        sys.exit(1)

    ranked = []
    for (shape, fmode, frate, fwin), runs in groups.items():
        metrics = score_group(runs)
        ranked.append(
            {
                "traffic_shape": shape,
                "fault_mode": fmode,
                "fault_rate": frate,
                "fault_window": fwin,
                **metrics,
            }
        )

    ranked.sort(key=lambda x: x["resilience_score"], reverse=True)
    best_3 = ranked[:3]
    worst_3 = (
        list(reversed(ranked[-3:])) if len(ranked) >= 3 else list(reversed(ranked))
    )

    selection = {
        "total_regimes_evaluated": len(ranked),
        "best_3_cases": best_3,
        "worst_3_cases": worst_3,
        "full_ranking": ranked,
    }
    out_sel = reports_dir / "selection_best_worst_1k.json"
    out_sel.write_text(json.dumps(selection, indent=2), encoding="utf-8")
    print(f"=== Selección guardada en {out_sel} ===")
    print(
        "TOP 3 MEJORES:",
        [(c["traffic_shape"], c["fault_mode"], c["resilience_score"]) for c in best_3],
    )
    print(
        "TOP 3 PEORES: ",
        [(c["traffic_shape"], c["fault_mode"], c["resilience_score"]) for c in worst_3],
    )

    if os.getenv("ANALYZE_ONLY", "0") == "1":
        return

    candidates = [("BEST", idx + 1, c) for idx, c in enumerate(best_3)] + [
        ("WORST", idx + 1, c) for idx, c in enumerate(worst_3)
    ]

    for bucket, rank_idx, cfg in candidates:
        for tier in TIERS_15K:
            agents = tier["agents"]
            conc = tier["concurrency"]
            rps = tier["rps"]
            tag = "91" if bucket == "BEST" else "92"
            id_seed = f"{tag}{rank_idx}{agents}"
            print(
                f"\n>>> Ejecutando [{bucket} #{rank_idx}] {cfg['traffic_shape']} | {cfg['fault_mode']} | {agents} agentes (conc={conc}, rps={rps}) <<<"
            )
            cmd = [
                "./scripts/run_campaign_persistent.sh",
                id_seed,
                str(agents),
                str(conc),
                str(rps),
                "",
                cfg["traffic_shape"],
                cfg["fault_mode"],
                cfg["fault_rate"],
                cfg["fault_window"],
                str(cfg["sample_seed"]),
            ]
            subprocess.run(cmd, check=False)


if __name__ == "__main__":
    main()
