resource "random_password" "session_secret" {
  length  = 48
  special = false
}

resource "google_secret_manager_secret" "session_secret" {
  project   = var.project_id
  secret_id = "milewise-session-secret"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret_version" "session_secret" {
  secret      = google_secret_manager_secret.session_secret.id
  secret_data = random_password.session_secret.result
}

# Populate versions for the OAuth secrets out-of-band after apply:
#   printf "%s" "<CLIENT_ID>" | gcloud secrets versions add milewise-oauth-client-id --data-file=-
#   printf "%s" "<CLIENT_SECRET>" | gcloud secrets versions add milewise-oauth-client-secret --data-file=-
resource "google_secret_manager_secret" "oauth_client_id" {
  project   = var.project_id
  secret_id = "milewise-oauth-client-id"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret" "oauth_client_secret" {
  project   = var.project_id
  secret_id = "milewise-oauth-client-secret"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

locals {
  secret_ids = {
    session_secret      = google_secret_manager_secret.session_secret.secret_id
    oauth_client_id     = google_secret_manager_secret.oauth_client_id.secret_id
    oauth_client_secret = google_secret_manager_secret.oauth_client_secret.secret_id
  }
}

resource "google_secret_manager_secret_iam_member" "runtime_secret_access" {
  for_each  = local.secret_ids
  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}
