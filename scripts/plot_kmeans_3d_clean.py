import json
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d import Axes3D  # noqa: F401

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

# Estandarización + peso x2.5 en Traceability Loss para garantizar separación topológica limpia
mean = X_raw.mean(axis=0)
std = np.where(X_raw.std(axis=0) == 0, 1.0, X_raw.std(axis=0))
X = (X_raw - mean) / std
X[:, 4] *= 2.5

# K-Means con k=6 (3 regímenes operativos x 2 estados de trazabilidad)
np.random.seed(42)
k = 6
centroids = X[np.random.choice(len(X), k, replace=False)].copy()
for _ in range(150):
    dists = np.linalg.norm(X[:, None, :] - centroids[None, :, :], axis=2)
    labels = np.argmin(dists, axis=1)
    new_c = np.array(
        [
            X[labels == c].mean(axis=0) if np.any(labels == c) else centroids[c]
            for c in range(k)
        ]
    )
    if np.allclose(centroids, new_c):
        break
    centroids = new_c

# Recuperar centroides en escala real
X_unweighted = X.copy()
X_unweighted[:, 4] /= 2.5
C_unweighted = centroids.copy()
C_unweighted[:, 4] /= 2.5
orig_c = C_unweighted * std + mean

# Clasificar cada clúster según su plano (0% vs 100%) y régimen de latencia/escala
cluster_info = {}
for c in range(k):
    loss_c = orig_c[c, 4]
    p95_c = orig_c[c, 2]
    scale_c = orig_c[c, 0]
    is_w3c = loss_c < 50.0
    if p95_c > 10000:
        regime = "Saturación Autoscaling (Sawtooth)"
        mk = "D"
        col = "#EF4444" if is_w3c else "#991B1B"
    elif p95_c > 4500 or scale_c < 2.2:
        regime = "Baja Escala / Cold Start"
        mk = "s"
        col = "#F59E0B" if is_w3c else "#94A3B8"
    else:
        regime = "Meseta Estable (1.5k–50k)"
        mk = "^"
        col = "#E20074" if is_w3c else "#2563EB"
    prefix = "W3C Full (0% Loss)" if is_w3c else "Broken/Partial (100% Loss)"
    cluster_info[c] = (f"{prefix} — {regime}", col, mk, is_w3c, p95_c)

ordered_c = sorted(range(k), key=lambda c: (not cluster_info[c][3], cluster_info[c][4]))

print("\nResumen de los 6 Clústeres Cohesivos (sin división en dos pisos):")
for c in ordered_c:
    sub = X_raw[labels == c]
    print(
        f"  - {cluster_info[c][0]:<54} | n={len(sub):>3} | P95={np.median(sub[:, 2]):>7.1f}ms | Loss={np.mean(sub[:, 4]):>5.1f}%"
    )

# PCA 3D sobre variables estandarizadas
U, S, Vt = np.linalg.svd(X_unweighted, full_matrices=False)
X_pca3 = X_unweighted @ Vt[:3].T
C_pca3 = C_unweighted @ Vt[:3].T
var_exp = (S[:3] ** 2) / np.sum(S**2) * 100.0

fig = plt.figure(figsize=(17.5, 8.2), dpi=180)

ax1 = fig.add_subplot(1, 2, 1, projection="3d")
for c in ordered_c:
    mask = labels == c
    lbl, col, mk, _, _ = cluster_info[c]
    pts = X_pca3[mask]
    ax1.scatter(
        pts[:, 0],
        pts[:, 1],
        pts[:, 2],
        c=col,
        marker=mk,
        s=34,
        alpha=0.82,
        label=f"{lbl} (n={mask.sum()})",
    )
    ax1.scatter(
        [C_pca3[c, 0]],
        [C_pca3[c, 1]],
        [C_pca3[c, 2]],
        c="#0F172A",
        marker="*",
        s=220,
        edgecolor="white",
        linewidth=1.1,
        zorder=10,
    )

ax1.set_xlabel(f"PC1 ({var_exp[0]:.1f}% — Escala & P50)", fontweight="bold", labelpad=8)
ax1.set_ylabel(
    f"PC2 ({var_exp[1]:.1f}% — Colas P95/P99)", fontweight="bold", labelpad=8
)
ax1.set_zlabel(f"PC3 ({var_exp[2]:.1f}% — Trazabilidad)", fontweight="bold", labelpad=8)
ax1.set_title(
    "3D Latent Space (PCA 3D — 6 Cohesive Clusters)",
    fontsize=11.5,
    fontweight="bold",
    pad=12,
)
ax1.view_init(elev=22, azim=-55)

ax2 = fig.add_subplot(1, 2, 2, projection="3d")
np.random.seed(7)
for c in ordered_c:
    mask = labels == c
    lbl, col, mk, _, _ = cluster_info[c]
    sub = X_raw[mask]
    z_jit = sub[:, 4] + np.random.normal(0, 1.0, size=len(sub))
    ax2.scatter(
        sub[:, 0], sub[:, 2], z_jit, c=col, marker=mk, s=34, alpha=0.80, label=lbl
    )
    ax2.scatter(
        [orig_c[c, 0]],
        [orig_c[c, 2]],
        [orig_c[c, 4]],
        c="#0F172A",
        marker="*",
        s=220,
        edgecolor="white",
        linewidth=1.1,
        zorder=10,
    )

ax2.set_xticks([1, 2, 3, 4, 4.7])
ax2.set_xticklabels(["10", "100", "1k", "10k", "50k"], fontsize=8.5)
ax2.set_xlabel("Fleet Scale (Agents)", fontweight="bold", labelpad=8)
ax2.set_ylabel("Tail Latency P95 (ms)", fontweight="bold", labelpad=8)
ax2.set_zlabel("Traceability Loss (%)", fontweight="bold", labelpad=8)
ax2.set_title(
    "3D Operational Space (Centroids Inside Each Cluster)",
    fontsize=11.5,
    fontweight="bold",
    pad=12,
)
ax2.view_init(elev=22, azim=-48)

handles, labels_leg = ax1.get_legend_handles_labels()
fig.legend(
    handles,
    labels_leg,
    loc="lower center",
    ncol=2,
    frameon=True,
    facecolor="#F8FAFC",
    edgecolor="#CBD5E1",
    fontsize=9.0,
)
fig.suptitle(
    "3D K-Means Topology (k=6): Separating W3C Full vs. Broken/Partial Regimes",
    fontsize=14,
    fontweight="bold",
    y=0.97,
)
fig.tight_layout(rect=[0, 0.11, 1, 0.94])

out_path = "reports/charts/kmeans_regimes_3d_clean.png"
fig.savefig(out_path)
plt.close(fig)
print(f"[OK] Gráfico 3D limpio guardado en: {out_path}")
