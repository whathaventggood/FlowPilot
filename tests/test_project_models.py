"""验证项目、成员关系及数据库完整性约束。"""

from datetime import datetime

import pytest
from sqlalchemy import Connection, delete, func, insert, select
from sqlalchemy.exc import IntegrityError

from app.models import Project, ProjectMember, User
from app.security import hash_password


@pytest.fixture
def project_context(db_connection: Connection) -> tuple[int, int]:
    """准备一个用户和项目，所有写入由测试外层事务最终回滚。"""
    email = "project-model-user@example.com"

    existing_user = db_connection.execute(
        select(User.id).where(User.email == email)
    ).first()
    assert existing_user is None, "测试专用邮箱已存在，请先排查残留数据"

    existing_project = db_connection.execute(
        select(Project.id).where(Project.name.in_(["项目约束测试A", "项目约束测试B"]))
    ).first()
    assert existing_project is None, "测试专用项目已存在，请先排查残留数据"

    user_id = db_connection.execute(
        insert(User)
        .values(
            email=email,
            password_hash=hash_password("FlowPilot-project-model-test!"),
        )
        .returning(User.id)
    ).scalar_one()

    project_id = db_connection.execute(
        insert(Project).values(name="项目约束测试A").returning(Project.id)
    ).scalar_one()

    assert project_id > 0
    created_at = db_connection.scalar(
        select(Project.created_at).where(Project.id == project_id)
    )
    assert isinstance(created_at, datetime)
    assert created_at.utcoffset() is not None

    return user_id, project_id


def _insert_member(
    connection: Connection,
    project_id: int,
    user_id: int,
    role: str,
) -> None:
    """执行成员插入，由真实数据库检查外键、主键和角色约束。"""
    connection.execute(
        insert(ProjectMember).values(
            project_id=project_id,
            user_id=user_id,
            role=role,
        )
    )


@pytest.mark.parametrize("role", ["owner", "member", "read_only"])
def test_valid_member_roles(
    db_connection: Connection,
    project_context: tuple[int, int],
    role: str,
) -> None:
    """三个合法角色均可保存，成员创建时间由数据库生成。"""
    user_id, project_id = project_context
    _insert_member(db_connection, project_id, user_id, role)

    row = (
        db_connection.execute(
            select(ProjectMember.role, ProjectMember.created_at).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        .mappings()
        .one()
    )

    assert row["role"] == role
    assert isinstance(row["created_at"], datetime)
    assert row["created_at"].utcoffset() is not None


def test_same_user_can_have_different_roles_in_two_projects(
    db_connection: Connection,
    project_context: tuple[int, int],
) -> None:
    """同一个用户可以加入不同项目，并分别拥有不同角色。"""
    user_id, project_id = project_context

    other_project_id = db_connection.execute(
        insert(Project).values(name="项目约束测试B").returning(Project.id)
    ).scalar_one()

    _insert_member(db_connection, project_id, user_id, "owner")
    _insert_member(db_connection, other_project_id, user_id, "read_only")

    rows = db_connection.execute(
        select(ProjectMember.project_id, ProjectMember.role).where(
            ProjectMember.user_id == user_id
        )
    ).all()

    assert {tuple(row) for row in rows} == {
        (project_id, "owner"),
        (other_project_id, "read_only"),
    }


def test_duplicate_membership_is_rejected(
    db_connection: Connection,
    project_context: tuple[int, int],
) -> None:
    """相同项目和用户不能重复插入，也不能借重复插入覆盖角色。"""
    user_id, project_id = project_context
    _insert_member(db_connection, project_id, user_id, "owner")

    statement = select(ProjectMember.role, ProjectMember.created_at).where(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id == user_id,
    )
    before = db_connection.execute(statement).one()

    with pytest.raises(IntegrityError) as error_info:
        with db_connection.begin_nested():
            _insert_member(db_connection, project_id, user_id, "member")

    assert error_info.value.orig.sqlstate == "23505"
    assert error_info.value.orig.diag.constraint_name == "project_members_pkey"
    assert db_connection.execute(statement).one() == before

    count = db_connection.scalar(
        select(func.count())
        .select_from(ProjectMember)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        )
    )
    assert count == 1


@pytest.mark.parametrize(
    ("missing_target", "constraint_name"),
    [
        ("project", "fk_project_members_project"),
        ("user", "fk_project_members_user"),
    ],
)
def test_member_requires_existing_project_and_user(
    db_connection: Connection,
    project_context: tuple[int, int],
    missing_target: str,
    constraint_name: str,
) -> None:
    """引用不存在的项目或用户时，成员插入必须被外键拒绝。"""
    user_id, project_id = project_context

    # 删除刚创建且尚无成员引用的测试对象，得到确定不存在的编号。
    if missing_target == "project":
        db_connection.execute(delete(Project).where(Project.id == project_id))
    else:
        db_connection.execute(delete(User).where(User.id == user_id))

    with pytest.raises(IntegrityError) as error_info:
        with db_connection.begin_nested():
            _insert_member(db_connection, project_id, user_id, "member")

    assert error_info.value.orig.sqlstate == "23503"
    assert error_info.value.orig.diag.constraint_name == constraint_name

    count = db_connection.scalar(
        select(func.count())
        .select_from(ProjectMember)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        )
    )
    assert count == 0


def test_invalid_member_role_is_rejected(
    db_connection: Connection,
    project_context: tuple[int, int],
) -> None:
    """数据库拒绝未定义角色，即使写入没有经过 HTTP 校验。"""
    user_id, project_id = project_context

    with pytest.raises(IntegrityError) as error_info:
        with db_connection.begin_nested():
            _insert_member(db_connection, project_id, user_id, "admin")

    assert error_info.value.orig.sqlstate == "23514"
    assert error_info.value.orig.diag.constraint_name == "ck_project_members_role"


def test_blank_project_name_is_rejected(
    db_connection: Connection,
) -> None:
    """项目名只含空白字符时，由数据库检查约束拒绝。"""
    with pytest.raises(IntegrityError) as error_info:
        with db_connection.begin_nested():
            db_connection.execute(insert(Project).values(name=" \t\n"))

    assert error_info.value.orig.sqlstate == "23514"
    assert error_info.value.orig.diag.constraint_name == "ck_projects_name_not_blank"


@pytest.mark.parametrize(
    ("delete_target", "constraint_name"),
    [
        ("project", "fk_project_members_project"),
        ("user", "fk_project_members_user"),
    ],
)
def test_referenced_project_or_user_cannot_be_deleted(
    db_connection: Connection,
    project_context: tuple[int, int],
    delete_target: str,
    constraint_name: str,
) -> None:
    """存在成员引用时，RESTRICT 阻止直接删除用户或项目。"""
    user_id, project_id = project_context
    _insert_member(db_connection, project_id, user_id, "owner")

    with pytest.raises(IntegrityError) as error_info:
        with db_connection.begin_nested():
            if delete_target == "project":
                db_connection.execute(delete(Project).where(Project.id == project_id))
            else:
                db_connection.execute(delete(User).where(User.id == user_id))

    assert error_info.value.orig.sqlstate == "23001"
    assert error_info.value.orig.diag.constraint_name == constraint_name

    assert (
        db_connection.scalar(select(Project.id).where(Project.id == project_id))
        == project_id
    )
    assert db_connection.scalar(select(User.id).where(User.id == user_id)) == user_id
    assert (
        db_connection.scalar(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        == "owner"
    )
