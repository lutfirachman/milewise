output "cloud_run_url" {
  description = "Cloud Run service URI for the MileWise FastAPI dashboard."
  value       = google_cloud_run_v2_service.dashboard.uri
}

output "runtime_service_account_email" {
  description = "Runtime service account email bound to Cloud Run."
  value       = google_service_account.runtime.email
}

output "firestore_database_name" {
  description = "Dedicated Native Firestore database name."
  value       = google_firestore_database.milewise.name
}

output "agent_engine_id" {
  description = "Managed Vertex AI Reasoning Engine resource identifier."
  value       = google_vertex_ai_reasoning_engine.milewise.name
}

output "artifact_registry_repository" {
  description = "Artifact Registry repository path for container pushes."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.milewise.repository_id}"
}

output "deploy_profile" {
  description = "Active network/IAM profile applied to Cloud Run."
  value       = var.deploy_profile
}

output "internal_alb_ip" {
  description = "Internal Application Load Balancer VIP when enable_internal_access is true."
  value       = var.enable_internal_access ? google_compute_address.internal_alb[0].address : null
}

output "bastion_instance_name" {
  description = "IAP bastion instance name when enable_internal_access is true."
  value       = var.enable_internal_access ? google_compute_instance.bastion[0].name : null
}

output "bastion_zone" {
  description = "Compute Engine zone hosting the IAP bastion when enable_internal_access is true."
  value       = var.enable_internal_access ? google_compute_instance.bastion[0].zone : null
}

output "iap_tunnel_command" {
  description = "Command to tunnel localhost (var.iap_local_port) to the IAP bastion OIDC proxy when enable_internal_access is true."
  value = var.enable_internal_access ? (
    "gcloud compute start-iap-tunnel ${google_compute_instance.bastion[0].name} 8080 --local-host-port=localhost:${var.iap_local_port} --zone=${google_compute_instance.bastion[0].zone} --project=${var.project_id}"
  ) : null
}
