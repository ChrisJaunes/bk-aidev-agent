# GenUI 追问按钮联调

本示例使用独立前端目录，后端保持当前分支。依赖 Node 22、pnpm 10 和本地可用的前端提交 c2d6672e（feat/generative_ui）。从仓库根目录执行以下命令，生成的临时目录在服务运行期间需要保留。

```bash
set -e
demo="$PWD/dev/gen_ui"
ui="$(mktemp -d)"
git archive c2d6672e6b78f7133c5cf783bebea9aa89f214b0 src/frontend | tar -x -C "$ui" --strip-components=2
cd "$ui"
git apply "$demo/chat-window.patch"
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
echo "$ui"
```

将上面输出的目录加入本地 Django 的 PYTHONPATH，设置 BKAPP_CHAT_USE_CELERY=0 并在本地 settings 中加入以下配置。GENUI_DEMO_DIR 取上面的目录路径。

```python
import os
from pathlib import Path

dist = Path(os.environ["GENUI_DEMO_DIR"]) / "publish-template" / "dist"
TEMPLATES[0]["DIRS"] = (str(dist), *TEMPLATES[0]["DIRS"])
STATICFILES_DIRS = [str(dist / "static"), *globals().get("STATICFILES_DIRS", ())]

def BKAI_CHAT_RESOURCE_MANAGER_FACTORY(**kwargs):
    from local_genui import LocalUIManager
    return LocalUIManager(**kwargs)
```

重启后新建会话，要求生成一张模拟告警卡片，包含编号输入框、查看详情和继续分析按钮。将 ALM-2048 改为 ALM-3072，点击继续分析，检查新用户消息包含修改后的编号。另可要求生成阅读卡片，带举例和出题两个按钮，刷新后分别点击。

sendMessage 点击后直接向当前会话发送模型生成的 message。可选的 value 在点击时读取一个状态值，替换文本里的 {value}。不执行脚本。历史卡片仍可调用旧的 monitor.analyzeAlarm。查看详情使用本地模拟数据。示例仅供开发环境使用，未实现发送前预览确认或编辑状态持久化。
