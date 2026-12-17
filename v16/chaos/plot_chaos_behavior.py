#!/usr/bin/env python3
import html
import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from v16.chaos.chaos_controller import (
    ARCHITECTURE_PROFILES,
    CHAOS_SCENARIO_CATALOG,
    ChaosController,
    build_scenario_events,
)
from v16.chaos.resilience_metrics import compute_run_resilience_metrics

MODE_COLORS: Dict[str, str] = {
    "weibull_lognormal": "#2563eb",
    "hawkes": "#d97706",
    "ctmc": "#7c3aed",
    "correlated": "#dc2626",
    "cascade": "#059669",
    "deterministic": "#475569",
}

ARCH_COLORS: Dict[str, str] = {
    "centralized_sinks__broken_otel__bq_direct": "#dc2626",
    "centralized_sinks__broken_otel__bq_pubsub": "#f87171",
    "centralized_sinks__partial_otel__bq_pubsub": "#fb923c",
    "centralized_sinks__w3c_full_otel__bq_pubsub": "#f59e0b",
    "decentralized_sinks__broken_otel__bq_pubsub": "#a855f7",
    "decentralized_sinks__partial_otel__bq_pubsub": "#8b5cf6",
    "decentralized_sinks__w3c_full_otel__bq_direct": "#6366f1",
    "decentralized_sinks__w3c_full_otel__bq_pubsub": "#3b82f6",
    "hybrid_log_views__broken_otel__bq_pubsub": "#14b8a6",
    "hybrid_log_views__partial_otel__bq_pubsub": "#34d399",
    "hybrid_log_views__w3c_full_otel__bq_direct": "#059669",
    "hybrid_log_views__w3c_full_otel__bq_pubsub": "#10b981",
}
SCENARIO_LABELS: Dict[str, str] = {
    "01_ablation_cpu_saturation": "01. Ablación: Saturación CPU (Weibull)",
    "02_ablation_ram_saturation": "02. Ablación: Saturación RAM (Weibull)",
    "03_ablation_network_latency": "03. Ablación: Latencia de Red (Weibull + Jitter)",
    "04_ablation_packet_loss": "04. Ablación: Pérdida de Paquetes (Gilbert-Elliott)",
    "05_ablation_otel_drop": "05. Ablación: Caída OTel Collector (CTMC)",
    "06_ablation_mcp_interruption": "06. Ablación: Interrupción MCP (CTMC 3 estados)",
    "07_ablation_instance_crash": "07. Ablación: Caída de Instancia / Cold Start",
    "08_ablation_event_duplication": "08. Ablación: Duplicación de Eventos (Hawkes)",
    "09_ablation_traffic_spike": "09. Ablación: Picos de Tráfico Auto-Excitados (Hawkes)",
    "10_compound_correlated_cascade": "10. Compuesto: Fallos Correlacionados + Cascada en Grafo",
    "11_extreme_catastrophic_cascade": "11. Extremo: Cascada Catastrófica Multi-Vector",
    "12_ablation_disk_io_throttle": "12. Ablación: Estrangulamiento Disco / IOPS",
    "13_ablation_rate_limit_429_storm": "13. Ablación: Tormenta Cuotas HTTP 429 (Hawkes)",
    "14_gray_failure_slow_drain": "14. Gray Failure: Degradación Silenciosa (Brownout)",
    "15_recovery_thundering_herd": "15. Estampida de Reconexión (Thundering Herd)",
    "16_split_brain_trace_orphan": "16. Partición Asimétrica / Trazas Huérfanas",
    "17_memory_leak_gradual_fatigue": "17. Fuga Progresiva de Memoria (Software Aging)",
    "18_multi_wave_diurnal_chaos": "18. Doble Ola Diurna y Prueba de Histéresis",
}


