import gzip
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from v16.profiler.deploy_dag import STAGES, analyze_deployments, main

DEPENDENCIES = {
    "gitlab_ci": [],
    "cloud_build": ["gitlab_ci"],
    "terraform_init": ["gitlab_ci"],
    "terraform_plan": ["terraform_init"],
    "terraform_apply": ["terraform_plan"],
    "infra_provisioning": ["terraform_apply"],
    "container_build": ["cloud_build"],
    "image_upload": ["container_build"],
    "cloud_run_deploy": ["infra_provisioning", "image_upload"],
    "service_readiness": ["cloud_run_deploy"],
    "health_checks": ["service_readiness"],
    "gateway_registration": ["service_readiness"],
    "e2e_validation": ["health_checks", "gateway_registration"],
}
INTERVALS = {
    "gitlab_ci": (0, 2),
    "cloud_build": (2, 5),
    "terraform_init": (2, 4),
    "terraform_plan": (4, 7),
    "terraform_apply": (7, 9),
    "infra_provisioning": (9, 10),
    "container_build": (5, 10),
    "image_upload": (10, 12),
    "cloud_run_deploy": (12, 15),
    "service_readiness": (15, 17),
    "health_checks": (17, 18),
    "gateway_registration": (17, 18),
    "e2e_validation": (18, 22),
}


def rows(
    execution: str, intervals: dict[str, tuple[float, float]]
) -> list[dict[str, object]]:
    epoch = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        {
            "execution_id": execution,
            "stage": stage,
            "started_at": (epoch + timedelta(seconds=start)).isoformat(),
            "finished_at": (epoch + timedelta(seconds=end)).isoformat(),
            "source_ref": f"synthetic_test:{stage}",
            "context": {
                "pipeline_id": "synthetic_test",
                "environment": "synthetic_test",
                "architecture_id": "synthetic_test",
            },
        }
        for stage, (start, end) in intervals.items()
    ]


class DeploymentDagTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.dependencies = self.root / "dependencies.json"
        self.dependencies.write_text(json.dumps(DEPENDENCIES), encoding="utf-8")

    def write_timing(self, name: str, data: list[dict[str, object]]) -> Path:
        path = self.root / name
        text = "".join(json.dumps(item) + "\n" for item in data)
        if path.suffix == ".gz":
            with gzip.open(path, "wt", encoding="utf-8") as file:
                file.write(text)
        else:
            path.write_text(text, encoding="utf-8")
        return path

    def test_critical_path_slack_parallelism_and_historical_variability(self) -> None:
        first = self.write_timing("first.jsonl", rows("synthetic_test-1", INTERVALS))
        shorter = {**INTERVALS, "terraform_init": (2, 3.5)}
        second = self.write_timing("second.jsonl.gz", rows("synthetic_test-2", shorter))
        first_hash = hashlib.sha256(first.read_bytes()).hexdigest()
        second_hash = hashlib.sha256(second.read_bytes()).hexdigest()
        result = analyze_deployments(
            [first, second], self.dependencies, evidence_kind="synthetic_test"
        )
        run = result["executions"][0]
        self.assertEqual(run["critical_path_duration_s"], 22)
        self.assertEqual(run["observed_wall_duration_s"], 22)
        self.assertEqual(run["hypothetical_serial_duration_s"], 31)
        self.assertEqual(run["hypothetical_serial_to_ideal_reduction_s"], 9)
        self.assertEqual(run["critical_path_count"], 2)
        self.assertIn("gateway_registration", run["critical_path"])
        self.assertEqual(run["critical_stages_by_duration"][0], "container_build")
        indexed = {stage["stage"]: stage for stage in run["stages"]}
        self.assertEqual(indexed["terraform_init"]["slack_s"], 2)
        self.assertEqual(indexed["container_build"]["slack_s"], 0)
        history = {stage["stage"]: stage for stage in result["historical_variability"]}
        self.assertAlmostEqual(history["terraform_init"]["sample_stddev_s"], 2**-1.5)
        self.assertEqual(result["evidence_kind"], "synthetic_test")
        self.assertEqual(run["timing_artifact"]["sha256"], first_hash)
        self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), first_hash)
        self.assertEqual(hashlib.sha256(second.read_bytes()).hexdigest(), second_hash)

    def test_rejects_cycles_missing_stages_and_inconsistent_timing(self) -> None:
        path = self.write_timing("one.jsonl", rows("synthetic_test", INTERVALS))
        cyclic = {**DEPENDENCIES, "gitlab_ci": ["e2e_validation"]}
        self.dependencies.write_text(json.dumps(cyclic), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cycle"):
            analyze_deployments(
                [path], self.dependencies, evidence_kind="synthetic_test"
            )
        self.dependencies.write_text(json.dumps(DEPENDENCIES), encoding="utf-8")
        missing = self.write_timing(
            "missing.jsonl", rows("synthetic_test", INTERVALS)[:-1]
        )
        with self.assertRaisesRegex(ValueError, "All 13 measured stages"):
            analyze_deployments(
                [missing], self.dependencies, evidence_kind="synthetic_test"
            )
        impossible = {**INTERVALS, "terraform_plan": (3, 7)}
        invalid = self.write_timing("invalid.jsonl", rows("synthetic_test", impossible))
        with self.assertRaisesRegex(ValueError, "violates dependency"):
            analyze_deployments(
                [invalid], self.dependencies, evidence_kind="synthetic_test"
            )
        other_rows = rows("synthetic_test-other", INTERVALS)
        for item in other_rows:
            item["context"] = {
                "pipeline_id": "synthetic_test",
                "environment": "other",
                "architecture_id": "synthetic_test",
            }
        other = self.write_timing("other.jsonl", other_rows)
        with self.assertRaisesRegex(ValueError, "identical contexts"):
            analyze_deployments(
                [path, other], self.dependencies, evidence_kind="synthetic_test"
            )
        self.assertEqual(len(STAGES), 13)

    def test_idle_time_is_not_reported_as_measured_parallelization_gain(self) -> None:
        delayed = {
            stage: (start + 5, end + 5) if stage != "gitlab_ci" else (start, end)
            for stage, (start, end) in INTERVALS.items()
        }
        path = self.write_timing(
            "delayed.jsonl", rows("synthetic_test-delayed", delayed)
        )
        report = analyze_deployments(
            [path], self.dependencies, evidence_kind="synthetic_test"
        )
        run = report["executions"][0]
        self.assertEqual(run["observed_wall_duration_s"], 27)
        self.assertEqual(run["critical_path_duration_s"], 22)
        self.assertEqual(run["hypothetical_serial_to_ideal_reduction_s"], 9)

    def test_cli_and_evidence_validation(self) -> None:
        path = self.write_timing("one.jsonl", rows("synthetic_test", INTERVALS))
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(
                [
                    str(path),
                    "--dependencies",
                    str(self.dependencies),
                    "--evidence-kind",
                    "synthetic_test",
                ]
            )
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["executions"][0]["execution_id"], "synthetic_test")
        with self.assertRaisesRegex(ValueError, "Duplicate execution_id"):
            analyze_deployments(
                [path, path], self.dependencies, evidence_kind="synthetic_test"
            )
        with self.assertRaisesRegex(ValueError, "evidence_kind"):
            analyze_deployments([path], self.dependencies, evidence_kind="unknown")
