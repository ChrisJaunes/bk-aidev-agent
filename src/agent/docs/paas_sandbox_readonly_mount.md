# PaaS 沙箱：只读挂载、资源上限与空闲超时

本文记录 AIDev SDK（`aidev_agent`）对 PaaS `create_agent_sandbox` 接口三类参数的支持：挂载只读（`read_only`）、资源上限（`cpu` / `memory`）、空闲超时（`idle_timeout_seconds`），以及对应的单元测试和真实环境验证方法。所有测试代码都附在文中。

## 1. 背景

PaaS 的 `POST agent_sandbox/applications/{app_code}/sandboxes/` 支持：

| 字段 | 位置 | 含义 |
|---|---|---|
| `read_only` | `volume_mounts[]` 每一项 | JSON 布尔；省略时默认可读写 |
| `cpu` | 顶层，与 `name` 同级 | CPU 核数上限，最多两位小数 |
| `memory` | 顶层 | 内存上限，单位 GB，最多两位小数 |
| `idle_timeout_seconds` | 顶层 | 空闲超时，从最近一次有效接口活动起计时，范围 300～7776000 |
| `ttl_seconds` | 顶层 | 固定寿命，从创建起计时，上限 24 小时 |

约束：

- `ttl_seconds` 与 `idle_timeout_seconds` **不能同时传**，否则 PaaS 校验失败；两者都省略时 PaaS 默认 1800 秒固定寿命。
- `mount_path` 必须是绝对路径；同一请求中卷 UUID 唯一，挂载路径不能重复或相互嵌套。
- 读写属性属于"本次挂载"，同一个卷可以在不同沙箱里分别以只读和读写挂载。

改动前 `PaasSandboxBackend` 只发送 `ttl_seconds`，不发送 `read_only` / `cpu` / `memory` / `idle_timeout_seconds`，因此 SDK 链路无法创建只读挂载或限额沙箱。

## 2. SDK 改动

文件：`src/agent/aidev_agent/core/tools/runtime_tools/paas_backend.py`

### 2.1 构造参数

`PaasSandboxBackend.__init__` 新增三个可选关键字参数，作为实例默认值：

| 参数 | 类型 | 说明 |
|---|---|---|
| `idle_timeout_seconds` | `int \| None` | 空闲超时秒数；与 `ttl_seconds` 同时设置时抛 `ValueError` |
| `cpu` | `float \| None` | CPU 核数上限 |
| `memory` | `float \| None` | 内存上限（GB） |

### 2.2 `create_sandbox` 参数解析规则

`create_sandbox(...)` 同样新增 `idle_timeout_seconds` / `cpu` / `memory`：

- **资源上限**：方法参数优先，未传则用实例默认值；两者都没有时不发送该字段（由 PaaS 取默认值）。
- **超时**：
  - 方法参数同时传 `ttl_seconds` 和 `idle_timeout_seconds` → `ValueError`，不发请求；
  - 方法参数传了其中**任意一个** → 整体覆盖实例的超时默认值（不会出现方法的 `ttl` + 实例的 `idle` 同发）；
  - 方法参数都没传 → 使用实例的 `ttl_seconds` / `idle_timeout_seconds`。
- **`volume_mounts`**：原样发送，每项可含 `read_only`。

### 2.3 `_build_volume_mounts`

从 state 的 `runtime_paas_sbx_pv` 生成挂载列表时：PV 记录带 `read_only` → 透传为布尔；不带 → 省略（PaaS 默认可读写）。旧数据行为不变。

### 2.4 使用示例

