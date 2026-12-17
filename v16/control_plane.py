#!/usr/bin/env python3
import asyncio
import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

PROJECT_ID = os.getenv("GCP_PROJECT", "t-mobile-geap-sbox")
BQ_DATASET = os.getenv("BQ_DATASET", "geap_v16_lab")
BQ_TRACES_TABLE = os.getenv("BQ_TRACES_TABLE", "t-mobile-geap-sbox.telemetry_lab.simulation_traces")
GCS_BUCKET = os.getenv("GCS_BUCKET", "gs://t-mobile-geap-sbox-datasets")
AGENT_URL = os.getenv("AGENT_URL", "https://agent-observability-service-h7ncf5hbzq-uc.a.run.app").rstrip("/")
API_GATEWAY_URL = os.getenv("API_GATEWAY_URL", "https://agent-lab-gateway-ak4uqv6o.uc.gateway.dev").rstrip("/")
MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "https://mock-mcp-server-h7ncf5hbzq-uc.a.run.app").rstrip("/")

DB_PATH = Path("v16/state/control_plane.db")
JOB_QUEUE: asyncio.Queue = asyncio.Queue()
WORKER_PAUSED = False
CURRENT_EXPERIMENT: Optional[Dict[str, Any]] = None

app = FastAPI(
    title="GEAP V16 Async Experiment Control Plane",
    description=(
        "Orquestador asíncrono con cola persistente en SQLite, sincronización automática a BigQuery "
        "(`geap_v16_lab`), flush de trazas en Cloud Run (`telemetry_lab.simulation_traces`), "
        "respaldo en GCS y liberación automática de disco local."
    ),
    version="16.1.0",
)


class ExperimentSpec(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "campaign_id": "v16_confirmatory_v1",
                "experiment_id": "711701",
                "architecture_id": "cloud_run_hybrid_w3c",
                "scenario_id": "confirmatory_control_steady",
                "seed_id": "701",
                "run_mode": "confirmatory_validation",
                "agents_count": 1000,
                "concurrency": 100,
                "target_rps": 250.0,
                "traffic_shape": "uniform_steady",
                "fault_mode": "none",
                "fault_rate": 0.0,
                "fault_window": "30:60",
                "cleanup_local_after_upload": True,
            }
        }
    )

    campaign_id: str = Field(..., description="Identificador único de campaña")
    experiment_id: str = Field(..., description="ID único de corrida (6 dígitos, ej. 711701)")
    architecture_id: str = Field(default="cloud_run_hybrid_w3c")
    scenario_id: str = Field(..., description="Nombre descriptivo del escenario")
    seed_id: str = Field(default="701")
    run_mode: str = Field(default="v16_async")
    agents_count: int = Field(default=1000, ge=5, le=50000)
    concurrency: int = Field(default=100, ge=1, le=1000)
    target_rps: float = Field(default=250.0, gt=0)
    traffic_shape: str = Field(default="uniform_steady")
    fault_mode: str = Field(default="none")
    fault_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    fault_window: str = Field(default="30:60")
    cleanup_local_after_upload: bool = Field(
        default=True,
        description="Comprime .jsonl, lo sube a GCS y borra archivos crudos locales para mantener disco libre.",
    )


