#!/usr/bin/env bash
# Runs the official PLE dev-set evaluator on this machine, which needs Docker
# with at least 4 CPUs and 16 GB of memory available (each dev task declares
# 4 CPUs and 8 GB, and the harness container beside it takes 2 CPUs).
#
#   ./scripts/run-local.sh wind-diaphragm-shear,seismic-diaphragm-shear
#
# Secrets are read from your terminal, never from this file: a Hugging Face read
# token with access to google/physical-engineerings-last-exam, and an
# OpenAI-compatible model key (any provider you have). Nothing is written into
# the entry repository, which is what the competition rules require.
set -euo pipefail

TASKS="${1:-wind-diaphragm-shear}"
MODEL_API="${MODEL_API:-openai-compatible/openai/gpt-4.1}"
MODEL_BASE_URL="${MODEL_BASE_URL:-https://models.github.ai/inference}"
MODEL_NAME="${MODEL_NAME:-openai/gpt-4.1}"

here="$(cd "$(dirname "$0")/.." && pwd)"
work="${PLE_WORK_DIR:-$HOME/ple-work}"

command -v docker >/dev/null || { echo "Docker is not installed or not on PATH"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running"; exit 1; }
command -v uv >/dev/null || { echo "uv is not installed: https://docs.astral.sh/uv/"; exit 1; }

cpus=$(docker info --format '{{.NCPU}}')
mem=$(docker info --format '{{.MemTotal}}')
echo "Docker sees $cpus CPUs and $((mem / 1024 / 1024 / 1024)) GB of memory; a dev task needs 4 CPUs and 16 GB."

mkdir -p "$work"
if [ ! -d "$work/kit" ]; then
  git clone --depth 1 https://github.com/google-research/ple.git "$work/kit"
fi

uv tool install harbor==0.20.0 --with websockets >/dev/null 2>&1 || true

if [ -z "${HF_TOKEN:-}" ]; then
  printf 'Hugging Face read token (input hidden): '
  read -rs HF_TOKEN; echo
fi
if [ -z "${MODEL_API_KEY:-}" ]; then
  printf 'Model API key (input hidden): '
  read -rs MODEL_API_KEY; echo
fi

envfile="$work/local.env"
umask 077
{
  echo "HF_TOKEN=$HF_TOKEN"
  echo "MODEL_API_KEY=$MODEL_API_KEY"
  echo "JUDGE_BASE_URL=$MODEL_BASE_URL"
  echo "JUDGE_API_KEY=$MODEL_API_KEY"
  echo "JUDGE_MODEL=$MODEL_NAME"
} > "$envfile"

# Point the entry at the model for this local run; the submitted commit is
# switched back to a google-cloud model afterwards (the rules allow this).
entry="$work/entry"
rm -rf "$entry"
cp -r "$here" "$entry"
python3 - "$entry/submission.yaml" "$MODEL_API" "$MODEL_BASE_URL" <<'PY'
import re, sys
path, api, base = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path).read()
text = re.sub(r"^model_api:.*$", f"model_api: {api}", text, flags=re.M)
text = re.sub(r"^model_base_url:.*$", f"model_base_url: {base}", text, flags=re.M)
if "model_base_url:" not in text:
    text = re.sub(r"^(model_api:.*)$", rf"\1\nmodel_base_url: {base}", text, flags=re.M)
open(path, "w").write(text)
PY
rm -rf "$entry/.git"

cd "$work/kit"
echo "running: $TASKS"
uv run python eval/run.py "$entry" --tasks "$TASKS" --env-file "$envfile"

echo
echo "artifacts written to $entry/artifacts — copy that folder into the entry repository and commit it."
