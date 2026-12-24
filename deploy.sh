#!/bin/sh
# Copy the plugin into a Hermes home for local testing. Usage: ./deploy.sh [HERMES_HOME]
set -eu
src=$(cd "$(dirname "$0")" && pwd)
dst="${1:-${HERMES_HOME:-$HOME/.hermes}}/plugins/session-inspector"
mkdir -p "$dst/dashboard" "$dst/desktop"
cp "$src/plugin.yaml" "$src/__init__.py" "$src/composition.py" "$src/store.py" "$src/README.md" "$src/LICENSE" "$dst/"
cp "$src/dashboard/manifest.json" "$src/dashboard/plugin_api.py" "$dst/dashboard/"
cp "$src/desktop/plugin.js" "$dst/desktop/"
echo "Copied to $dst. Restart Hermes to load it: hermes gateway restart"
