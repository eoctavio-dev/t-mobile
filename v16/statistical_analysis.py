#!/usr/bin/env python3
import datetime as dt
import json
import math
import random
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple


def _sync_gcs_reports(reports_dir: Path) -> None:
    (reports_dir / "gcs_evo_50k").mkdir(parents=True, exist_ok=True)
    (reports_dir / "gcs_ff_20k").mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["gcloud", "storage", "cp", "-n", "gs://t-mobile-geap-sbox-datasets/v16_evolutionary_50k_full_seeds/reports/*.json", str(reports_dir / "gcs_evo_50k") + "/"],
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["gcloud", "storage", "cp", "-n", "gs://t-mobile-geap-sbox-datasets/v16_full_factorial_20k/reports/*.json", str(reports_dir / "gcs_ff_20k") + "/"],
        capture_output=True,
        text=True,
    )


def _load_all_summaries(reports_dir: Path) -> List[Dict[str, Any]]:
    _sync_gcs_reports(reports_dir)
    records: List[Dict[str, Any]] = []
    for path in sorted(reports_dir.rglob("summary_idSeed_*.json")):
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            data = json.loads(raw)
        except Exception:
            continue

        cfg = data.get("config") or data.get("experiment") or data
        stem = path.stem.replace("summary_idSeed_", "")
        agents = int(cfg.get("agents_count") or data.get("agents_count") or 0)
        if agents <= 0:
            continue

        total_req = int(data.get("requests") or data.get("total_requests") or 0)
        accepted = int(data.get("accepted") or data.get("successful_requests") or total_req)
        duration_s = float(data.get("duration_s") or data.get("elapsed_s") or 60.0)
        throughput = float(data.get("throughput_rps") or (accepted / max(duration_s, 1e-3)))
        p50 = float(data.get("http_p50_ms") or data.get("p50_ms") or 0.0)
        p95 = float(data.get("http_p95_ms") or data.get("p95_ms") or 0.0)
        p99 = float(data.get("http_p99_ms") or data.get("p99_ms") or p95)
        err_rate = max(0.0, 1.0 - (accepted / max(total_req, 1)))
        corr_rate = float(data.get("correlation_rate") if data.get("correlation_rate") is not None else 1.0)
        trace_loss = max(0.0, 1.0 - corr_rate)

        if stem.startswith(("91", "92")):
            phase = "evolutionary_50k"
        elif stem.startswith("50"):
            phase = "full_factorial_20k"
        else:
            phase = "base_1k"

        records.append({
            "experiment_id": stem,
            "phase": phase,
            "architecture_id": str(cfg.get("architecture_id") or data.get("architecture_id") or "cloud_run_hybrid_w3c"),
            "traffic_shape": str(cfg.get("traffic_shape") or data.get("traffic_shape") or "uniform_steady"),
            "fault_mode": str(cfg.get("fault_mode") or data.get("fault_mode") or "none"),
            "fault_rate": float(cfg.get("fault_rate") if cfg.get("fault_rate") is not None else (data.get("fault_rate") or 0.0)),
            "agents_count": agents,
            "concurrency": int(cfg.get("concurrency") or data.get("concurrency") or 100),
            "target_rps": float(cfg.get("target_rps") or data.get("target_rps") or 250.0),
            "throughput_rps": throughput,
            "p50_ms": p50,
            "p95_ms": p95,
            "p99_ms": p99,
            "error_rate": err_rate,
            "trace_loss_rate": trace_loss,
        })
    return records


def _bootstrap_ci(values: List[float], n_boot: int = 2000, seed: int = 42) -> Dict[str, float]:
    if not values:
        return {"mean": 0.0, "ci95_low": 0.0, "ci95_high": 0.0, "std": 0.0, "n": 0}
    n = len(values)
    mean_val = sum(values) / n
    if n == 1:
        return {"mean": round(mean_val, 4), "ci95_low": round(mean_val, 4), "ci95_high": round(mean_val, 4), "std": 0.0, "n": 1}

    rng = random.Random(seed)
    means = sorted(sum(rng.choice(values) for _ in range(n)) / n for _ in range(n_boot))
    low = means[int(0.025 * n_boot)]
    high = means[min(n_boot - 1, int(0.975 * n_boot))]
    var = sum((x - mean_val) ** 2 for x in values) / (n - 1)
    return {
        "mean": round(mean_val, 4),
        "ci95_low": round(low, 4),
        "ci95_high": round(high, 4),
        "std": round(math.sqrt(var), 4),
        "n": n,
    }


