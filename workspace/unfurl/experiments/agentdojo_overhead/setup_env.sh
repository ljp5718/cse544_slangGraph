#!/usr/bin/env bash
# Build the AgentDojo overhead evaluation's own Python environment, OUTSIDE the repository.
#
# It never runs the project's interpreter, never installs into or writes to the project's .uv-venv, and builds
# nothing in libs/. Everything it makes is under $UNFURL_EVAL (default: a folder next to the repository).
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
EVAL=${UNFURL_EVAL:-$(dirname "$REPO")/unfurl-eval}
PY=${EVAL_PYTHON:-/usr/bin/python3.12}
PROJECT_SITE="$REPO/.uv-venv/lib/python3.12/site-packages"

if [ -e "$EVAL/venv" ]; then
  echo "$EVAL/venv already exists; remove it to build again" >&2
  exit 1
fi
mkdir -p "$EVAL/results"
"$PY" -m venv "$EVAL/venv"
EPY="$EVAL/venv/bin/python"

# 1. The project's third-party packages at its exact versions, read from its venv's metadata (read only).
"$EPY" -I -B "$HERE/project_requirements.py" "$PROJECT_SITE" > "$EVAL/requirements.txt"
"$EPY" -I -B -m pip install --no-cache-dir --quiet -r "$EVAL/requirements.txt"

# 2. AgentDojo, without its own dependency list, because two of its dependencies do not fit the project:
#    - langchain: AgentDojo never imports it, and its recent releases pull langgraph from PyPI, which would hide the
#      repository's slangGraph. It is left out.
#    - google-genai: imported by AgentDojo's Gemini client, never called here. Every recent release requires
#      tenacity<9.2.0 and the project has 9.2.1, so it is installed without its dependency list; its other
#      dependencies are installed normally. That one unmet bound is recorded in pip_check.txt.
#    Everything else AgentDojo needs is installed against the project's pins (-c).
"$EPY" -I -B -m pip install --no-cache-dir --quiet --no-deps agentdojo==0.1.35 google-genai==3.11.1
"$EPY" -I -B -m pip install --no-cache-dir --quiet -c "$EVAL/requirements.txt" \
  openai anthropic cohere deepdiff docstring-parser rich "pydantic[email]" pyyaml click python-dotenv tenacity \
  typing-extensions anyio "google-auth[requests]" httpx2 requests websockets distro sniffio

# 3. The project's own code, read in place: the same directories the project venv points at, plus workspace/ for
#    unfurl. Nothing is built or installed in the repository.
SITE=$("$EPY" -I -c "import sysconfig; print(sysconfig.get_paths()['purelib'])")
{
  echo "$REPO/workspace"
  for pth in "$PROJECT_SITE"/_editable_impl_*.pth; do cat "$pth"; echo; done
} > "$SITE/unfurl_project.pth"

# 4. Check what was built: the project's exact versions, no langgraph from PyPI, the repository's code.
"$EPY" -I -B -m pip check > "$EVAL/pip_check.txt" || true
"$EPY" -I -B "$HERE/verify_env.py" "$REPO" "$EVAL/requirements.txt"
echo "evaluation environment ready in $EVAL"
