# Vendor credentials for ingestion. Terraform creates the secrets EMPTY: their
# values are set by a person with `aws secretsmanager put-secret-value`, so no
# token ever passes through Terraform state, the repo or an assistant.
# recovery_window_in_days = 0 lets a destroyed dev stack be re-applied at once.

locals {
  # env var name read by app/connectors/clients.py -> secret name suffix
  credentials = {
    SENTRY_READ_TOKEN = "sentry-read-token"
    JIRA_EMAIL        = "jira-email"
    JIRA_API_TOKEN    = "jira-api-token"
    GITHUB_READ_TOKEN = "github-read-token"
  }
}

resource "aws_secretsmanager_secret" "vendor" {
  for_each = local.credentials

  name                    = "${var.name}/${each.value}"
  description             = "Ingestion credential ${each.key} (value set by hand, never by Terraform)"
  recovery_window_in_days = 0
}

# Hashes of the bearer keys that state observation producers write with
# (app/producers.py). Unlike the vendor tokens it starts with a value, "[]"
# (no producers, so every write is refused), because the API task can't
# start while a secret it references has no version. Only hashes go in here;
# Terraform never overwrites what a person set.
resource "aws_secretsmanager_secret" "producer_keys" {
  name                    = "${var.name}/producer-keys"
  description             = "MEI_PRODUCER_KEYS: producer write-key hashes (value set by hand, never by Terraform)"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "producer_keys_initial" {
  secret_id     = aws_secretsmanager_secret.producer_keys.id
  secret_string = "[]"

  lifecycle {
    ignore_changes = [secret_string]
  }
}
