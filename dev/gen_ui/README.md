# GenUI 追问按钮联调

从仓库根目录运行以下命令。需要 Node 22、pnpm 10、Python 3.11、uv 和 patch。

```bash
bash dev/gen_ui/build.sh
```

脚本从 [feat/generative_ui 的 d2e37eba](https://github.com/TencentBlueKing/bk-aidev-agent/commit/d2e37eba4cf3fe14c510f3f602b675b74a5289e4) 导出前端，在独立临时目录应用本分支的按钮补丁、执行动作测试、导出契约，用当前 HEAD 的 Django 插件源码打包。缺少该提交时优先从 github-tb 获取，未配置该 remote 时使用上游 HTTPS 地址。可用 GENUI_FRONTEND_REMOTE 指定其他地址。

构建结束会输出 GENUI_DEMO_DIR。目录下的 `dist/*.whl` 是带有本地版本标记的 aidev-ai-blueking 联调包，包含页面和静态资源。后端仍需同次生成的 `followup.json` 和 `local_genui.py`。以下开发配置直接加载构建目录，无需安装 wheel，服务运行期间请保留该目录。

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
