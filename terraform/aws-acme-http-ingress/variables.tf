variable "security_group_id" {
  description = "Existing AWS security group attached to the intended HTTP challenge endpoint."
  type        = string

  validation {
    condition     = can(regex("^sg-[0-9a-f]{8}([0-9a-f]{9})?$", var.security_group_id))
    error_message = "Supply the ID of an existing AWS security group."
  }
}

variable "enable_http_ingress" {
  description = "Create restricted TCP port 80 ingress rules; disabled by default."
  type        = bool
  default     = false
}

variable "external_cidrs" {
  description = "Restricted source CIDRs from the common EXTERNAL_CIDRS allowlist."
  type        = set(string)
  default     = []

  validation {
    condition = alltrue([
      for cidr in var.external_cidrs :
      try(cidrhost(cidr, 0) != "" && tonumber(split("/", cidr)[1]) > 0, false)
    ])
    error_message = "Use valid restricted IPv4 or IPv6 CIDRs; world-open sources are prohibited."
  }

  validation {
    condition     = !var.enable_http_ingress || length(var.external_cidrs) > 0
    error_message = "Enabling HTTP ingress requires at least one restricted source CIDR."
  }
}