def _fit_usl(points: List[Tuple[int, float]]) -> Dict[str, float]:
    """Ajuste Universal Scalability Law: C(N) = N / (1 + sigma*(N - 1) + kappa*N*(N - 1))."""
    if len(points) < 2:
        return {"sigma_contention": 0.0, "kappa_coherency": 0.0, "n_max_optimal": 0.0, "x_max_rps": 0.0, "r2": 0.0}

    by_n: Dict[int, List[float]] = defaultdict(list)
    for n_ag, x_rps in points:
        if n_ag > 0 and x_rps > 0:
            by_n[n_ag].append(x_rps)

    sorted_ns = sorted(by_n.keys())
    if len(sorted_ns) < 2:
        return {"sigma_contention": 0.0, "kappa_coherency": 0.0, "n_max_optimal": float(sorted_ns[0]), "x_max_rps": round(sum(by_n[sorted_ns[0]]) / len(by_n[sorted_ns[0]]), 2), "r2": 0.0}

    n1 = sorted_ns[0]
    x1 = sum(by_n[n1]) / len(by_n[n1])
    unit_cap = x1 / n1

    # Regresión lineal sobre y_i = (N_i * unit_cap / X_i) - 1 = sigma*(N_i - 1) + kappa*N_i*(N_i - 1)
    xs, ys = [], []
    for n_i in sorted_ns[1:]:
        x_i = sum(by_n[n_i]) / len(by_n[n_i])
        u1 = float(n_i - 1)
        u2 = float(n_i * (n_i - 1))
        y_i = max(0.0, (n_i * unit_cap / max(x_i, 1e-6)) - 1.0)
        xs.append((u1, u2))
        ys.append(y_i)

    s11 = sum(a * a for a, _ in xs)
    s12 = sum(a * b for a, b in xs)
    s22 = sum(b * b for _, b in xs)
    t1 = sum(a * y for (a, _), y in zip(xs, ys))
    t2 = sum(b * y for (_, b), y in zip(xs, ys))
    det = s11 * s22 - s12 * s12

    if abs(det) > 1e-12:
        sigma = max(0.0, (t1 * s22 - t2 * s12) / det)
        kappa = max(0.0, (s11 * t2 - s12 * t1) / det)
    else:
        sigma = max(0.0, t1 / max(s11, 1e-9))
        kappa = 0.0

    n_opt = math.sqrt((1.0 - sigma) / kappa) if (kappa > 1e-12 and sigma < 1.0) else float(max(sorted_ns))
    denom_opt = 1.0 + sigma * (n_opt - 1.0) + kappa * n_opt * (n_opt - 1.0)
    x_max = (unit_cap * n_opt) / max(denom_opt, 1e-6)

    obs = [sum(by_n[n]) / len(by_n[n]) for n in sorted_ns]
    preds = [(unit_cap * n) / (1.0 + sigma * (n - 1) + kappa * n * (n - 1)) for n in sorted_ns]
    mean_obs = sum(obs) / len(obs)
    ss_tot = sum((o - mean_obs) ** 2 for o in obs) or 1.0
    ss_res = sum((o - p) ** 2 for o, p in zip(obs, preds))
    r2 = max(0.0, min(1.0, 1.0 - (ss_res / ss_tot)))

    return {
        "sigma_contention": round(sigma, 6),
        "kappa_coherency": round(kappa, 8),
        "n_max_optimal": round(n_opt, 1),
        "x_max_rps": round(x_max, 2),
        "r2": round(r2, 4),
    }


