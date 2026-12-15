import json
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Ellipse

QUERY = """
SELECT
  logging_strategy, otel_strategy, traffic_shape, agents_count,
  ROUND(100 * COUNTIF(NOT correlated AND COALESCE(armor_verdict, "ALLOWED") = "ALLOWED") / NULLIF(COUNTIF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED"), 0), 2) AS trace_loss_pct,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(50)], 2) AS p50_ms,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(95)], 2) AS p95_ms,
  ROUND(APPROX_QUANTILES(IF(COALESCE(armor_verdict, "ALLOWED") = "ALLOWED", latency_ms, NULL), 100)[OFFSET(99)], 2) AS p99_ms
FROM `t-mobile-geap-sbox.telemetry_lab.exp_matrix_110_complete`
GROUP BY logging_strategy, otel_strategy, traffic_shape, agents_count
"""

print("[1/2] Consultando BigQuery y calculando K-Means (k=6) log-normalizado...")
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
            np.log10(float(r["p50_ms"])),
            np.log10(float(r["p95_ms"])),
            np.log10(float(r["p99_ms"])),
            float(r["trace_loss_pct"]),
        ]
        for r in rows
    ],
    dtype=float,
)

mean, std = X_raw.mean(axis=0), np.where(X_raw.std(axis=0) == 0, 1.0, X_raw.std(axis=0))
X = (X_raw - mean) / std
X[:, 4] *= 2.0

np.random.seed(42)
k = 6
centroids = X[np.random.choice(len(X), k, replace=False)].copy()
for _ in range(150):
    labels = np.argmin(
        np.linalg.norm(X[:, None, :] - centroids[None, :, :], axis=2), axis=1
    )
    new_c = np.array(
        [
            X[labels == c].mean(axis=0) if np.any(labels == c) else centroids[c]
            for c in range(k)
        ]
    )
    if np.allclose(centroids, new_c):
        break
    centroids = new_c

X_uw, C_uw = X.copy(), centroids.copy()
X_uw[:, 4] /= 2.0
C_uw[:, 4] /= 2.0
_, S, Vt = np.linalg.svd(X_uw, full_matrices=False)
X_pca3, C_pca3 = X_uw @ Vt[:3].T, C_uw @ Vt[:3].T
var_exp = (S[:3] ** 2) / np.sum(S**2) * 100.0

orig_c = C_uw * std + mean
cluster_meta = {}
for c in range(k):
    loss_c, p95_log, scale_log = orig_c[c, 4], orig_c[c, 2], orig_c[c, 0]
    p95_val = 10**p95_log
    is_w3c = loss_c < 50.0
    if is_w3c:
        if scale_log >= 2.8:
            cluster_meta[c] = (
                "W3C Full — Meseta Óptima Alta Escala",
                "#E20074",
                "^",
                0,
            )
        elif p95_val > 2600 or scale_log >= 1.8:
            cluster_meta[c] = ("W3C Full — Transición & Ráfagas", "#8B5CF6", "s", 2)
        else:
            cluster_meta[c] = ("W3C Full — Operación Baja Escala", "#10B981", "o", 1)
    else:
        if p95_val > 4200:
            cluster_meta[c] = (
                "Broken/Partial — Picos Extremos Cola",
                "#F59E0B",
                "D",
                5,
            )
        elif scale_log >= 2.5:
            cluster_meta[c] = (
                "Broken/Partial — Alta Escala (Ciego)",
                "#2563EB",
                "v",
                3,
            )
        else:
            cluster_meta[c] = (
                "Broken/Partial — Baja Escala (Ciego)",
                "#64748B",
                "x",
                4,
            )

ordered_c = sorted(range(k), key=lambda c: cluster_meta[c][3])


def draw_cov_ellipse(ax, pts2d, col):
    if len(pts2d) < 4:
        return
    cov = np.cov(pts2d, rowvar=False)
    vals, vecs = np.linalg.eigh(cov)
    order = vals.argsort()[::-1]
    vals, vecs = np.maximum(vals[order], 1e-6), vecs[:, order]
    angle = np.degrees(np.arctan2(*vecs[:, 0][::-1]))
    w, h = 2.0 * 1.5 * np.sqrt(vals)
    ell = Ellipse(
        xy=pts2d.mean(axis=0),
        width=w,
        height=h,
        angle=angle,
        edgecolor=col,
        fc=col,
        alpha=0.10,
        lw=1.3,
        ls="--",
    )
    ax.add_patch(ell)


print("[2/2] Construyendo matriz PNG 4x3 (3 planos ortogonales + 9 rotaciones 3D)...")
fig = plt.figure(figsize=(18.5, 22.0), dpi=180)

