terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0, < 7.0"
    }
  }
}

resource "aws_iam_policy" "infrastructure" {
  name        = "${var.name_prefix}-awc-infrastructure"
  description = "Operator-reviewed AWC infrastructure permissions"
  policy      = var.policy_json
  tags        = var.tags
}

resource "aws_iam_user" "infrastructure" {
  count = var.create_iam_user ? 1 : 0

  name = "${var.name_prefix}-awc-infrastructure"
  tags = var.tags
}

resource "aws_iam_user_policy_attachment" "infrastructure" {
  count = var.create_iam_user ? 1 : 0

  user       = aws_iam_user.infrastructure[0].name
  policy_arn = aws_iam_policy.infrastructure.arn
}

resource "aws_iam_access_key" "infrastructure" {
  count = var.create_access_key ? 1 : 0

  user = aws_iam_user.infrastructure[0].name
}
