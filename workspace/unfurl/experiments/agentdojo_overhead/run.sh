#!/usr/bin/env bash
# Run the AgentDojo overhead comparison in the evaluation's own venv (setup_env.sh), in a clean environment:
# - only HOME, LANG, PATH (with cedar) and TMPDIR are set: no API key or other variable of yours reaches the run;
# - Python runs isolated (-I) and writes no bytecode (-B);
# - the run starts in its own new folder, $UNFURL_EVAL/results/<date-time>/, where its results go;
# - its TMPDIR is <that folder>/tmp, counted and removed at the end.
# Extra arguments go to run.py (for example --repeat 1 --suites banking).
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
EVAL=${UNFURL_EVAL:-$(dirname "$REPO")/unfurl-eval}
OUT="$EVAL/results/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$EVAL/results"
mkdir "$OUT"  # fails rather than reuse a folder
mkdir "$OUT/tmp"
cd "$OUT"

exec env -i HOME="$HOME" LANG=C.UTF-8 TMPDIR="$OUT/tmp" \
  PATH="$HOME/.cargo/bin:/usr/local/bin:/usr/bin:/bin" \
  "$EVAL/venv/bin/python" -I -B "$HERE/run.py" --repo "$REPO" --out "$OUT" "$@"
