"""Barrido de escalado (agentes x concurrencia) por combinación de estrategias."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.benchmark_runner import ScalingConfig, run_scaling
from app.main import app

COLUMNS = (
    "success_rate_pct",
    "error_429_pct",
    "error_507_pct",
    "e2e_correlation_pct",
    "p50_ms",
    "p95_ms",
    "p99_ms",
)


async def main() -> None:
    config = ScalingConfig(seed=42)
    result = await run_scaling(app, config)
    print(f"quotas (assumptions): {config.quotas.model_dump()}\n")
    print(
        f"{'agents':>7}{'conc':>6} {'combination':<36}"
        + "".join(f"{c[:14]:>15}" for c in COLUMNS)
    )
    for row in result["rows"]:
        print(
            f"{row['agents']:>7}{row['concurrency']:>6} {row['combination_id']:<36}"
            + "".join(f"{row[c]:>15}" for c in COLUMNS)
        )
    print(f"\nscaling_csv: {result['scaling_csv']}")


if __name__ == "__main__":
    asyncio.run(main())
