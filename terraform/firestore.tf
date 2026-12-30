resource "google_firestore_database" "milewise" {
  project                           = var.project_id
  name                              = var.firestore_database_name
  location_id                       = var.region
  type                              = "FIRESTORE_NATIVE"
  delete_protection_state           = "DELETE_PROTECTION_ENABLED"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_ENABLED"

  depends_on = [google_project_service.enabled]
}

resource "google_firestore_index" "readings_status_date" {
  project     = var.project_id
  database    = google_firestore_database.milewise.name
  collection  = "readings"
  query_scope = "COLLECTION"

  fields {
    field_path = "status"
    order      = "ASCENDING"
  }

  fields {
    field_path = "reading_date"
    order      = "DESCENDING"
  }
}

resource "google_firestore_index" "planned_trips_status_date" {
  project     = var.project_id
  database    = google_firestore_database.milewise.name
  collection  = "planned_trips"
  query_scope = "COLLECTION"

  fields {
    field_path = "status"
    order      = "ASCENDING"
  }

  fields {
    field_path = "planned_date"
    order      = "ASCENDING"
  }
}
