output "public_zone_ids" {
  description = "Created public zone IDs keyed by DNS name."
  value       = { for name, zone in aws_route53_zone.public : name => zone.zone_id }
}

output "public_zone_name_servers" {
  description = "Name servers to delegate for created public zones."
  value       = { for name, zone in aws_route53_zone.public : name => zone.name_servers }
}

output "policy_arns" {
  description = "DNS policy ARNs keyed by consumer."
  value       = { for name, policy in aws_iam_policy.dns : name => policy.arn }
}

output "iam_user_names" {
  description = "Created IAM user names keyed by consumer."
  value       = { for name, user in aws_iam_user.dns : name => user.name }
}

output "access_key_ids" {
  description = "Created access key IDs keyed by consumer."
  value       = { for name, key in aws_iam_access_key.dns : name => key.id }
  sensitive   = true
}

output "secret_access_keys" {
  description = "Created secret access keys keyed by consumer; also stored in Terraform state."
  value       = { for name, key in aws_iam_access_key.dns : name => key.secret }
  sensitive   = true
}
