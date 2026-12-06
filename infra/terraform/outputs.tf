output "cloud_run_url" {
  description = "Direct URL of the Cloud Run service (IAM protected)."
  value       = google_cloud_run_v2_service.agent.uri
}

output "mcp_server_url" {
  description = "Direct URL of the MCP Cloud Run service (IAM protected)."
  value       = google_cloud_run_v2_service.mcp_server.uri
}

output "api_gateway_url" {
  description = "Public API Gateway URL."
  value       = "https://${google_api_gateway_gateway.agent.default_hostname}"
}

output "bigquery_table" {
  description = "Fully qualified BigQuery table for simulation traces."
  value       = "${var.project_id}.${google_bigquery_dataset.telemetry.dataset_id}.${google_bigquery_table.simulation_traces.table_id}"
}

output "pubsub_topic" {
  description = "Telemetry events topic."
  value       = google_pubsub_topic.telemetry.id
}

/* Disabled while Workload Identity Federation is unavailable in the sandbox.
output "workload_identity_provider" {
  description = "Value for the WIF_PROVIDER GitHub secret."
  value       = google_iam_workload_identity_pool_provider.github.name
}
*/

output "github_deployer_service_account" {
  description = "Value for the WIF_SERVICE_ACCOUNT GitHub secret."
  value       = google_service_account.github_deployer.email
}

output "artifact_registry_repository" {
  description = "Docker repository path."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}
