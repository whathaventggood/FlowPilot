"""配置 PostgreSQL 连接与请求独立使用的同步会话。"""

import os
from collections.abc import Iterator
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

database_url = URL.create(
    drivername="postgresql+psycopg",
    username=os.getenv("FLOWPILOT_DB_USER", "flowpilot"),
    password=os.environ["FLOWPILOT_DB_PASSWORD"],
    host=os.getenv("FLOWPILOT_DB_HOST", "127.0.0.1"),
    port=int(os.getenv("FLOWPILOT_DB_PORT", "5433")),
    # 默认连接开发库；测试命令可以单独指定 flowpilot_test。
    database=os.getenv("FLOWPILOT_DB_NAME", "flowpilot"),
)

# 创建 Engine 只配置连接，实际使用时才连接数据库。
engine = create_engine(
    database_url,
    connect_args={
        "connect_timeout": 5,
        "options": "-c statement_timeout=5000 -c lock_timeout=3000",
    },
    pool_pre_ping=True,
    hide_parameters=True,
)

SessionFactory = sessionmaker(bind=engine)


def get_session() -> Iterator[Session]:
    """为当前请求提供独立会话，并在请求结束时关闭。

    Yields:
        当前请求使用的同步 Session。

    Notes:
        此处管理会话生命周期，业务代码明确管理事务。
    """
    with SessionFactory() as session:
        yield session