```python
backend = PaasSandboxBackend(
    app_code=app_code,
    client=client,
    snapshot=snapshot,
    snapshot_entrypoint=entrypoint,
    env_vars=env_vars,
    workspace="/app/workspace",
    cpu=4,
    memory=4,
    idle_timeout_seconds=int(os.getenv("BKAI_AGENT_RUNTIME_TTL_SECONDS", "86400")),
)

# state 中的 PV 记录带 read_only 即可生成只读挂载
state = {
    "runtime_paas_sbx_pv": [
        {"type": "paas-sbx-pv", "volume_id": agent_vol, "mount_path": "agent", "read_only": True},
        {"type": "paas-sbx-pv", "volume_id": user_vol, "mount_path": "user", "read_only": False},
        {"type": "paas-sbx-pv", "volume_id": session_vol, "mount_path": "session", "read_only": False},
    ]
}
backend.run("ls /app/.storage", state=state)

# 临时卷操作沙箱：单次调用覆盖为 10 分钟空闲超时
backend.create_sandbox(name="tmp-op", workspace="/tmp", idle_timeout_seconds=600, volume_mounts=[...])
```

### 2.5 完整 diff

```diff
diff --git a/src/agent/aidev_agent/core/tools/runtime_tools/paas_backend.py b/src/agent/aidev_agent/core/tools/runtime_tools/paas_backend.py
index 96a02a262..5c8766726 100644
--- a/src/agent/aidev_agent/core/tools/runtime_tools/paas_backend.py
+++ b/src/agent/aidev_agent/core/tools/runtime_tools/paas_backend.py
@@ -274,7 +274,10 @@ class PaasSandboxBackend(RuntimeBackend):
         env_vars: 沙箱启动时注入的环境变量字典，必填。
         sandbox_id: 已有沙箱 UUID，可选。传入后跳过创建流程，直接复用该沙箱。
         workspace: 沙箱工作目录路径，可选。未传入时回退到 API 默认值。
-        ttl_seconds: 沙箱存活时长秒数，可选。未传入时回退到 API 默认值。
+        ttl_seconds: 沙箱固定寿命秒数（从创建起计时），可选。与 idle_timeout_seconds 互斥。
+        idle_timeout_seconds: 沙箱空闲超时秒数（从最近一次接口活动起计时），可选。与 ttl_seconds 互斥。
+        cpu: CPU 核数上限（最多两位小数），可选。未传入时由 PaaS 取默认值。
+        memory: 内存上限，单位 GB（最多两位小数），可选。未传入时由 PaaS 取默认值。
 
     注意：
         沙箱环境内命令执行与文件操作均为远程操作，性能与失败模式与本地不同。
@@ -294,6 +297,9 @@ class PaasSandboxBackend(RuntimeBackend):
         ttl_seconds: int | None = None,
         extra_sensitive_values: list[str] | None = None,
         request_timeout: int | None = None,
+        idle_timeout_seconds: int | None = None,
+        cpu: float | None = None,
+        memory: float | None = None,
     ) -> None:
         """初始化 PaaS Sandbox 后端。
 
@@ -305,7 +311,10 @@ class PaasSandboxBackend(RuntimeBackend):
             env_vars: 沙箱启动时注入的环境变量字典，必填。
             sandbox_id: 已有沙箱 UUID，可选。传入后跳过创建流程，直接复用该沙箱。
             workspace: 沙箱工作目录路径，可选。未传入时回退到 API 默认值。
-            ttl_seconds: 沙箱存活时长秒数，可选。未传入时回退到 API 默认值。
+            ttl_seconds: 沙箱固定寿命秒数，可选。与 idle_timeout_seconds 互斥。
+            idle_timeout_seconds: 沙箱空闲超时秒数，可选。与 ttl_seconds 互斥。
+            cpu: CPU 核数上限，可选。
+            memory: 内存上限（GB），可选。
             client: 预构建的已授权 BkPaaSSandboxApi client，必填。
                 由 resource_manager.get_paas_sbx_client 统一构造，
                 resource_manager 负责处理认证逻辑，PaasSandboxBackend 不再直接依赖 BkPaaSSandboxApi。
@@ -332,7 +341,12 @@ class PaasSandboxBackend(RuntimeBackend):
         self._sandbox_lock = threading.Lock()
         self._home_dir: str | None = None
         self._workspace = workspace
+        if ttl_seconds is not None and idle_timeout_seconds is not None:
+            raise ValueError("ttl_seconds 与 idle_timeout_seconds 不能同时设置")
         self._ttl_seconds = ttl_seconds
+        self._idle_timeout_seconds = idle_timeout_seconds
+        self._cpu = cpu
+        self._memory = memory
 
     # ---- 额外脱敏值 ----
 
@@ -353,7 +367,10 @@ class PaasSandboxBackend(RuntimeBackend):
         snapshot_entrypoint: Optional[list[str]] = None,
         workspace: Optional[str] = None,
         ttl_seconds: Optional[int] = None,
-        volume_mounts: Optional[list[dict[str, str]]] = None,
+        volume_mounts: Optional[list[dict[str, Any]]] = None,
+        idle_timeout_seconds: Optional[int] = None,
+        cpu: Optional[float] = None,
+        memory: Optional[float] = None,
     ) -> str:
         """创建沙箱。
 
@@ -363,14 +380,20 @@ class PaasSandboxBackend(RuntimeBackend):
             snapshot: 镜像文件
             snapshot_entrypoint: 启动入口(可选)
             workspace: 沙箱工作目录路径（可选）。未传入时回退到实例默认值。
-            ttl_seconds: 沙箱存活时长秒数（可选）。未传入时回退到实例默认值。
-            volume_mounts: 共享文件挂载配置列表（可选）。每项为 {"volume_id": uuid, "mount_path": str}。
+            ttl_seconds: 沙箱固定寿命秒数（可选）。与 idle_timeout_seconds 互斥。
+            volume_mounts: 共享文件挂载配置列表（可选）。每项为
+                {"volume_id": uuid, "mount_path": str, "read_only": bool(可选，省略时可读写)}。
+            idle_timeout_seconds: 沙箱空闲超时秒数（可选）。与 ttl_seconds 互斥。
+            cpu: CPU 核数上限（可选）。
+            memory: 内存上限，单位 GB（可选）。
+
+            超时�
```

