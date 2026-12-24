terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0, < 7.0"
    }
  }
}

data "aws_partition" "current" {}

resource "aws_route53_zone" "public" {
  for_each = var.public_zone_names

  name          = each.value
  comment       = "Managed by CCF and AWC automation"
  force_destroy = false
  tags          = var.tags
}

locals {
  zone_ids = setunion(var.existing_zone_ids, toset([for zone in aws_route53_zone.public : zone.zone_id]))
  zone_arns = [
    for zone_id in local.zone_ids : "arn:${data.aws_partition.current.partition}:route53:::hostedzone/${zone_id}"
  ]
  identities = toset(["external-dns", "cert-manager"])
}

data "aws_iam_policy_document" "dns" {
  statement {
    sid       = "ChangeSelectedZones"
    actions   = ["route53:ChangeResourceRecordSets", "route53:ListResourceRecordSets", "route53:GetHostedZone"]
    resources = local.zone_arns
  }

  statement {
    sid       = "DiscoverZones"
    actions   = ["route53:ListHostedZones", "route53:ListHostedZonesByName"]
    resources = ["*"]
  }

  statement {
    sid       = "ReadChangeStatus"
    actions   = ["route53:GetChange"]
    resources = ["arn:${data.aws_partition.current.partition}:route53:::change/*"]
  }
}

resource "aws_iam_policy" "dns" {
  for_each = local.identities

  name   = "${var.name_prefix}-${each.key}"
  policy = data.aws_iam_policy_document.dns.json
  tags   = var.tags

  lifecycle {
    precondition {
      condition     = length(local.zone_ids) > 0
      error_message = "Supply at least one existing zone ID or one public zone name."
    }
  }
}

resource "aws_iam_user" "dns" {
  for_each = var.create_iam_users ? local.identities : toset([])

  name = "${var.name_prefix}-${each.key}"
  tags = var.tags
}

resource "aws_iam_user_policy_attachment" "dns" {
  for_each = aws_iam_user.dns

  user       = each.value.name
  policy_arn = aws_iam_policy.dns[each.key].arn
}

resource "aws_iam_access_key" "dns" {
  for_each = var.create_access_keys ? aws_iam_user.dns : {}

  user = each.value.name
}