# FILA 1: 3 Planos Ortogonales (X,Y), (Y,Z), (Z,X)
planes = [
    (
        0,
        1,
        f"X = PC1 ({var_exp[0]:.1f}% Escala & P50)",
        f"Y = PC2 ({var_exp[1]:.1f}% Colas P95/P99)",
        "1. Plano Ortogonal (X, Y)",
    ),
    (
        1,
        2,
        f"Y = PC2 ({var_exp[1]:.1f}% Colas P95/P99)",
        f"Z = PC3 ({var_exp[2]:.1f}% Trazabilidad)",
        "2. Plano Ortogonal (Y, Z)",
    ),
    (
        2,
        0,
        f"Z = PC3 ({var_exp[2]:.1f}% Trazabilidad)",
        f"X = PC1 ({var_exp[0]:.1f}% Escala & P50)",
        "3. Plano Ortogonal (Z, X)",
    ),
]

first_ax = None
for idx, (ix, iy, xl, yl, title) in enumerate(planes, start=1):
    ax = fig.add_subplot(4, 3, idx)
    if first_ax is None:
        first_ax = ax
    for c in ordered_c:
        m = labels == c
        lbl, col, mk, _ = cluster_meta[c]
        pts = X_pca3[m][:, [ix, iy]]
        draw_cov_ellipse(ax, pts, col)
        ax.scatter(
            pts[:, 0],
            pts[:, 1],
            c=col,
            marker=mk,
            s=26,
            alpha=0.78,
            label=f"{lbl} (n={m.sum()})",
        )
        ax.scatter(
            [C_pca3[c, ix]],
            [C_pca3[c, iy]],
            c="#0F172A",
            marker="*",
            s=180,
            edgecolor="white",
            linewidth=0.9,
            zorder=10,
        )
    ax.axhline(0, color="#CBD5E1", lw=0.8, ls=":")
    ax.axvline(0, color="#CBD5E1", lw=0.8, ls=":")
    ax.set_xlabel(xl, fontweight="bold", fontsize=8.5)
    ax.set_ylabel(yl, fontweight="bold", fontsize=8.5)
    ax.set_title(title, fontweight="bold", fontsize=10.5, pad=6)
    ax.grid(True, linestyle="--", alpha=0.3)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

# FILAS 2, 3 y 4: 9 Rotaciones 3D (0° a 320° en pasos de 40°)
views_3d = [
    (18, 0, "4. Vista 3D — Azimut 0° (Frente X-Z)"),
    (22, 40, "5. Vista 3D — Azimut 40°"),
    (26, 80, "6. Vista 3D — Azimut 80° (Lateral Y-Z)"),
    (22, 120, "7. Vista 3D — Azimut 120°"),
    (18, 160, "8. Vista 3D — Azimut 160°"),
    (24, 200, "9. Vista 3D — Azimut 200° (Posterior)"),
    (28, 240, "10. Vista 3D — Azimut 240°"),
    (22, 280, "11. Vista 3D — Azimut 280°"),
    (35, 320, "12. Vista 3D — Azimut 320° (Perspectiva Superior)"),
]

for offset_idx, (elev, azim, title) in enumerate(views_3d, start=4):
    ax3 = fig.add_subplot(4, 3, offset_idx, projection="3d")
    for c in ordered_c:
        m = labels == c
        lbl, col, mk, _ = cluster_meta[c]
        ax3.scatter(
            X_pca3[m, 0], X_pca3[m, 1], X_pca3[m, 2], c=col, marker=mk, s=22, alpha=0.78
        )
        ax3.scatter(
            [C_pca3[c, 0]],
            [C_pca3[c, 1]],
            [C_pca3[c, 2]],
            c="#0F172A",
            marker="*",
            s=160,
            edgecolor="white",
            linewidth=0.9,
            zorder=10,
        )
    ax3.set_xlabel("X (PC1)", fontsize=7.5, fontweight="bold", labelpad=2)
    ax3.set_ylabel("Y (PC2)", fontsize=7.5, fontweight="bold", labelpad=2)
    ax3.set_zlabel("Z (PC3)", fontsize=7.5, fontweight="bold", labelpad=2)
    ax3.tick_params(labelsize=6.5)
    ax3.set_title(title, fontweight="bold", fontsize=10.0, pad=4)
    ax3.view_init(elev=elev, azim=azim)

handles, labels_leg = first_ax.get_legend_handles_labels()
fig.legend(
    handles,
    labels_leg,
    loc="lower center",
    ncol=3,
    frameon=True,
    facecolor="#F8FAFC",
    edgecolor="#CBD5E1",
    fontsize=9.5,
)
fig.suptitle(
    "K-Means (k=6) Complete Spatial Audit: Orthogonal Planes (X,Y), (Y,Z), (Z,X) + 360° 3D Views",
    fontsize=14.5,
    fontweight="bold",
    y=0.992,
)
fig.tight_layout(rect=[0, 0.045, 1, 0.978])

out_png = "reports/charts/kmeans_matrix_4x3_planes_and_360_views.png"
fig.savefig(out_png)
plt.close(fig)
print(f"[OK] Matriz PNG 4x3 guardada en: {out_png}")