## 3. 单元测试

文件：`src/agent/tests/core/tools/runtime_tools/test_paas_backend_pv.py`（追加在文件末尾，复用该文件已有的 `_make_backend` 辅助函数）。不依赖网络，用 `MagicMock` 替换 apigw client，断言实际发出的 `json` 请求体。

| 用例 | 验证点 |
|---|---|
| `test_build_volume_mounts_passes_read_only` | PV 的 `read_only` 透传为布尔，缺省则省略 |
| `test_create_sandbox_instance_defaults_for_resources_and_idle_timeout` | 实例默认 `cpu/memory/idle_timeout_seconds` 进入请求体，且不带 `ttl_seconds` |
| `test_create_sandbox_method_args_override_instance_defaults` | 方法参数覆盖实例默认；方法传 `ttl` 时不再发送实例的 `idle` |
| `test_create_sandbox_omits_unset_fields` | 未设置的字段不出现在请求体 |
| `test_create_sandbox_passes_read_only_in_volume_mounts` | 显式 `volume_mounts` 的 `read_only` 原样发送 |
| `test_ttl_and_idle_timeout_are_mutually_exclusive` | 构造与调用时同传两个超时都抛 `ValueError`，且未发请求 |
| `test_ensure_sandbox_sends_read_only_and_resources` | 端到端：state → `_ensure_sandbox` → 请求体同时含只读挂载与资源/超时 |

完整代码：

