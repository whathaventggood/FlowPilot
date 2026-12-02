"""一次完成环境与当前后端基线验收，不修改原开发库或测试库。

默认先做离线检查，再等待 Docker、启动现有 db 服务，在随机命名的新库执行迁移
和全量测试。新库保留以便排查，不自动删除数据。--offline 不访问 Docker/数据库。
输出只含公开的配置状态、版本和检查结果，不输出环境值或完整数据库异常。
"""

import argparse
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """保存检查日志，任何必需步骤失败时停止并返回非零退出码。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="仅执行离线检查")
    parser.add_argument(
        "--existing-db",
        action="store_true",
        help="使用已运行的数据库，不访问Docker socket",
    )
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    moment = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S")
    output = ROOT / "docs" / "evidence" / f"baseline_{moment}_{uuid4().hex[:6]}"
    output.mkdir(parents=True, exist_ok=False)
    results: dict = {"time": moment, "mode": "offline" if args.offline else "full"}
    results["steps"] = []
    child_env = os.environ.copy()
    # 离线收集也使用允许的库名；不在此阶段建立数据库连接。
    child_env["FLOWPILOT_DB_NAME"] = "flowpilot_test"
    child_env["FLOWPILOT_LLM_BACKEND"] = "mock"
    child_env["RAYON_NUM_THREADS"] = "1"
    child_env["PIP_NO_CACHE_DIR"] = "1"

    def save() -> None:
        """逐步落盘，失败时保留已有证据。"""
        (output / "result.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2) + "\n"
        )

    def run(label: str, command: list[str], timeout: int = 60) -> bool:
        """执行不含凭据的命令，把实际输出和退出码保存到独立日志。"""
        try:
            completed = subprocess.run(
                command,
                cwd=ROOT,
                env=child_env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            (output / f"{label}.log").write_text(completed.stdout + completed.stderr)
            code = completed.returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
            (output / f"{label}.log").write_text("Command exceeded its timeout.\n")
        results["steps"].append({"name": label, "command": command, "exit_code": code})
        save()
        print(f"{label}: {'PASS' if code == 0 else 'FAIL'} ({code})", flush=True)
        return code == 0

    try:
        required = {
            "database_password": bool(os.getenv("FLOWPILOT_DB_PASSWORD")),
            "jwt_key": len(os.getenv("FLOWPILOT_JWT_SECRET", "").encode()) >= 32,
        }
        results["configuration_present"] = required
        results["python"] = sys.version.split()[0]
        results["packages"] = {
            package: importlib.metadata.version(package)
            for package in (
                "fastapi",
                "pydantic",
                "SQLAlchemy",
                "psycopg",
                "pytest",
                "ruff",
            )
        }
        save()
        if not all(required.values()):
            print("FAIL: 数据库密码未配置或 JWT 密钥不足32字节；请在本地 .env 配置。")
            return 1

        # 优先使用已安装的 uv 检查同一个虚拟环境，不依赖 pip 的启动链。
        # uv 不可用才回退 pip；两者的失败都会阻止验收，不能跳过依赖检查。
        uv = shutil.which("uv")
        dependency_command = (
            [
                uv,
                "pip",
                "check",
                "--python",
                sys.executable,
                "--cache-dir",
                str(Path(tempfile.gettempdir()) / "flowpilot-uv-cache"),
            ]
            if uv
            else [sys.executable, "-m", "pip", "check"]
        )
        results["dependency_checker"] = "uv" if uv else "pip"
        checks = [
            ("dependencies", dependency_command),
            (
                "ruff_check",
                [
                    sys.executable,
                    "-m",
                    "ruff",
                    "check",
                    "--no-cache",
                    "app",
                    "scripts",
                    "tests",
                    "alembic",
                ],
            ),
            (
                "ruff_format",
                [
                    sys.executable,
                    "-m",
                    "ruff",
                    "format",
                    "--check",
                    "app",
                    "scripts",
                    "tests",
                    "alembic",
                ],
            ),
            ("migration_heads", [sys.executable, "-m", "alembic", "heads"]),
            (
                "migration_sql",
                [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
            ),
            (
                "test_collection",
                [sys.executable, "-m", "pytest", "tests", "--collect-only", "-q"],
            ),
            (
                "password_tests",
                [sys.executable, "-m", "pytest", "tests/test_security.py", "-q"],
            ),
        ]
        # 汇总所有离线问题，不在第一个普通检查失败时隐藏其余检查结果。
        offline_ok = True
        for label, command in checks:
            if not run(label, command):
                offline_ok = False
        results["offline_passed"] = offline_ok
        save()
        if not offline_ok or args.offline:
            return 0 if offline_ok else 1

        if not args.existing_db:
            docker = shutil.which("docker")
            if docker is None:
                results["blocker"] = "docker_cli_missing"
                print("FAIL: 未找到 Docker CLI。")
                return 1
            print("等待 Docker Desktop 就绪（最多60秒）……", flush=True)
            ready = False
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    probe = subprocess.run(
                        [docker, "version", "--format", "{{.Server.Version}}"],
                        capture_output=True,
                        text=True,
                        timeout=3,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    continue
                if probe.returncode == 0:
                    results["docker_server"] = probe.stdout.strip()
                    ready = True
                    break
                # 权限拒绝与服务未启动不同，不能靠重启数据库解决权限边界。
                if "permission denied" in probe.stderr.lower():
                    results["blocker"] = "docker_permission_denied"
                    print("FAIL: Docker访问被拒绝，请在本机独立终端执行本脚本。")
                    return 1
                time.sleep(1)
            if not ready:
                results["blocker"] = "docker_not_ready"
                print("FAIL: Docker Desktop 未就绪，请启动后重新执行。")
                return 1
            if not run(
                "database_service",
                [docker, "compose", "up", "-d", "--wait", "db"],
                timeout=180,
            ):
                return 1

        import psycopg
        from psycopg import sql

        name = "flowpilot_verify_" + uuid4().hex[:12]
        # 仅 CREATE 一个随机命名的新库，不对旧库运行迁移、DELETE 或 DROP。
        try:
            with psycopg.connect(
                dbname="postgres",
                user=os.getenv("FLOWPILOT_DB_USER", "flowpilot"),
                password=os.environ["FLOWPILOT_DB_PASSWORD"],
                host=os.getenv("FLOWPILOT_DB_HOST", "127.0.0.1"),
                port=int(os.getenv("FLOWPILOT_DB_PORT", "5433")),
                connect_timeout=5,
                autocommit=True,
            ) as connection:
                connection.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
                )
        except psycopg.Error as exc:
            results["blocker"] = "isolated_database_creation_failed"
            results["database_error"] = {
                "type": type(exc).__name__,
                "sqlstate": exc.sqlstate,
            }
            print("FAIL: 无法创建隔离库；检查本机数据库访问、凭据和建库权限。")
            return 1
        results["isolated_database"] = name
        child_env["FLOWPILOT_DB_NAME"] = name
        save()
        for label, command in [
            ("migration_upgrade", [sys.executable, "-m", "alembic", "upgrade", "head"]),
            ("migration_drift", [sys.executable, "-m", "alembic", "check"]),
            ("postgresql_tests", [sys.executable, "-m", "pytest", "tests", "-q"]),
        ]:
            if not run(label, command, timeout=180):
                return 1
        results["baseline_passed"] = True
        print("当前后端基线验收通过；这不代表 MVP 已完成或个人独立能力已验收。")
        return 0
    finally:
        save()
        print(f"报告：{output.relative_to(ROOT)}/result.json", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
