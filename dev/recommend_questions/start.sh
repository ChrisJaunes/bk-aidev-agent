#!/usr/bin/env bash
# Local template only. Use a trusted shell environment file.
set -eo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
project="$root/template/builtin/{{cookiecutter.project_name}}"
env_file=${ENV_FILE:-"$root/.env"}
[[ "$env_file" = /* ]] || env_file="$PWD/$env_file"
[[ -f "$env_file" ]] || { echo "Missing $env_file" >&2; exit 1; }

if [[ "${SKIP_BUILD:-0}" != 1 ]]; then
  "$here/build-frontend.sh"
  (cd "$project" && uv sync --frozen --python 3.11 --no-install-project)
fi
cd "$project"
umask 077
# shellcheck disable=SC1090
source "$env_file"
plugins="$root/src/plugins"
export PYTHONPATH="$here:$root/src/agent:$plugins/aidev_bkplugin:$plugins/aidev_ai_blueking:$plugins/aidev_wxbot:$project"
export DJANGO_SETTINGS_MODULE=recommend_local_settings
export BKAPP_CHAT_USE_CELERY=0 BKAPP_USE_CELERY=false
export BKAI_AGENT_METRICS_PUSH_MODE=direct
export AIDEV_GATEWAY_NAME=${RECO_GATEWAY:-$AIDEV_GATEWAY_NAME}
export BK_APIGW_STAGE=${RECO_STAGE:-$BK_APIGW_STAGE}
if [[ "${RECO_USE_LLM_GATEWAY_URL:-0}" == 1 ]]; then
  export LLM_GW_ENDPOINT="${LLM_GATEWAY_URL:?Missing LLM_GATEWAY_URL in .env}"
fi
export RECO_HOST=${RECO_HOST:-dev.bkapps-t.oa.com}
port=${RECO_PORT:-18002}
mkdir -p .venv/reco-templates
cp "$here/dist/index.html" .venv/reco-templates/home.html
.venv/bin/python bin/manage.py migrate --noinput
.venv/bin/python bin/manage.py createcachetable
echo "http://$RECO_HOST:$port/chat-window/"
exec .venv/bin/python bin/manage.py runserver "127.0.0.1:$port" --noreload
