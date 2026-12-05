"""Genera datasets/ y muestra la tabla comparativa de la matriz de estrategias."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.benchmark_runner import MatrixConfig, run_matrix
from app.main import app

COLUMNS = (
    "success_rate_pct",
    "error_429_pct",
    "error_507_pct",
    "e2e_correlation_pct",
    "pii_leak_pct",
    "p50_ms",
    "p95_ms",
    "p99_ms",
)


async def main() -> None:
    config = MatrixConfig(seed=42)
    result = await run_matrix(app, config)
    print(f"\n{config.runs} runs x {config.requests_per_run} requests, ")
    print(f"concurrency {config.concurrency}\n")
    print(f"{'#':<3}{'combination':<40}" + "".join(f"{c[:15]:>16}" for c in COLUMNS))
    for entry in result["ranking"]:
        print(
            f"{entry['rank']:<3}{entry['combination_id']:<40}"
            + "".join(f"{entry[c]:>16}" for c in COLUMNS)
        )
    print(f"\nrecommended_combination: {result['recommended_combination']}")
    for name, path in result["files"].items():
        print(f"{name}: {path}")


if __name__ == "__main__":
    asyncio.run(main())