```python
# ---------------------------------------------------------------------------
# 只读挂载 / 资源上限 / 空闲超时
# ---------------------------------------------------------------------------


def test_build_volume_mounts_passes_read_only():
    """PV 记录带 read_only 时透传为布尔；未带时省略（PaaS 默认可读写）。"""
    backend = _make_backend()
    state = {
        "runtime_paas_sbx_pv": [
            {"type": "paas-sbx-pv", "volume_id": "v-agent", "mount_path": "agent", "read_only": True},
            {"type": "paas-sbx-pv", "volume_id": "v-user", "mount_path": "user", "read_only": False},
            {"type": "paas-sbx-pv", "volume_id": "v-session", "mount_path": "session"},
        ]
    }
    assert backend._build_volume_mounts(state) == [
        {"volume_id": "v-agent", "mount_path": "/app/storage/agent", "read_only": True},
        {"volume_id": "v-user", "mount_path": "/app/storage/user", "read_only": False},
        {"volume_id": "v-session", "mount_path": "/app/storage/session"},
    ]


def _payload_of(backend: PaasSandboxBackend) -> dict:
    return backend.client.create_sandbox.request.call_args.kwargs["json"]


def _backend_with_ok_client(**kwargs) -> PaasSandboxBackend:
    client = MagicMock()
    client.create_sandbox.request.return_value.json.return_value = {"uuid": "sbx-1"}
    return _make_backend(client=client, **kwargs)


def test_create_sandbox_instance_defaults_for_resources_and_idle_timeout():
    backend = _backend_with_ok_client(cpu=4, memory=4, idle_timeout_seconds=86400)
    assert backend.create_sandbox(name="n") == "sbx-1"
    payload = _payload_of(backend)
    assert payload["cpu"] == 4
    assert payload["memory"] == 4
    assert payload["idle_timeout_seconds"] == 86400
    assert "ttl_seconds" not in payload


def test_create_sandbox_method_args_override_instance_defaults():
    backend = _backend_with_ok_client(cpu=4, memory=4, idle_timeout_seconds=86400)
    backend.create_sandbox(cpu=2, memory=1.5, ttl_seconds=600)
    payload = _payload_of(backend)
    assert payload["cpu"] == 2
    assert payload["memory"] == 1.5
    # 方法传了 ttl_seconds 即整体覆盖超时默认值，不能与实例的 idle_timeout 同发
    assert payload["ttl_seconds"] == 600
    assert "idle_timeout_seconds" not in payload


def test_create_sandbox_omits_unset_fields():
    backend = _backend_with_ok_client()
    backend.create_sandbox()
    payload = _payload_of(backend)
    for key in ("cpu", "memory", "ttl_seconds", "idle_timeout_seconds"):
        assert key not in payload


def test_create_sandbox_passes_read_only_in_volume_mounts():
    backend = _backend_with_ok_client()
    mounts = [{"volume_id": "v1", "mount_path": "/app/.storage/agent", "read_only": True}]
    backend.create_sandbox(volume_mounts=mounts)
    assert _payload_of(backend)["volume_mounts"] == mounts


def test_ttl_and_idle_timeout_are_mutually_exclusive():
    with pytest.raises(ValueError):
        _make_backend(ttl_seconds=600, idle_timeout_seconds=600)
    backend = _backend_with_ok_client()
    with pytest.raises(ValueError):
        backend.create_sandbox(ttl_seconds=600, idle_timeout_seconds=600)
    backend.client.create_sandbox.request.assert_not_called()


def test_ensure_sandbox_sends_read_only_and_resources():
    backend = _backend_with_ok_client(cpu=4, memory=4, idle_timeout_seconds=86400)
    state = {
        "runtime_paas_sbx_pv": [
            {"type": "paas-sbx-pv", "volume_id": "v-agent", "mount_path": "agent", "read_only": True},
        ]
    }
    assert backend._ensure_sandbox(state=state) == "sbx-1"
    payload = _payload_of(backend)
    assert payload["volume_mounts"] == [
        {"volume_id": "v-agent", "mount_path": "/app/storage/agent", "read_only": True}
    ]
    assert (payload["cpu"], payload["memory"], payload["idle_timeout_seconds"]) == (4, 4, 86400)
```

文件中已有的辅助函数（供参考）：

```python
from unittest.mock import MagicMock

import pytest
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend


def _make_backend(**kwargs) -> PaasSandboxBackend:
    """创建一个带默认参数的 PaasSandboxBackend 实例。"""
    defaults = dict(
        app_code="test-app",
        bk_username="test-username",
        client=MagicMock(),
        snapshot="",
        snapshot_entrypoint=[],
        env_vars={"STORAGE_PATH": "/app/storage"},
    )
    defaults.update(kwargs)
    return PaasSandboxBackend(**defaults)
```