class CampaignBatchRequest(BaseModel):
    campaign_id: str = Field(..., examples=["v16_confirmatory_v1"])
    run_mode: str = Field(default="v16_batch", examples=["v16_batch"])
    force_rerun: bool = Field(default=False)
    experiments: List[ExperimentSpec]


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _git_sha() -> str:
    return subprocess.getoutput("git rev-parse --short HEAD 2>/dev/null || echo unknown").strip()


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS queue_jobs (
                campaign_id TEXT NOT NULL,
                experiment_id TEXT NOT NULL,
                status TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                queued_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                duration_s REAL,
                dataset_sha256 TEXT,
                report_sha256 TEXT,
                gcs_uri TEXT,
                error_summary TEXT,
                PRIMARY KEY (campaign_id, experiment_id)
            )
            """
        )
        conn.commit()


def _save_job_sqlite(
    spec: ExperimentSpec,
    status: str,
    *,
    queued_at: str,
    started_at: Optional[str] = None,
    finished_at: Optional[str] = None,
    duration_s: Optional[float] = None,
    dataset_sha256: str = "",
    report_sha256: str = "",
    gcs_uri: str = "",
    error_summary: str = "",
):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute(
            """
            INSERT INTO queue_jobs (
                campaign_id, experiment_id, status, spec_json, queued_at,
                started_at, finished_at, duration_s, dataset_sha256,
                report_sha256, gcs_uri, error_summary
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id, experiment_id) DO UPDATE SET
                status=excluded.status,
                spec_json=excluded.spec_json,
                started_at=COALESCE(excluded.started_at, queue_jobs.started_at),
                finished_at=COALESCE(excluded.finished_at, queue_jobs.finished_at),
                duration_s=COALESCE(excluded.duration_s, queue_jobs.duration_s),
                dataset_sha256=CASE WHEN excluded.dataset_sha256 != '' THEN excluded.dataset_sha256 ELSE queue_jobs.dataset_sha256 END,
                report_sha256=CASE WHEN excluded.report_sha256 != '' THEN excluded.report_sha256 ELSE queue_jobs.report_sha256 END,
                gcs_uri=CASE WHEN excluded.gcs_uri != '' THEN excluded.gcs_uri ELSE queue_jobs.gcs_uri END,
                error_summary=excluded.error_summary
            """,
            (
                spec.campaign_id,
                spec.experiment_id,
                status,
                spec.model_dump_json(),
                queued_at,
                started_at,
                finished_at,
                duration_s,
                dataset_sha256,
                report_sha256,
                gcs_uri,
                error_summary,
            ),
        )
        conn.commit()


def _bq_insert(table: str, rows: List[Dict[str, Any]]) -> Optional[str]:
    if not rows:
        return None
    try:
        from google.cloud import bigquery
        client = bigquery.Client(project=PROJECT_ID)
        errors = client.insert_rows_json(f"{PROJECT_ID}.{BQ_DATASET}.{table}", rows)
        return str(errors[:3]) if errors else None
    except Exception as exc:
        return str(exc)


def _log_error(campaign_id: str, experiment_id: str, stage: str, severity: str, code: str, msg: str, tail: str = ""):
    _bq_insert(
        "execution_errors",
        [
            {
                "campaign_id": campaign_id,
                "experiment_id": experiment_id,
                "logged_at": _utc_now(),
                "stage": stage,
                "severity": severity,
                "error_code": code,
                "error_message": msg[:2000],
                "log_tail": tail[-4000:],
            }
        ],
    )


def _push_control_bq(
    spec: ExperimentSpec,
    status: str,
    queued_at: str,
    started_at: Optional[str] = None,
    finished_at: Optional[str] = None,
    duration_s: Optional[float] = None,
    dataset_sha: str = "",
    report_sha: str = "",
    gcs_uri: str = "",
    error_summary: str = "",
):
    _bq_insert(
        "control_executions",
        [
            {
                "campaign_id": spec.campaign_id,
                "experiment_id": spec.experiment_id,
                "architecture_id": spec.architecture_id,
                "scenario_id": spec.scenario_id,
                "seed_id": spec.seed_id,
                "run_mode": spec.run_mode,
                "status": status,
                "agents_count": spec.agents_count,
                "concurrency": spec.concurrency,
                "target_rps": spec.target_rps,
                "traffic_shape": spec.traffic_shape,
                "fault_mode": spec.fault_mode,
                "fault_rate": spec.fault_rate,
                "fault_window": spec.fault_window,
                "git_commit_sha": _git_sha(),
                "dataset_sha256": dataset_sha,
                "report_sha256": report_sha,
                "gcs_uri": gcs_uri,
                "error_summary": error_summary,
                "queued_at": queued_at,
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_s": duration_s,
            }
        ],
    )


def _trigger_service_bq_flush() -> Dict[str, Any]:
    """Llama a POST /telemetry/flush-bigquery en Cloud Run para volcar trazas a telemetry_lab.simulation_traces."""
    try:
        tok = subprocess.check_output(["gcloud", "auth", "print-identity-token"], text=True).strip()
        req = urllib.request.Request(
            f"{AGENT_URL}/telemetry/flush-bigquery",
            data=b"{}",
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return {"status": resp.status, "body": resp.read().decode("utf-8", errors="replace")}
    except Exception as exc:
        return {"status": "error", "detail": str(exc)}


def _finalize_and_cleanup(spec: ExperimentSpec, queued_at: str, started_at: str, finished_at: str, duration_s: float):
    summary_path = Path(f"reports/summary_idSeed_{spec.experiment_id}.json")
    if not summary_path.is_file():
        err = f"No se encontró {summary_path}"
        _log_error(spec.campaign_id, spec.experiment_id, "JSONL_VERIFY", "ERROR", "MISSING_SUMMARY", err)
        _save_job_sqlite(
            spec,
            "FAILED",
            queued_at=queued_at,
            started_at=started_at,
            finished_at=finished_at,
            duration_s=round(duration_s, 3),
            error_summary=err,
        )
        _push_control_bq(spec, "FAILED", queued_at, started_at, finished_at, round(duration_s, 3), error_summary=err)
        return

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    report_sha = _sha256_file(summary_path)
    out_str = str(summary.get("output") or "").strip()
    raw_jsonl = Path(out_str) if out_str else None
    gz_path = None
    dataset_sha = ""
    gcs_uri = ""

    if raw_jsonl and raw_jsonl.name.endswith(".jsonl.gz") and raw_jsonl.is_file():
        gz_path = raw_jsonl
        dataset_sha = _sha256_file(gz_path)
    elif raw_jsonl and raw_jsonl.is_file():
        dataset_sha = _sha256_file(raw_jsonl)
        gz_path = Path(f"{raw_jsonl}.gz")
        with open(raw_jsonl, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
        if spec.cleanup_local_after_upload:
            raw_jsonl.unlink(missing_ok=True)
    elif raw_jsonl and Path(f"{raw_jsonl}.gz").is_file():
        gz_path = Path(f"{raw_jsonl}.gz")
        dataset_sha = _sha256_file(gz_path)
    else:
        matches = sorted(Path("datasets").glob(f"real_scale_{spec.experiment_id}_*.jsonl*"))
        if matches:
            gz_path = matches[-1]
            dataset_sha = _sha256_file(gz_path)

    dest_dir = f"{GCS_BUCKET.rstrip('/')}/{spec.campaign_id}"
    subprocess.run(["gcloud", "storage", "cp", str(summary_path), f"{dest_dir}/reports/"], check=False)
    if gz_path and gz_path.is_file():
        cp_gz = subprocess.run(["gcloud", "storage", "cp", str(gz_path), f"{dest_dir}/jsonl_gz/"], check=False)
        if cp_gz.returncode == 0:
            gcs_uri = f"{dest_dir}/jsonl_gz/{gz_path.name}"
            if spec.cleanup_local_after_upload:
                gz_path.unlink(missing_ok=True)
        else:
            _log_error(
                spec.campaign_id,
                spec.experiment_id,
                "GCS_UPLOAD",
                "WARNING",
                f"GCS_EXIT_{cp_gz.returncode}",
                f"No se borró {gz_path} porque falló subida a GCS",
            )

    comb_rows = []
    for c in summary.get("combinations", []):
        comb_rows.append(
            {
                "campaign_id": spec.campaign_id,
                "experiment_id": spec.experiment_id,
                "recorded_at": finished_at,
                "agents_count": spec.agents_count,
                "traffic_shape": spec.traffic_shape,
                "fault_mode": spec.fault_mode,
                "logging_strategy": c.get("logging_strategy"),
                "otel_strategy": c.get("otel_strategy"),
                "requests": c.get("requests"),
                "accepted": c.get("accepted"),
                "failed": int(c.get("requests", 0)) - int(c.get("accepted", 0)),
                "correlated": c.get("correlated"),
                "correlation_rate": c.get("correlation_rate"),
                "http_p50_ms": c.get("http_p50_ms"),
                "http_p95_ms": c.get("http_p95_ms"),
                "http_p99_ms": c.get("http_p99_ms"),
                "input_tokens": c.get("input_tokens"),
                "output_tokens": c.get("output_tokens"),
                "total_tokens": c.get("total_tokens"),
                "dataset_sha256": dataset_sha,
            }
        )
    bq_err = _bq_insert("experiment_results", comb_rows)
    if bq_err:
        _log_error(spec.campaign_id, spec.experiment_id, "BQ_UPLOAD", "ERROR", "BQ_INSERT_ERR", bq_err)

    # Registrar degradaciones o fallos HTTP detectados en las combinaciones para trazabilidad completa
    for c in summary.get("combinations", []):
        reqs = int(c.get("requests", 0))
        acc = int(c.get("accepted", 0))
        failed_cnt = reqs - acc
        corr_rate = float(c.get("correlation_rate") or 0.0)
        if failed_cnt > 0 or corr_rate < 0.90:
            _log_error(
                spec.campaign_id,
                spec.experiment_id,
                "TELEMETRY_SLO_AUDIT",
                "WARNING" if failed_cnt == 0 else "ERROR",
                "HTTP_OR_CORR_DEGRADATION",
                f"combo={c.get('logging_strategy')}+{c.get('otel_strategy')} failed={failed_cnt}/{reqs} corr={corr_rate:.4f} p95={c.get('http_p95_ms')}ms",
                json.dumps(c)[:1500],
            )

    if spec.run_mode != "historical_backfill":
        _trigger_service_bq_flush()

    _save_job_sqlite(
        spec,
        "COMPLETED",
        queued_at=queued_at,
        started_at=started_at,
        finished_at=finished_at,
        duration_s=round(duration_s, 3),
        dataset_sha256=dataset_sha,
        report_sha256=report_sha,
        gcs_uri=gcs_uri,
    )
    _push_control_bq(
        spec,
        "COMPLETED",
        queued_at,
        started_at,
        finished_at,
        round(duration_s, 3),
        dataset_sha=dataset_sha,
        report_sha=report_sha,
        gcs_uri=gcs_uri,
    )


async def _worker_loop():
    global CURRENT_EXPERIMENT
    while True:
        while WORKER_PAUSED:
            await asyncio.sleep(2.0)
        queued_at, spec = await JOB_QUEUE.get()
        started_dt = dt.datetime.now(dt.timezone.utc)
        started_at = started_dt.isoformat()
        CURRENT_EXPERIMENT = {"campaign_id": spec.campaign_id, "experiment_id": spec.experiment_id, "started_at": started_at}
        _save_job_sqlite(spec, "RUNNING", queued_at=queued_at, started_at=started_at)
        _push_control_bq(spec, "RUNNING", queued_at, started_at)
        try:
            cmd = [
                "./scripts/run_campaign_persistent.sh",
                spec.experiment_id,
                str(spec.agents_count),
                str(spec.concurrency),
                str(spec.target_rps),
                "",
                spec.traffic_shape,
                spec.fault_mode,
                str(spec.fault_rate),
                spec.fault_window,
                str(spec.seed_id),
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            out_bytes, _ = await proc.communicate()
            out_text = out_bytes.decode("utf-8", errors="replace")
            finished_dt = dt.datetime.now(dt.timezone.utc)
            duration_s = (finished_dt - started_dt).total_seconds()

            if proc.returncode != 0 or "CalledProcessError" in out_text or "Traceback" in out_text:
                _log_error(
                    spec.campaign_id,
                    spec.experiment_id,
                    "HTTP_INVOKE",
                    "ERROR",
                    f"EXIT_{proc.returncode}",
                    "Error detectado durante ejecución de run_campaign_persistent.sh",
                    out_text[-3500:],
                )

            await asyncio.to_thread(
                _finalize_and_cleanup,
                spec,
                queued_at,
                started_at,
                finished_dt.isoformat(),
                duration_s,
            )
        except Exception as exc:
            _log_error(spec.campaign_id, spec.experiment_id, "WORKER_LOOP", "CRITICAL", "UNHANDLED_EXC", str(exc))
            _save_job_sqlite(spec, "FAILED", queued_at=queued_at, started_at=started_at, finished_at=_utc_now(), error_summary=str(exc))
        finally:
            CURRENT_EXPERIMENT = None
            JOB_QUEUE.task_done()


@app.on_event("startup")
async def _on_startup():
    _init_db()
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT queued_at, spec_json FROM queue_jobs WHERE status IN ('QUEUED', 'RUNNING') ORDER BY queued_at ASC"
        ).fetchall()
        for r in rows:
            spec = ExperimentSpec.model_validate_json(r["spec_json"])
            await JOB_QUEUE.put((r["queued_at"], spec))
    asyncio.create_task(_worker_loop())


def _build_preset_experiments(preset_name: str) -> List[ExperimentSpec]:
    specs: List[ExperimentSpec] = []
    if preset_name in ("confirmatory_v16", "all_v16_campaigns"):
        seeds = ["701", "702", "703"]
        regimes = [
            ("uniform_steady", "none", 0.0, "30:60", "control_steady"),
            ("sinusoidal_diurnal", "stochastic_seed", 0.15, "30:60", "intermediate_diurnal"),
            ("flash_crowd_storm", "load_coupled", 0.20, "30:60", "stress_flash_crowd"),
            ("adversarial_wave", "deterministic_cutover", 0.20, "25:55", "stress_adversarial"),
        ]
        for idx, (shape, fmode, frate, fwin, sc_name) in enumerate(regimes, start=1):
            for s in seeds:
                specs.append(
                    ExperimentSpec(
                        campaign_id="v16_confirmatory_v1",
                        experiment_id=f"71{idx:02d}{s[-2:]}",
                        architecture_id="cloud_run_hybrid_w3c",
                        scenario_id=sc_name,
                        seed_id=s,
                        run_mode="confirmatory_validation",
                        agents_count=1000,
                        concurrency=100,
                        target_rps=250.0,
                        traffic_shape=shape,
                        fault_mode=fmode,
                        fault_rate=frate,
                        fault_window=fwin,
                    )
                )

    if preset_name in ("scalability_15k_v16", "all_v16_campaigns"):
        tiers = [(2500, 120, 350.0), (5000, 150, 500.0), (10000, 200, 750.0), (15000, 250, 1000.0)]
        for t_idx, (ag, conc, rps) in enumerate(tiers, start=1):
            for s in ("801", "802"):
                specs.append(
                    ExperimentSpec(
                        campaign_id="v16_scalability_15k_v1",
                        experiment_id=f"81{t_idx:02d}{s[-2:]}",
                        architecture_id="cloud_run_hybrid_w3c",
                        scenario_id=f"scale_{ag}_agents",
                        seed_id=s,
                        run_mode="scalability_curve",
                        agents_count=ag,
                        concurrency=conc,
                        target_rps=rps,
                        traffic_shape="sawtooth_ramp",
                        fault_mode="load_coupled",
                        fault_rate=0.15,
                        fault_window="30:60",
                    )
                )

    if preset_name in ("chaos_v16", "all_v16_campaigns"):
        chaos_cases = [
            ("adversarial_wave", "deterministic_cutover", 0.30, "20:70", "chaos_cutover_30pct"),
            ("double_tap_burst", "load_coupled", 0.25, "25:65", "chaos_queue_overflow"),
            ("otel_drift_oscillation", "stochastic_seed", 0.25, "15:80", "chaos_delayed_drift"),
            ("heavy_tail_pareto", "load_coupled", 0.20, "30:60", "chaos_endpoint_timeout"),
        ]
        for c_idx, (shape, fmode, frate, fwin, sc_name) in enumerate(chaos_cases, start=1):
            for s in ("901", "902"):
                specs.append(
                    ExperimentSpec(
                        campaign_id="v16_chaos_resilience_v1",
                        experiment_id=f"61{c_idx:02d}{s[-2:]}",
                        architecture_id="cloud_run_hybrid_w3c",
                        scenario_id=sc_name,
                        seed_id=s,
                        run_mode="chaos_resilience",
                        agents_count=1500,
                        concurrency=120,
                        target_rps=300.0,
                        traffic_shape=shape,
                        fault_mode=fmode,
                        fault_rate=frate,
                        fault_window=fwin,
                    )
                )
    return specs


@app.post("/v16/campaigns/enqueue", status_code=202, tags=["Campaigns"])
async def enqueue_campaign(batch: CampaignBatchRequest):
    if not batch.experiments:
        raise HTTPException(status_code=400, detail="experiments list cannot be empty")
    now = _utc_now()
    enqueued = 0
    skipped = 0
    with closing(sqlite3.connect(DB_PATH)) as conn:
        for exp in batch.experiments:
            if not batch.force_rerun:
                row = conn.execute(
                    "SELECT status FROM queue_jobs WHERE campaign_id=? AND experiment_id=?",
                    (exp.campaign_id, exp.experiment_id),
                ).fetchone()
                if row and row[0] in ("QUEUED", "RUNNING", "COMPLETED"):
                    skipped += 1
                    continue
            _save_job_sqlite(exp, "QUEUED", queued_at=now)
            _push_control_bq(exp, "QUEUED", now)
            await JOB_QUEUE.put((now, exp))
            enqueued += 1

    return {
        "accepted": True,
        "campaign_id": batch.campaign_id,
        "enqueued": enqueued,
        "skipped_existing": skipped,
        "queue_depth": JOB_QUEUE.qsize(),
        "bigquery_table": f"{PROJECT_ID}.{BQ_DATASET}.control_executions",
    }


@app.post("/v16/campaigns/presets/{preset_name}", status_code=202, tags=["Campaigns"])
async def enqueue_preset(preset_name: str, force_rerun: bool = Query(default=False)):
    valid = {"confirmatory_v16", "scalability_15k_v16", "chaos_v16", "all_v16_campaigns"}
    if preset_name not in valid:
        raise HTTPException(status_code=400, detail=f"Preset inválido. Opciones: {sorted(valid)}")
    specs = _build_preset_experiments(preset_name)
    return await enqueue_campaign(
        CampaignBatchRequest(campaign_id=preset_name, run_mode=preset_name, force_rerun=force_rerun, experiments=specs)
    )


@app.post("/v16/backfill/sync-existing", status_code=202, tags=["Sync & Telemetry"])
async def backfill_existing_reports():
    def _run_backfill():
        now = _utc_now()
        synced = 0
        for p in sorted(Path("reports").glob("summary_idSeed_*.json")):
            stem = p.stem.replace("summary_idSeed_", "")
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                spec = ExperimentSpec(
                    campaign_id="historical_v15_matrix",
                    experiment_id=stem,
                    architecture_id="cloud_run_default",
                    scenario_id=f"{data.get('traffic_shape', 'unknown')}_{stem}",
                    seed_id=str(data.get("seed", "0")),
                    run_mode="historical_backfill",
                    agents_count=int(data.get("agents_count", 1000)),
                    concurrency=int(data.get("concurrency", 100)),
                    target_rps=float(data.get("target_rps", 250.0)),
                    traffic_shape=str(data.get("traffic_shape", "unknown")),
                    cleanup_local_after_upload=False,
                )
                with closing(sqlite3.connect(DB_PATH)) as conn:
                    exists = conn.execute(
                        "SELECT 1 FROM queue_jobs WHERE campaign_id=? AND experiment_id=? AND status='COMPLETED'",
                        (spec.campaign_id, spec.experiment_id),
                    ).fetchone()
                    if exists:
                        continue
                _finalize_and_cleanup(spec, now, now, now, 0.0)
                synced += 1
            except Exception as exc:
                _log_error("historical_v15_matrix", stem, "BACKFILL", "WARNING", "BACKFILL_ERR", str(exc))
        return synced

    asyncio.create_task(asyncio.to_thread(_run_backfill))
    return {"accepted": True, "message": "Backfill iniciado en segundo plano hacia BigQuery geap_v16_lab"}


@app.post("/v16/telemetry/flush-service", tags=["Sync & Telemetry"])
async def flush_service_telemetry():
    return await asyncio.to_thread(_trigger_service_bq_flush)


@app.get("/v16/status", tags=["Monitoring"])
async def get_status():
    disk = shutil.disk_usage(".")
    with closing(sqlite3.connect(DB_PATH)) as conn:
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM queue_jobs GROUP BY status").fetchall())
    legacy_f1 = len([p for p in Path("reports").glob("summary_idSeed_??????.json") if not p.stem.endswith(("91", "92"))])
    return {
        "worker_state": "PAUSED" if WORKER_PAUSED else "RUNNING",
        "queue_depth": JOB_QUEUE.qsize(),
        "current_experiment": CURRENT_EXPERIMENT,
        "v16_queue_counts": counts,
        "legacy_pubsub_worker_completed_1k": legacy_f1,
        "disk_free_gb": round(disk.free / (1024**3), 2),
        "endpoints": {
            "cloud_run": AGENT_URL,
            "api_gateway": API_GATEWAY_URL,
            "mcp_server": MCP_SERVER_URL,
            "bq_traces": BQ_TRACES_TABLE,
        },
        "timestamp": _utc_now(),
    }


@app.get("/v16/executions", tags=["Monitoring"])
async def list_executions(
    campaign_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        q = "SELECT campaign_id, experiment_id, status, queued_at, started_at, finished_at, duration_s, dataset_sha256, gcs_uri, error_summary FROM queue_jobs WHERE 1=1"
        params: List[Any] = []
        if campaign_id:
            q += " AND campaign_id=?"
            params.append(campaign_id)
        if status:
            q += " AND status=?"
            params.append(status)
        q += " ORDER BY queued_at DESC LIMIT ?"
        params.append(limit)
        rows = [dict(r) for r in conn.execute(q, params).fetchall()]
    return {"count": len(rows), "executions": rows}


@app.get("/v16/errors", tags=["Monitoring"])
async def list_errors(limit: int = Query(default=25, ge=1, le=200)):
    try:
        from google.cloud import bigquery
        client = bigquery.Client(project=PROJECT_ID)
        sql = f"""
            SELECT logged_at, campaign_id, experiment_id, stage, severity, error_code, error_message, SUBSTR(log_tail, 1, 500) AS log_tail
            FROM `{PROJECT_ID}.{BQ_DATASET}.execution_errors`
            ORDER BY logged_at DESC
            LIMIT {int(limit)}
        """
        rows = [dict(row) for row in client.query(sql).result()]
        return {"source": "bigquery", "count": len(rows), "errors": rows}
    except Exception as exc:
        return {"source": "error", "detail": str(exc), "errors": []}


@app.get("/v16/logs/tail", tags=["Monitoring"])
async def tail_logs(
    source: str = Query(default="control_plane", pattern="^(control_plane|pubsub_worker)$"),
    lines: int = Query(default=50, ge=5, le=500),
):
    log_path = Path("datasets/logs/v16_control_plane.log" if source == "control_plane" else "datasets/logs/pubsub_worker.log")
    if not log_path.is_file():
        return {"source": source, "lines": []}
    content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"source": source, "total_lines": len(content), "lines": content[-lines:]}


@app.post("/v16/worker/pause", tags=["Worker Control"])
async def pause_worker():
    global WORKER_PAUSED
    WORKER_PAUSED = True
    return {"worker_state": "PAUSED"}


@app.post("/v16/worker/resume", tags=["Worker Control"])
async def resume_worker():
    global WORKER_PAUSED
    WORKER_PAUSED = False
    return {"worker_state": "RUNNING"}


@app.post("/v16/analysis/run", tags=["Analysis"])
async def trigger_statistical_analysis(upload_gcs: bool = Query(default=True)):
    from v16.statistical_analysis import run_statistical_analysis
    return run_statistical_analysis(upload_gcs=upload_gcs)


@app.post("/v16/chaos/benchmark/run", tags=["Chaos"])
async def execute_paired_chaos_benchmark(
    seeds_count: int = Query(default=10, ge=1, le=100),
    horizon_s: float = Query(default=120.0, ge=30.0, le=600.0),
    upload_gcs: bool = Query(default=True),
):
    from v16.chaos.chaos_controller import run_paired_chaos_benchmark
    seeds = [101 * i for i in range(1, seeds_count + 1)]
    return run_paired_chaos_benchmark(seeds=seeds, horizon_s=horizon_s, upload_gcs=upload_gcs)


@app.post("/v16/chaos/abort", tags=["Chaos"])
async def abort_active_chaos():
    from v16.chaos.chaos_controller import ChaosController
    ChaosController(dry_run=False).emergency_stop()
    return {"ok": True, "status": "EMERGENCY_STOP_EXECUTED"}
