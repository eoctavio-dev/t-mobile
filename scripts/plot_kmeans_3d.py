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

print("[1/3] Extrayendo 990 celdas de BigQuery...")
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

# Matriz 5D: [log10_agents, p50_ms, p95_ms, p99_ms, trace_loss_pct]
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

mean = X_raw.mean(axis=0)
std = np.where(X_raw.std(axis=0) == 0, 1.0, X_raw.std(axis=0))
X = (X_raw - mean) / std

# K-Means determinista (k=4)
np.random.seed(42)
k = 4
centroids = X[np.random.choice(len(X), k, replace=False)].copy()
for _ in range(100):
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

# Etiquetado exacto según los centroides reales de cada nube
orig_c = centroids * std + mean
used = set()

# 1. Saturación extrema de cola (P95 > 12,000 ms)
c_sat = int(np.argmax(orig_c[:, 2]))
used.add(c_sat)

# 2. Ceguera de trazabilidad (Trace Loss > 80%)
rem = [c for c in range(k) if c not in used]
c_blind = rem[int(np.argmax(orig_c[rem, 4]))]
used.add(c_blind)

# 3. Cold starts / picos intermedios (mayor P95 entre los dos grupos con Trace Loss ~ 0%)
rem = [c for c in range(k) if c not in used]
c_cold = rem[int(np.argmax(orig_c[rem, 2]))]
used.add(c_cold)

# 4. Régimen Óptimo W3C (meseta estable)
c_opt = [c for c in range(k) if c not in used][0]  # noqa: RUF015

cluster_meta = {
    c_opt: ("Régimen Óptimo W3C (Meseta Estable)", "#E20074", "^"),
    c_blind: ("Ceguera de Trazabilidad (Partial / Broken)", "#3B82F6", "o"),
    c_cold: ("Picos Cold Start / Baja Escala", "#F59E0B", "s"),
    c_sat: ("Saturación Extrema Autoscaling (Sawtooth)", "#EF4444", "D"),
}

# PCA 3D mediante SVD para proyectar las 5 dimensiones en nubes volumétricas 3D
U, S, Vt = np.linalg.svd(X, full_matrices=False)
X_pca3 = X @ Vt[:3].T
C_pca3 = centroids @ Vt[:3].T
var_exp = (S[:3] ** 2) / np.sum(S**2) * 100.0

print("[2/3] Resumen corregido de los 4 Clústeres:")
for c in [c_opt, c_blind, c_cold, c_sat]:
    sub = X_raw[labels == c]
    name = cluster_meta[c][0]
    print(
        f"  - {name:<44} | n={len(sub):>3} | P50={np.median(sub[:, 1]):>7.1f}ms | P95={np.median(sub[:, 2]):>7.1f}ms | Loss={np.mean(sub[:, 4]):>5.1f}%"
    )

print("[3/3] Renderizando figura 3D de doble vista (PCA 3D + Espacio Físico 3D)...")
fig = plt.figure(figsize=(17, 7.8), dpi=180)

# Panel 1: Espacio latente PCA 3D (donde las 5 variables forman nubes volumétricas reales)
ax1 = fig.add_subplot(1, 2, 1, projection="3d")
for c in [c_opt, c_blind, c_cold, c_sat]:
    mask = labels == c
    lbl, col, mk = cluster_meta[c]
    pts = X_pca3[mask]
    ax1.scatter(
        pts[:, 0],
        pts[:, 1],
        pts[:, 2],
        c=col,
        marker=mk,
        s=36,
        alpha=0.78,
        label=f"{lbl} (n={mask.sum()})",
    )
    # Centroide 3D destacado
    ax1.scatter(
        [C_pca3[c, 0]],
        [C_pca3[c, 1]],
        [C_pca3[c, 2]],
        c="#0F172A",
        marker="*",
        s=240,
        edgecolor="white",
        linewidth=1.2,
        zorder=10,
    )
    # Línea vertical al piso para dar profundidad 3D
    z_min = X_pca3[:, 2].min() - 0.3
    ax1.plot(
        [C_pca3[c, 0], C_pca3[c, 0]],
        [C_pca3[c, 1], C_pca3[c, 1]],
        [z_min, C_pca3[c, 2]],
        color=col,
        linestyle="--",
        linewidth=1.3,
        alpha=0.85,
    )

ax1.set_xlabel(
    f"PC1 ({var_exp[0]:.1f}% var — Escala & P50)", fontweight="bold", labelpad=8
)
ax1.set_ylabel(
    f"PC2 ({var_exp[1]:.1f}% var — Colas P95/P99)", fontweight="bold", labelpad=8
)
ax1.set_zlabel(
    f"PC3 ({var_exp[2]:.1f}% var — Trazabilidad)", fontweight="bold", labelpad=8
)
ax1.set_title(
    "3D Latent Feature Space (PCA 3D + Centroids)",
    fontsize=11.5,
    fontweight="bold",
    pad=12,
)
ax1.view_init(elev=24, azim=-52)

# Panel 2: Espacio Físico 3D (Escala Log10 x Latencia P95 x Pérdida de Trazabilidad)
ax2 = fig.add_subplot(1, 2, 2, projection="3d")
for c in [c_opt, c_blind, c_cold, c_sat]:
    mask = labels == c
    lbl, col, mk = cluster_meta[c]
    sub = X_raw[mask]
    # Jitter sutil en Z solo para distinguir profundidad de puntos superpuestos en 0% y 100%
    z_jit = sub[:, 4] + np.random.normal(0, 1.2, size=len(sub))
    ax2.scatter(
        sub[:, 0], sub[:, 2], z_jit, c=col, marker=mk, s=34, alpha=0.75, label=lbl
    )
    # Centroide físico
    ax2.scatter(
        [orig_c[c, 0]],
        [orig_c[c, 2]],
        [orig_c[c, 4]],
        c="#0F172A",
        marker="*",
        s=240,
        edgecolor="white",
        linewidth=1.2,
        zorder=10,
    )
    ax2.plot(
        [orig_c[c, 0], orig_c[c, 0]],
        [orig_c[c, 2], orig_c[c, 2]],
        [-5, orig_c[c, 4]],
        color=col,
        linestyle="--",
        linewidth=1.3,
        alpha=0.85,
    )

ax2.set_xticks([1, 2, 3, 4, 4.7])
ax2.set_xticklabels(["10", "100", "1k", "10k", "50k"], fontsize=8.5)
ax2.set_xlabel("Fleet Scale (Agents)", fontweight="bold", labelpad=8)
ax2.set_ylabel("Tail Latency P95 (ms)", fontweight="bold", labelpad=8)
ax2.set_zlabel("Traceability Loss (%)", fontweight="bold", labelpad=8)
ax2.set_title(
    "3D Operational Space (Scale x Latency x Trace Loss)",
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
    fontsize=9.5,
)
fig.suptitle(
    "3D K-Means Cluster Topology & Centroids (990 Experimental Cells)",
    fontsize=14,
    fontweight="bold",
    y=0.97,
)
fig.tight_layout(rect=[0, 0.09, 1, 0.94])

out_path = "reports/charts/kmeans_regimes_3d.png"
fig.savefig(out_path)
plt.close(fig)
print(f"[OK] Gráfico K-Means 3D guardado en: {out_path}")
