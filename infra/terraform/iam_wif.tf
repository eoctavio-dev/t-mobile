data "google_project" "this" {
  project_id = var.project_id
}

locals {
  runtime_roles = [
    "roles/cloudtrace.agent",
    "roles/monitoring.metricWriter",
    "roles/logging.logWriter",
    "roles/pubsub.publisher",
    "roles/bigquery.dataEditor",
  ]

  # Roles que necesita el pipeline para aplicar/destruir esta topología.
  deployer_roles = [
    "roles/run.admin",
    "roles/apigateway.admin",
    "roles/pubsub.admin",
    "roles/bigquery.admin",
    "roles/logging.admin",
    "roles/artifactregistry.admin",
    "roles/cloudbuild.builds.editor",
    "roles/storage.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/iam.serviceAccountUser",
    "roles/iam.workloadIdentityPoolAdmin",
    "roles/resourcemanager.projectIamAdmin",
    "roles/serviceusage.serviceUsageAdmin",
  ]
}

# --- Identidad de ejecución (Cloud Run) --------------------------------------
resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "sa-agent-lab-runtime"
  display_name = "Agent lab runtime (${var.environment})"

  depends_on = [google_project_service.apis]
}

/* Disabled in the sandbox: project IAM changes are restricted.
resource "google_project_iam_member" "runtime" {
  for_each = toset(local.runtime_roles)

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.runtime.email}"
}
*/

# --- Identidad del API Gateway (solo invoca Cloud Run) -----------------------
resource "google_service_account" "gateway" {
  project      = var.project_id
  account_id   = "sa-agent-lab-gateway"
  display_name = "Agent lab API Gateway (${var.environment})"

  depends_on = [google_project_service.apis]
}

# --- Workload Identity Federation para GitHub Actions ------------------------
resource "google_service_account" "github_deployer" {
  project      = var.project_id
  account_id   = "sa-github-deployer"
  display_name = "GitHub Actions deployer (${var.environment})"

  depends_on = [google_project_service.apis]
}

/* Disabled in the sandbox: IAM and Workload Identity Federation are restricted.
resource "google_project_iam_member" "github_deployer" {
  for_each = toset(local.deployer_roles)

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.github_deployer.email}"
}

resource "google_iam_workload_identity_pool" "github" {
  project                   = var.project_id
  workload_identity_pool_id = "github-pool"
  display_name              = "GitHub Actions pool"

  depends_on = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-provider"
  display_name                       = "GitHub OIDC"

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }

  # Solo tokens del repositorio indicado pueden usar el proveedor.
  attribute_condition = "assertion.repository == \"${var.github_repo}\""

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "github_wif" {
  service_account_id = google_service_account.github_deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repo}"
}
*/
