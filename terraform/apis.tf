locals {
  base_apis = toset([
    "run.googleapis.com",
    "firestore.googleapis.com",
    "aiplatform.googleapis.com",
    "secretmanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "telemetry.googleapis.com",
    "logging.googleapis.com",
    "artifactregistry.googleapis.com",
    "iam.googleapis.com",
  ])

  internal_access_apis = toset([
    "compute.googleapis.com",
    "iap.googleapis.com",
  ])

  required_apis = setunion(
    local.base_apis,
    var.enable_internal_access ? local.internal_access_apis : toset([]),
  )
}

resource "google_project_service" "enabled" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}
