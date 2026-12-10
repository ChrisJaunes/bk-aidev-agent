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