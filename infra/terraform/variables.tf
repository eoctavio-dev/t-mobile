variable "project_id" {
  description = "GCP project that hosts the lab."
  type        = string
  default     = "t-mobile-geap-sbox"
}

variable "region" {
  description = "Default region for regional resources."
  type        = string
  default     = "us-central1"
}

variable "image_tag" {
  description = "Tag of the agent-observability-service image in Artifact Registry."
  type        = string
  default     = "latest"
}

variable "environment" {
  description = "Environment label applied to resources."
  type        = string
  default     = "lab"
}

variable "runtime_service_account" {
  description = "Existing service account email for Cloud Run; null uses the lab runtime account."
  type        = string
  default     = null
}

variable "mcp_enable_cloud_trace" {
  description = "Enable Cloud Trace export from the MCP server."
  type        = bool
  default     = false
}

variable "github_repo" {
  description = "GitHub repository (owner/repo) allowed to deploy through Workload Identity Federation."
  type        = string
  default     = "eoctavio-dev/t-mobile"
}
