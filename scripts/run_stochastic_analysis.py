import itertools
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
ORDER BY logging_strategy, otel_strategy, traffic_shape, agents_count ASC
"""

print("[1/3] Extrayendo datos experimentales de BigQuery para modelado estocástico...")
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

# Agrupar por combinación arquitectónica
arch_groups = {}
for r in rows:
    key = f"{r['logging_strategy']} + {r['otel_strategy']}"
    arch_groups.setdefault(key, []).append(r)

# -------------------------------------------------------------------------
# 1. SIMULACIÓN DE MONTE CARLO (10,000 escenarios ponderados por tráfico real)
# -------------------------------------------------------------------------
np.random.seed(42)
n_mc = 10000
# Pesos realistas de operación diaria (mayor peso a tráfico estable/diurno, menor a tormentas extremas)
shape_weights = {
    "uniform_steady": 0.22,
    "sinusoidal_diurnal": 0.22,
    "random_brownian": 0.12,
    "random_walk_markov": 0.10,
    "otel_drift_oscillation": 0.08,
    "periodic_cron_spikes": 0.07,
    "double_tap_burst": 0.06,
    "heavy_tail_pareto": 0.05,
    "sawtooth_ramp": 0.04,
    "flash_crowd_storm": 0.02,
    "adversarial_wave": 0.02,
}

mc_results = {}
print(
    "\n[2/3] Resultados Estocásticos (Monte Carlo 10,000 iteraciones & Cadena de Markov):"
)
print("-" * 98)
for arch, recs in sorted(arch_groups.items()):
    # Filtrar operación productiva (500 a 50,000 agentes) para Monte Carlo operativo
    prod_recs = [x for x in recs if int(x["agents_count"]) >= 500] or recs
    weights = np.array(
        [shape_weights.get(x["traffic_shape"], 0.05) for x in prod_recs], dtype=float
    )
    weights /= weights.sum()

    idx_sample = np.random.choice(len(prod_recs), size=n_mc, p=weights)
    # Perturbación estocástica log-normal alrededor del P95 observado de cada celda
    base_p95 = np.array([float(prod_recs[i]["p95_ms"]) for i in idx_sample])
    sim_p95 = base_p95 * np.random.lognormal(mean=0.0, sigma=0.08, size=n_mc)
    sim_loss = np.array([float(prod_recs[i]["trace_loss_pct"]) for i in idx_sample])

    sla_ok_prob = np.mean((sim_p95 <= 2500.0) & (sim_loss <= 5.0)) * 100.0
    var_99 = np.percentile(sim_p95, 99)
    cvar_99 = np.mean(sim_p95[sim_p95 >= var_99])

    # ---------------------------------------------------------------------
    # 2. CADENA DE MARKOV DISCRETA (Transiciones entre estados a lo largo de la escala)
    # Estados: 0=Óptimo (P95<=2500 & Loss<5%), 1=Cola Elevada (P95>2500 & Loss<5%), 2=Ceguera/Fallo (Loss>=5%)
    # ---------------------------------------------------------------------
    by_shape = {}
    for x in recs:
        by_shape.setdefault(x["traffic_shape"], []).append(x)

    T = np.zeros((3, 3), dtype=float)
    for seq in by_shape.values():
        seq_sorted = sorted(seq, key=lambda z: int(z["agents_count"]))
        states = []
        for z in seq_sorted:
            if float(z["trace_loss_pct"]) >= 5.0:
                states.append(2)
            elif float(z["p95_ms"]) > 2500.0:
                states.append(1)
            else:
                states.append(0)
        for s1, s2 in itertools.pairwise(states):
            T[s1, s2] += 1.0

    # Suavizado de Laplace para ergodicidad y cálculo de distribución estacionaria pi * T = pi
    T_prob = (T + 0.01) / (T + 0.01).sum(axis=1, keepdims=True)
    eigvals, eigvecs = np.linalg.eig(T_prob.T)
    stat_idx = np.argmin(np.abs(eigvals - 1.0))
    pi = np.real(eigvecs[:, stat_idx])
    pi = np.maximum(pi, 0)
    pi /= pi.sum()

    mc_results[arch] = {
        "sim_p95": sim_p95,
        "sla_ok_prob": sla_ok_prob,
        "var_99": var_99,
        "cvar_99": cvar_99,
        "pi": pi * 100.0,
    }
    print(
        f"{arch:<42} | SLA+Trace OK={sla_ok_prob:>5.1f}% | VaR99={var_99:>7.1f}ms | CVaR99={cvar_99:>7.1f}ms | Markov[Opt={pi[0] * 100:>4.1f}%, Deg={pi[1] * 100:>4.1f}%, Blind={pi[2] * 100:>4.1f}%]"
    )
print("-" * 98)

# -------------------------------------------------------------------------
# 3. VISUALIZACIÓN EJECUTIVA ESTOCÁSTICA (3 Paneles)
# -------------------------------------------------------------------------
print("[3/3] Generando gráfica estocástica PNG...")
fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(19, 6.4), dpi=180)

# Panel 1: Densidad Monte Carlo de Latencia P95 para las 3 arquitecturas W3C Full vs Broken
focus_archs = [
    (
        "hybrid_log_views + w3c_full_otel",
        "Hybrid Log Views + W3C Full (Target)",
        "#E20074",
        "-",
    ),
    (
        "centralized_sinks + w3c_full_otel",
        "Centralized Sinks + W3C Full",
        "#2563EB",
        "--",
    ),
    (
        "decentralized_sinks + w3c_full_otel",
        "Decentralized Sinks + W3C Full",
        "#10B981",
        "-.",
    ),
    (
        "hybrid_log_views + broken_otel",
        "Hybrid Log Views + Broken OTel",
        "#64748B",
        ":",
    ),
]
bins = np.linspace(1000, 4500, 55)
for key, lbl, col, ls in focus_archs:
    if key in mc_results:
        vals = mc_results[key]["sim_p95"]
        hist, edges = np.histogram(vals, bins=bins, density=True)
        centers = 0.5 * (edges[:-1] + edges[1:])
        ax1.plot(
            centers, hist * 1000, color=col, linestyle=ls, linewidth=2.2, label=lbl
        )

ax1.axvline(
    2500,
    color="#EF4444",
    linestyle="--",
    linewidth=1.3,
    label="Umbral SLA Latencia (2,500 ms)",
)
ax1.set_xlabel("Simulated Tail Latency P95 (ms)", fontweight="bold")
ax1.set_ylabel("Probability Density (x10⁻³)", fontweight="bold")
ax1.set_title("1. Monte Carlo Latency PDF (10,000 Runs)", fontweight="bold")
ax1.legend(fontsize=8.0, loc="upper right")
ax1.grid(True, linestyle="--", alpha=0.3)
ax1.spines["top"].set_visible(False)
ax1.spines["right"].set_visible(False)

# Panel 2: Probabilidad Conjunta de Cumplimiento SLA + Trazabilidad (Monte Carlo)
all_keys = sorted(mc_results.keys())
short_labels = [
    k.replace("hybrid_log_views", "Hybrid")
    .replace("centralized_sinks", "Central")
    .replace("decentralized_sinks", "Decent")
    .replace("w3c_full_otel", "W3C")
    .replace("partial_otel", "Partial")
    .replace("broken_otel", "Broken")
    for k in all_keys
]
sla_probs = [mc_results[k]["sla_ok_prob"] for k in all_keys]
bar_cols = [
    "#E20074" if "Hybrid + W3C" in l else ("#2563EB" if "W3C" in l else "#94A3B8")
    for l in short_labels
]

bars = ax2.barh(short_labels, sla_probs, color=bar_cols, alpha=0.9)
ax2.set_xlim(0, 112)
ax2.set_xlabel(
    "Joint Compliance Probability: P(P95 ≤ 2.5s & Trace OK) %", fontweight="bold"
)
ax2.set_title("2. Stochastic SLA + Observability Reliability", fontweight="bold")
for b, val in zip(bars, sla_probs):
    ax2.text(
        val + 1.5,
        b.get_y() + b.get_height() / 2,
        f"{val:.1f}%",
        va="center",
        fontsize=8.5,
        fontweight="bold",
    )
ax2.grid(True, axis="x", linestyle="--", alpha=0.3)
ax2.spines["top"].set_visible(False)
ax2.spines["right"].set_visible(False)

# Panel 3: Distribución Estacionaria de Estados de Markov (Barras apiladas)
pi_opt = [mc_results[k]["pi"][0] for k in all_keys]
pi_deg = [mc_results[k]["pi"][1] for k in all_keys]
pi_bld = [mc_results[k]["pi"][2] for k in all_keys]

ax3.barh(short_labels, pi_opt, color="#10B981", label="Estado S1: Óptimo & Trazable")
ax3.barh(
    short_labels,
    pi_deg,
    left=pi_opt,
    color="#F59E0B",
    label="Estado S2: Degradación Cola (>2.5s)",
)
ax3.barh(
    short_labels,
    pi_bld,
    left=np.array(pi_opt) + np.array(pi_deg),
    color="#EF4444",
    label="Estado S3: Ceguera Trazabilidad",
)
ax3.set_xlim(0, 100)
ax3.set_xlabel("Steady-State Time Share (%)", fontweight="bold")
ax3.set_title("3. Markov Chain Stationary Regime Distribution", fontweight="bold")
ax3.legend(fontsize=8.0, loc="lower right", frameon=True, facecolor="white")
ax3.grid(True, axis="x", linestyle="--", alpha=0.3)
ax3.spines["top"].set_visible(False)
ax3.spines["right"].set_visible(False)

fig.suptitle(
    "Stochastic Evaluation: Monte Carlo Simulation, Tail Risk (VaR/CVaR) & Markov Chains",
    fontsize=13.5,
    fontweight="bold",
    y=0.99,
)
fig.tight_layout(rect=[0, 0, 1, 0.95])
out_path = "reports/charts/stochastic_analysis_mc_markov_evt.png"
fig.savefig(out_path)
plt.close(fig)
print(f"[OK] Gráfica estocástica guardada en: {out_path}")
