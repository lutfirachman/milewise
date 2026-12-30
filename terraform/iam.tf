resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "milewise-runtime"
  display_name = "MileWise Runtime Service Account"
  description  = "Least-privilege identity for Cloud Run dashboard, Firestore ledger, Vertex AI inference/sessions, and OTel."
  depends_on   = [google_project_service.enabled]
}

locals {
  runtime_roles = toset([
    "roles/datastore.user",
    "roles/aiplatform.user",
    "roles/secretmanager.secretAccessor",
    "roles/cloudtrace.agent",
    "roles/telemetry.writer",
    "roles/logging.logWriter",
  ])
}

resource "google_project_iam_member" "runtime" {
  for_each = local.runtime_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.runtime.email}"
}