def _compute_pareto_topsis(groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Frontera de Pareto (minimizar p95_ms, error_rate, trace_loss_rate; maximizar throughput_rps) + TOPSIS."""
    if not groups:
        return []

    for g in groups:
        dominated = False
        for o in groups:
            if o is g:
                continue
            better_or_eq = (
                o["p95_mean"] <= g["p95_mean"]
                and o["err_mean"] <= g["err_mean"]
                and o["loss_mean"] <= g["loss_mean"]
                and o["thr_mean"] >= g["thr_mean"]
            )
            strictly_better = (
                o["p95_mean"] < g["p95_mean"]
                or o["err_mean"] < g["err_mean"]
                or o["loss_mean"] < g["loss_mean"]
                or o["thr_mean"] > g["thr_mean"]
            )
            if better_or_eq and strictly_better:
                dominated = True
                break
        g["is_pareto_optimal"] = not dominated

    # Normalización vectorial TOPSIS
    w = {"p95": 0.35, "err": 0.30, "loss": 0.20, "thr": 0.15}
    d_p95 = math.sqrt(sum(g["p95_mean"] ** 2 for g in groups)) or 1.0
    d_err = math.sqrt(sum(g["err_mean"] ** 2 for g in groups)) or 1.0
    d_loss = math.sqrt(sum(g["loss_mean"] ** 2 for g in groups)) or 1.0
    d_thr = math.sqrt(sum(g["thr_mean"] ** 2 for g in groups)) or 1.0

    norm_rows = []
    for g in groups:
        norm_rows.append({
            "p95": w["p95"] * (g["p95_mean"] / d_p95),
            "err": w["err"] * (g["err_mean"] / d_err),
            "loss": w["loss"] * (g["loss_mean"] / d_loss),
            "thr": w["thr"] * (g["thr_mean"] / d_thr),
        })

    ideal_best = {
        "p95": min(r["p95"] for r in norm_rows),
        "err": min(r["err"] for r in norm_rows),
        "loss": min(r["loss"] for r in norm_rows),
        "thr": max(r["thr"] for r in norm_rows),
    }
    ideal_worst = {
        "p95": max(r["p95"] for r in norm_rows),
        "err": max(r["err"] for r in norm_rows),
        "loss": max(r["loss"] for r in norm_rows),
        "thr": min(r["thr"] for r in norm_rows),
    }

    for g, r in zip(groups, norm_rows):
        s_plus = math.sqrt(sum((r[k] - ideal_best[k]) ** 2 for k in w))
        s_minus = math.sqrt(sum((r[k] - ideal_worst[k]) ** 2 for k in w))
        g["topsis_score"] = round(s_minus / max(s_plus + s_minus, 1e-9), 4)

    return sorted(groups, key=lambda x: x["topsis_score"], reverse=True)


def _compute_sobol_variance_indices(records: List[Dict[str, Any]]) -> Dict[str, float]:
    """Descomposición ANOVA / Sobol de primer orden sobre P95 y error_rate por factor experimental."""
    if not records:
        return {"agents_count": 0.0, "traffic_shape": 0.0, "fault_mode": 0.0, "residual_interaction": 1.0}

    y = [r["p95_ms"] + (r["error_rate"] * 1000.0) for r in records]
    y_mean = sum(y) / len(y)
    ss_total = sum((v - y_mean) ** 2 for v in y) or 1.0

    def main_effect_share(key_fn) -> float:
        buckets: Dict[Any, List[float]] = defaultdict(list)
        for r, val in zip(records, y):
            buckets[key_fn(r)].append(val)
        ss_between = sum(len(vals) * ((sum(vals) / len(vals) - y_mean) ** 2) for vals in buckets.values())
        return round(min(1.0, ss_between / ss_total), 4)

    s_agents = main_effect_share(lambda r: r["agents_count"])
    s_shape = main_effect_share(lambda r: r["traffic_shape"])
    s_fault = main_effect_share(lambda r: f"{r['fault_mode']}_{r['fault_rate']}")
    residual = round(max(0.0, 1.0 - min(1.0, s_agents + s_shape + s_fault)), 4)

    return {
        "agents_count": s_agents,
        "traffic_shape": s_shape,
        "fault_mode": s_fault,
        "residual_interaction": residual,
    }


def run_statistical_analysis(
    reports_dir: Path = Path("reports"),
    out_dir: Path = Path("reports/v16_final"),
    gcs_bucket: str = "gs://t-mobile-geap-sbox-datasets/reports/v16_final",
    upload_gcs: bool = True,
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    records = _load_all_summaries(reports_dir)

    by_phase: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_regime: Dict[Tuple[str, str, float], List[Dict[str, Any]]] = defaultdict(list)
    usl_by_shape: Dict[str, List[Tuple[int, float]]] = defaultdict(list)

    for r in records:
        by_phase[r["phase"]].append(r)
        by_regime[(r["traffic_shape"], r["fault_mode"], r["fault_rate"])].append(r)
        usl_by_shape[r["traffic_shape"]].append((r["agents_count"], r["throughput_rps"]))

    phase_summary = {}
    for ph, rows in sorted(by_phase.items()):
        phase_summary[ph] = {
            "runs": len(rows),
            "max_agents": max((x["agents_count"] for x in rows), default=0),
            "p95_ms": _bootstrap_ci([x["p95_ms"] for x in rows]),
            "throughput_rps": _bootstrap_ci([x["throughput_rps"] for x in rows]),
            "error_rate": _bootstrap_ci([x["error_rate"] for x in rows]),
            "trace_loss_rate": _bootstrap_ci([x["trace_loss_rate"] for x in rows]),
        }

    usl_models = {shape: _fit_usl(pts) for shape, pts in sorted(usl_by_shape.items())}

    regime_rows = []
    for (shape, fmode, frate), rows in sorted(by_regime.items()):
        p95_ci = _bootstrap_ci([x["p95_ms"] for x in rows])
        thr_ci = _bootstrap_ci([x["throughput_rps"] for x in rows])
        err_ci = _bootstrap_ci([x["error_rate"] for x in rows])
        loss_ci = _bootstrap_ci([x["trace_loss_rate"] for x in rows])
        regime_rows.append({
            "traffic_shape": shape,
            "fault_mode": fmode,
            "fault_rate": frate,
            "runs": len(rows),
            "p95_mean": p95_ci["mean"],
            "p95_ci95": [p95_ci["ci95_low"], p95_ci["ci95_high"]],
            "thr_mean": thr_ci["mean"],
            "err_mean": err_ci["mean"],
            "loss_mean": loss_ci["mean"],
        })

    ranked_regimes = _compute_pareto_topsis(regime_rows)
    sobol_indices = _compute_sobol_variance_indices(records)

    generated_at = dt.datetime.now(dt.timezone.utc).isoformat()
    payload = {
        "generated_at": generated_at,
        "total_runs_analyzed": len(records),
        "phase_summary": phase_summary,
        "sobol_sensitivity_first_order": sobol_indices,
        "usl_scalability_models": usl_models,
        "pareto_topsis_ranking": ranked_regimes,
    }

    json_path = out_dir / "v16_comparative_metrics.json"
    md_path = out_dir / "v16_comparative_report.md"
    html_path = out_dir / "v16_comparative_dashboard.html"

    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    # Reporte Markdown
    md_lines = [
        "# Reporte Estadístico Final — GEAP v16 (Escala 1k → 20k → 50k Agentes)",
        f"- **Generado:** `{generated_at}`",
        f"- **Total de corridas analizadas:** `{len(records)}`",
        "",
        "## 1. Resumen por Fase Experimental (Bootstrap 95% CI)",
        "| Fase | Corridas | Máx. Agentes | P95 Latencia (ms) [IC 95%] | Throughput (RPS) [IC 95%] | Error Rate | Trace Loss |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for ph, st in phase_summary.items():
        p95 = st["p95_ms"]
        thr = st["throughput_rps"]
        md_lines.append(
            f"| `{ph}` | {st['runs']} | {st['max_agents']:,} | {p95['mean']:.2f} [{p95['ci95_low']:.2f}, {p95['ci95_high']:.2f}] | "
            f"{thr['mean']:.2f} [{thr['ci95_low']:.2f}, {thr['ci95_high']:.2f}] | {st['error_rate']['mean']:.4f} | {st['trace_loss_rate']['mean']:.4f} |"
        )

    md_lines.extend([
        "",
        "## 2. Sensibilidad Global de Varianza (Índices de Sobol de 1er Orden)",
        f"- **Escala de Agentes (`agents_count`):** `{sobol_indices['agents_count']*100:.2f}%`",
        f"- **Patrón de Tráfico (`traffic_shape`):** `{sobol_indices['traffic_shape']*100:.2f}%`",
        f"- **Inyección de Fallos (`fault_mode`):** `{sobol_indices['fault_mode']*100:.2f}%`",
        f"- **Interacciones de Orden Superior / Residual:** `{sobol_indices['residual_interaction']*100:.2f}%`",
        "",
        "## 3. Ley Universal de Escalabilidad (USL — Gunther) por Patrón de Tráfico",
        "| Traffic Shape | Contención (σ) | Coherencia (κ) | N* Óptimo (Agentes) | X_max (RPS) | R² Ajuste |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for shape, u in usl_models.items():
        md_lines.append(
            f"| `{shape}` | {u['sigma_contention']:.6f} | {u['kappa_coherency']:.8f} | {u['n_max_optimal']:,.1f} | {u['x_max_rps']:,.2f} | {u['r2']:.4f} |"
        )

    md_lines.extend([
        "",
        "## 4. Ranking Multi-Objetivo Pareto + TOPSIS (Top 15 Regímenes)",
        "| Rank | Pareto | Traffic Shape | Fault Mode | Rate | Corridas | P95 (ms) | Throughput (RPS) | Error Rate | TOPSIS |",
        "|---:|:---:|---|---|---:|---:|---:|---:|---:|---:|",
    ])
    for idx, g in enumerate(ranked_regimes[:15], start=1):
        pareto_flag = "★" if g["is_pareto_optimal"] else "—"
        md_lines.append(
            f"| {idx} | {pareto_flag} | `{g['traffic_shape']}` | `{g['fault_mode']}` | {g['fault_rate']:.2f} | {g['runs']} | "
            f"{g['p95_mean']:.2f} | {g['thr_mean']:.2f} | {g['err_mean']:.4f} | **{g['topsis_score']:.4f}** |"
        )

    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Dashboard HTML autocontenido
    table_rows_html = "\n".join(
        f"<tr><td>{i}</td><td>{'★' if g['is_pareto_optimal'] else ''}</td><td>{g['traffic_shape']}</td>"
        f"<td>{g['fault_mode']} ({g['fault_rate']:.2f})</td><td>{g['runs']}</td><td>{g['p95_mean']:.2f} ms</td>"
        f"<td>{g['thr_mean']:.2f}</td><td>{g['err_mean']*100:.2f}%</td><td><b>{g['topsis_score']:.4f}</b></td></tr>"
        for i, g in enumerate(ranked_regimes, start=1)
    )
    html_doc = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>GEAP v16 Statistical Dashboard</title>
<style>
body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem; background: #0f172a; color: #e2e8f0; }}
h1, h2 {{ color: #38bdf8; }}
.grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 1rem; margin-bottom: 2rem; }}
.card {{ background: #1e293b; padding: 1rem; border-radius: 8px; border: 1px solid #334155; }}
table {{ width: 100%; border-collapse: collapse; background: #1e293b; font-size: 0.9rem; }}
th, td {{ padding: 0.6rem; border-bottom: 1px solid #334155; text-align: left; }}
th {{ background: #0284c7; color: #fff; }}
</style></head><body>
<h1>GEAP v16 — Análisis Estadístico Comparativo (1k → 20k → 50k)</h1>
<p>Generado: {generated_at} | Total de corridas analizadas: <b>{len(records)}</b></p>
<div class="grid">
  <div class="card"><div>Sobol: Escala Agentes</div><h2>{sobol_indices['agents_count']*100:.1f}%</h2></div>
  <div class="card"><div>Sobol: Traffic Shape</div><h2>{sobol_indices['traffic_shape']*100:.1f}%</h2></div>
  <div class="card"><div>Sobol: Fault Mode</div><h2>{sobol_indices['fault_mode']*100:.1f}%</h2></div>
  <div class="card"><div>Sobol: Interacciones</div><h2>{sobol_indices['residual_interaction']*100:.1f}%</h2></div>
</div>
<h2>Ranking Pareto + TOPSIS (55 Regímenes Experimentales)</h2>
<table><thead><tr><th>#</th><th>Pareto</th><th>Traffic Shape</th><th>Fallo</th><th>N</th><th>P95</th><th>RPS</th><th>Error</th><th>TOPSIS</th></tr></thead>
<tbody>{table_rows_html}</tbody></table>
</body></html>"""
    html_path.write_text(html_doc, encoding="utf-8")

    gcs_uploaded = False
    if upload_gcs and gcs_bucket:
        res = subprocess.run(
            ["gcloud", "storage", "cp", str(json_path), str(md_path), str(html_path), f"{gcs_bucket}/"],
            capture_output=True,
            text=True,
        )
        gcs_uploaded = res.returncode == 0

    return {
        "ok": True,
        "total_runs_analyzed": len(records),
        "artifacts": {
            "json": str(json_path),
            "markdown": str(md_path),
            "html": str(html_path),
            "gcs_bucket": gcs_bucket if gcs_uploaded else None,
        },
        "sobol_sensitivity_first_order": sobol_indices,
        "top_5_pareto_topsis": ranked_regimes[:5],
    }


if __name__ == "__main__":
    print(json.dumps(run_statistical_analysis(), indent=2))
