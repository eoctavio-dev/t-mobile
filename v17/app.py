"""GEAP v17 HTTP interface. Real experiment execution is not yet available."""

import asyncio
import json
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from app.traffic_shapes import TRAFFIC_SHAPES
from v16.chaos.chaos_controller import ARCHITECTURE_PROFILES, CHAOS_SCENARIO_CATALOG

app = FastAPI(title="GEAP v17", version="0.1.0")


class RunConfig(BaseModel):
    mode: Literal["single", "combo", "all"]
    scenarios: list[str] = Field(default_factory=list)
    agent_tiers: list[int] = Field(min_length=1)
    traffic_shape: str
    architectures: list[str] = Field(min_length=1)
    seed: int
    p95_sla_ms: float = Field(gt=0, allow_inf_nan=False)
    backlog_threshold: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_catalog(self) -> "RunConfig":
        if any(s not in CHAOS_SCENARIO_CATALOG for s in self.scenarios):
            raise ValueError("Unknown scenario")
        if self.mode == "single" and len(self.scenarios) != 1:
            raise ValueError("Single mode requires exactly one scenario")
        if self.mode == "combo" and not self.scenarios:
            raise ValueError("Combo mode requires at least one scenario")
        if len(set(self.scenarios)) != len(self.scenarios):
            raise ValueError("Duplicate scenarios are not allowed")
        if any(a not in ARCHITECTURE_PROFILES for a in self.architectures):
            raise ValueError("Unknown architecture")
        if len(set(self.architectures)) != len(self.architectures):
            raise ValueError("Duplicate architectures are not allowed")
        if self.traffic_shape not in TRAFFIC_SHAPES:
            raise ValueError("Unknown traffic shape")
        if any(tier <= 0 for tier in self.agent_tiers) or len(
            set(self.agent_tiers)
        ) != len(self.agent_tiers):
            raise ValueError("Agent tiers must be unique positive integers")
        return self


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(Path(__file__).with_name("index.html"))


@app.get("/api/metadata")
async def metadata() -> dict[str, list[str]]:
    return {
        "scenarios": list(CHAOS_SCENARIO_CATALOG),
        "architectures": list(ARCHITECTURE_PROFILES),
        "traffic_shapes": list(TRAFFIC_SHAPES),
    }


@app.get("/api/status")
async def status() -> dict[str, object]:
    return {
        "status": "UNAVAILABLE",
        "reason": "Real experiment execution and telemetry sources are not configured.",
    }


@app.post("/api/start")
async def start(config: RunConfig) -> None:
    raise HTTPException(
        status_code=503,
        detail="Real experiment execution is not implemented; no campaign was started.",
    )


@app.post("/api/stop")
async def stop() -> None:
    raise HTTPException(status_code=409, detail="No campaign is running.")


@app.get("/api/stream")
async def stream(request: Request) -> StreamingResponse:
    async def events():
        while not await request.is_disconnected():
            yield f"data: {json.dumps(await status())}\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


@app.get("/api/export/json")
async def export_json() -> None:
    raise HTTPException(status_code=404, detail="No completed run is available.")


@app.get("/api/export/csv")
async def export_csv() -> None:
    raise HTTPException(status_code=404, detail="No completed run is available.")
