"""LLM settings. The model and effort are overridable per environment; the
prompt version is part of every cache key, so changing a prompt means bumping
it (stored outputs for the old version are then simply not reused)."""

import os

# "anthropic": the Claude API with ANTHROPIC_API_KEY (local development).
# "aws": Claude Platform on AWS -- same API surface and model ids, authenticated
# by IAM/SigV4 (e.g. the ECS task role); needs AWS_REGION and
# ANTHROPIC_AWS_WORKSPACE_ID. Inference geography there is Global or US only.
PROVIDER = os.environ.get("LLM_PROVIDER", "anthropic")
MODEL = os.environ.get("LLM_MODEL", "claude-opus-5-5")
# Always sent explicitly: claude-opus-5-5's API default is "medium", one below claude-opus-5's.
EFFORT = os.environ.get("LLM_EFFORT", "high")
MAX_TOKENS = 16000  # non-streaming: stays well under the SDK's HTTP timeout
PROMPT_VERSION = "2026-09-25.1"
# Server-side refusal fallback: a policy decline is re-run on Anthropic's
# recommended model for that refusal category (Claude API only).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
