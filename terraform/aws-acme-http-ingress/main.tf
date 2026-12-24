terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0, < 7.0"
    }
  }
}

resource "aws_vpc_security_group_ingress_rule" "http" {
  for_each = var.enable_http_ingress ? var.external_cidrs : toset([])

  security_group_id = var.security_group_id
  description       = "Optional HTTP access for ACME HTTP-01"
  cidr_ipv4         = can(cidrnetmask(each.value)) ? each.value : null
  cidr_ipv6         = can(cidrnetmask(each.value)) ? null : each.value
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}
