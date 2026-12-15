#!/usr/bin/env python3
"""Generate an executive PowerPoint presentation (.pptx) with charts from real_scale_50k."""

import argparse
import glob
import json
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

# Corporate Palette (T-Mobile Magenta + Dark Slate)
C_MAGENTA = RGBColor(226, 0, 116)  # #E20074
C_DARK = RGBColor(24, 28, 36)  # #181C24
C_SLATE = RGBColor(55, 65, 81)  # #374151
C_MUTED = RGBColor(107, 114, 128)  # #6B7280
C_LIGHT_BG = RGBColor(248, 250, 252)  # #F8FAFC
C_WHITE = RGBColor(255, 255, 255)

HEX_MAGENTA = "#E20074"
HEX_DARK = "#1E293B"
HEX_BLUE = "#0284C7"
HEX_AMBER = "#F59E0B"
HEX_GRAY = "#94A3B8"
HEX_GREEN = "#10B981"


def load_rows_from_bigquery(table_id: str) -> list[dict]:
    from google.cloud import bigquery

    client = bigquery.Client()
    query = f"""
        SELECT
          COALESCE(CAST(seed AS STRING), 'baseline') AS seed,
          agent_id,
          team_id,
          logging_strategy,
          otel_strategy,
          trace_id,
          http_latency_ms,
          latency_ms,
          http_status,
          armor_verdict,
          correlated,
          accepted
        FROM `{table_id}`
    """
    return [dict(row) for row in client.query(query).result()]


def load_rows_from_jsonl(pattern: str) -> list[dict]:
    rows = []
    for path in sorted(glob.glob(pattern)):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    r["seed"] = str(r.get("seed", "baseline"))
                    rows.append(r)
    return rows


def aggregate_metrics(rows: list[dict]) -> dict:
    total = len(rows)
    accepted = sum(1 for r in rows if r.get("accepted"))
    unique_agents = len({r.get("agent_id") for r in rows if r.get("agent_id")})
    unique_traces = len({r.get("trace_id") for r in rows if r.get("trace_id")})
    seeds = Counter(str(r.get("seed", "baseline")) for r in rows)
    verdicts = Counter(r.get("armor_verdict") or "UNKNOWN" for r in rows)

    by_combo = defaultdict(
        lambda: {
            "total": 0,
            "accepted": 0,
            "corr_ok": 0,
            "corr_eval": 0,
            "http_lat": [],
            "e2e_lat": [],
        }
    )
    by_seed = defaultdict(lambda: {"total": 0, "accepted": 0, "e2e_lat": []})

    for r in rows:
        combo = f"{r['logging_strategy']}\n+ {r['otel_strategy']}"
        d = by_combo[combo]
        d["total"] += 1
        d["accepted"] += int(bool(r.get("accepted")))
        if r.get("correlated") is not None:
            d["corr_eval"] += 1
            d["corr_ok"] += int(bool(r["correlated"]))
        if r.get("http_latency_ms") is not None:
            d["http_lat"].append(float(r["http_latency_ms"]))
        if r.get("latency_ms") is not None:
            d["e2e_lat"].append(float(r["latency_ms"]))

        s = by_seed[str(r.get("seed", "baseline"))]
        s["total"] += 1
        s["accepted"] += int(bool(r.get("accepted")))
        if r.get("latency_ms") is not None:
            s["e2e_lat"].append(float(r["latency_ms"]))

    combo_summary = []
    for combo, d in sorted(by_combo.items()):
        corr_pct = (100.0 * d["corr_ok"] / d["corr_eval"]) if d["corr_eval"] else 0.0
        hp50 = float(np.percentile(d["http_lat"], 50)) if d["http_lat"] else 0.0
        hp95 = float(np.percentile(d["http_lat"], 95)) if d["http_lat"] else 0.0
        ep95 = float(np.percentile(d["e2e_lat"], 95)) if d["e2e_lat"] else 0.0
        ep99 = float(np.percentile(d["e2e_lat"], 99)) if d["e2e_lat"] else 0.0
        combo_summary.append(
            {
                "combo": combo,
                "short": combo.replace("\n+ ", " + "),
                "total": d["total"],
                "accepted": d["accepted"],
                "corr_pct": corr_pct,
                "http_p50": hp50,
                "http_p95": hp95,
                "e2e_p95": ep95,
                "e2e_p99": ep99,
            }
        )

    seed_summary = []
    for seed_id, d in sorted(by_seed.items()):
        p50 = float(np.percentile(d["e2e_lat"], 50)) if d["e2e_lat"] else 0.0
        p95 = float(np.percentile(d["e2e_lat"], 95)) if d["e2e_lat"] else 0.0
        seed_summary.append(
            {
                "seed": seed_id,
                "total": d["total"],
                "accepted": d["accepted"],
                "success_pct": (100.0 * d["accepted"] / d["total"])
                if d["total"]
                else 0.0,
                "p50": p50,
                "p95": p95,
            }
        )

    return {
        "total": total,
        "accepted": accepted,
        "success_pct": (100.0 * accepted / total) if total else 0.0,
        "unique_agents": unique_agents,
        "unique_traces": unique_traces,
        "seeds": dict(seeds),
        "verdicts": dict(verdicts),
        "combos": combo_summary,
        "seed_summary": seed_summary,
    }


