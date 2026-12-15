import json
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

QUERY = """
SELECT
  logging_strategy,
  otel_strategy,
  traffic_shape,
  agents_count,
  COUNTIF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED") AS n_allowed,
  ROUND(100 * COUNTIF(NOT correlated AND COALESCE(armor_verdict, "ALLOWED") = "ALLOWED") / NULLIF(COUNTIF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED"), 0), 2) AS trace_loss_pct,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(50)], 2) AS p50_ms,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(95)], 2) AS p95_ms,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(99)], 2) AS p99_ms,
  AVG(total_tokens) AS avg_tokens
FROM `t-mobile-geap-sbox.telemetry_lab.exp_matrix_110_complete`
GROUP BY logging_strategy, otel_strategy, traffic_shape, agents_count
"""

print("[1/2] Extrayendo las 990 celdas de BigQuery para cálculo de correlaciones...")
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

# Codificación numérica ordinal / binaria de variables arquitectónicas y de carga
log_map = {"centralized_sinks": 0, "decentralized_sinks": 1, "hybrid_log_views": 2}
otel_map = {"broken_otel": 0, "partial_otel": 1, "w3c_full_otel": 2}
burst_shapes = {
    "flash_crowd_storm",
    "periodic_cron_spikes",
    "heavy_tail_pareto",
    "double_tap_burst",
    "sawtooth_ramp",
}

data = []
for r in rows:
    if r.get("p95_ms") is None or r.get("trace_loss_pct") is None:
        continue
    data.append(
        [
            log_map[r["logging_strategy"]],
            otel_map[r["otel_strategy"]],
            np.log10(float(r["agents_count"])),
            1.0 if r["traffic_shape"] in burst_shapes else 0.0,
            float(r["avg_tokens"] or 0.0),
            float(r["p50_ms"]),
            float(r["p95_ms"]),
            float(r["p99_ms"]),
            float(r["trace_loss_pct"]),
        ]
    )

mat = np.array(data, dtype=float)
labels = [
    "Logging Arch\n(0=Cent, 1=Dec, 2=Hyb)",
    "OTel Level\n(0=Brk, 1=Part, 2=W3C)",
    "Fleet Scale\n(log10 Agents)",
    "Burst Traffic\n(0=Steady, 1=Burst)",
    "Avg Tokens\nper Request",
    "Latency P50\n(Median ms)",
    "Latency P95\n(Tail ms)",
    "Latency P99\n(Extreme ms)",
    "Traceability Loss\n(% Orphaned)",
]

corr = np.corrcoef(mat, rowvar=False)

print("[2/2] Generando matriz de correlación PNG...")
fig, ax = plt.subplots(figsize=(11, 9), dpi=180)
im = ax.imshow(corr, cmap="RdBu_r", vmin=-1.0, vmax=1.0)

ax.set_xticks(np.arange(len(labels)))
ax.set_yticks(np.arange(len(labels)))
ax.set_xticklabels(labels, rotation=35, ha="right", fontsize=8.5, fontweight="bold")
ax.set_yticklabels(labels, fontsize=8.5, fontweight="bold")

for i in range(len(labels)):
    for j in range(len(labels)):
        val = corr[i, j]
        txt_col = "white" if abs(val) > 0.55 else "#0F172A"
        ax.text(
            j,
            i,
            f"{val:.2f}",
            ha="center",
            va="center",
            color=txt_col,
            fontsize=8.5,
            fontweight="bold",
        )

cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
cbar.set_label("Pearson Correlation Coefficient (r)", fontweight="bold")
ax.set_title(
    "Architectural & Workload Correlation Matrix (990 Experimental Cells)",
    fontsize=12.5,
    fontweight="bold",
    pad=14,
)

fig.tight_layout()
out_path = "reports/charts/correlation_matrix_heatmap.png"
fig.savefig(out_path)
plt.close(fig)
print(f"[OK] Matriz de correlación guardada en: {out_path}")
