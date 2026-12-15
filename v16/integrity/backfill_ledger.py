"""Index historical summaries without modifying or fabricating evidence."""

import argparse
import hashlib
import json
from pathlib import Path

from v16.integrity.artifacts import _reject_constant
from v16.integrity.ledger import ExperimentLedger


def backfill(ledger: ExperimentLedger, paths: list[Path]) -> list[str]:
    result = []
    for path in sorted(paths):
        contents = path.read_bytes()
        report = json.loads(contents, parse_constant=_reject_constant)
        if not isinstance(report, dict):
            raise TypeError(f"{path}: expected a JSON object")
        seed = report.get("idSeed")
        requests = report.get("requests")
        if (
            isinstance(seed, bool)
            or not isinstance(seed, (str, int))
            or not str(seed)
            or isinstance(requests, bool)
            or not isinstance(requests, int)
            or requests < 0
        ):
            raise ValueError(f"{path}: missing valid idSeed or requests")
        source_id = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()
        report_hash = hashlib.sha256(contents).hexdigest()
        config = {
            key: report[key]
            for key in ("agents_count", "concurrency", "target_rps", "traffic_shape")
            if key in report
        }
        config.update(source_path=str(path.resolve()), source_report_sha256=report_hash)
        experiment_id = ledger.create(
            campaign_id=f"historical:{source_id}",
            experiment_id=f"historical:{source_id}",
            architecture_id="mixed",
            scenario_id=str(report.get("traffic_shape", "unknown")),
            seed_id=str(seed),
            config=config,
            dependency_versions={},
        )
        ledger.mark_historical(experiment_id, report_hash)
        result.append(experiment_id)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument(
        "--database", type=Path, default=Path("v16/state/experiment_ledger.db")
    )
    parser.add_argument(
        "--backup", type=Path, default=Path("v16/state/experiment_ledger.jsonl")
    )
    args = parser.parse_args()
    ids = backfill(ExperimentLedger(args.database, args.backup), args.reports)
    print(f"Indexed {len(ids)} historical reports as unverified")


if __name__ == "__main__":
    main()
