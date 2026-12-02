"""新隔离库的迁移升降级及历史无归属工单保留实验。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
from dotenv import load_dotenv
from psycopg import sql


def main() -> None:
    """只操作本次创建的隔离库，不执行DROP DATABASE或修改原业务库。"""
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    name = "flowpilot_verify_" + uuid4().hex[:12]
    settings = dict(
        user=os.getenv("FLOWPILOT_DB_USER", "flowpilot"),
        password=os.environ["FLOWPILOT_DB_PASSWORD"],
        host=os.getenv("FLOWPILOT_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("FLOWPILOT_DB_PORT", "5433")),
        connect_timeout=5,
    )
    with psycopg.connect(dbname="postgres", autocommit=True, **settings) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    env = os.environ.copy()
    env["FLOWPILOT_DB_NAME"] = name
    results = []

    def migrate(*arguments: str) -> None:
        """执行显式迁移并保留结果，不向旧库传播设置。"""
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *arguments],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        results.append(
            {
                "arguments": arguments,
                "exit_code": result.returncode,
                "output": result.stdout + result.stderr,
            }
        )
        if result.returncode:
            raise RuntimeError("隔离库迁移失败")

    migrate("upgrade", "9dbf1e6ad9ba")
    with psycopg.connect(dbname=name, **settings) as conn:
        before = conn.execute(
            "INSERT INTO tickets(title,description) VALUES (%s,%s) RETURNING id,title,description,status,created_at,updated_at,project_id,creator_id",
            ("历史保留验证", "不编造归属"),
        ).fetchone()
    migrate("upgrade", "head")
    with psycopg.connect(dbname=name, **settings) as conn:
        after = conn.execute(
            "SELECT id,title,description,status,created_at,updated_at,project_id,creator_id FROM tickets WHERE id=%s",
            (before[0],),
        ).fetchone()
        assert before == after and after[-2:] == (None, None)
    migrate("downgrade", "9dbf1e6ad9ba")
    migrate("upgrade", "head")
    migrate("check")
    with psycopg.connect(dbname=name, **settings) as conn:
        final = conn.execute(
            "SELECT id,title,description,status,created_at,updated_at,project_id,creator_id FROM tickets WHERE id=%s",
            (before[0],),
        ).fetchone()
        assert final == before
    report = root / "docs/evidence/mvp_migration_roundtrip.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps(
            {"database": name, "history_preserved": True, "steps": results},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    print(
        "MIGRATION PASS: historical fields preserved; upgrade/downgrade/upgrade/check succeeded"
    )


if __name__ == "__main__":
    main()
