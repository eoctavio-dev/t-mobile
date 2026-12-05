locals {
  # vista -> team_id que puede ver
  log_views = {
    "view-payments" = "team-payments"
    "view-network"  = "team-network"
    "view-cyber"    = "team-cyber"
    "view-support"  = "team-support"
  }
}

/* Disabled in the sandbox: creation of custom logging buckets is restricted.
resource "google_logging_project_bucket_config" "governance" {
  project        = var.project_id
  location       = var.region
  bucket_id      = "tmo-governance-logs"
  retention_days = 30
  description    = "Governed agent logs (${var.environment})"

  index_configs {
    field_path = "jsonPayload.agent_id"
    type       = "INDEX_TYPE_STRING"
  }

  index_configs {
    field_path = "jsonPayload.team_id"
    type       = "INDEX_TYPE_STRING"
  }

  depends_on = [google_project_service.apis]
}

resource "google_logging_log_view" "team" {
  for_each = local.log_views

  name        = each.key
  bucket      = google_logging_project_bucket_config.governance.id
  description = "Logs of ${each.value} only"
  filter      = "SOURCE(\"projects/${var.project_id}\") AND jsonPayload.team_id = \"${each.value}\""
}

# Enruta los logs de Cloud Run al bucket gobernado.
resource "google_logging_project_sink" "governance" {
  project     = var.project_id
  name        = "sink-agent-governance"
  destination = "logging.googleapis.com/${google_logging_project_bucket_config.governance.id}"
  filter      = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"agent-observability-service\""

  unique_writer_identity = false
}
*/
