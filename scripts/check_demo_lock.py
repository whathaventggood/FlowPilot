"""独立连接确认工单行锁生效，仅使用已生成的隔离演示库。"""

import json
import os
import re
from pathlib import Path

import psycopg
from dotenv import load_dotenv


def main() -> None:
    """不修改工单数据：持有行锁时第二连接NOWAIT失败，释放后成功。"""
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    demo = json.loads((root / "docs/evidence/mvp_http_demo.json").read_text())
    if re.fullmatch(r"flowpilot_verify_[a-f0-9]{12}", demo["database"]) is None:
        raise ValueError("只允许隔离库")
    settings = dict(
        dbname=demo["database"],
        user=os.getenv("FLOWPILOT_DB_USER", "flowpilot"),
        password=os.environ["FLOWPILOT_DB_PASSWORD"],
        host=os.getenv("FLOWPILOT_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("FLOWPILOT_DB_PORT", "5433")),
        connect_timeout=5,
    )
    with psycopg.connect(**settings) as first, psycopg.connect(**settings) as second:
        query = "SELECT id FROM tickets WHERE id=%s AND project_id=%s FOR UPDATE NOWAIT"
        values = (demo["ticket_id"], demo["project_id"])
        assert first.execute(query, values).fetchone()[0] == demo["ticket_id"]
        denied = False
        try:
            second.execute(query, values)
        except psycopg.errors.LockNotAvailable as exc:
            assert exc.sqlstate == "55P03"
            denied = True
            second.rollback()
        assert denied
        first.rollback()
        assert second.execute(query, values).fetchone()[0] == demo["ticket_id"]
        second.rollback()
    result = {
        "database": demo["database"],
        "independent_connections": 2,
        "blocked_while_held": True,
        "succeeded_after_release": True,
        "sqlstate": "55P03",
        "writes": 0,
    }
    (root / "docs/evidence/mvp_row_lock.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(
        "ROW LOCK PASS: second connection blocked while held, succeeds after release; no data writes"
    )


if __name__ == "__main__":
    main()
