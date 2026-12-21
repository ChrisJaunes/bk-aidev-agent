#!/usr/bin/env bash
# Build a disposable snapshot. Never fetch into the backend repository.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=${FRONTEND_REPO:-git@github.com:TencentBlueKing/bk-aidev-agent.git}
branch=${FRONTEND_BRANCH:-feat/recommend_question}
patch=${FRONTEND_PATCH:-}
out="$here/dist"
git check-ref-format "refs/heads/$branch"
tmp=$(mktemp -d "$here/.build.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
git init -q "$tmp"
git -C "$tmp" fetch --depth=1 --no-tags -- "$repo" "refs/heads/$branch"
git -C "$tmp" checkout --quiet --detach FETCH_HEAD --no-recurse-submodules
sha=$(git -C "$tmp" rev-parse HEAD)
echo "Frontend $branch @ $sha"
if [[ -n "$patch" ]]; then
  echo "Applying local integration patch to temporary checkout: $patch"
  git -C "$tmp" apply - < "$patch"
fi
(
  cd "$tmp/src/frontend/ai-blueking"
  pnpm install --ignore-scripts --frozen-lockfile
  pnpm run build:helper
  (cd packages/chat-x && pnpm exec vite build && pnpm run dts)
  pnpm run build:ai
  cd ..
  pnpm --filter frontend install --ignore-scripts --frozen-lockfile
  cd publish-template
  pnpm run build
)
bundle="$tmp/src/frontend/publish-template/dist"
test -s "$bundle/index.html"
test -d "$bundle/static/js"
if ! grep -qF 'session/recommend_questions/' "$bundle"/static/js/*.js; then
  echo "WARNING: 推荐接口未出现在 JS 中，请确认前端接入情况或指定 FRONTEND_PATCH。" >&2
fi
printf '%s\n' "$sha" > "$bundle/frontend-revision"
if [[ -e "$out" ]]; then mv "$out" "$tmp/previous"; fi
mv "$bundle" "$out"
echo "Frontend bundle: $out"
