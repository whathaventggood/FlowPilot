"""配置 Alembic 的数据库连接、模型信息和迁移范围。"""

from collections.abc import Mapping
from logging.config import fileConfig

from alembic import context
from app.db import database_url, engine
from app.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 导入 app.models 时，Ticket 的表定义已登记到 Base.metadata。
target_metadata = Base.metadata


def include_name(
    name: str | None,
    type_: str,
    parent_names: Mapping[str, str | None],
) -> bool:
    """限定自动比较的数据库对象范围。

    Args:
        name: 当前对象名称。
        type_: 对象类别，例如 table 或 column。
        parent_names: 当前对象所属的表、模式等信息。

    Returns:
        是否将该对象纳入自动比较。

    Notes:
        当前只比较模型中声明的表，保留手工建立的练习表。
        此规则不用于判断是否允许执行已有迁移脚本。
    """
    if type_ == "table":
        return name in target_metadata.tables

    return True


def run_migrations_offline() -> None:
    """生成 SQL 文本，不建立数据库连接。"""
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """连接数据库，执行迁移或自动比较表结构。"""
    # 复用项目连接配置，凭据仍由 app.db 从本地环境读取。
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_name=include_name,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
