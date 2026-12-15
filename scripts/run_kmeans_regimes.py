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
  ROUND(100 * COUNTIF(NOT correlated AND COALESCE(armor_verdict, "ALLOWED") = "ALLOWED") / NULLIF(COUNTIF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED"), 0), 2) AS trace_loss_pct,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(50)], 2) AS p50_ms,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(95)], 2) AS p95_ms,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(99)], 2) AS p99_ms
FROM `t-mobile-geap-sbox.telemetry_lab.exp_matrix_110_complete`
GROUP BY logging_strategy, otel_strategy, traffic_shape, agents_count
"""

print("[1/3] Consultando las 990 celdas en BigQuery...")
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
rows = [r for r in json.loads(raw[raw.find("[") :]) if r.get("p95_ms") is not None]

# Matriz de características: [log10_agents, p50, p95, p99, trace_loss]
X_raw = np.array(
    [
        [
            np.log10(float(r["agents_count"])),
            float(r["p50_ms"]),
            float(r["p95_ms"]),
            float(r["p99_ms"]),
            float(r["trace_loss_pct"]),
        ]
        for r in rows
    ],
    dtype=float,
)

# Estandarización Z-score
mean = X_raw.mean(axis=0)
std = np.where(X_raw.std(axis=0) == 0, 1.0, X_raw.std(axis=0))
X = (X_raw - mean) / std

# K-Means determinista en NumPy (k=4)
np.random.seed(42)
k = 4
idx_init = np.random.choice(len(X), k, replace=False)
centroids = X[idx_init].copy()

for _ in range(100):
    dists = np.linalg.norm(X[:, None, :] - centroids[None, :, :], axis=2)
    labels = np.argmin(dists, axis=1)
    new_centroids = np.array(
        [
            X[labels == c].mean(axis=0) if np.any(labels == c) else centroids[c]
            for c in range(k)
        ]
    )
    if np.allclose(centroids, new_centroids):
        break
    centroids = new_centroids

# Etiquetado automático según centroides en escala original
orig_centroids = centroids * std + mean
cluster_names = {}
used = set()

# 1. Mayor pérdida de trazabilidad -> Ceguera de Observabilidad (Broken/Partial)
c_blind = int(np.argmax(orig_centroids[:, 4]))
cluster_names[c_blind] = "Ceguera de Trazabilidad (Partial / Broken OTel)"
used.add(c_blind)

# 2. Mayor P95 restante -> Saturación / Cold Start Outlier
rem = [c for c in range(k) if c not in used]
c_spike = rem[int(np.argmax(orig_centroids[rem, 2]))]
cluster_names[c_spike] = "Picos de Cola / Cold Start & Autoscaling"
used.add(c_spike)

# 3. Mayor escala log10_agents restante -> Meseta Óptima W3C (Target Sweet Spot)
rem = [c for c in range(k) if c not in used]
c_opt = rem[int(np.argmax(orig_centroids[rem, 0]))]
cluster_names[c_opt] = "Régimen Óptimo W3C (Meseta Estable 1.5k-50k)"
used.add(c_opt)

# 4. Restante -> Arranque W3C Baja Escala
rem = [c for c in range(k) if c not in used]
cluster_names[rem[0]] = "Operación W3C Baja Escala (5-500 Agentes)"

print("\n[2/3] Resumen de los 4 Clústeres K-Means:")
print("-" * 92)
for c in range(k):
    mask = labels == c
    sub = X_raw[mask]
    w3c_share = (
        100.0
        * sum(
            1
            for i, r in enumerate(rows)
            if labels[i] == c and r["otel_strategy"] == "w3c_full_otel"
        )
        / max(1, mask.sum())
    )
    print(
        f"Cluster {c} | {cluster_names[c]:<46} | n={mask.sum():>3} | P50={np.median(sub[:, 1]):>7.1f}ms | P95={np.median(sub[:, 2]):>7.1f}ms | Loss={np.mean(sub[:, 4]):>5.1f}% | W3C={w3c_share:>5.1f}%"
    )
print("-" * 92)

# Visualización 2 paneles: (A) P95 vs Trace Loss y (B) Escala vs P95
print("[3/3] Generando gráfica de clústeres PNG...")
palette = {
    c_opt: ("#E20074", "^"),
    rem[0]: ("#2563EB", "o"),
    c_spike: ("#F59E0B", "D"),
    c_blind: ("#64748B", "x"),
}

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 6), dpi=180)

for c in [c_opt, rem[0], c_spike, c_blind]:
    mask = labels == c
    col, mk = palette[c]
    ax1.scatter(
        X_raw[mask, 2],
        X_raw[mask, 4],
        c=col,
        marker=mk,
        s=42,
        alpha=0.82,
        label=f"{cluster_names[c]} (n={mask.sum()})",
    )
    ax2.scatter(
        10 ** X_raw[mask, 0],
        X_raw[mask, 2],
        c=col,
        marker=mk,
        s=42,
        alpha=0.82,
        label=cluster_names[c],
    )

ax1.set_xlabel("Tail Latency P95 (ms)", fontweight="bold")
ax1.set_ylabel("Traceability Loss (% Orphaned Spans)", fontweight="bold")
ax1.set_title("K-Means Separation: Latency vs. Observability Loss", fontweight="bold")
ax1.grid(True, linestyle="--", alpha=0.35)
ax1.spines["top"].set_visible(False)
ax1.spines["right"].set_visible(False)

ax2.set_xscale("log")
ax2.set_xlabel("Fleet Scale — Agents Count (Log Scale)", fontweight="bold")
ax2.set_ylabel("Tail Latency P95 (ms)", fontweight="bold")
ax2.set_title("K-Means Regimes Across Fleet Scale (5 to 50,000)", fontweight="bold")
ax2.grid(True, which="both", linestyle="--", alpha=0.35)
ax2.spines["top"].set_visible(False)
ax2.spines["right"].set_visible(False)
ax2.legend(fontsize=8.5, loc="upper right", frameon=True, facecolor="#F8FAFC")

fig.suptitle(
    "K-Means Operational Regime Clustering (990 Experimental Cells)",
    fontsize=13.5,
    fontweight="bold",
    y=0.99,
)
fig.tight_layout(rect=[0, 0, 1, 0.96])
out_path = "reports/charts/kmeans_regimes_clusters.png"
fig.savefig(out_path)
plt.close(fig)
print(f"[OK] Gráfico K-Means guardado en: {out_path}")
