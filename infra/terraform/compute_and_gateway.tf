locals {
  image           = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}/agent-observability-service:${var.image_tag}"
  collector_image = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}/otel-collector:${var.image_tag}"
}

resource "google_cloud_run_v2_service" "mcp_server" {
  project             = var.project_id
  name                = "mock-mcp-server"
  location            = var.region
  labels              = { environment = var.environment }
  deletion_protection = false

  template {
    service_account = var.runtime_service_account != null ? var.runtime_service_account : google_service_account.runtime.email
    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = local.image

      ports {
        container_port = 8080
      }

      env {
        name  = "APP_MODULE"
        value = "mcp_server.main:app"
      }
      env {
        name  = "TELEMETRY_BACKEND"
        value = "gcp"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "OTEL_SERVICE_NAME"
        value = "mock-mcp-server"
      }
      env {
        name  = "ENABLE_CLOUD_TRACE"
        value = tostring(var.mcp_enable_cloud_trace)
      }
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_service" "agent" {
  project  = var.project_id
  name     = "agent-observability-service"
  location = var.region
  labels   = { environment = var.environment }

  # Permite que `make destroy` elimine el servicio.
  deletion_protection = false

  template {
    service_account                  = var.runtime_service_account != null ? var.runtime_service_account : google_service_account.runtime.email
    max_instance_request_concurrency = 80

    scaling {
      min_instance_count = 1
      max_instance_count = 10
    }

    containers {
      name       = "agent"
      image      = local.image
      depends_on = ["mcp-sidecar", "otel-collector"]

      ports {
        container_port = 8080
      }

      resources {
        cpu_idle = false
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      liveness_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        period_seconds    = 30
        timeout_seconds   = 2
        failure_threshold = 3
      }

      env {
        name  = "APP_MODULE"
        value = "app.main:app"
      }
      env {
        name  = "TELEMETRY_BACKEND"
        value = "gcp"
      }
      env {
        name  = "ENABLE_CLOUD_TRACE"
        value = "false"
      }
      env {
        name  = "ENABLE_CLOUD_MONITORING"
        value = "false"
      }
      env {
        name  = "ENABLE_OTEL_COLLECTOR"
        value = "true"
      }
      env {
        name  = "SCALE_MODE"
        value = "true"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "BIGQUERY_TABLE"
        value = "${var.project_id}.telemetry_lab.simulation_traces"
      }
      env {
        name  = "OTEL_SERVICE_NAME"
        value = "agent-observability-lab"
      }
      env {
        name  = "TELEMETRY_TOPIC"
        value = google_pubsub_topic.telemetry.name
      }
      env {
        name  = "MCP_MODE"
        value = "remote"
      }
      env {
        name  = "MCP_SERVER_URL"
        value = "http://127.0.0.1:8081"
      }
      env {
        name  = "MCP_FORWARD_AUTH"
        value = "false"
      }
    }

    containers {
      name  = "mcp-sidecar"
      image = local.image

      resources {
        cpu_idle = false
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }

      startup_probe {
        http_get {
          path = "/health"
          port = 8081
        }
      }

      liveness_probe {
        http_get {
          path = "/health"
          port = 8081
        }
        period_seconds    = 30
        timeout_seconds   = 2
        failure_threshold = 3
      }

      env {
        name  = "APP_MODULE"
        value = "mcp_server.main:app"
      }
      env {
        name  = "PORT"
        value = "8081"
      }
      env {
        name  = "TELEMETRY_BACKEND"
        value = "gcp"
      }
      env {
        name  = "ENABLE_CLOUD_TRACE"
        value = "false"
      }
      env {
        name  = "ENABLE_CLOUD_MONITORING"
        value = "false"
      }
      env {
        name  = "ENABLE_OTEL_COLLECTOR"
        value = "true"
      }
      env {
        name  = "SCALE_MODE"
        value = "true"
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "OTEL_SERVICE_NAME"
        value = "mock-mcp-server"
      }
    }

    containers {
      name  = "otel-collector"
      image = local.collector_image

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }

      resources {
        cpu_idle = false
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }

      startup_probe {
        tcp_socket {
          port = 4317
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
  ]
}

/* Disabled in the sandbox: Cloud Run IAM changes are restricted.
resource "google_cloud_run_v2_service_iam_member" "gateway_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.agent.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.gateway.email}"
}
*/

resource "google_api_gateway_api" "agent" {
  provider     = google-beta
  project      = var.project_id
  api_id       = "agent-lab-api"
  display_name = "Agent lab API (${var.environment})"

  depends_on = [google_project_service.apis]
}

resource "google_api_gateway_api_config" "agent" {
  provider             = google-beta
  project              = var.project_id
  api                  = google_api_gateway_api.agent.api_id
  api_config_id_prefix = "agent-lab-cfg-"

  openapi_documents {
    document {
      path = "openapi.yaml"
      contents = base64encode(templatefile("${path.module}/openapi.yaml", {
        cloud_run_url = google_cloud_run_v2_service.agent.uri
      }))
    }
  }

  gateway_config {
    backend_config {
      google_service_account = google_service_account.gateway.email
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "google_api_gateway_gateway" "agent" {
  provider   = google-beta
  project    = var.project_id
  region     = var.region
  api_config = google_api_gateway_api_config.agent.id
  gateway_id = "agent-lab-gateway"
  labels     = { environment = var.environment }
}