运行：

```bash
cd agent_skills/src/agent
.venv/bin/python -m pytest -q \
  tests/core/tools/runtime_tools/test_paas_backend_pv.py \
  tests/core/tools/runtime_tools/test_paas_backend.py
# 96 passed, 1 skipped
```

回归：`tests/core/tools/runtime_tools`（不含需要真实模型的 `test_integration.py`）全部通过；`tests/services` 改动前后均为 56 failed / 1188 passed，失败与本改动无关。

## 4. 真实环境验证（live）

### 4.1 前置条件

| 项 | 要求 |
|---|---|
| 环境变量 | `BKPAAS_APP_SECRET`、`BK_INIT_SUPERUSER`、`BK_API_URL_TMPL`、`PAAS_SBX_ACCESS_TOKEN` |
| app_code | 统一用 `ai-judge-aidev-t`，密钥取 `BKPAAS_APP_SECRET` |
| 网关 | 只能用 prod：`http://paasv3.apigw.o.woa.com/prod`；stag 网关会返回 `app not found` |
| 用户身份 | 鉴权头除 app 凭证外必须带 `access_token` + `bk_username`，否则报 `user authentication failed`；token 为调用用户的 bkoauth access_token，通过 `PAAS_SBX_ACCESS_TOKEN` 传入 |
| 镜像 | `bk-data-fetcher` 的 `pre_start.sh` 要求 `env_vars` 含 `ACCESS_TOKEN` 与 `BK_API_URL_TMPL`，否则沙箱创建 400 |

### 4.2 验证脚本

`docs/scripts/paas_sandbox_readonly_live.py`（在 `agent_skills/src/agent/.venv` 下运行）：

