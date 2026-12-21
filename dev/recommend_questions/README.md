# 本地构建与验证问题推荐

从仓库根目录运行。脚本启动 `template/builtin/{{cookiecutter.project_name}}`，使用真实蓝鲸登录、会话服务和模型网关。测试会话会写入所选平台，并产生模型调用。

## 环境

- 本机验证版本为 Python 3.11.13、uv 0.7.12、Node.js 22.17.0、pnpm 10.12.1 和 Bash。需要能访问锁文件中的包源以及蓝鲸内网。
- 准备可信的 Bash 格式 `.env`，变量用 `export` 导出。默认读取仓库根目录，也可通过 `ENV_FILE` 指定已有文件。脚本会执行该文件。不要提交密钥。
- 可参考 [模板环境示例](../../template/builtin/%7B%7Bcookiecutter.project_name%7D%7D/support-files/env.template)。需要应用 ID、应用编码和密钥（`BKPAAS_APP_ID`、`BKPAAS_APP_CODE`、`BKPAAS_APP_SECRET`）、`AIDEV_SPACE_ID`、蓝鲸域名、登录和 OAuth 地址、API 网关模板、`AIDEV_GATEWAY_NAME`、`BK_APIGW_STAGE` 和 `LLM_GW_ENDPOINT`。应用需要具备模型和会话访问权限。
- 确保登录允许的开发域名指向本机。默认使用 `dev.bkapps-t.oa.com`，服务只监听 `127.0.0.1`。可设置 `RECO_HOST` 和 `RECO_PORT`。

## 独立打包前端

在后端仓库根目录执行。默认从 TencentBlueKing 的 `feat/recommend_question` 拉取最新分支头，每次构建都使用独立的临时 Git 仓库。前端强推后直接重跑即可。不需要合并前端提交、切换后端分支或配置 github-tb 远端。

```bash
./dev/recommend_questions/build-frontend.sh

# 也可指定其他仓库和分支
FRONTEND_REPO=https://github.com/TencentBlueKing/bk-aidev-agent.git \
FRONTEND_BRANCH=feat/recommend_question \
./dev/recommend_questions/build-frontend.sh
```

构建按 chat-helper、chat-x、ai-blueking、publish-template 的顺序执行。产物在 `dev/recommend_questions/dist/`，其中 `frontend-revision` 记录源提交。构建目录和产物均被 Git 忽略。完整启动会自动执行上述打包。

**前端接入要求**：前端提交 `54be38f8` 只有 chat-x 组件，聊天页还没有请求推荐接口。直接构建该版本时脚本会提示缺少接口。请使用已接入的分支，或在构建或启动命令前设置 `FRONTEND_PATCH=/绝对路径/联调.patch`。补丁需从仓库根目录生成，只应用到临时前端检出，后端仓库不包含补丁。上游接入后移除该变量。若前端强推导致补丁不再适用，构建会中止，保留上次的产物。

## 启动

```bash
git clone --single-branch -b feat/gen_question_recomend git@github.com:ChrisJaunes/bk-aidev-agent.git bk-aidev-agent-reco
cd bk-aidev-agent-reco
# 已经在仓库根目录放好 .env 时
./dev/recommend_questions/start.sh
```

如果复用另一份仓库的环境文件，并且它包含多组网关配置，可按本次联调方式显式选择网关。以下命令会访问 bkaidev 的 prod 环境，模型地址取自该文件的 `LLM_GATEWAY_URL`。其他环境请使用对应的网关配置。

```bash
ENV_FILE="$HOME/git-repo/bk-aidev-agent/.env" \
RECO_GATEWAY=bkaidev RECO_STAGE=prod RECO_USE_LLM_GATEWAY_URL=1 \
./dev/recommend_questions/start.sh
```

首次运行会独立打包前端，安装模板锁定的依赖，然后初始化模板 `.venv/reco.sqlite3` 和缓存表。无需已有 SQLite。锁文件中的 SDK 包可能较旧，脚本通过 PYTHONPATH 优先加载当前检出的四个源码包，Django 使用新构建的首页和静态资源。

本地聊天使用 `BKAPP_CHAT_USE_CELERY=0`，无需为普通聊天启动 Celery Worker。仅在本地 migrate 进程中兼容 Django 4.2 复制 SymmetricTextField 的问题。服务关闭了自动重载。仅改后端或已单独重新打包前端，且模板依赖已安装时，停止服务后在相同启动命令前加 `SKIP_BUILD=1` 即可复用构建产物。前端或依赖变化时重新完整构建。

## 验收

打开 [聊天窗](http://dev.bkapps-t.oa.com:18002/chat-window/)，登录后新建会话，发送“如何排查网页加载慢？”。回答完成后检查：

1. 浏览器发出 `POST /bk_plugin/plugin_api/session/recommend_questions/`，请求体为 `{"session_code":"当前会话编码"}`。
2. 成功响应中的 `data` 为三个字符串，显示在回答下方。点击推荐项会直接发送追问。
3. 历史回显不会自动补拉。若请求返回空数组，检查会话是否已有可见文本、模型网关是否可用，以及模型是否输出了三个不同的问题。
