# Mobile Engineering Intelligence

A backend service that answers two questions about a mobile app, without guessing:

1. **Is this subject's state consistent?** For example, can this installation actually receive push notifications, and does this account's profile agree across every system that holds a copy?
2. **What changed before this crash?** For a Sentry issue, which release introduced it, which commits and Jira tickets shipped in that release, and which commits touched the files in the stack trace?

The rule behind both: when the evidence is missing or ambiguous, the answer is `UNKNOWN` with a finding explaining why. It is never quietly turned into "fine" or "no suspects".

Stack: Python 3.13, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, managed with [uv](https://docs.astral.sh/uv/).

## Contents

- [How it works](#how-it-works)
- [API](#api)
- [Local development](#local-development)
- [Ingesting real data](#ingesting-real-data)
- [Deployment](#deployment)
- [Repository layout](#repository-layout)
- [Design notes](#design-notes)

## How it works

### State reconciliation (`/v1/state`)

Systems report facts about a subject as rows in one generic table, `state_observation`: `(org, subject_type, subject_id, domain, source, key, value, observed_at)`, plus the server's `received_at` and an optional `producer_event_id` that makes a retried write a no-op. At query time the API keeps only the newest row for each `(source, key)` by `observed_at`, with `received_at` breaking ties. That filtering runs in SQL with `ROW_NUMBER() OVER (...)`, not in Python. The remaining rows are then evaluated by that domain's reconciliation logic.

Two domains share the same table with no schema changes between them:

| Domain | Subject type | What it evaluates |
|---|---|---|
| `push` | `installation` | *Combines* three independent signals: backend intent (`push_enabled`), OS capability (`os_permission`) and provider registration (Braze). Produces `effective_state.deliverable` as `true`, `false` or `null`, with precedence `false > unknown > true`. |
| `profile` | `account` | *Compares* copies of the same fact against the field's authoritative source: `email` from `auth`, `postal_code` from `backend`. Produces `effective_state.consistent`. |

Raw values are normalized when they are loaded, and unrecognized tokens are rejected rather than coerced. Writers validate with the same normalizers before storing (`app/reconciliation/validation.py`), so a stored value is one the read path understands. For example, a postal code stored as the JSON number `1067` has already lost the leading zero of `"01067"`, so it is rejected. Staleness is judged against wall-clock time.

`os.permission` takes the platform's own status, `{"platform": "ios", "status": "<UNAuthorizationStatus>"}` or `{"platform": "android", "status": "granted" | "denied" | "channel_blocked"}`, or a platform-neutral `"allowed"`/`"denied"`/`"unknown"`. `app/reconciliation/os_permission.py` is the one place that maps these: iOS `provisional` counts as allowed with an `OS_PERMISSION_QUIET_DELIVERY` finding, `ephemeral` as allowed, `notDetermined` as unknown with an `OS_PERMISSION_NOT_DETERMINED` finding, and Android `channel_blocked` as denied.

Consistency issue codes:

| Domain | Codes |
|---|---|
| `push` | `OS_PERMISSION_BLOCKS_PUSH`, `OS_PERMISSION_QUIET_DELIVERY`, `OS_PERMISSION_NOT_DETERMINED`, `PROVIDER_REGISTRATION_MISSING`, `PROVIDER_REGISTRATION_STALE`, `BACKEND_PROVIDER_STATE_DIVERGED` |
| `profile` | `PROFILE_FIELD_DIVERGED`, `PROFILE_FIELD_MISSING`, `PROFILE_FIELD_SYNC_PENDING` |

### Incident context (`/v1/incidents`)

`python -m app.ingest` pulls three kinds of data into dedicated tables: GitHub tags and commits, the Jira tickets those commits reference, and Sentry issues, events and session counts. `app/incidents/context.py` then walks this chain:

**Sentry issue → first release → git tag → commits since the previous tag → changed files + tickets → suspect commits**

A commit is a suspect when it changed a file that appears in the incident's stack trace. Suspects are ranked by how close the matching frame is to the crash. `suspects` is `"UNKNOWN"`, never `[]`, when:

- the first release has no git tag (`RELEASE_NOT_FOUND`),
- it is the first tagged release, so there is nothing to diff against (`NO_PREVIOUS_RELEASE`),
- no stack frame maps to a repo path (`FRAMES_UNMAPPABLE`): a minified bundle without source maps, `node_modules` (Capacitor core and plugins), or Android/iOS platform frames. A frame maps only when its path exists in the repo tree at the event's release tag (ingested per tag via the GitHub trees API); Kotlin/Java frames are located under `android/` through their package, Swift/Objective-C frames under `ios/` through the build path or a unique in-app file name (`frame_paths.native` in the org config, `app/incidents/frames.py`).

Other findings: `NO_SUSPECT_COMMIT`, `SUSPECT_WITHOUT_TICKET`.

Everything specific to one organization lives in `config/org.<name>.yaml`: repo, Jira project and ticket-key pattern, Sentry org and project, release/tag naming templates, path-to-component globs, and frame-path rewriting. Pointing the service at another org means adding a config file, not changing code. `config/org.demo.yaml` targets the personal demo accounts. `config/org.meinestadt.yaml` is a skeleton for the meinestadt app: its `TODO-meinestadt` placeholders and `VERIFY` assumptions must be resolved before ingesting.

## API

Interactive docs are served at `/docs` while the app is running.

### `POST /v1/observations`

Writes state observations. Callers are server-side producers (such as the app's backend), never devices. Each producer has its own bearer key, bound to one org and the sources it may write. Keys are configured as SHA-256 hashes in `MEI_PRODUCER_KEYS` (see `app/producers.py`). `python -m app.producers new-key` prints a new key and its hash.

```console
$ curl -s -X POST localhost:8000/v1/observations -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{
  "observations": [{
    "event_id": "b0c1-42", "subject_type": "installation", "subject_id": "inst-1",
    "domain": "push", "source": "os", "key": "permission",
    "value": {"platform": "ios", "status": "provisional"}, "observed_at": "2026-12-09T10:00:00Z"
  }]}'
{"inserted": 1, "duplicates": 0}
```

- Up to 500 observations per request. A batch is all-or-nothing.
- The org comes from the key, never from the body.
- `event_id` is the producer's own id. A retried `event_id` counts as a duplicate and is not stored again, so blind retries are safe.
- `401` for a missing or unknown key. `403` when the batch writes a source the key doesn't allow. `422` for any invalid observation, listed by index: an unknown `(domain, source, key)`, a value the read path wouldn't accept, a null value, or an `observed_at` without a timezone or more than 5 minutes in the future.

### `GET /v1/state/{subject_type}/{subject_id}?domain=push|profile&org=demo`

- `domain` defaults to `push`, `org` to `demo`. Observations never cross orgs.
- `400` for an unknown `org`, `subject_type` or `domain`, or when they don't match (`push` requires `installation`, `profile` requires `account`).
- A subject with no observations returns `200` with every state `UNKNOWN`, `deliverable`/`consistent` set to `null`, and `consistency_issues: []`. It does not return `404`, because nothing records which subjects exist, so "doesn't exist" and "hasn't reported yet" look the same.

```console
$ curl -s localhost:8000/v1/state/installation/install-case-c | jq
{
  "subject": { "type": "installation", "id": "install-case-c" },
  "domain": "push",
  "desired_state": { "push_enabled": "ENABLED" },
  "capability_state": { "os_permission": "DENIED" },
  "registration_state": { "provider_registration": "REGISTERED" },
  "effective_state": { "deliverable": false },
  "consistency_issues": [ { "code": "OS_PERMISSION_BLOCKS_PUSH", ... } ]
}
```

### `GET /v1/incidents/{sentry_issue_id}/context?org=demo`

- `org` defaults to `demo`. An `org` with no matching `config/org.<org>.yaml` returns `400`.
- `404` if that Sentry issue hasn't been ingested for the org. An incident is a concrete ingested record, unlike a state subject.
- Returns `incident`, `release`, `commits`, `tickets`, `suspects` (a list or `"UNKNOWN"`) and `findings`.

## Local development

Prerequisites: [uv](https://docs.astral.sh/uv/getting-started/installation/) and either Docker or a local PostgreSQL 16.

### Option A: Docker Compose

```sh
docker compose up --build
```

This starts Postgres plus the API on `localhost:8000`. The container runs `alembic upgrade head` before `uvicorn` starts (`scripts/start.sh`).

### Option B: local Postgres

```sh
uv sync

# One role, two databases: `mei` for dev, `mei_test` for pytest.
psql -U postgres -c "CREATE ROLE mei WITH LOGIN PASSWORD 'mei';"
createdb -U postgres -O mei mei
createdb -U postgres -O mei mei_test

uv run alembic upgrade head               # dev DB (DATABASE_URL defaults to .../mei)
uv run uvicorn app.main:app --reload
```

The connection comes from `DATABASE_URL`, which defaults to `postgresql+psycopg://mei:mei@localhost:5432/mei`. On ECS it is assembled from `DB_HOST`, `DB_USER` and `DB_PASSWORD` (optionally `DB_PORT` and `DB_NAME`) instead; see `app/db.py`.

### Seed data and end-to-end check

```sh
uv run python -m app.seed               # 13 push installations (A–M) + 10 profile accounts (P1–P10)
bash scripts/verify_seed_scenarios.sh   # curl + jq sweep against the running API; needs jq
```

The seed is idempotent: it deletes and re-inserts only its own fixed subject IDs, so re-running it produces identical rows. Seeded timestamps are fixed. Because staleness is judged against wall-clock time, "fresh" seed rows will eventually read as stale. That is expected.

### Tests

```sh
uv run pytest
```

The API and ingestion tests run against a real Postgres database, `mei_test`, not mocks. A session fixture migrates the database to `head`, and each test truncates the tables it uses. `tests/conftest.py` points `DATABASE_URL` at `mei_test` unless you set it yourself. The reconciliation and incident-context logic tests are pure and need no database.

### Schema changes

Alembic owns the schema. The app never calls `create_all`.

```sh
uv run alembic revision --autogenerate -m "describe the change"
uv run alembic upgrade head
```

## Ingesting real data

Copy `.env.example` to `.env` and fill in the read tokens. `.env` is gitignored, and tokens are only read from the environment.

```sh
uv run python -m app.ingest --org demo --days 14    # GitHub + Jira + Sentry -> Postgres
```

Ingestion is read-only towards GitHub, Jira and Sentry. Every write is a Postgres upsert on the table's primary key, so re-runs are idempotent. `--days` sets the Sentry lookback window.

Supporting tools:

- `uv run python -m app.connectors.record --org demo` runs a normal ingest through a recording transport and saves scrubbed vendor responses under `tests/fixtures/vendors/<org>/` for replay in tests. No recordings are committed yet; the current ingestion tests use fake connectors built from `scripts/demo/scenario.py`.
- `uv run python -m scripts.demo.generate {jira|git|sentry-events|sentry-sessions} [--dry-run]` plants the demo scenario in the personal demo accounts. These commands **write** to external services. Use `--dry-run` first.

## Deployment

There is one AWS dev environment (`eu-central-1`), defined with Terraform under `infra/`. It is applied, verified and destroyed again, never left running.

| Path | Purpose |
|---|---|
| `infra/bootstrap/` | Applied once, with local state. Creates the S3 bucket for Terraform state and a monthly budget alert. |
| `infra/envs/dev/` | The environment. It uses its own VPC, or an existing one via `existing_network`. |
| `infra/modules/network` | VPC with public subnets (ALB, NAT gateway) and private subnets (tasks, RDS). |
| `infra/modules/service` | ECR, an internal ALB in the private subnets, and ECS Fargate for the API. The ALB admits only CloudFront, which it checks by prefix list and a secret header. It also defines the API task's IAM role (Claude Platform on AWS and X-Ray) and an ADOT sidecar that sends traces to X-Ray. |
| `infra/modules/edge` | CloudFront, with HTTPS on its default certificate. The ALB is a VPC origin, so CloudFront reaches it through the private subnets, not the internet. A CloudFront Function IPv4 allowlist (`allowed_cidrs`) is the only control on reads, and a second one on top of producer keys for `POST /v1/observations`. |
| `infra/modules/database` | RDS Postgres in the private subnets. |
| `infra/modules/secrets` | Secrets Manager entries for the ingestion credentials and for `MEI_PRODUCER_KEYS`. Terraform creates the ingestion secrets **empty**, and creates the producer-keys secret as `[]` (no writers). A person sets the values (below). |
| `infra/modules/jobs` | The ingestion task (ingest, then retention). EventBridge Scheduler runs it every 6 hours. It is the only task that can read the vendor credentials. |
| `infra/modules/observability` | SNS email alerts, and alarms for: API down, 5xx, LLM errors, database CPU and storage, and ingestion that failed to start or exited non-zero. Also a CloudWatch dashboard. |
| `infra/modules/github_oidc` | The GitHub Actions role that pushes images. |

```sh
cd infra/envs/dev
cp backend.hcl.example backend.hcl && cp terraform.tfvars.example terraform.tfvars   # both gitignored; fill in
terraform init -backend-config=backend.hcl
terraform apply                      # first pass: image_tag = "", schedule off
# set each vendor credential yourself (names: terraform output vendor_secret_names)
aws secretsmanager put-secret-value --secret-id mei-dev/sentry-read-token --secret-string "$SENTRY_READ_TOKEN"
# allow a producer to write (hashes only; give the key itself to the producer). Then force a new deployment.
aws secretsmanager put-secret-value --secret-id mei-dev/producer-keys --secret-string '[{"name": "app-backend", "org": "demo", "sources": ["backend", "os"], "sha256": "..."}]'
```

- **Database password:** the RDS-managed password reaches the task as its own secret. `app/db.py` URL-quotes it when building the connection string, because it may contain characters like `@` or `/`.
- **LLM:** the API calls Claude through **Claude Platform on AWS** (`LLM_PROVIDER=aws`). It authenticates with the task role, so there's no API key.
  - Set `anthropic_aws_workspace_id` to a workspace created in the AWS console.
  - Inference geography on that platform is Global or US only, with no EU option. That's an open question for any GDPR review.
- **Data handling:**
  - Ingestion minimises personal data before storing it (`app/privacy.py`).
  - `retention_days` in the org config bounds how long event payloads and generated text are kept.
  - Request logs record route templates, never ids.

**CI:** `.github/workflows/ci.yml` runs the tests, `alembic check`, and `terraform fmt` and `validate` on every PR.

`.github/workflows/image.yml` builds the Docker image and pushes it to ECR, tagged with the commit SHA.
- It runs on pushes to `main` that touch app, config, migration or image files, and can also be triggered manually.
- It authenticates to AWS through GitHub OIDC, so no AWS keys are stored in the repo.
- It is skipped until the repo variables `AWS_ROLE_ARN` and `ECR_REPOSITORY` (optionally `AWS_REGION`) are set.

## Repository layout

```
app/
  main.py                 FastAPI app; mounts the state and incident routers
  db.py                   engine/session, DATABASE_URL or DB_* resolution
  models.py               SQLAlchemy models (state_observation + incident-context tables)
  api/                    HTTP layer: state.py, incidents.py
  reconciliation/         pure domain logic: push_state.py, profile_state.py, common.py
  incidents/              pure incident-context logic, event normalization, DB loading
  connectors/             read-only GitHub / Jira / Sentry clients + recording transport
  ingest.py               CLI: vendor data -> Postgres (upserts)
  orgs.py                 typed loader for config/org.<name>.yaml
  seed.py                 deterministic A–M / P1–P10 fixtures
alembic/                  migrations (Alembic owns the schema)
config/                   per-org configuration (no secrets)
scripts/
  start.sh                container entrypoint: migrate, then serve
  verify_seed_scenarios.sh
  demo/                   demo-data scenario + generator (writes to external accounts)
infra/                    Terraform: bootstrap, envs/dev, modules
tests/                    pytest; API/ingest tests use a real mei_test Postgres
```

## Design notes

- **UNKNOWN is a first-class answer.** No observations, stale data, unmappable frames and untagged releases each produce `UNKNOWN` and an explanatory finding. A confident "all good" would be wrong.
- **Pure logic, thin edges.** `app/reconciliation/` and `app/incidents/context.py` do no I/O and are tested directly. The API modules only load data and serialize the result.
- **One generic observation table.** New state domains are additions to `DOMAINS` in `app/api/state.py` plus a reconciliation module. No new tables.
- **Org-specific values are config.** Nothing about a particular GitHub repo, Jira project or Sentry org is hard-coded.
- **Architecture context** (ADRs, the MVP plan, the A–M and P1–P10 scenario tables) lives in the separate `context-vault` repository. `AGENTS.md` and `CLAUDE.md` describe how to use it. The `mvp_*.md` files in this repo are working notes from the MVP build steps.