```python
# -*- coding: utf-8 -*-
"""PaaS 沙箱只读挂载 / 资源上限 / 空闲超时 live 验证。

流程：建 2 个卷 -> 建沙箱（agent 卷只读、user 卷读写，cpu=4 memory=4 idle=600）
     -> 沙箱内检查 mountinfo、写入行为、cgroup 限额 -> 删除沙箱与测试卷。

运行环境：agent_skills/src/agent/.venv
需要的环境变量：
  BKPAAS_APP_SECRET      应用 ai-judge-aidev-t 的密钥
  BK_INIT_SUPERUSER      调用用户（取逗号分隔的第一个）
  BK_API_URL_TMPL        apigw URL 模板，注入沙箱供镜像 pre_start 使用
  PAAS_SBX_ACCESS_TOKEN  该用户的 bkoauth access_token
运行：
  .venv/bin/python -u docs/scripts/paas_sandbox_readonly_live.py
"""
import json
import os
import sys
import time
import uuid

from bkapi_client_core.django_helper import _get_client_by_settings

from aidev_agent.api.paas_client import Client

APP = "ai-judge-aidev-t"
ENDPOINT = "http://paasv3.apigw.o.woa.com/prod"  # stag 网关会报 app not found
SNAPSHOT = "mirrors.tencent.com/bkpaas-sandbox/bkaidev-dev/bk-data-fetcher:0.0.2"
PREFIX = "rotest"

secret = os.environ["BKPAAS_APP_SECRET"]
user = os.environ["BK_INIT_SUPERUSER"].split(",")[0]
token = os.environ["PAAS_SBX_ACCESS_TOKEN"]

client = _get_client_by_settings(Client, endpoint=ENDPOINT, bk_app_code=APP, bk_app_secret=secret)
client.update_bkapi_authorization(access_token=token, bk_username=user)


def call(op, **kwargs):
    r = op.request(**kwargs)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text[:500]


def sh(sandbox_id, cmd):
    # 沙箱刚 running 时 exec 偶发 5xx，重试
    for _ in range(12):
        status, data = call(
            client.exec_command, json={"cmd": ["sh", "-c", cmd]}, path_params={"sandbox_id": sandbox_id}, timeout=60
        )
        if status < 500 and status not in (409, 425):
            return data
        time.sleep(5)
    raise RuntimeError(f"exec failed: {status} {data}")


def main():
    volumes, sandbox_id, failures = [], None, []
    try:
        for kind in ("ro", "rw"):
            status, data = call(
                client.create_agent_sandbox_volume,
                json={"name": f"{PREFIX}-{kind}-{uuid.uuid4().hex[:6]}"},
                path_params={"app_code": APP},
            )
            if not (isinstance(data, dict) and data.get("uuid")):
                raise RuntimeError(f"create volume failed: {status} {data}")
            volumes.append(data["uuid"])

        body = {
            "name": f"{PREFIX}-{uuid.uuid4().hex[:6]}",
            "cpu": 4,
            "memory": 4,
            "workspace": "/tmp",
            "idle_timeout_seconds": 600,
            "snapshot": SNAPSHOT,
            "snapshot_entrypoint": [],
            # bk-data-fetcher 的 pre_start 强制要求 ACCESS_TOKEN / BK_API_URL_TMPL
            "env_vars": {
                "ACCESS_TOKEN": token,
                "BK_API_URL_TMPL": os.environ["BK_API_URL_TMPL"],
                "BKPAAS_APP_ID": APP,
                "BKPAAS_ENGINE_REGION": "ieod",
                "BKPAAS_MAJOR_VERSION": "3",
                "WORKSPACE": "/app",
                "STORAGE_PATH": "/app/.storage/",
            },
            "volume_mounts": [
                {"volume_id": volumes[0], "mount_path": "/app/.storage/agent", "read_only": True},
                {"volume_id": volumes[1], "mount_path": "/app/.storage/user", "read_only": False},
            ],
        }
        status, data = call(client.create_sandbox, json=body, path_params={"app_code": APP})
        if not (isinstance(data, dict) and data.get("uuid")):
            raise RuntimeError(f"create sandbox failed: {status} {data}")
        sandbox_id = data["uuid"]
        data.pop("env_vars", None)  # 避免打印 token
        print("sandbox:", json.dumps(data, ensure_ascii=False))

        def check(name, ok, detail):
            print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
            if not ok:
                failures.append(name)

        check("echo cpu/memory", str(data.get("cpu")) in ("4", "4.00"), data.get("cpu"))
        check("echo idle_timeout", data.get("idle_timeout_seconds") == 600, data.get("idle_timeout_seconds"))
        check("echo read_only", [m.get("read_only") for m in data["volume_mounts"]] == [True, False],
              data["volume_mounts"])

        mounts = sh(sandbox_id, "grep /app/.storage /proc/self/mountinfo | awk '{print $5, $6}'")["stdout"]
        opts = dict(line.split(" ", 1) for line in mounts.strip().splitlines())
        check("agent mount ro", opts.get("/app/.storage/agent", "").startswith("ro"), opts)
        check("user mount rw", opts.get("/app/.storage/user", "").startswith("rw"), opts)

        out = sh(sandbox_id, "touch /app/.storage/agent/x && echo WRITE_OK || echo WRITE_DENIED")["stdout"]
        check("agent write denied", "WRITE_DENIED" in out, out.strip())
        out = sh(sandbox_id, "touch /app/.storage/user/x && echo WRITE_OK || echo WRITE_DENIED")["stdout"]
        check("user write ok", "WRITE_OK" in out, out.strip())

        out = sh(sandbox_id, "cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max")["stdout"].split("\n")
        check("cgroup cpu.max", out[0].strip() == "400000 100000", out[0])
        check("cgroup memory.max", out[1].strip() == str(4 * 1024**3), out[1])
    finally:
        if sandbox_id:
            print("delete sandbox:", call(client.delete_sandbox, path_params={"sandbox_id": sandbox_id})[0])
            time.sleep(20)
        for vid in volumes:
            status, data = call(client.delete_agent_sandbox_volume, path_params={"app_code": APP, "volume_id": vid})
            print("delete volume:", vid, status, str(data)[:150])  # 已知：当前常返回 500

    print("RESULT:", "FAIL " + ", ".join(failures) if failures else "ALL PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
```

