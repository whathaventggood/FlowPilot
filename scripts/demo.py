"""建立独立演示数据库，经ASGI或真实本地HTTP完成合成诊断闭环。"""

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx2
import psycopg
from dotenv import load_dotenv
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """演示仅写新库或明确指定的隔离库，不触碰原业务数据库。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", help="仅允许flowpilot_verify_<12位hex>隔离库，必须已迁移"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--http", action="store_true", help="启动临时Uvicorn，经真实HTTP验证"
    )
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    database = args.database or "flowpilot_verify_" + uuid4().hex[:12]
    if re.fullmatch(r"flowpilot_verify_[a-f0-9]{12}", database) is None:
        parser.error("只允许新建/指定隔离库，拒绝原开发库或测试库")
    output = args.output or ROOT / "docs" / "evidence" / f"demo_{uuid4().hex[:8]}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    os.environ["FLOWPILOT_DB_NAME"] = database
    os.environ["FLOWPILOT_LLM_BACKEND"] = "mock"
    os.environ.setdefault("FLOWPILOT_JWT_SECRET", secrets.token_urlsafe(48))
    if not args.database:
        with psycopg.connect(
            dbname="postgres",
            user=os.getenv("FLOWPILOT_DB_USER", "flowpilot"),
            password=os.environ["FLOWPILOT_DB_PASSWORD"],
            host=os.getenv("FLOWPILOT_DB_HOST", "127.0.0.1"),
            port=int(os.getenv("FLOWPILOT_DB_PORT", "5433")),
            connect_timeout=5,
            autocommit=True,
        ) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT,
            check=True,
            timeout=60,
        )
    process = None
    log = None
    try:
        if args.http:
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            log = output.with_suffix(".server.log").open("w")
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=ROOT,
                stdout=log,
                stderr=log,
            )
            client = httpx2.Client(
                base_url=f"http://127.0.0.1:{port}", timeout=40, trust_env=False
            )
            ready = False
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("演示服务退出，检查server.log")
                try:
                    with httpx2.Client(trust_env=False, timeout=1) as probe:
                        healthy = (
                            probe.get(f"http://127.0.0.1:{port}/health").status_code
                            == 200
                        )
                    if healthy:
                        ready = True
                        break
                except httpx2.HTTPError:
                    pass
                time.sleep(0.1)
            if not ready:
                raise RuntimeError("演示服务未就绪")
        else:
            from fastapi.testclient import TestClient

            from app.main import app

            client = TestClient(app)
        with client:
            suffix = uuid4().hex[:10]
            password = "Synthetic-demo-password!2026"

            def register(label: str) -> tuple[int, dict[str, str]]:
                """使用合成账户登录，不将密码或令牌写入输出文件。"""
                payload = {
                    "email": f"demo-{label}-{suffix}@example.com",
                    "password": password,
                }
                r = client.post("/auth/register", json=payload)
                assert r.status_code == 201, r.text
                user_id = r.json()["id"]
                r = client.post("/auth/login", json=payload)
                assert r.status_code == 200, r.text
                return user_id, {"Authorization": "Bearer " + r.json()["access_token"]}

            owner, headers = register("owner")
            reader, reader_headers = register("reader")
            _, outsider_headers = register("outsider")

            def post(path: str, payload: dict | None = None) -> dict:
                """经API执行并验证创建结果。"""
                r = (
                    client.post(path, headers=headers, json=payload)
                    if payload is not None
                    else client.post(path, headers=headers)
                )
                assert r.status_code == 201, r.text
                return r.json()

            project = post("/projects", {"name": f"FlowPilot演示-{suffix}"})
            post("/projects", {"name": f"对照项目-{suffix}"})
            root = f"/projects/{project['id']}"
            post(root + "/members", {"user_id": reader, "role": "read_only"})
            ticket = post(
                root + "/tickets",
                {"title": "CI缺少requests依赖", "description": "合成失败样例"},
            )
            post(
                root + f"/tickets/{ticket['id']}/logs",
                {"content": (ROOT / "fixtures/demo/build_failure.log").read_text()},
            )
            document = post(
                root + "/documents",
                {
                    "title": "CI依赖排查",
                    "version": "demo-2026.1",
                    "content": (ROOT / "fixtures/demo/dependency_guide.md").read_text(),
                },
            )
            run = post(root + f"/tickets/{ticket['id']}/diagnoses")
            assert run["status"] == "succeeded", run
            assert run["model_backend"] == "mock"
            returned = client.get(root + f"/runs/{run['id']}", headers=headers)
            assert returned.json() == run
            calls = client.get(
                root + f"/runs/{run['id']}/tool-calls", headers=headers
            ).json()
            assert len(calls) == 3
            assert (
                client.get(
                    root + f"/runs/{run['id']}", headers=reader_headers
                ).status_code
                == 200
            )
            assert (
                client.post(
                    root + f"/tickets/{ticket['id']}/diagnoses", headers=reader_headers
                ).status_code
                == 403
            )
            assert (
                client.get(
                    root + f"/runs/{run['id']}", headers=outsider_headers
                ).status_code
                == 404
            )
            assert client.get("/tickets", headers=headers).status_code == 404
            result = {
                "database": database,
                "transport": "http" if args.http else "asgi",
                "project_id": project["id"],
                "ticket_id": ticket["id"],
                "document_id": document["id"],
                "run_id": run["id"],
                "model_backend": "mock",
                "run": run,
                "tool_calls": calls,
                "checks": {
                    "reader_can_read": True,
                    "reader_cannot_diagnose": True,
                    "outsider_cannot_read": True,
                    "legacy_closed": True,
                },
            }
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
            print(
                f"DEMO PASS: {output}\nDatabase: {database}\nRun: {run['id']} / {run['status']} / mock / {len(calls)} tool calls"
            )
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if log is not None:
            log.close()


if __name__ == "__main__":
    main()
