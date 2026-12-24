mock_provider "aws" {}

run "policy_without_long_lived_credentials" {
  command = plan

  variables {
    name_prefix = "awc"
    policy_json = jsonencode({
      Version   = "2012-10-17"
      Statement = [{ Effect = "Allow", Action = ["sts:GetCallerIdentity"], Resource = "*" }]
    })
  }

  assert {
    condition     = length(aws_iam_user.infrastructure) == 0 && length(aws_iam_access_key.infrastructure) == 0
    error_message = "Creating a policy must not create credentials by default."
  }
}

run "optional_user_and_key" {
  command = plan

  variables {
    name_prefix       = "awc"
    create_iam_user   = true
    create_access_key = true
    policy_json = jsonencode({
      Version   = "2012-10-17"
      Statement = [{ Effect = "Allow", Action = ["sts:GetCallerIdentity"], Resource = "*" }]
    })
  }

  assert {
    condition     = length(aws_iam_user.infrastructure) == 1 && length(aws_iam_user_policy_attachment.infrastructure) == 1 && length(aws_iam_access_key.infrastructure) == 1
    error_message = "Opting in must create and attach the user and create its key."
  }
}

run "reject_key_without_user" {
  command = plan

  variables {
    name_prefix       = "awc"
    create_access_key = true
    policy_json = jsonencode({
      Version   = "2012-10-17"
      Statement = [{ Effect = "Allow", Action = ["sts:GetCallerIdentity"], Resource = "*" }]
    })
  }

  expect_failures = [var.create_access_key]
}

run "reject_invalid_policy" {
  command = plan

  variables {
    name_prefix = "awc"
    policy_json = "{}"
  }

  expect_failures = [var.policy_json]
}

run "reject_non_array_statements" {
  command = plan

  variables {
    name_prefix = "awc"
    policy_json = jsonencode({ Version = "2012-10-17", Statement = "not-an-array" })
  }

  expect_failures = [var.policy_json]
}
