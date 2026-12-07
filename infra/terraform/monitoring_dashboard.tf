locals {
  governance_labels = {
    team_id       = "EXTRACT(jsonPayload.team_id)"
    otel_strategy = "EXTRACT(jsonPayload.otel_strategy)"
  }
}

resource "google_logging_metric" "agent_e2e_total_requests" {
  project = var.project_id
  name    = "agent_e2e_total_requests"
  filter  = "resource.type=\"cloud_run_revision\" AND jsonPayload.event_type=\"governance_request\""
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key        = "team_id"
      value_type = "STRING"
    }
    labels {
      key        = "otel_strategy"
      value_type = "STRING"
    }
  }
  label_extractors = local.governance_labels
  depends_on       = [google_project_service.apis]
}

resource "google_logging_metric" "agent_e2e_correlated_requests" {
  project = var.project_id
  name    = "agent_e2e_correlated_requests"
  filter  = "resource.type=\"cloud_run_revision\" AND jsonPayload.event_type=\"governance_request\" AND jsonPayload.correlated=true"
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key        = "team_id"
      value_type = "STRING"
    }
    labels {
      key        = "otel_strategy"
      value_type = "STRING"
    }
  }
  label_extractors = local.governance_labels
  depends_on       = [google_project_service.apis]
}

resource "google_logging_metric" "agent_mcp_latency_ms" {
  project         = var.project_id
  name            = "agent_mcp_latency_ms"
  filter          = "resource.type=\"cloud_run_revision\" AND jsonPayload.event_type=\"governance_mcp_call\""
  value_extractor = "EXTRACT(jsonPayload.mcp_latency_ms)"
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "ms"
    labels {
      key        = "team_id"
      value_type = "STRING"
    }
    labels {
      key        = "tool_name"
      value_type = "STRING"
    }
  }
  label_extractors = {
    team_id   = "EXTRACT(jsonPayload.team_id)"
    tool_name = "EXTRACT(jsonPayload.tool_name)"
  }
  bucket_options {
    explicit_buckets {
      bounds = [5, 10, 25, 50, 75, 100, 150, 200, 300, 500, 1000, 2500]
    }
  }
  depends_on = [google_project_service.apis]
}

resource "google_logging_metric" "agent_dlp_redactions_total" {
  project         = var.project_id
  name            = "agent_dlp_redactions_total"
  filter          = "resource.type=\"cloud_run_revision\" AND jsonPayload.event_type=\"governance_request\""
  value_extractor = "EXTRACT(jsonPayload.dlp_redactions)"
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "1"
    labels {
      key        = "team_id"
      value_type = "STRING"
    }
  }
  label_extractors = { team_id = "EXTRACT(jsonPayload.team_id)" }
  bucket_options {
    explicit_buckets {
      bounds = [1, 2, 5, 10, 20, 50, 100]
    }
  }
  depends_on = [google_project_service.apis]
}

resource "google_logging_metric" "agent_container_health_checks" {
  project = var.project_id
  name    = "agent_container_health_checks"
  filter  = "resource.type=\"cloud_run_revision\" AND jsonPayload.event_type=\"governance_health\""
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key        = "service_name"
      value_type = "STRING"
    }
  }
  label_extractors = { service_name = "EXTRACT(jsonPayload.service_name)" }
  depends_on       = [google_project_service.apis]
}

resource "google_monitoring_dashboard" "agent_governance" {
  project        = var.project_id
  dashboard_json = file("${path.module}/../observability/dashboard_agent_governance.json")
  depends_on = [
    google_logging_metric.agent_e2e_total_requests,
    google_logging_metric.agent_e2e_correlated_requests,
    google_logging_metric.agent_mcp_latency_ms,
    google_logging_metric.agent_dlp_redactions_total,
    google_logging_metric.agent_container_health_checks,
  ]
}
