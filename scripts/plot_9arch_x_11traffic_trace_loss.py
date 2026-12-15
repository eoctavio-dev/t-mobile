import json
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

QUERY = """
SELECT
  traffic_shape,
  agents_count,
  logging_strategy,
  otel_strategy,
  ROUND(
    100 * COUNTIF(NOT correlated AND COALESCE(armor_verdict, "ALLOWED") != "BLOCKED")
    / NULLIF(COUNTIF(COALESCE(armor_verdict, "ALLOWED") != "BLOCKED"), 0),
    2
  ) AS trace_loss_pct
FROM `t-mobile-geap-sbox.telemetry_lab.exp_matrix_110_complete`
GROUP BY traffic_shape, agents_count, logging_strategy, otel_strategy
ORDER BY traffic_shape, agents_count ASC
"""

print("[1/2] Consultando tasas de pérdida de trazabilidad en BigQuery (990 celdas)...")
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
    if r.get("trace_loss_pct") is not None:
        key = (
            r["traffic_shape"],
            r["logging_strategy"],
            r["otel_strategy"],
            int(r["agents_count"]),
        )
        lookup[key] = float(r["trace_loss_pct"])

# Ligeros offsets visuales para que las curvas superpuestas en 0% y 100% se distingan claramente
combos = [
    (
        "hybrid_log_views",
        "w3c_full_otel",
        "Hybrid Log Views + W3C Full (Target)",
        "#E20074",
        "-",
        "^",
        2.5,
        0.0,
    ),
    (
        "centralized_sinks",
        "w3c_full_otel",
        "Centralized Sinks + W3C Full",
        "#2563EB",
        "-",
        "o",
        2.0,
        1.2,
    ),
    (
        "decentralized_sinks",
        "w3c_full_otel",
        "Decentralized Sinks + W3C Full",
        "#D97706",
        "-",
        "s",
        2.0,
        -1.2,
    ),
    (
        "hybrid_log_views",
        "partial_otel",
        "Hybrid Log Views + Partial OTel",
        "#F472B6",
        "--",
        "^",
        1.6,
        0.0,
    ),
    (
        "centralized_sinks",
        "partial_otel",
        "Centralized Sinks + Partial OTel",
        "#60A5FA",
        "--",
        "o",
        1.6,
        1.5,
    ),
    (
        "decentralized_sinks",
        "partial_otel",
        "Decentralized Sinks + Partial OTel",
        "#FBBF24",
        "--",
        "s",
        1.6,
        -1.5,
    ),
    (
        "hybrid_log_views",
        "broken_otel",
        "Hybrid Log Views + Broken OTel",
        "#9D174D",
        ":",
        "x",
        1.5,
        -3.0,
    ),
    (
        "centralized_sinks",
        "broken_otel",
        "Centralized Sinks + Broken OTel",
        "#1E3A8A",
        ":",
        "x",
        1.5,
        -4.5,
    ),
    (
        "decentralized_sinks",
        "broken_otel",
        "Decentralized Sinks + Broken OTel",
        "#78350F",
        ":",
        "x",
        1.5,
        -6.0,
    ),
]

print("[2/2] Generando matriz 4x3 de pérdida de trazabilidad...")
fig, axes = plt.subplots(4, 3, figsize=(18, 16), dpi=180, sharex=True)
axes_flat = axes.flatten()

for idx, shape in enumerate(shapes):
    ax = axes_flat[idx]
    for log_s, otel_s, lbl, col, ls, mk, lw, offset in combos:
        y_vals = [
            (lookup[(shape, log_s, otel_s, st)] + offset)
            if (shape, log_s, otel_s, st) in lookup
            else np.nan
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
            alpha=0.9,
            label=lbl,
        )

    ax.set_xscale("log")
    ax.set_xticks(steps)
    ax.set_xticklabels([f"{s:,}" for s in steps], rotation=40, ha="right", fontsize=7.5)
    ax.set_ylim(-10, 110)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.set_title(shape, fontsize=10.5, fontweight="bold", pad=6)
    ax.set_ylabel("Trace Loss (%)", fontsize=8.5)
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
    fontsize=9.2,
    title="9 Architectural Combinations\n(Slight vertical jitter applied to distinguish 0% & 100% bands)",
    title_fontsize=9.2,
)

fig.suptitle(
    "Traceability Loss Rate (5 to 50,000 Agents) — 9 Architectures x 11 Traffic Burst Shapes",
    fontsize=14,
    fontweight="bold",
    y=0.995,
)
fig.tight_layout(rect=[0, 0, 1, 0.98])
out_path = "reports/charts/matrix_4x3_9arch_x_11traffic_trace_loss.png"
fig.savefig(out_path)
plt.close(fig)
print(f"[OK] Matriz de trazabilidad guardada en: {out_path}")
