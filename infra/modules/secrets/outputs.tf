output "env_to_arn" {
  description = "Environment variable name -> secret ARN, for ECS task definition secrets."
  value       = { for env, secret in aws_secretsmanager_secret.vendor : env => secret.arn }
}

output "names" {
  description = "Secret names, for aws secretsmanager put-secret-value --secret-id."
  value       = { for env, secret in aws_secretsmanager_secret.vendor : env => secret.name }
}

output "producer_keys_secret_arn" {
  description = "Secret the API reads MEI_PRODUCER_KEYS from."
  value       = aws_secretsmanager_secret.producer_keys.arn
  # The API task can't start until the secret has a value.
  depends_on = [aws_secretsmanager_secret_version.producer_keys_initial]
}

output "producer_keys_secret_name" {
  value = aws_secretsmanager_secret.producer_keys.name
}