def build_chaos_behavior_dashboard(
    out_html: Path = Path("reports/chaos_benchmark/chaos_noise_and_dynamics_dashboard.html"),
    seeds: List[int] = None,
    horizon_s: float = 120.0,
) -> str:
    seeds = seeds or [101, 202, 303]
    controller = ChaosController(dry_run=True)

    manifests = sorted(Path("reports/chaos_benchmark/manifests").glob("chaos_manifest_*_seed_*.json"))
    mode_counts: Counter = Counter()
    intensities: List[float] = []
    durations: List[float] = []

    for mpath in manifests:
        evs = json.loads(mpath.read_text(encoding="utf-8"))
        for e in evs:
            mode_counts[e["generation_mode"]] += 1
            intensities.append(float(e["intensity"]))
            durations.append(float(e["duration_s"]))

    # Precalcular trayectorias de las 9 arquitecturas para los 18 escenarios y semillas seleccionadas
    dataset: Dict[str, Any] = {}
    for sc_id in CHAOS_SCENARIO_CATALOG:
        dataset[sc_id] = {}
        for sd in seeds:
            evs = build_scenario_events(sc_id, seed=sd, horizon_s=horizon_s)
            sched_dicts = [
                {
                    "event_id": e.event_id,
                    "fault_type": e.fault_type,
                    "target_component": e.target_component,
                    "start_offset_s": e.start_offset_s,
                    "duration_s": e.duration_s,
                    "intensity": e.intensity,
                    "generation_mode": e.generation_mode,
                }
                for e in evs
            ]
            arch_series: Dict[str, Any] = {}
            arch_summary: Dict[str, Any] = {}
            for arch, prof in ARCHITECTURE_PROFILES.items():
                ts = controller.simulate_dynamical_trajectory(arch, evs, horizon_s=horizon_s, base_rps=900.0, seed=sd)
                cum_emit = 0.0
                cum_pers = 0.0
                compact_ts = []
                for pt in ts:
                    cum_emit += pt["traces_emitted"]
                    cum_pers += pt["traces_persisted"]
                    loss_pct = max(0.0, (1.0 - (cum_pers / max(cum_emit, 1.0))) * 100.0)
                    compact_ts.append({
                        "t": int(pt["t_s"]),
                        "p95": pt["p95_ms"],
                        "bk": pt["pending_backlog"],
                        "tl": round(loss_pct, 2),
                        "thr": pt["throughput_rps"],
                    })
                arch_series[arch] = compact_ts
                arch_summary[arch] = compute_run_resilience_metrics(
                    ts, sched_dicts, infra_cost_usd_per_hour=prof["cost_usd_per_hour"]
                )
            dataset[sc_id][str(sd)] = {
                "events": sched_dicts,
                "series": arch_series,
                "summary": arch_summary,
            }

    avg_int = sum(intensities) / max(len(intensities), 1)
    avg_dur = sum(durations) / max(len(durations), 1)

    scenario_options = "\n".join(
        f'<option value="{sc}">{html.escape(SCENARIO_LABELS.get(sc, sc))}</option>'
        for sc in CHAOS_SCENARIO_CATALOG
    )
    seed_options = "\n".join(f'<option value="{sd}">Semilla {sd}</option>' for sd in seeds)

    arch_toggles = []
    for arch, col in ARCH_COLORS.items():
        family = arch.split("_")[0]
        arch_toggles.append(
            f'<label data-family="{family}" style="display:inline-flex;align-items:center;gap:6px;padding:5px 9px;background:#1e293b;border:1px solid #334155;border-radius:6px;cursor:pointer;font-size:12px;">'
            f'<input type="checkbox" class="arch-chk" value="{arch}" checked onchange="renderAll()"/>'
            f'<span style="width:12px;height:12px;border-radius:2px;background:{col};display:inline-block;"></span>'
            f'<code>{arch}</code></label>'
        )

    mode_badges = " ".join(
        f'<span style="display:inline-flex;align-items:center;gap:5px;margin-right:12px;font-size:12px;">'
        f'<span style="width:10px;height:10px;border-radius:2px;background:{col};display:inline-block;"></span>{m} ({mode_counts.get(m,0)})</span>'
        for m, col in MODE_COLORS.items()
    )

    doc = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8"/>
  <title>GEAP v16 — Dashboard Interactivo de Caos por las 9 Arquitecturas</title>
  <style>
    body {{ background:#020617; color:#e2e8f0; font-family:system-ui,-apple-system,sans-serif; max-width:1180px; margin:20px auto; padding:0 16px; }}
    .card {{ background:#0f172a; border:1px solid #1e293b; border-radius:10px; padding:16px; margin-bottom:16px; }}
    select, button {{ background:#1e293b; color:#f8fafc; border:1px solid #334155; border-radius:6px; padding:6px 10px; font-size:13px; cursor:pointer; }}
    button:hover {{ background:#334155; }}
    table {{ width:100%; border-collapse:collapse; font-size:12px; margin-top:8px; }}
    th, td {{ padding:7px 8px; border-bottom:1px solid #1e293b; text-align:right; }}
    th:first-child, td:first-child {{ text-align:left; }}
    .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
    @media (max-width: 900px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  </style>
</head>
<body>
  <h1 style="margin:0 0 6px 0;font-size:22px;">GEAP v16 — Comportamiento Dinámico de las 9 Arquitecturas bajo Caos Estocástico</h1>
  <p style="color:#94a3b8;font-size:13px;margin:0 0 14px 0;">
    Matriz ortogonal GEAP: <b>12 combinaciones (Gobernanza × OTel × BQ Sink)</b> × <b>18 escenarios</b> | Manifiestos auditados: <b>{len(manifests)}</b> | Eventos totales: <b>{len(intensities)}</b> | Intensidad media: <b>{avg_int:.3f}</b> | Duración media: <b>{avg_dur:.2f}s</b>
  </p>

  <div class="card">
    <div style="display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:12px;">
      <div>
        <label style="font-size:12px;color:#94a3b8;display:block;margin-bottom:3px;">Escenario de Caos (18 disponibles)</label>
        <select id="scSelect" onchange="renderAll()">{scenario_options}</select>
      </div>
      <div>
        <label style="font-size:12px;color:#94a3b8;display:block;margin-bottom:3px;">Semilla Estocástica</label>
        <select id="seedSelect" onchange="renderAll()">{seed_options}</select>
      </div>
      <div style="margin-left:auto;display:flex;gap:6px;flex-wrap:wrap;align-items:flex-end;">
        <button onclick="setFamily('all')">Todas (12)</button>
        <button onclick="setFamily('key3')">3 Clave (Peor / Intermedia / Ganadora)</button>
        <button onclick="setFamily('hybrid_log_views')">Solo hybrid_log_views (4)</button>
        <button onclick="setFamily('decentralized_sinks')">Solo decentralized_sinks (4)</button>
        <button onclick="setFamily('centralized_sinks')">Solo centralized_sinks (4)</button>
      </div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
      {"".join(arch_toggles)}
    </div>
    <div style="border-top:1px solid #1e293b;padding-top:8px;">
      <span style="font-size:12px;color:#94a3b8;margin-right:8px;">Procesos Estocásticos:</span>{mode_badges}
    </div>
  </div>

  <div class="card">
    <h2 style="margin:0 0 6px 0;font-size:16px;" id="scHeader">1. Perfil Temporal del Ruido Inyectado (0–120s)</h2>
    <p id="scStats" style="margin:0 0 10px 0;color:#94a3b8;font-size:12px;"></p>
    <div id="timelineBox"></div>
  </div>

  <div class="grid2">
    <div class="card">
      <h3 style="margin:0 0 8px 0;font-size:15px;">2. Respuesta Dinámica: Latencia P95 (ms)</h3>
      <div id="p95Box"></div>
    </div>
    <div class="card">
      <h3 style="margin:0 0 8px 0;font-size:15px;">3. Dinámica de Colas: Eventos Pendientes (Backlog)</h3>
      <div id="bkBox"></div>
    </div>
  </div>

  <div class="grid2">
    <div class="card">
      <h3 style="margin:0 0 8px 0;font-size:15px;">4. Observabilidad: Pérdida Acumulada de Trazas (%)</h3>
      <div id="tlBox"></div>
    </div>
    <div class="card">
      <h3 style="margin:0 0 8px 0;font-size:15px;">5. Comparativa Cuantitativa en el Escenario Seleccionado</h3>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Arquitectura</th>
              <th>Resiliencia</th>
              <th>MTTR (s)</th>
              <th>Disp. SLA</th>
              <th>Pérd. Trazas</th>
              <th>Recup. Cola</th>
              <th>Costo/10k</th>
            </tr>
          </thead>
          <tbody id="metricsBody"></tbody>
        </table>
      </div>
    </div>
  </div>

<script>
const DATA = {json.dumps(dataset)};
const ARCH_COLORS = {json.dumps(ARCH_COLORS)};
const MODE_COLORS = {json.dumps(MODE_COLORS)};
const HORIZON = {int(horizon_s)};

function setFamily(fam) {{
  const key3 = new Set([
    'centralized_sinks__broken_otel__bq_direct',
    'decentralized_sinks__w3c_full_otel__bq_direct',
    'hybrid_log_views__w3c_full_otel__bq_pubsub'
  ]);
  document.querySelectorAll('.arch-chk').forEach(chk => {{
    if (fam === 'all') chk.checked = true;
    else if (fam === 'key3') chk.checked = key3.has(chk.value);
    else chk.checked = chk.value.startsWith(fam);
  }});
  renderAll();
}}

function selectedArchs() {{
  return Array.from(document.querySelectorAll('.arch-chk:checked')).map(c => c.value);
}}

function renderTimeline(events) {{
  const w = 1100, rowH = 24, left = 240, top = 24;
  const h = top + Math.max(1, events.length) * rowH + 30;
  const sx = (w - left - 35) / HORIZON;
  let svg = `<svg viewBox="0 0 ${{w}} ${{h}}" width="100%" style="background:#020617;border-radius:6px;font-family:monospace;">`;
  for (let s = 0; s <= HORIZON; s += 15) {{
    const x = left + s * sx;
    svg += `<line x1="${{x}}" y1="${{top-6}}" x2="${{x}}" y2="${{h-22}}" stroke="#1e293b" stroke-width="1"/>`;
    svg += `<text x="${{x}}" y="${{h-7}}" fill="#94a3b8" font-size="11" text-anchor="middle">${{s}}s</text>`;
  }}
  events.forEach((ev, i) => {{
    const y = top + i * rowH;
    const x = left + ev.start_offset_s * sx;
    const bw = Math.max(3, ev.duration_s * sx);
    const col = MODE_COLORS[ev.generation_mode] || '#38bdf8';
    const op = (0.45 + 0.55 * Math.min(1, ev.intensity)).toFixed(2);
    svg += `<text x="${{left-8}}" y="${{y+14}}" fill="#cbd5e1" font-size="11" text-anchor="end">${{ev.fault_type}} (${{ev.target_component}})</text>`;
    svg += `<rect x="${{x}}" y="${{y+3}}" width="${{bw}}" height="15" rx="3" fill="${{col}}" fill-opacity="${{op}}"><title>${{ev.event_id}} | ${{ev.generation_mode}} | int=${{ev.intensity}}</title></rect>`;
    svg += `<text x="${{x+bw+4}}" y="${{y+14}}" fill="#94a3b8" font-size="10">${{ev.intensity.toFixed(2)}}</text>`;
  }});
  svg += `</svg>`;
  document.getElementById('timelineBox').innerHTML = svg;
}}

function renderLineChart(containerId, seriesMap, archs, key, unitLabel) {{
  const w = 540, h = 240, left = 62, right = 16, top = 18, bot = 30;
  const pw = w - left - right, ph = h - top - bot;
  let maxVal = 1.0;
  archs.forEach(a => {{
    (seriesMap[a] || []).forEach(pt => {{ if (pt[key] > maxVal) maxVal = pt[key]; }});
  }});
  maxVal = Math.max(maxVal * 1.1, 1.0);

  let svg = `<svg viewBox="0 0 ${{w}} ${{h}}" width="100%" style="background:#020617;border-radius:6px;font-family:monospace;">`;
  for (let i = 0; i <= 4; i++) {{
    const frac = i / 4;
    const y = top + ph * (1 - frac);
    const val = maxVal * frac;
    const fmt = maxVal < 20 ? val.toFixed(1) : Math.round(val);
    svg += `<line x1="${{left}}" y1="${{y}}" x2="${{w-right}}" y2="${{y}}" stroke="#1e293b" stroke-width="1"/>`;
    svg += `<text x="${{left-6}}" y="${{y+4}}" fill="#94a3b8" font-size="10" text-anchor="end">${{fmt}}</text>`;
  }}
  for (let s = 0; s <= HORIZON; s += 20) {{
    const x = left + (s / HORIZON) * pw;
    svg += `<text x="${{x}}" y="${{h-9}}" fill="#94a3b8" font-size="10" text-anchor="middle">${{s}}s</text>`;
  }}
  archs.forEach(a => {{
    const pts = (seriesMap[a] || []).map(pt => {{
      const px = left + (pt.t / HORIZON) * pw;
      const py = top + ph * (1 - Math.min(1, pt[key] / maxVal));
      return `${{px.toFixed(1)}},${{py.toFixed(1)}}`;
    }}).join(' ');
    svg += `<polyline fill="none" stroke="${{ARCH_COLORS[a] || '#38bdf8'}}" stroke-width="2" points="${{pts}}"/>`;
  }});
  svg += `<text x="${{left+6}}" y="${{top+12}}" fill="#94a3b8" font-size="11">${{unitLabel}}</text></svg>`;
  document.getElementById(containerId).innerHTML = svg;
}}

function renderAll() {{
  const sc = document.getElementById('scSelect').value;
  const sd = document.getElementById('seedSelect').value;
  const archs = selectedArchs();
  const entry = DATA[sc][sd];
  const casc = entry.events.filter(e => e.generation_mode === 'cascade').length;
  document.getElementById('scStats').innerHTML = `Eventos totales: <b>${{entry.events.length}}</b> (Raíz: <b>${{entry.events.length - casc}}</b> | Cascada propagada: <b>${{casc}}</b>)`;
  renderTimeline(entry.events);
  renderLineChart('p95Box', entry.series, archs, 'p95', 'ms');
  renderLineChart('bkBox', entry.series, archs, 'bk', 'eventos');
  renderLineChart('tlBox', entry.series, archs, 'tl', '% trazas perdidas');

  const sorted = [...archs].sort((a, b) => entry.summary[b].resilience_index - entry.summary[a].resilience_index);
  document.getElementById('metricsBody').innerHTML = sorted.map(a => {{
    const m = entry.summary[a];
    const col = ARCH_COLORS[a];
    return `<tr>
      <td><span style="display:inline-block;width:9px;height:9px;background:${{col}};margin-right:6px;border-radius:2px;"></span><code>${{a}}</code></td>
      <td><b>${{m.resilience_index.toFixed(4)}}</b></td>
      <td>${{m.mttr_s.toFixed(1)}}s</td>
      <td>${{(m.availability*100).toFixed(1)}}%</td>
      <td>${{(m.trace_loss_rate*100).toFixed(2)}}%</td>
      <td>${{(m.backlog_recovery_ratio*100).toFixed(1)}}%</td>
      <td>$${{m.cost_per_10k_events_usd.toFixed(4)}}</td>
    </tr>`;
  }}).join('');
}}

document.getElementById('scSelect').value = '10_compound_correlated_cascade';
renderAll();
</script>
</body>
</html>
"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(doc, encoding="utf-8")
    return str(out_html)


if __name__ == "__main__":
    print(f"Dashboard interactivo de 9 arquitecturas generado en: {build_chaos_behavior_dashboard()}")
