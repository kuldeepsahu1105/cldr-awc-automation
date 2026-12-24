output "policy_arn" {
  description = "ARN of the infrastructure policy; attach to the chosen AWS principal if no user is created."
  value       = aws_iam_policy.infrastructure.arn
}

output "iam_user_name" {
  description = "Name of the optional infrastructure IAM user."
  value       = try(aws_iam_user.infrastructure[0].name, null)
}

output "iam_user_arn" {
  description = "ARN of the optional infrastructure IAM user."
  value       = try(aws_iam_user.infrastructure[0].arn, null)
}

output "access_key_id" {
  description = "Optional infrastructure access key ID."
  value       = try(aws_iam_access_key.infrastructure[0].id, null)
  sensitive   = true
}

output "secret_access_key" {
  description = "Optional infrastructure secret key; also present in Terraform state."
  value       = try(aws_iam_access_key.infrastructure[0].secret, null)
  sensitive   = true
}
