mock_provider "aws" {}

variables {
  security_group_id = "sg-0123456789abcdef0"
}

run "disabled_by_default" {
  command = plan

  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.http) == 0
    error_message = "HTTP ingress must be disabled by default."
  }
}

run "enabled_for_restricted_sources" {
  command = plan

  variables {
    enable_http_ingress = true
    external_cidrs      = ["192.0.2.0/24", "2001:db8::/32"]
  }

  assert {
    condition = (
      aws_vpc_security_group_ingress_rule.http["192.0.2.0/24"].cidr_ipv4 == "192.0.2.0/24" &&
      aws_vpc_security_group_ingress_rule.http["2001:db8::/32"].cidr_ipv6 == "2001:db8::/32" &&
      alltrue([for rule in aws_vpc_security_group_ingress_rule.http : rule.from_port == 80 && rule.to_port == 80])
    )
    error_message = "HTTP rules must use the requested restricted sources and TCP port 80."
  }
}

run "reject_empty_enabled_sources" {
  command = plan

  variables {
    enable_http_ingress = true
  }

  expect_failures = [var.external_cidrs]
}

run "reject_public_ipv4" {
  command = plan

  variables {
    enable_http_ingress = true
    external_cidrs      = ["0.0.0.0/0"]
  }

  expect_failures = [var.external_cidrs]
}

run "reject_public_ipv6" {
  command = plan

  variables {
    enable_http_ingress = true
    external_cidrs      = ["::/0"]
  }

  expect_failures = [var.external_cidrs]
}

run "reject_malformed_sources" {
  command = plan

  variables {
    enable_http_ingress = true
    external_cidrs      = ["invalid"]
  }

  expect_failures = [var.external_cidrs]
}
