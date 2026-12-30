resource "google_artifact_registry_repository" "milewise" {
  project       = var.project_id
  location      = var.region
  repository_id = "milewise"
  description   = "Container registry for MileWise Cloud Run deployments"
  format        = "DOCKER"

  depends_on = [google_project_service.enabled]
}

resource "google_vertex_ai_reasoning_engine" "milewise" {
  provider     = google-beta
  project      = var.project_id
  region       = var.region
  display_name = "milewise-concierge-sessions"
  description  = "Managed Vertex AI Session and Memory Bank engine for MileWise"

  spec {
    agent_framework = "google-adk"
  }

  lifecycle {
    ignore_changes = [context_spec]
  }

  depends_on = [google_project_service.enabled]
}
