import json
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

QUERY = """
SELECT
  logging_strategy,
  traffic_shape,
  agents_count,
  ROUND(APPROX_QUANTILES(IF(otel_strategy = "w3c_full_otel" AND armor_verdict = "BLOCKED", latency_ms, NULL), 100)[OFFSET(50)], 2) AS p50_gateway_armor_ms,
  ROUND(
    APPROX_QUANTILES(IF(otel_strategy = "w3c_full_otel" AND COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(50)]
    - APPROX_QUANTILES(IF(otel_strategy = "w3c_full_otel" AND armor_verdict = "BLOCKED", latency_ms, NULL), 100)[OFFSET(50)],
    2
  ) AS delta_mcp_ms,
  ROUND(
    APPROX_QUANTILES(IF(otel_strategy = "w3c_full_otel" AND COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(95)]
    - APPROX_QUANTILES(IF(otel_strategy = "broken_otel" AND COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(95)],
    2
  ) AS overhead_otel_p95_ms
FROM `t-mobile-geap-sbox.telemetry_lab.exp_matrix_110_complete`
GROUP BY logging_strategy, traffic_shape, agents_count
ORDER BY logging_strategy, traffic_shape, agents_count ASC
"""

print(
    "[1/4] Consultando BigQuery para descomponer componentes por arquitectura y tráfico..."
)
raw = subprocess.check_output(
    [
        "bq",
        "query",
        "--project_id=t-mobile-geap-sbox",
        "--use_legacy_sql=false",
        "--format=json",
        "--max_rows=5000",
        QUERY,
    ],
    text=True,
)
rows = json.loads(raw[raw.find("[") :])

shapes = sorted({r["traffic_shape"] for r in rows})
steps = sorted({int(r["agents_count"]) for r in rows})

lookup = {}
for r in rows:
    key = (r["logging_strategy"], r["traffic_shape"], int(r["agents_count"]))
    lookup[key] = {
        "gw": float(r["p50_gateway_armor_ms"])
        if r.get("p50_gateway_armor_ms") is not None
        else np.nan,
        "mcp": float(r["delta_mcp_ms"])
        if r.get("delta_mcp_ms") is not None
        else np.nan,
        "otel": float(r["overhead_otel_p95_ms"])
        if r.get("overhead_otel_p95_ms") is not None
        else np.nan,
    }

architectures = [
    ("hybrid_log_views", "Hybrid Log Views (Target Architecture)"),
    ("centralized_sinks", "Centralized Sinks Architecture"),
    ("decentralized_sinks", "Decentralized Sinks Architecture"),
]

components = [
    (
        "mcp",
        "Puntos 2+3: Salto + Ejecución MCP Sidecar (Delta P50)",
        "#E20074",
        "-",
        "^",
        2.2,
    ),
    ("gw", "Punto 1: Gateway + Model Armor Perimeter (P50)", "#2563EB", "-", "o", 2.0),
    (
        "otel",
        "Punto 5: OTel Collector Export Overhead (P95 Delta)",
        "#10B981",
        "--",
        "s",
        1.8,
    ),
]

for idx_arch, (arch_key, arch_title) in enumerate(architectures, start=2):
    print(f"[{idx_arch}/4] Generando matriz 4x3 para {arch_key}...")
    fig, axes = plt.subplots(4, 3, figsize=(18, 16), dpi=180, sharex=True)
    axes_flat = axes.flatten()

    for idx_s, shape in enumerate(shapes):
        ax = axes_flat[idx_s]
        for comp_key, lbl, col, ls, mk, lw in components:
            y_vals = [
                lookup.get((arch_key, shape, st), {}).get(comp_key, np.nan)
                for st in steps
            ]
            ax.plot(
                steps,
                y_vals,
                color=col,
                linestyle=ls,
                marker=mk,
                linewidth=lw,
                markersize=4.5,
                alpha=0.92,
                label=lbl,
            )

        ax.axhline(0, color="#94A3B8", linestyle=":", linewidth=0.9)
        ax.set_xscale("log")
        ax.set_xticks(steps)
        ax.set_xticklabels(
            [f"{s:,}" for s in steps], rotation=40, ha="right", fontsize=7.5
        )
        ax.set_title(shape, fontsize=10.5, fontweight="bold", pad=6)
        ax.set_ylabel("Latency Component (ms)", fontsize=8.5)
        ax.grid(True, which="both", linestyle="--", alpha=0.3)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    legend_ax = axes_flat[11]
    legend_ax.axis("off")
    handles, labels = axes_flat[0].get_legend_handles_labels()
    legend_ax.legend(
        handles,
        labels,
        loc="center",
        frameon=True,
        facecolor="#F8FAFC",
        edgecolor="#CBD5E1",
        fontsize=9.5,
        title=f"Component Latency Breakdown\n({arch_title})",
        title_fontsize=10.0,
    )

    fig.suptitle(
        f"Component Degradation Breakdown (5 to 50,000 Agents) — {arch_title}",
        fontsize=14,
        fontweight="bold",
        y=0.995,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.98])
    out_file = f"reports/charts/degradation_components_{arch_key}.png"
    fig.savefig(out_file)
    plt.close(fig)
    print(f"[OK] Guardado: {out_file}")