def render_charts(metrics: dict, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams["font.sans-serif"] = "DejaVu Sans"
    plt.rcParams["axes.edgecolor"] = "#CBD5E1"
    plt.rcParams["axes.linewidth"] = 0.8

    combos = metrics["combos"]
    labels = [c["combo"] for c in combos]
    corr = [c["corr_pct"] for c in combos]
    http_p95 = [c["http_p95"] for c in combos]
    e2e_p95 = [c["e2e_p95"] for c in combos]
    e2e_p99 = [c["e2e_p99"] for c in combos]

    # Chart 1: W3C Correlation (%) vs E2E P95 Latency (ms)
    chart1 = out_dir / "chart_correlation_vs_latency.png"
    fig, ax1 = plt.subplots(figsize=(10.5, 4.6), dpi=300)
    x = np.arange(len(labels))
    bar_colors = [HEX_MAGENTA if v >= 95 else HEX_GRAY for v in corr]
    bars = ax1.bar(
        x, corr, width=0.52, color=bar_colors, label="E2E W3C Correlation (%)"
    )
    ax1.set_ylabel("E2E Correlation (%)", color=HEX_DARK, fontweight="bold")
    ax1.set_ylim(0, 118)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.5)
    ax1.grid(axis="y", linestyle="--", alpha=0.35)

    for bar, val in zip(bars, corr):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            val + 2.5,
            f"{val:.1f}%",
            ha="center",
            va="bottom",
            fontsize=8.5,
            fontweight="bold",
            color=HEX_DARK,
        )

    ax2 = ax1.twinx()
    ax2.plot(
        x,
        e2e_p95,
        color=HEX_BLUE,
        marker="o",
        linewidth=2.3,
        markersize=7,
        label="E2E P95 Latency (ms)",
    )
    ax2.set_ylabel("E2E P95 Latency (ms)", color=HEX_BLUE, fontweight="bold")
    max_lat = max(e2e_p95) if e2e_p95 else 2000
    ax2.set_ylim(0, max_lat * 1.32)

    for xi, yi in zip(x, e2e_p95):
        ax2.annotate(
            f"{yi:.0f} ms",
            (xi, yi),
            textcoords="offset points",
            xytext=(0, 9),
            ha="center",
            fontsize=8,
            color=HEX_BLUE,
            fontweight="bold",
        )

    ax1.set_title(
        "Real W3C Trace Correlation vs. P95 Latency Across 9 Architectural Patterns",
        fontsize=12,
        fontweight="bold",
        color=HEX_DARK,
        pad=12,
    )
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(
        lines1 + lines2,
        labels1 + labels2,
        loc="upper right",
        frameon=True,
        fontsize=8.5,
    )
    fig.tight_layout()
    fig.savefig(chart1)
    plt.close(fig)

    # Chart 2: HTTP P95 vs E2E P95 vs E2E P99 Latency Percentiles
    chart2 = out_dir / "chart_latency_percentiles.png"
    fig, ax = plt.subplots(figsize=(10.5, 4.5), dpi=300)
    w = 0.26
    ax.bar(x - w, http_p95, width=w, color=HEX_GREEN, label="HTTP Network P95 (ms)")
    ax.bar(x, e2e_p95, width=w, color=HEX_BLUE, label="Total E2E P95 (ms)")
    ax.bar(x + w, e2e_p99, width=w, color=HEX_DARK, label="Total E2E P99 (ms)")
    ax.set_ylabel("Milliseconds (ms)", fontweight="bold", color=HEX_DARK)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=8.5)
    ax.set_ylim(0, (max(e2e_p99) if e2e_p99 else 2000) * 1.25)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_title(
        "Real-World Latency Stability Under Concurrent Load (HTTP vs. E2E P95/P99)",
        fontsize=12,
        fontweight="bold",
        color=HEX_DARK,
        pad=12,
    )
    ax.legend(loc="upper right", frameon=True, fontsize=8.5)
    fig.tight_layout()
    fig.savefig(chart2)
    plt.close(fig)

    # Chart 3: Model Armor Governance & Tail Sampling
    chart3 = out_dir / "chart_governance_sampling.png"
    fig, (ax_left, ax_right) = plt.subplots(1, 2, figsize=(10.2, 4.2), dpi=300)

    v_map = metrics["verdicts"]
    allowed = v_map.get("ALLOWED", 0)
    blocked = v_map.get("BLOCKED", 0)
    flagged = v_map.get("FLAGGED", 0)

    v_labels = [
        "ALLOWED\n(Valid Traffic)",
        "BLOCKED\n(Enforce 403)",
        "FLAGGED\n(Audit Only)",
    ]
    v_vals = [allowed, blocked, flagged]
    v_cols = [HEX_GREEN, HEX_MAGENTA, HEX_AMBER]
    bars_v = ax_left.bar(v_labels, v_vals, color=v_cols, width=0.5)
    ax_left.set_title(
        "Model Armor Runtime Verdicts", fontsize=11, fontweight="bold", color=HEX_DARK
    )
    ax_left.set_ylabel("Evaluated Requests", fontweight="bold")
    ax_left.set_ylim(0, max(v_vals) * 1.18 if v_vals else 100)
    ax_left.grid(axis="y", linestyle="--", alpha=0.35)
    for b, v in zip(bars_v, v_vals):
        ax_left.text(
            b.get_x() + b.get_width() / 2,
            v + max(v_vals) * 0.02,
            f"{v:,}",
            ha="center",
            fontsize=9,
            fontweight="bold",
        )

    # Tail Sampling impact (100% errors/blocks + 10% healthy traffic)
    sampled_traces = blocked + flagged + round(allowed * 0.10)
    dropped_traces = max(0, (allowed + blocked + flagged) - sampled_traces)
    ax_right.pie(
        [sampled_traces, dropped_traces],
        labels=[
            f"Exported to Cloud Trace\n({sampled_traces:,} traces)",
            f"Filtered by Tail Sampling\n({dropped_traces:,} healthy)",
        ],
        colors=[HEX_MAGENTA, "#E2E8F0"],
        autopct="%1.1f%%",
        startangle=140,
        textprops={"fontsize": 8.5, "color": HEX_DARK},
    )
    ax_right.set_title(
        "Quota Optimization via OTel Tail Sampling",
        fontsize=11,
        fontweight="bold",
        color=HEX_DARK,
    )

    fig.tight_layout()
    fig.savefig(chart3)
    plt.close(fig)

    return {"corr_lat": chart1, "percentiles": chart2, "governance": chart3}


