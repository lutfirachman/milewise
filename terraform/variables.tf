variable "project_id" {
  description = "Google Cloud project ID hosting MileWise."
  type        = string
}

variable "region" {
  description = "Primary regional deployment location for Cloud Run, Artifact Registry, Firestore, and Agent Engine."
  type        = string
  default     = "us-central1"
}

variable "model_location" {
  description = "Vertex AI endpoint location for Gemini 3.x inference."
  type        = string
  default     = "global"
}

variable "deploy_profile" {
  description = "Ingress and IAM exposure profile: 'restricted_org' (internal LB + IAM) or 'public' (allUsers + app OAuth)."
  type        = string
  default     = "restricted_org"

  validation {
    condition     = contains(["public", "restricted_org"], var.deploy_profile)
    error_message = "deploy_profile must be either 'public' or 'restricted_org'."
  }
}

variable "service_name" {
  description = "Cloud Run service name for the MileWise FastAPI dashboard."
  type        = string
  default     = "milewise-dashboard"
}

variable "container_image" {
  description = "Container image URI for Cloud Run (defaults to bootstrap image; CI updates with ignore_changes)."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "public_base_url" {
  description = "Exact external HTTPS URL used for OAuth redirects and Origin CSRF verification."
  type        = string
}

variable "allowed_email_domains" {
  description = "Comma-separated OAuth email domains permitted to sign in (empty allows all verified Google accounts unless allowed_emails is set)."
  type        = string
  default     = ""
}

variable "allowed_emails" {
  description = "Comma-separated explicit OAuth email addresses permitted to sign in."
  type        = string
  default     = ""
}

variable "max_instance_count" {
  description = "Maximum Cloud Run container instances."
  type        = number
  default     = 2
}

variable "firestore_database_name" {
  description = "Dedicated Native Firestore database name for MileWise user ledgers."
  type        = string
  default     = "milewise"
}

variable "enable_internal_access" {
  description = "When true, provisions a VPC, Regional Internal ALB + Serverless NEG, and a zero-external-IP IAP bastion running an OIDC-injecting proxy."
  type        = bool
  default     = false
}

variable "bastion_zone" {
  description = "Compute Engine zone for the optional IAP bastion proxy VM."
  type        = string
  default     = "us-central1-a"
}

variable "iap_tunnel_members" {
  description = "IAM members granted roles/iap.tunnelResourceAccessor on the bastion VM (e.g., [\"user:driver@example.com\"])."
  type        = list(string)
  default     = []
}

variable "iap_local_port" {
  description = "Local workstation port used in the generated start-iap-tunnel command (match the port in public_base_url)."
  type        = number
  default     = 8080
}
