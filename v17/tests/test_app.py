import asyncio
import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from v17.app import app, stream

client = TestClient(app)


def test_metadata_and_frontend() -> None:
    assert client.get("/").status_code == 200
    metadata = client.get("/api/metadata").json()
    assert len(metadata["scenarios"]) == 18
    assert len(metadata["architectures"]) == 12
    assert len(metadata["traffic_shapes"]) == 11


def test_start_fails_explicitly_without_real_runner() -> None:
    metadata = client.get("/api/metadata").json()
    payload = {
        "mode": "single",
        "scenarios": metadata["scenarios"][:1],
        "architectures": metadata["architectures"][:1],
        "agent_tiers": [2500],
        "traffic_shape": "uniform_steady",
        "seed": 42,
        "p95_sla_ms": 500,
        "backlog_threshold": 50,
    }
    response = client.post("/api/start", json=payload)
    assert response.status_code == 503
    assert "no campaign was started" in response.json()["detail"]
    payload["agent_tiers"] = [0]
    assert client.post("/api/start", json=payload).status_code == 422
    assert client.get("/api/status").json()["status"] == "UNAVAILABLE"
    assert client.post("/api/stop").status_code == 409
    assert client.get("/api/export/json").status_code == 404
    assert client.get("/api/export/csv").status_code == 404


def test_stream_reports_current_status() -> None:
    async def read_first_event() -> str:
        request = AsyncMock()
        request.is_disconnected.return_value = False
        response = await stream(request)
        event = await anext(response.body_iterator)
        await response.body_iterator.aclose()
        return event

    event = asyncio.run(read_first_event())
    assert json.loads(event.removeprefix("data: ").strip())["status"] == "UNAVAILABLE"
