"""Export an instance's bounded events and campaign windows to BigQuery or disk."""

import asyncio
import json
import logging
import os
import re
import threading
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import google.auth
from fastapi import FastAPI
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from pydantic import BaseModel, Field
from requests import RequestException

from app import dlp, governance_views, settings

logger = logging.getLogger("agent-observability-lab.bigquery")
_lock = threading.Lock()
_cursor = 0
_instance_id = uuid.uuid4().hex
_window_history: list[dict[str, object]] = []
_active_campaign: str | None = None


class TrendWindow(BaseModel):
    profile: Literal[
        "steady_enterprise", "traffic_surge_and_attack", "otel_drift_incident"
    ]
    window_index: int = Field(ge=0)
    requests: int = Field(ge=0, le=100000)
    p95_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    correlation_rate_pct: float | None = Field(default=None, ge=0, le=100)
    blocked: int = Field(ge=0)
    errors_429: int = Field(ge=0)
    errors_507: int = Field(ge=0)


class FlushRequest(BaseModel):
    windows: list[TrendWindow] = Field(default_factory=list, max_length=100)
    campaign_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


async def _periodic_scale_flush() -> None:
    while True:
        await asyncio.sleep(10)
        try:
            result = await asyncio.to_thread(flush, FlushRequest())
            if (
                result.get("events_dropped")
                or result.get("status") == "buffered_fallback"
            ):
                logger.warning("Scale BigQuery flush incomplete: %s", result)
        except (OSError, ValueError, TypeError):
            logger.exception("Scale BigQuery flush failed")


@asynccontextmanager
async def scale_lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    task = (
        asyncio.create_task(_periodic_scale_flush()) if settings.scale_mode() else None
    )
    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            result = await asyncio.to_thread(flush, FlushRequest())
            if (
                result.get("events_dropped")
                or result.get("status") == "buffered_fallback"
            ):
                logger.warning("Final scale BigQuery flush incomplete: %s", result)


def _event_row(event: dict[str, object]) -> dict[str, object]:
    trace = event.get("trace_id") or event.get(dlp.TRACE_FIELD)
    span = event.get("span_id") or event.get(dlp.SPAN_FIELD)
    if isinstance(trace, str):
        trace = trace.rsplit("/", 1)[-1]
    allowed = {
        "trace_id": trace,
        "span_id": span,
        "team_id": event.get("team_id"),
        "agent_id": event.get("agent_id"),
        "event_type": event.get("event_type"),
        "logging_strategy": event.get("logging_strategy"),
        "otel_strategy": event.get("otel_strategy"),
        "correlated": event.get("correlated"),
        "armor_verdict": event.get("verdict"),
        "dlp_redactions": event.get("dlp_redactions"),
        "latency_ms": event.get("latency_ms"),
        "recorded_at": event["_recorded_at"],
        "event_ts": event["_recorded_at"],
    }
    return {key: value for key, value in allowed.items() if value is not None}


def _insert(rows: list[dict[str, object]], ids: list[str]) -> list[int]:
    table = os.getenv(
        "BIGQUERY_TABLE", f"{settings.gcp_project_id()}.telemetry_lab.simulation_traces"
    )
    if not re.fullmatch(
        r"[a-z0-9][a-z0-9-]{0,62}\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+", table
    ):
        raise ValueError("Invalid BIGQUERY_TABLE")
    project, dataset, name = table.split(".")
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/bigquery.insertdata"]
    )
    with AuthorizedSession(credentials) as session:
        response = session.post(
            f"https://bigquery.googleapis.com/bigquery/v2/projects/{project}/datasets/{dataset}/tables/{name}/insertAll",
            json={
                "rows": [
                    {"insertId": id_, "json": row}
                    for id_, row in zip(ids, rows, strict=True)
                ]
            },
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
    errors = body.get("insertErrors", [])
    if not isinstance(errors, list):
        raise TypeError("Invalid BigQuery insert response")
    indices = [entry["index"] for entry in errors]
    if any(not isinstance(i, int) or i < 0 or i >= len(rows) for i in indices):
        raise ValueError("Invalid BigQuery insert error index")
    return sorted(set(indices))


def _buffer(rows: list[dict[str, object]]) -> str:
    directory = Path(os.getenv("DATASET_DIR", "/tmp/datasets"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "bigquery_buffer.ndjson"
    with path.open("a", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=True) + "\n")
        file.flush()
        os.fsync(file.fileno())
    return str(path)


def _record_windows(campaign_id: str, windows: list[TrendWindow], now: str) -> None:
    if not windows:
        return
    profile = windows[0].profile
    if any(window.profile != profile for window in windows):
        raise ValueError("A campaign cannot contain multiple profiles")
    directory = Path(os.getenv("DATASET_DIR", "/tmp/datasets"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"soak_{profile}_server_{campaign_id}.json"
    if path.exists():
        campaign = json.loads(path.read_text(encoding="utf-8"))
    else:
        campaign = {"profile": profile, "started_at": now, "windows": []}
    by_index = {entry["window_index"]: entry for entry in campaign["windows"]}
    by_index.update({window.window_index: window.model_dump() for window in windows})
    campaign["windows"] = [by_index[index] for index in sorted(by_index)]
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(campaign, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def flush(request: FlushRequest) -> dict[str, object]:
    global _cursor, _active_campaign
    with _lock:
        events, dropped = governance_views.export_events(_cursor)
        rows = [_event_row(event) for event in events]
        ids = [f"{_instance_id}-{event['_export_sequence']}" for event in events]
        now = datetime.now(UTC).isoformat()
        if request.campaign_id:
            _record_windows(request.campaign_id, request.windows, now)
        for window in request.windows:
            rows.append(
                {
                    "event_type": "soak_window",
                    "recorded_at": now,
                    "event_ts": now,
                    **window.model_dump(),
                }
            )
            ids.append(
                f"{request.campaign_id}-{window.window_index}"
                if request.campaign_id
                else uuid.uuid4().hex
            )
        if not rows:
            return {"status": "empty", "rows_processed": 0, "events_dropped": dropped}
        failed = list(range(len(rows)))
        reason = "memory backend"
        if settings.telemetry_backend() == "gcp":
            try:
                failed = _insert(rows, ids)
                reason = "BigQuery rejected individual rows"
            except (GoogleAuthError, RequestException) as error:
                reason = type(error).__name__
                logger.warning("BigQuery export failed (%s); buffering", reason)
        result: dict[str, object] = {
            "status": "buffered_fallback" if failed else "inserted",
            "rows_processed": len(rows),
            "rows_buffered": len(failed),
            "events_dropped": dropped,
        }
        if failed:
            result["buffer_path"] = _buffer([rows[i] for i in failed])
            result["fallback_reason"] = reason
        if events:
            _cursor = int(events[-1]["_export_sequence"])
        if request.windows:
            if request.campaign_id != _active_campaign:
                _window_history.clear()
                _active_campaign = request.campaign_id
            by_index = {
                int(window["window_index"]): window for window in _window_history
            }
            by_index.update(
                {window.window_index: window.model_dump() for window in request.windows}
            )
            _window_history[:] = [by_index[index] for index in sorted(by_index)[-50:]]
        return result


def recent_windows() -> list[dict[str, object]]:
    with _lock:
        return [window.copy() for window in _window_history]
