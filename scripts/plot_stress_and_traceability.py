#!/usr/bin/env python3
import json
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

QUERY = """
SELECT
  agents_count,
  IF(
    traffic_shape IN ('flash_crowd_storm', 'periodic_cron_spikes', 'heavy_tail_pareto', 'double_tap_burst', 'random_brownian'),
    'STRESS_BURST',
    'STEADY_NORMAL'
  ) AS load_regime,
  logging_strategy,
  otel_strategy,
  COUNT(*) AS n,
  ROUND(
    100 * COUNTIF(NOT correlated AND COALESCE(armor_verdict, 'ALLOWED') != 'BLOCKED')
    / NULLIF(COUNTIF(COALESCE(armor_verdict, 'ALLOWED') != 'BLOCKED'), 0),
    2
  ) AS trace_loss_pct,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, 'ALLOWED') = 'ALLOWED', latency_ms, NULL), 100)[OFFSET(95)], 2) AS p95_ms
FROM `t-mobile-geap-sbox.telemetry_lab.exp_matrix_110_complete`
GROUP BY agents_count, load_regime, logging_strategy, otel_strategy
ORDER BY agents_count ASC
"""


def main():
    print("[1/3] Consultando BigQuery (exp_matrix_110_complete)...")
    cmd = [
        "bq",
        "query",
        "--project_id=t-mobile-geap-sbox",
        "--use_legacy_sql=false",
        "--format=json",
        "--max_rows=5000",
        QUERY,
    ]
    raw = subprocess.check_output(cmd, text=True)
    # Filtrar posibles líneas de advertencia antes del JSON '['
    json_start = raw.find("[")
    rows = json.loads(raw[json_start:]) if json_start != -1 else []

    if not rows:
        raise RuntimeError("No se obtuvieron filas de BigQuery.")

    steps = sorted({int(r["agents_count"]) for r in rows})

    # Gráfica 1: Curva de Degradación bajo Estrés
    print("[2/3] Generando stress_degradation_curve.png...")
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2), dpi=180)
    arch_styles = {
        "centralized_sinks": ("Centralized Sync DLP + Sinks", "#3B82F6", "o"),
        "decentralized_sinks": ("Local DLP + Dedicated Sinks", "#F59E0B", "s"),
        "hybrid_log_views": ("Local Pre-Log DLP + Hybrid Log Views", "#E20074", "^"),
    }

    for regime, ax, title in [
        ("STEADY_NORMAL", ax1, "Baseline Load: P95 Tail Latency vs. Scale"),
        ("STRESS_BURST", ax2, "Stress Regimes (Storm/Spikes/Pareto): P95 Degradation"),
    ]:
        for strat, (lbl, col, mk) in arch_styles.items():
            vals = []
            for st in steps:
                matched = [
                    float(r["p95_ms"])
                    for r in rows
                    if int(r["agents_count"]) == st
                    and r["load_regime"] == regime
                    and r["logging_strategy"] == strat
                    and r["otel_strategy"] == "w3c_full_otel"
                    and r.get("p95_ms") is not None
                ]
                vals.append(matched[0] if matched else np.nan)
            ax.plot(steps, vals, marker=mk, color=col, linewidth=2.2, label=lbl)

        ax.set_xscale("log")
        ax.set_xticks(steps)
        ax.set_xticklabels(
            [f"{s:,}" for s in steps], rotation=35, ha="right", fontsize=8.5
        )
        ax.set_xlabel("Agents Count (Log Scale)", fontweight="bold")
        ax.set_ylabel("P95 Latency (ms)", fontweight="bold")
        ax.set_title(title, fontweight="bold")
        ax.set_ylim(1000, 7500)
        ax.grid(True, which="both", linestyle="--", alpha=0.35)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    ax2.legend(fontsize=8.5, loc="upper right")
    fig.tight_layout()
    out_deg = "reports/charts/stress_degradation_curve.png"
    fig.savefig(out_deg)
    plt.close(fig)

    # Gráfica 2: Curva de Pérdida de Trazabilidad
    print("[3/3] Generando traceability_loss_curve.png...")
    fig, ax = plt.subplots(figsize=(9.5, 5.0), dpi=180)
    otel_styles = {
        "broken_otel": (
            "broken_otel (Text Logs / No W3C Header)",
            "#EF4444",
            "x",
            "--",
        ),
        "partial_otel": (
            "partial_otel (Drops traceparent at MCP Hop)",
            "#F59E0B",
            "s",
            "-.",
        ),
        "w3c_full_otel": (
            "w3c_full_otel (End-to-End W3C Propagation)",
            "#10B981",
            "o",
            "-",
        ),
    }

    for otel_s, (lbl, col, mk, ls) in otel_styles.items():
        loss_vals = []
        for st in steps:
            matched = [
                float(r["trace_loss_pct"])
                for r in rows
                if int(r["agents_count"]) == st
                and r["otel_strategy"] == otel_s
                and r["load_regime"] == "STRESS_BURST"
                and r.get("trace_loss_pct") is not None
            ]
            loss_vals.append(float(np.mean(matched)) if matched else np.nan)
        ax.plot(
            steps,
            loss_vals,
            marker=mk,
            color=col,
            linestyle=ls,
            linewidth=2.5,
            markersize=7,
            label=lbl,
        )

    ax.set_xscale("log")
    ax.set_xticks(steps)
    ax.set_xticklabels([f"{s:,}" for s in steps], rotation=35, ha="right", fontsize=9)
    ax.set_xlabel("Agents Count Under Stress Load (Log Scale)", fontweight="bold")
    ax.set_ylabel("Traceability Loss Rate (% Orphaned / Lost Spans)", fontweight="bold")
    ax.set_title(
        "Traceability Loss Curve Under Stress Load (5 to 50,000 Agents)",
        fontweight="bold",
    )
    ax.set_ylim(-5, 110)
    ax.grid(True, which="both", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(fontsize=9, loc="center right")

    fig.tight_layout()
    out_loss = "reports/charts/traceability_loss_curve.png"
    fig.savefig(out_loss)
    plt.close(fig)

    print(f"[OK] Listo:\n  - {out_deg}\n  - {out_loss}")


if __name__ == "__main__":
    main()
