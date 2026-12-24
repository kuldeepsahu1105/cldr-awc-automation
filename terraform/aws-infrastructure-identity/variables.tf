variable "name_prefix" {
  description = "Prefix for the infrastructure IAM policy and optional user."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,40}$", var.name_prefix))
    error_message = "Use 1-41 characters valid in AWS IAM names."
  }
}

variable "policy_json" {
  description = "Operator-reviewed IAM policy document for the AWC AWS infrastructure integration."
  type        = string

  validation {
    condition = try(
      jsondecode(var.policy_json).Version == "2012-10-17" &&
      can(jsondecode(var.policy_json).Statement[0].Effect),
      false
    )
    error_message = "Provide a JSON IAM policy document with Version 2012-10-17 and a nonempty Statement array."
  }
}

variable "create_iam_user" {
  description = "Create an IAM user and attach the policy; prefer an existing role where supported."
  type        = bool
  default     = false
}

variable "create_access_key" {
  description = "Create a long-lived access key for the user; its secret is stored in Terraform state."
  type        = bool
  default     = false

  validation {
    condition     = !var.create_access_key || var.create_iam_user
    error_message = "create_access_key requires create_iam_user."
  }
}

variable "tags" {
  description = "Tags applied to created AWS resources."
  type        = map(string)
  default     = {}
}