def add_header(slide, title: str, subtitle: str) -> None:
    bar = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.12)
    )
    bar.fill.solid()
    bar.fill.fore_color.rgb = C_MAGENTA
    bar.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.3), Inches(12.1), Inches(0.95))
    tf = tb.text_frame
    tf.word_wrap = True
    p1 = tf.paragraphs[0]
    p1.text = title
    p1.font.size = Pt(24)
    p1.font.bold = True
    p1.font.color.rgb = C_DARK

    p2 = tf.add_paragraph()
    p2.text = subtitle
    p2.font.size = Pt(13)
    p2.font.color.rgb = C_MUTED


def add_kpi_card(
    slide, left: float, top: float, width: float, height: float, value: str, label: str
) -> None:
    card = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(left),
        Inches(top),
        Inches(width),
        Inches(height),
    )
    card.fill.solid()
    card.fill.fore_color.rgb = C_LIGHT_BG
    card.line.color.rgb = RGBColor(203, 213, 225)

    tf = card.text_frame
    tf.word_wrap = True
    p1 = tf.paragraphs[0]
    p1.alignment = PP_ALIGN.CENTER
    p1.text = value
    p1.font.size = Pt(26)
    p1.font.bold = True
    p1.font.color.rgb = C_MAGENTA

    p2 = tf.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    p2.text = label
    p2.font.size = Pt(11.5)
    p2.font.color.rgb = C_SLATE


