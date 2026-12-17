import json
import time
import urllib.request
from pathlib import Path

CONTROL_URL = "http://127.0.0.1:8090"
LOCK_FILE = Path("v16/state/base_275_completion_enqueued.lock")

def wait_for_control_plane(timeout_s: int = 90) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{CONTROL_URL}/v16/status", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(2)
    return False

def main():
    if LOCK_FILE.exists():
        print(f"[BASE-275] Lock existente en {LOCK_FILE}, omitiendo re-encolado.")
        return

    reports_dir = Path("reports")
    base_files = sorted([
        p for p in reports_dir.glob("summary_idSeed_??????.json")
        if p.stem.replace("summary_idSeed_", "").isdigit()
        and not p.stem.replace("summary_idSeed_", "").startswith(("91", "92", "71", "81", "61", "99", "50"))
        and not p.stem.replace("summary_idSeed_", "").endswith(("91", "92"))
    ])

    existing_ids = set()
    scenarios = {}  # prefix (ej. "011") -> template dict
    seeds = {}      # suffix (ej. "101") -> seed int

    for p in base_files:
        exp_id = p.stem.replace("summary_idSeed_", "")
        existing_ids.add(exp_id)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue

        cfg = data.get("config") or data.get("experiment") or data
        prefix, suffix = exp_id[:3], exp_id[3:]

        if prefix not in scenarios:
            scenarios[prefix] = {
                "agents_count": int(cfg.get("agents_count", 1000)),
                "concurrency": int(cfg.get("concurrency", 100)),
                "target_rps": float(cfg.get("target_rps", 250.0)),
                "traffic_shape": str(cfg.get("traffic_shape", "uniform_steady")),
                "logging_strategy": str(cfg.get("logging_strategy", "hybrid_log_views_w3c")),
                "otel_strategy": str(cfg.get("otel_strategy", "otel_full_spans")),
                "fault_mode": str(cfg.get("fault_mode", "none")),
                "fault_rate": float(cfg.get("fault_rate", 0.0)),
                "fault_window_start_s": cfg.get("fault_window_start_s"),
                "fault_window_end_s": cfg.get("fault_window_end_s"),
                "prompting_version": str(cfg.get("prompting_version", "v0.15.01")),
            }
        if suffix not in seeds:
            seeds[suffix] = int(cfg.get("seed", int(suffix)))

    missing_experiments = []
    for prefix in sorted(scenarios.keys()):
        for suffix in sorted(seeds.keys()):
            exp_id = f"{prefix}{suffix}"
            if exp_id not in existing_ids:
                spec = dict(scenarios[prefix])
                spec["campaign_id"] = "v16_base_matrix_completion"
                spec["experiment_id"] = exp_id
                spec["seed"] = seeds[suffix]
                missing_experiments.append(spec)

    print(f"[BASE-275] Escenarios: {len(scenarios)} | Semillas: {len(seeds)} | Existentes: {len(existing_ids)} | Faltantes: {len(missing_experiments)}")

    if not missing_experiments:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOCK_FILE.write_text(json.dumps({"enqueued": 0, "status": "already_complete"}), encoding="utf-8")
        return

    if not wait_for_control_plane():
        raise RuntimeError("Control Plane no respondió en :8090")

    payload = json.dumps({
        "campaign_id": "v16_base_matrix_completion",
        "experiment_type": "base_matrix_completion_1k",
        "experiments": missing_experiments,
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{CONTROL_URL}/v16/campaigns/enqueue",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
        print(f"[BASE-275] Encolado exitoso: {result}")

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOCK_FILE.write_text(json.dumps({"enqueued": len(missing_experiments), "ids": [e["experiment_id"] for e in missing_experiments]}, indent=2), encoding="utf-8")

if __name__ == "__main__":
    main()
