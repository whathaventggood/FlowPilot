"""从新进程、独立数据库连接读取演示报告，验证真实提交。"""

import argparse
import json
import os
import re
from pathlib import Path

import psycopg
from dotenv import load_dotenv


def main() -> None:
    """只读检查演示数据库，输出不含任何凭据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    demo = json.loads(args.report.read_text())
    if re.fullmatch(r"flowpilot_verify_[a-f0-9]{12}", demo["database"]) is None:
        raise ValueError("只允许核对隔离数据库")
    with psycopg.connect(
        dbname=demo["database"],
        user=os.getenv("FLOWPILOT_DB_USER", "flowpilot"),
        password=os.environ["FLOWPILOT_DB_PASSWORD"],
        host=os.getenv("FLOWPILOT_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("FLOWPILOT_DB_PORT", "5433")),
        connect_timeout=5,
    ) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        status, report, evidence = conn.execute(
            "SELECT status, report, evidence FROM diagnosis_runs WHERE id=%s",
            (demo["run_id"],),
        ).fetchone()
        assert status == "succeeded"
        assert report == demo["run"]["report"] and evidence == demo["run"]["evidence"]
        count = conn.execute(
            "SELECT count(*) FROM tool_calls WHERE run_id=%s", (demo["run_id"],)
        ).fetchone()[0]
        assert count == 3
    result = {
        "database": demo["database"],
        "run_id": demo["run_id"],
        "status": status,
        "tool_calls": count,
        "fresh_process_readback": True,
        "report_equal": True,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(
        "PERSISTENCE PASS: independent process read the committed report and 3 tool calls"
    )


if __name__ == "__main__":
    main()
