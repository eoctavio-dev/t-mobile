resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = "agent-lab"
  description   = "Docker images for the agent observability lab"
  format        = "DOCKER"
  labels        = { environment = var.environment }

  depends_on = [google_project_service.apis]
}

resource "google_pubsub_topic" "telemetry" {
  project = var.project_id
  name    = "agent-telemetry-events"
  labels  = { environment = var.environment }

  depends_on = [google_project_service.apis]
}

resource "google_pubsub_topic" "telemetry_dlq" {
  project = var.project_id
  name    = "agent-telemetry-dlq"
  labels  = { environment = var.environment }

  depends_on = [google_project_service.apis]
}

resource "google_bigquery_dataset" "telemetry" {
  project    = var.project_id
  dataset_id = "telemetry_lab"
  location   = var.region
  labels     = { environment = var.environment }

  # Permite que `make destroy` borre el dataset aunque tenga filas.
  delete_contents_on_destroy = true

  depends_on = [google_project_service.apis]
}

resource "google_bigquery_table" "simulation_traces" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.telemetry.dataset_id
  table_id   = "simulation_traces"

  deletion_protection = false

  time_partitioning {
    type  = "DAY"
    field = "event_ts"
  }

  schema = jsonencode([
    { name = "event_ts", type = "TIMESTAMP", mode = "NULLABLE" },
    { name = "simulation_run_id", type = "STRING", mode = "NULLABLE" },
    { name = "combination_id", type = "STRING", mode = "NULLABLE" },
    { name = "scale_step", type = "INTEGER", mode = "NULLABLE" },
    { name = "client_trace_id", type = "STRING", mode = "NULLABLE" },
    { name = "agent_trace_id", type = "STRING", mode = "NULLABLE" },
    { name = "mcp_trace_id", type = "STRING", mode = "NULLABLE" },
    { name = "hop_lost_at", type = "STRING", mode = "NULLABLE" },
    { name = "e2e_latency_ms", type = "FLOAT", mode = "NULLABLE" },
    { name = "bq_ingest_latency_ms", type = "FLOAT", mode = "NULLABLE" },
    { name = "http_status", type = "INTEGER", mode = "NULLABLE" },
    { name = "pii_leaked", type = "BOOLEAN", mode = "NULLABLE" },
    { name = "trace_id", type = "STRING", mode = "NULLABLE" },
    { name = "span_id", type = "STRING", mode = "NULLABLE" },
    { name = "team_id", type = "STRING", mode = "NULLABLE" },
    { name = "agent_id", type = "STRING", mode = "NULLABLE" },
    { name = "event_type", type = "STRING", mode = "NULLABLE" },
    { name = "logging_strategy", type = "STRING", mode = "NULLABLE" },
    { name = "otel_strategy", type = "STRING", mode = "NULLABLE" },
    { name = "correlated", type = "BOOLEAN", mode = "NULLABLE" },
    { name = "armor_verdict", type = "STRING", mode = "NULLABLE" },
    { name = "dlp_redactions", type = "INTEGER", mode = "NULLABLE" },
    { name = "latency_ms", type = "FLOAT", mode = "NULLABLE" },
    { name = "recorded_at", type = "TIMESTAMP", mode = "NULLABLE" },
    { name = "profile", type = "STRING", mode = "NULLABLE" },
    { name = "window_index", type = "INTEGER", mode = "NULLABLE" },
    { name = "requests", type = "INTEGER", mode = "NULLABLE" },
    { name = "p95_ms", type = "FLOAT", mode = "NULLABLE" },
    { name = "correlation_rate_pct", type = "FLOAT", mode = "NULLABLE" },
    { name = "blocked", type = "INTEGER", mode = "NULLABLE" },
    { name = "errors_429", type = "INTEGER", mode = "NULLABLE" },
    { name = "errors_507", type = "INTEGER", mode = "NULLABLE" },
  ])
}

# Cuenta de servicio gestionada de Pub/Sub (escribe en BigQuery y publica al DLQ).
locals {
  pubsub_service_agent = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_bigquery_dataset_iam_member" "pubsub_writer" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.telemetry.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = local.pubsub_service_agent
}

/* Disabled in the sandbox: project and topic IAM changes are restricted.
resource "google_project_iam_member" "pubsub_bq_metadata" {
  project = var.project_id
  role    = "roles/bigquery.metadataViewer"
  member  = local.pubsub_service_agent
}

resource "google_pubsub_topic_iam_member" "dlq_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.telemetry_dlq.name
  role    = "roles/pubsub.publisher"
  member  = local.pubsub_service_agent
}
*/

resource "google_pubsub_subscription" "telemetry_to_bq" {
  project = var.project_id
  name    = "agent-telemetry-to-bq"
  topic   = google_pubsub_topic.telemetry.id
  labels  = { environment = var.environment }

  bigquery_config {
    table               = "${var.project_id}.${google_bigquery_dataset.telemetry.dataset_id}.${google_bigquery_table.simulation_traces.table_id}"
    use_table_schema    = true
    drop_unknown_fields = true
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.telemetry_dlq.id
    max_delivery_attempts = 5
  }

  depends_on = [
    google_bigquery_dataset_iam_member.pubsub_writer,
  ]
}

/* Disabled in the sandbox: subscription IAM changes are restricted.
resource "google_pubsub_subscription_iam_member" "dlq_subscriber" {
  project      = var.project_id
  subscription = google_pubsub_subscription.telemetry_to_bq.name
  role         = "roles/pubsub.subscriber"
  member       = local.pubsub_service_agent
}
*/
