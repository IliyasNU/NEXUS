#!/usr/bin/env bash
# Builds everything that belongs to a release into dist/. Used by .github/workflows.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

rm -rf dist
(cd web && npm ci && npm run build)
NEXUS_RELEASE=1 uv build --wheel --quiet # refuses to build without the dashboard
{
  echo "# $(basename dist/*.whl)"
  uv export --quiet --frozen --no-dev --no-emit-project --no-hashes --no-header
} >dist/constraints.txt
cp scripts/setup.sh compose.yaml dist/
ls -l dist
