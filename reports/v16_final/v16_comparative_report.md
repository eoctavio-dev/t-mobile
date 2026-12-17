# Reporte Estadístico Final — GEAP v16 (Escala 1k → 20k → 50k Agentes)
- **Generado:** `2026-12-16T16:54:12.788441+00:00`
- **Total de corridas analizadas:** `592`

## 1. Resumen por Fase Experimental (Bootstrap 95% CI)
| Fase | Corridas | Máx. Agentes | P95 Latencia (ms) [IC 95%] | Throughput (RPS) [IC 95%] | Error Rate | Trace Loss |
|---|---:|---:|---:|---:|---:|---:|
| `base_1k` | 377 | 50,000 | 13517.65 [11828.98, 15118.62] | 62.03 [46.31, 80.00] | 0.0289 | 0.6756 |
| `evolutionary_50k` | 49 | 50,000 | 501.06 [412.35, 589.35] | 232.99 [172.62, 305.27] | 0.0000 | 0.0000 |
| `full_factorial_20k` | 166 | 20,000 | 552.71 [517.24, 588.82] | 193.37 [177.91, 209.44] | 0.0000 | 0.0040 |

## 2. Sensibilidad Global de Varianza (Índices de Sobol de 1er Orden)
- **Escala de Agentes (`agents_count`):** `33.17%`
- **Patrón de Tráfico (`traffic_shape`):** `16.36%`
- **Inyección de Fallos (`fault_mode`):** `0.00%`
- **Interacciones de Orden Superior / Residual:** `50.47%`

## 3. Ley Universal de Escalabilidad (USL — Gunther) por Patrón de Tráfico
| Traffic Shape | Contención (σ) | Coherencia (κ) | N* Óptimo (Agentes) | X_max (RPS) | R² Ajuste |
|---|---:|---:|---:|---:|---:|
| `adversarial_wave` | 0.000000 | 0.00000000 | 50,000.0 | 830.00 | 1.0000 |
| `double_tap_burst` | 0.000000 | 0.00000000 | 50,000.0 | 829.36 | 1.0000 |
| `flash_crowd_storm` | 0.000000 | 0.00000000 | 50,000.0 | 827.02 | 0.9999 |
| `heavy_tail_pareto` | 0.000000 | 0.00000000 | 50,000.0 | 828.46 | 1.0000 |
| `otel_drift_oscillation` | 0.000000 | 0.00000000 | 50,000.0 | 830.22 | 1.0000 |
| `periodic_cron_spikes` | 0.000000 | 0.00000000 | 50,000.0 | 830.23 | 1.0000 |
| `random_brownian` | 0.000000 | 0.00000000 | 50,000.0 | 833.33 | 1.0000 |
| `random_walk_markov` | 0.000000 | 0.00000000 | 50,000.0 | 830.39 | 1.0000 |
| `sawtooth_ramp` | 0.000008 | 0.00000000 | 50,000.0 | 593.95 | 0.9165 |
| `sinusoidal_diurnal` | 0.000000 | 0.00000000 | 50,000.0 | 828.98 | 1.0000 |
| `uniform_steady` | 0.000000 | 0.00000000 | 50,000.0 | 830.93 | 1.0000 |

## 4. Ranking Multi-Objetivo Pareto + TOPSIS (Top 15 Regímenes)
| Rank | Pareto | Traffic Shape | Fault Mode | Rate | Corridas | P95 (ms) | Throughput (RPS) | Error Rate | TOPSIS |
|---:|:---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | ★ | `random_brownian` | `none` | 0.00 | 26 | 894.26 | 177.80 | 0.0000 | **0.9855** |
| 2 | ★ | `uniform_steady` | `none` | 0.00 | 106 | 2108.23 | 155.94 | 0.0087 | **0.8349** |
| 3 | — | `random_walk_markov` | `none` | 0.00 | 46 | 4881.48 | 107.82 | 0.0140 | **0.6708** |
| 4 | — | `otel_drift_oscillation` | `none` | 0.00 | 50 | 4453.90 | 100.47 | 0.0162 | **0.6460** |
| 5 | — | `adversarial_wave` | `none` | 0.00 | 53 | 4782.03 | 95.68 | 0.0183 | **0.6174** |
| 6 | — | `periodic_cron_spikes` | `none` | 0.00 | 50 | 10813.15 | 100.47 | 0.0162 | **0.4760** |
| 7 | — | `heavy_tail_pareto` | `none` | 0.00 | 50 | 10651.73 | 100.32 | 0.0250 | **0.3867** |
| 8 | — | `sinusoidal_diurnal` | `none` | 0.00 | 54 | 11495.96 | 95.36 | 0.0233 | **0.3748** |
| 9 | — | `double_tap_burst` | `none` | 0.00 | 50 | 14076.89 | 100.40 | 0.0205 | **0.3287** |
| 10 | — | `sawtooth_ramp` | `none` | 0.00 | 54 | 15394.08 | 100.53 | 0.0259 | **0.2233** |
| 11 | — | `flash_crowd_storm` | `none` | 0.00 | 53 | 19545.14 | 95.42 | 0.0338 | **0.0188** |
