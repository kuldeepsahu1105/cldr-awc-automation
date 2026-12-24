mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

run "policies_without_long_lived_credentials" {
  command = plan

  variables {
    name_prefix       = "awc"
    existing_zone_ids = ["Z123ABC"]
  }

  assert {
    condition     = length(aws_iam_policy.dns) == 2 && length(aws_iam_user.dns) == 0 && length(aws_iam_access_key.dns) == 0
    error_message = "DNS policies must not create IAM users or access keys by default."
  }

  assert {
    condition = one([
      for statement in data.aws_iam_policy_document.dns.statement : statement.resources
      if contains(statement.actions, "route53:ChangeResourceRecordSets")
    ]) == toset(["arn:aws:route53:::hostedzone/Z123ABC"])
    error_message = "DNS record changes must be restricted to the configured zones."
  }
}

run "optional_credentials" {
  command = plan

  variables {
    name_prefix        = "awc"
    existing_zone_ids  = ["Z123ABC"]
    create_iam_users   = true
    create_access_keys = true
  }

  assert {
    condition     = length(aws_iam_user.dns) == 2 && length(aws_iam_access_key.dns) == 2
    error_message = "Enabling credentials must create users and access keys for both consumers."
  }
}

run "keys_require_users" {
  command = plan

  variables {
    name_prefix        = "awc"
    existing_zone_ids  = ["Z123ABC"]
    create_access_keys = true
  }

  expect_failures = [var.create_access_keys]
}

run "reject_empty_zones" {
  command = plan

  variables {
    name_prefix = "awc"
  }

  expect_failures = [aws_iam_policy.dns]
}

run "zones_are_not_force_destroyed" {
  command = plan

  variables {
    name_prefix       = "awc"
    public_zone_names = ["example.test"]
  }

  assert {
    condition     = aws_route53_zone.public["example.test"].force_destroy == false
    error_message = "Hosted zones must not force-delete existing records."
  }
}
