variable "name_prefix" {
  description = "Prefix for DNS IAM policy and optional user names."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,40}$", var.name_prefix))
    error_message = "Use 1-41 characters valid in AWS IAM names."
  }
}

variable "public_zone_names" {
  description = "Public Route 53 zones to create; existing zones must not be listed here."
  type        = set(string)
  default     = []
}

variable "existing_zone_ids" {
  description = "Existing public or private Route 53 zone IDs to include in DNS policies."
  type        = set(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.existing_zone_ids : can(regex("^Z[A-Z0-9]+$", id))])
    error_message = "Use Route 53 zone IDs such as Z123ABC, without a hostedzone/ prefix."
  }
}

variable "create_iam_users" {
  description = "Create IAM users and attach the DNS policies. Prefer workload roles when possible."
  type        = bool
  default     = false
}

variable "create_access_keys" {
  description = "Create long-lived keys for the IAM users. The secrets are stored in Terraform state."
  type        = bool
  default     = false

  validation {
    condition     = !var.create_access_keys || var.create_iam_users
    error_message = "create_access_keys requires create_iam_users."
  }
}

variable "tags" {
  description = "Tags applied to created AWS resources."
  type        = map(string)
  default     = {}
}