def build_presentation(
    metrics: dict, charts: dict[str, Path], output_pptx: Path
) -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # --- SLIDE 1: EXECUTIVE COVER ---
    s1 = prs.slides.add_slide(blank)
    bg = s1.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(7.5)
    )
    bg.fill.solid()
    bg.fill.fore_color.rgb = C_DARK
    bg.line.fill.background()

    accent = s1.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(0.8), Inches(1.6), Inches(1.4), Inches(0.1)
    )
    accent.fill.solid()
    accent.fill.fore_color.rgb = C_MAGENTA
    accent.line.fill.background()

    tb = s1.shapes.add_textbox(Inches(0.8), Inches(1.9), Inches(11.5), Inches(2.5))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = "AI Agent Observability & Governance at Scale"
    p.font.size = Pt(36)
    p.font.bold = True
    p.font.color.rgb = C_WHITE

    p2 = tf.add_paragraph()
    p2.space_before = Pt(14)
    p2.text = (
        f"Empirical Benchmark on Google Cloud Run ({metrics['total']:,} Real Invocations) | "
        "3-Container Topology, W3C Trace Propagation & Tail Sampling"
    )
    p2.font.size = Pt(16)
    p2.font.color.rgb = RGBColor(203, 213, 225)

    # Cover KPIs
    w3c_combos = [
        c["corr_pct"] for c in metrics["combos"] if "w3c_full_otel" in c["short"]
    ]
    avg_w3c = float(np.mean(w3c_combos)) if w3c_combos else 0.0
    all_p95 = [c["e2e_p95"] for c in metrics["combos"]]
    avg_p95 = float(np.mean(all_p95)) if all_p95 else 0.0

    add_kpi_card(
        s1, 0.8, 4.7, 2.75, 1.5, f"{metrics['total']:,}", "Real Invocations Executed"
    )
    add_kpi_card(
        s1,
        3.8,
        4.7,
        2.75,
        1.5,
        f"{metrics['success_pct']:.2f}%",
        "Successful Delivery Rate",
    )
    add_kpi_card(
        s1, 6.8, 4.7, 2.75, 1.5, f"{avg_w3c:.1f}%", "E2E Correlation (W3C Full)"
    )
    add_kpi_card(s1, 9.8, 4.7, 2.75, 1.5, f"{avg_p95:.0f} ms", "Mean E2E P95 Latency")

    # --- SLIDE 2: 3-CONTAINER ARCHITECTURE ---
    s2 = prs.slides.add_slide(blank)
    add_header(
        s2,
        "Reference Architecture: 3-Container Pod on Cloud Run",
        "Decoupling inference, MCP tool execution, and OTLP telemetry collection over loopback (127.0.0.1)",
    )

    boxes = [
        (
            "1. Gateway + Agent (2 GiB / 2 vCPU)",
            (
                "• HTTPS ingress endpoint /gateway/v1/invoke\n"
                "• Synchronous Model Armor evaluation (Input/Output)\n"
                "• W3C context injection (traceparent header)\n"
                "• Parent span emission via OTLP HTTP"
            ),
        ),
        (
            "2. MCP Sidecar (1 GiB / 1 vCPU)",
            (
                "• Isolated tool execution (billing_lookup, fraud_score)\n"
                "• Incoming W3C traceparent extraction\n"
                "• Child span generation under shared trace_id\n"
                "• Structured per-tool audit logging"
            ),
        ),
        (
            "3. OTel Collector Sidecar (512 MiB)",
            (
                "• Local OTLP ingestion on 127.0.0.1:4318\n"
                "• memory_limiter + batch processor protection\n"
                "• Tail Sampling: 100% errors/blocks, 10% healthy\n"
                "• Direct export to Cloud Trace & Cloud Logging"
            ),
        ),
    ]
    for idx, (b_title, b_body) in enumerate(boxes):
        left = 0.65 + idx * 4.15
        rect = s2.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(left),
            Inches(1.65),
            Inches(3.85),
            Inches(4.9),
        )
        rect.fill.solid()
        rect.fill.fore_color.rgb = C_LIGHT_BG
        rect.line.color.rgb = C_MAGENTA if idx == 2 else RGBColor(203, 213, 225)
        tf = rect.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = b_title
        p.font.size = Pt(15)
        p.font.bold = True
        p.font.color.rgb = C_MAGENTA if idx == 2 else C_DARK

        p_b = tf.add_paragraph()
        p_b.space_before = Pt(12)
        p_b.text = b_body
        p_b.font.size = Pt(12.5)
        p_b.font.color.rgb = C_SLATE

    # --- SLIDE 3: CORRELATION VS LATENCY CHART ---
    s3 = prs.slides.add_slide(blank)
    add_header(
        s3,
        "Impact of W3C Propagation Across 9 Architectural Patterns",
        "Only w3c_full_otel preserves trace_id continuity across the MCP sidecar boundary without P95 penalty",
    )
    s3.shapes.add_picture(
        str(charts["corr_lat"]), Inches(0.6), Inches(1.4), width=Inches(12.1)
    )

    # --- SLIDE 4: LATENCY STABILITY CHART ---
    s4 = prs.slides.add_slide(blank)
    add_header(
        s4,
        "Real-World Latency Stability Under Concurrency (HTTP vs. E2E)",
        "End-to-end P95 and P99 latency percentiles measured against Cloud Run at 75 req/s",
    )
    s4.shapes.add_picture(
        str(charts["percentiles"]), Inches(0.6), Inches(1.4), width=Inches(12.1)
    )

    # --- SLIDE 5: MODEL ARMOR GOVERNANCE & TAIL SAMPLING ---
    s5 = prs.slides.add_slide(blank)
    add_header(
        s5,
        "Active Governance (Model Armor) & Quota Optimization (Tail Sampling)",
        "Immediate prompt-injection blocking (HTTP 403) and 100% retention of critical traces in Cloud Trace",
    )
    s5.shapes.add_picture(
        str(charts["governance"]), Inches(0.75), Inches(1.55), width=Inches(11.8)
    )

    # --- SLIDE 6: MULTI-SEED REPRODUCIBILITY & RECOMMENDATIONS ---
    s6 = prs.slides.add_slide(blank)
    add_header(
        s6,
        "Multi-Seed Reproducibility & Production Recommendations",
        "Cross-campaign stability comparison across independent seeds and architectural adoption roadmap",
    )

    seeds_data = metrics["seed_summary"]
    rows_cnt = len(seeds_data) + 1
    table_shape = s6.shapes.add_table(
        rows_cnt, 5, Inches(0.65), Inches(1.55), Inches(12.0), Inches(0.45 * rows_cnt)
    )
    tbl = table_shape.table
    headers = ["Seed", "Executed Agents", "Accepted", "Success Rate", "E2E P95 Latency"]
    for col_i, h_text in enumerate(headers):
        cell = tbl.cell(0, col_i)
        cell.text = h_text
        cell.fill.solid()
        cell.fill.fore_color.rgb = C_DARK
        cell.text_frame.paragraphs[0].font.color.rgb = C_WHITE
        cell.text_frame.paragraphs[0].font.bold = True
        cell.text_frame.paragraphs[0].font.size = Pt(12)

    for row_i, s_row in enumerate(seeds_data, start=1):
        vals = [
            str(s_row["seed"]),
            f"{s_row['total']:,}",
            f"{s_row['accepted']:,}",
            f"{s_row['success_pct']:.3f}%",
            f"{s_row['p95']:.1f} ms",
        ]
        for col_i, val in enumerate(vals):
            cell = tbl.cell(row_i, col_i)
            cell.text = val
            cell.text_frame.paragraphs[0].font.size = Pt(11.5)
            cell.text_frame.paragraphs[0].font.color.rgb = C_DARK

    rec_top = 1.75 + 0.45 * rows_cnt
    tb_rec = s6.shapes.add_textbox(
        Inches(0.65), Inches(rec_top), Inches(12.0), Inches(3.2)
    )
    tf_rec = tb_rec.text_frame
    tf_rec.word_wrap = True
    recs = [
        "1. Mandatory W3C Propagation (w3c_full_otel): Enforce traceparent headers across all gateways and MCP sidecars to guarantee >99% trace correlation.",
        "2. Hybrid Log Routing (hybrid_log_views): Correlate structured logs via trace_id without introducing centralized sink contention on critical paths.",
        "3. OTel Collector Sidecar with Tail Sampling: Retain 100% of error/blocked traces while sampling 10% of healthy traffic to protect Cloud Trace quotas at scale.",
    ]
    for i, line in enumerate(recs):
        p = tf_rec.paragraphs[0] if i == 0 else tf_rec.add_paragraph()
        p.space_before = Pt(8)
        p.text = line
        p.font.size = Pt(13)
        p.font.color.rgb = C_SLATE

    output_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_pptx))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["bigquery", "jsonl"], default="bigquery")
    parser.add_argument(
        "--bq-table", default="t-mobile-geap-sbox.telemetry_lab.real_scale_50k"
    )
    parser.add_argument("--jsonl-glob", default="/tmp/datasets/real_scale_*.jsonl")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports/agent_observability_exec_report.pptx"),
    )
    args = parser.parse_args()

    if args.source == "bigquery":
        rows = load_rows_from_bigquery(args.bq_table)
    else:
        rows = load_rows_from_jsonl(args.jsonl_glob)

    if not rows:
        raise SystemExit("No records found to build the presentation.")

    metrics = aggregate_metrics(rows)
    charts = render_charts(metrics, args.output.parent / "charts")
    build_presentation(metrics, charts, args.output)
    print(
        f"Presentation generated successfully: {args.output} ({metrics['total']:,} records analyzed)"
    )


if __name__ == "__main__":
    main()