运行命令：

```bash
cd agent_skills/src/agent
export BKPAAS_APP_SECRET=... BK_INIT_SUPERUSER=... BK_API_URL_TMPL=... PAAS_SBX_ACCESS_TOKEN=...
.venv/bin/python -u docs/scripts/paas_sandbox_readonly_live.py
```

### 4.3 实测结果（2026-12-09，prod）

创建接口回显：`cpu: "4.00"`、`memory: "4.00"`、`idle_timeout_seconds: 600`，`expired_at` = 创建时间 + 10 分钟，`volume_mounts` 回显了 `read_only`。

沙箱内检查：

```text
$ grep /app/.storage /proc/self/mountinfo | awk '{print $5, $6}'
/app/.storage/agent ro,relatime
/app/.storage/user rw,relatime

$ touch /app/.storage/agent/x
touch: cannot touch '/app/.storage/agent/x': Read-only file system

$ touch /app/.storage/user/x && echo USER_WRITE_OK
USER_WRITE_OK

$ ls -ld /app/.storage/agent /app/.storage/user; nproc; cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max
drwxrwxrwx 2 root root 4096 Dec  9 09:36 /app/.storage/agent
drwxrwxrwx 2 root root 4352 Dec  9 09:36 /app/.storage/user
16
400000 100000
4294967296
```

结论：

| 检查项 | 结果 |
|---|---|
| agent 挂载只读 | 通过（`ro`，写入报 Read-only file system） |
| user 挂载读写 | 通过（`rw`，写入成功） |
| CPU 上限 4 核 | 通过（`cpu.max` = 400000/100000） |
| 内存上限 4 GB | 通过（`memory.max` = 4 GiB） |
| 空闲超时 600s | 通过（`expired_at` = 创建 + 10 分钟） |

说明：

- `drwxrwxrwx` 是目录权限位，与挂载层的只读可以并存，判断只读以 `mountinfo` 的挂载选项为准。
- `nproc` 显示的是节点核数，不反映限额；限额以 cgroup 为准。

### 4.4 集群侧验收命令

```bash
kubectl -n "$NS" get pod "$POD" -o json |
  jq '.spec.containers[] | select(.name == "main") |
      {resources, mounts: [.volumeMounts[] |
       select(.mountPath | startswith("/app/.storage/")) |
       {mountPath, readOnly: (.readOnly // false)}]}'

kubectl -n "$NS" exec "$POD" -c main -- cat /proc/self/mountinfo |
  awk '$5 ~ /^\/app\/\.storage\/(agent|user|session)$/ {print $5, $6}'
```

## 5. 已知问题与后续

1. **测试卷无法删除**：`DELETE volumes/{volume_id}` 一直返回 500 `AGENT_SANDBOX_VOLUME_DELETE_FAILED`（沙箱删除正常 204）。当前遗留若干 `rotest-*` 卷，需要 PaaS 侧确认或手动清理。
2. **调用方尚未接入**：SDK 已支持参数，但以下位置还没传值，生效前需要接线：
   - `services/sandbox_pv_files.py` 中两处 `PaasSandboxBackend(...)` 构造，以及临时上传沙箱 `_create_upload_sandbox`（目前仍用 `ttl_seconds`）；
   - 生成 `runtime_paas_sbx_pv` 记录的位置需要为 agent 卷写入 `read_only: True`；
   - Channel 运行沙箱：`cpu=4, memory=4, idle_timeout_seconds=BKAI_AGENT_RUNTIME_TTL_SECONDS(默认 86400)`；Resource 临时卷操作沙箱：`workspace=/tmp, idle_timeout_seconds=600`。