import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TF_DIR = ROOT / "infra" / "terraform"
SCRIPT = ROOT / "scripts" / "gcp_lifecycle.sh"
TF_FILES = [
    "versions.tf",
    "variables.tf",
    "apis.tf",
    "iam_wif.tf",
    "storage_and_messaging.tf",
    "logging_views.tf",
    "monitoring_dashboard.tf",
    "compute_and_gateway.tf",
    "outputs.tf",
    "backend.tf",
]


def tf_text(name: str) -> str:
    return (TF_DIR / name).read_text()


def active_tf(name: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", tf_text(name), flags=re.DOTALL)
    return re.sub(r"#.*", "", text)


def balanced(text: str) -> bool:
    """Llaves/corchetes/paréntesis balanceados, ignorando cadenas."""
    stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', text)
    stripped = re.sub(r"#.*", "", stripped)
    return all(stripped.count(a) == stripped.count(b) for a, b in ("{}", "[]", "()"))


class TerraformStructureTests(unittest.TestCase):
    def test_collector_tail_sampling_pipeline(self) -> None:
        config = yaml.safe_load(
            (ROOT / "infra" / "otel" / "otel-collector-config.yaml").read_text()
        )
        receivers = config["receivers"]["otlp"]["protocols"]
        self.assertEqual(receivers["http"]["endpoint"], "0.0.0.0:4318")
        self.assertEqual(receivers["grpc"]["endpoint"], "0.0.0.0:4317")
        processors = config["processors"]
        sampling = processors["tail_sampling"]
        self.assertEqual(sampling["decision_wait"], "5s")
        self.assertEqual(sampling["num_traces"], 50000)
        policies = {policy["name"]: policy for policy in sampling["policies"]}
        self.assertEqual(
            policies["errors-100pct"]["status_code"]["status_codes"], ["ERROR"]
        )
        self.assertEqual(
            policies["armor-blocked-100pct"]["string_attribute"],
            {"key": "armor.verdict", "values": ["BLOCKED", "FLAGGED"]},
        )
        self.assertEqual(
            policies["healthy-traffic-10pct"]["probabilistic"]["sampling_percentage"],
            10,
        )
        self.assertEqual(
            config["service"]["pipelines"]["traces"]["processors"],
            ["memory_limiter", "tail_sampling", "batch"],
        )

    def test_all_terraform_files_exist_and_are_balanced(self) -> None:
        for name in TF_FILES:
            with self.subTest(name):
                self.assertTrue((TF_DIR / name).is_file())
                self.assertTrue(balanced(tf_text(name)))

    def test_state_is_stored_in_the_gcs_bucket(self) -> None:
        text = tf_text("backend.tf")
        self.assertIn('backend "gcs"', text)
        self.assertIn('bucket = "t-mobile-geap-sbox-tfstate"', text)
        self.assertIn('prefix = "terraform/state"', text)

    def test_variable_defaults(self) -> None:
        text = tf_text("variables.tf")
        for variable, default in {
            "project_id": "t-mobile-geap-sbox",
            "region": "us-central1",
            "image_tag": "latest",
            "environment": "lab",
        }.items():
            self.assertRegex(
                text,
                rf'variable "{variable}" \{{[^}}]*default\s*=\s*"{default}"',
            )
        self.assertIn('variable "github_repo"', text)

    def test_required_apis_are_enabled(self) -> None:
        text = tf_text("apis.tf")
        for api in (
            "run",
            "apigateway",
            "pubsub",
            "bigquery",
            "logging",
            "monitoring",
            "cloudtrace",
            "artifactregistry",
            "iamcredentials",
        ):
            self.assertIn(f'"{api}.googleapis.com"', text)

    def test_bigquery_is_destroyable_and_partitioned(self) -> None:
        text = tf_text("storage_and_messaging.tf")
        self.assertRegex(text, r"delete_contents_on_destroy\s*=\s*true")
        self.assertRegex(text, r"deletion_protection\s*=\s*false")
        self.assertIn("time_partitioning", text)
        for column in (
            "simulation_run_id",
            "combination_id",
            "scale_step",
            "client_trace_id",
            "agent_trace_id",
            "mcp_trace_id",
            "hop_lost_at",
            "e2e_latency_ms",
            "bq_ingest_latency_ms",
            "http_status",
            "pii_leaked",
        ):
            self.assertIn(f'name = "{column}"', text)
        self.assertIn("bigquery_config", text)
        self.assertIn("agent-telemetry-dlq", text)

    def test_restricted_resources_are_disabled_but_accounts_remain(self) -> None:
        text = tf_text("iam_wif.tf")
        active = active_tf("iam_wif.tf")
        for account in (
            "sa-agent-lab-runtime",
            "sa-agent-lab-gateway",
            "sa-github-deployer",
        ):
            self.assertIn(account, active)
        for resource in (
            "google_project_iam_member",
            "google_iam_workload_identity_pool",
            "google_iam_workload_identity_pool_provider",
            "google_service_account_iam_member",
        ):
            self.assertIn(f'resource "{resource}"', text)
            self.assertNotIn(f'resource "{resource}"', active)
        for name in TF_FILES:
            self.assertNotIn("google_service_account_key", tf_text(name))

    def test_restricted_logging_and_resource_iam_are_disabled(self) -> None:
        views = tf_text("logging_views.tf")
        active_views = active_tf("logging_views.tf")
        for resource in (
            "google_logging_project_bucket_config",
            "google_logging_project_sink",
            "google_logging_log_view",
        ):
            self.assertIn(f'resource "{resource}"', views)
            self.assertNotIn(f'resource "{resource}"', active_views)
        storage = active_tf("storage_and_messaging.tf")
        self.assertIn('resource "google_bigquery_dataset_iam_member"', storage)
        for resource in (
            "google_project_iam_member",
            "google_pubsub_topic_iam_member",
            "google_pubsub_subscription_iam_member",
        ):
            self.assertNotIn(f'resource "{resource}"', storage)
        self.assertNotIn(
            'resource "google_cloud_run_v2_service_iam_member"',
            active_tf("compute_and_gateway.tf"),
        )

    def test_cloud_run_configuration(self) -> None:
        compute = tf_text("compute_and_gateway.tf")
        self.assertIn("agent-observability-service", compute)
        self.assertIn('value = "gcp"', compute)
        self.assertIn("google_api_gateway_gateway", compute)
        self.assertIn(
            "var.runtime_service_account", active_tf("compute_and_gateway.tf")
        )
        outputs = active_tf("outputs.tf")
        for output in (
            "cloud_run_url",
            "api_gateway_url",
            "bigquery_table",
            "pubsub_topic",
        ):
            self.assertIn(f'output "{output}"', outputs)
        self.assertNotIn('output "workload_identity_provider"', outputs)

    def test_remote_mcp_cloud_run_has_no_iam_binding(self) -> None:
        compute = active_tf("compute_and_gateway.tf")
        self.assertIn('resource "google_cloud_run_v2_service" "mcp_server"', compute)
        self.assertIn('value = "mcp_server.main:app"', compute)
        self.assertIn('name  = "MCP_MODE"', compute)
        agent = compute.split('resource "google_cloud_run_v2_service" "agent"')[1]
        self.assertRegex(agent, r'name\s*=\s*"agent"')
        self.assertRegex(agent, r'name\s*=\s*"mcp-sidecar"')
        self.assertIn('value = "http://127.0.0.1:8081"', agent)
        self.assertIn('name  = "MCP_FORWARD_AUTH"\n        value = "false"', agent)
        self.assertIn('depends_on = ["mcp-sidecar", "otel-collector"]', agent)
        self.assertIn('name  = "PORT"\n        value = "8081"', agent)
        self.assertEqual(
            agent.count('name  = "ENABLE_CLOUD_MONITORING"\n        value = "false"'),
            2,
        )
        agent_container = agent.split('name  = "mcp-sidecar"')[0]
        self.assertRegex(agent_container, r'cpu\s*=\s*"2"')
        self.assertRegex(agent_container, r'memory\s*=\s*"2Gi"')
        sidecar_container = agent.split('name  = "mcp-sidecar"')[1].split(
            'name  = "otel-collector"'
        )[0]
        self.assertRegex(sidecar_container, r'memory\s*=\s*"1Gi"')
        self.assertIn('name  = "otel-collector"', agent)
        self.assertRegex(agent, r"max_instance_request_concurrency\s*=\s*80")
        self.assertRegex(agent, r"min_instance_count\s*=\s*1")
        self.assertRegex(agent, r"max_instance_count\s*=\s*10")
        self.assertEqual(agent.count('name  = "ENABLE_OTEL_COLLECTOR"'), 2)
        self.assertIn("value = tostring(var.mcp_enable_cloud_trace)", compute)
        self.assertNotIn('resource "google_cloud_run_v2_service_iam_member"', compute)
        self.assertIn('output "mcp_server_url"', active_tf("outputs.tf"))

    def test_openapi_is_valid_yaml_routing_to_cloud_run(self) -> None:
        spec = yaml.safe_load((TF_DIR / "openapi.yaml").read_text())
        self.assertEqual(spec["swagger"], "2.0")
        self.assertEqual(spec["x-google-backend"]["address"], "${cloud_run_url}")
        self.assertIn("/agentes/{agent_id}/invoke", spec["paths"])
        self.assertIn("/gateway/v1/invoke", spec["paths"])
        for path in ("/ui", "/governance/overview", "/governance/team-view/{team_id}"):
            self.assertIn(path, spec["paths"])
        self.assertIn("/health", spec["paths"])


class LifecycleScriptTests(unittest.TestCase):
    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "DRY_RUN": "1"}
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_script_is_executable_with_valid_bash_syntax(self) -> None:
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        syntax = subprocess.run(
            ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_deploy_builds_the_image_before_the_full_apply(self) -> None:
        result = self.run_script("deploy")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertLess(
            out.index("-target="), out.index("gcloud auth configure-docker")
        )
        self.assertLess(
            out.index("gcloud auth configure-docker"), out.index("docker build")
        )
        self.assertLess(out.index("docker build"), out.index("docker push"))
        self.assertLess(out.index("docker push"), out.rindex("apply"))
        self.assertIn("Dockerfile.otel", out)
        self.assertNotIn("gcloud builds submit", out)
        self.assertIn("apply -auto-approve", out)

    def test_update_passes_a_new_image_tag(self) -> None:
        out = self.run_script("update").stdout
        self.assertLess(out.index("docker build"), out.index("docker push"))
        self.assertLess(out.index("docker push"), out.index("apply -auto-approve"))
        self.assertRegex(out, r"apply -auto-approve .*-var=image_tag=\d{14}-\S+")
        self.assertNotIn("destroy", out)

    def test_destroy_force_destroys_and_verifies_cloud_run(self) -> None:
        result = self.run_script("destroy", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("destroy -auto-approve", result.stdout)
        self.assertIn("gcloud run services list", result.stdout)
        self.assertIn("metadata.name=mock-mcp-server", result.stdout)

    def test_unknown_subcommand_prints_usage(self) -> None:
        result = self.run_script("bogus")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage", result.stderr)


class MakefileAndWorkflowTests(unittest.TestCase):
    def test_makefile_lifecycle_targets(self) -> None:
        makefile = (ROOT / "Makefile").read_text()
        for target in ("deploy", "update", "destroy"):
            self.assertRegex(
                makefile,
                rf"(?m)^{target}:\n\t\./scripts/gcp_lifecycle\.sh {target}$",
            )

    def test_deploy_workflow_uses_wif_and_manual_dispatch(self) -> None:
        text = (ROOT / ".github" / "workflows" / "deploy-gcp.yml").read_text()
        workflow = yaml.safe_load(text)
        trigger = workflow.get("on", workflow.get(True))
        self.assertEqual(
            trigger["workflow_dispatch"]["inputs"]["action"]["options"],
            ["deploy", "update", "destroy"],
        )
        self.assertEqual(workflow["jobs"]["lifecycle"]["environment"], "sandbox")
        self.assertIn("google-github-actions/auth@v2", text)
        self.assertIn("secrets.WIF_PROVIDER", text)
        self.assertIn("secrets.WIF_SERVICE_ACCOUNT", text)
        self.assertNotIn("credentials_json", text)
