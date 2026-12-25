#!/usr/bin/env bash
set -euo pipefail

demo="$(cd "$(dirname "$0")" && pwd)"
cd "$demo/../.."
sha=d2e37eba4cf3fe14c510f3f602b675b74a5289e4
if ! git cat-file -e "$sha^{commit}" 2>/dev/null; then
    remote="${GENUI_FRONTEND_REMOTE:-github-tb}"
    if [[ "$remote" == github-tb ]] && ! git remote get-url github-tb >/dev/null 2>&1; then
        remote=https://github.com/TencentBlueKing/bk-aidev-agent.git
    fi
    git fetch --no-tags "$remote" "$sha"
fi
ui="$(mktemp -d)"
echo "GENUI_DEMO_DIR=$ui"
git archive "$sha" src/frontend/{ai-blueking,publish-template,package.json,pnpm-lock.yaml,pnpm-workspace.yaml} |
    tar -x -C "$ui" --strip-components=2
git archive HEAD src/plugins/aidev_ai_blueking | tar -x -C "$ui"
cd "$ui"
patch -p1 < "$demo/chat-window.patch"
cp "$demo"/*.mjs "$demo/prompt.md" ai-blueking/packages/chat-x/
cp "$demo/local_genui.py" .
cd ai-blueking
pnpm install --frozen-lockfile --ignore-scripts
pnpm --filter @blueking/chat-helper exec bk-cli-service build
pnpm --filter @blueking/chat-x exec vite build
pnpm --filter @blueking/ai-blueking exec tsx ./scripts/vite.build.ts
cd packages/chat-x
node --test followup.test.mjs
node export-contract.mjs "$ui/followup.json"
cd "$ui"
pnpm --filter frontend install --no-frozen-lockfile --ignore-scripts
cd publish-template
pnpm run build
cp dist/index.html dist/home.html

plugin="$ui/src/plugins/aidev_ai_blueking"
cp -R dist/static "$plugin/aidev_ai_blueking/"
cp dist/index.html "$plugin/aidev_ai_blueking/templates/home.html"
cd "$plugin"
# Distinguish the demo from a published wheel of the same upstream version.
python3 - "${sha:0:8}" <<'PY'
import sys
from pathlib import Path

path = Path("pyproject.toml")
lines = path.read_text().splitlines()
for i, line in enumerate(lines):
    if line.startswith('version = "'):
        lines[i] = line[:-1] + '+genui.' + sys.argv[1] + '"'
        break
else:
    raise SystemExit("Missing plugin version")
path.write_text("\n".join(lines) + "\n")
PY
uv build --wheel --out-dir "$ui/dist"
echo "GENUI_DEMO_DIR=$ui"
