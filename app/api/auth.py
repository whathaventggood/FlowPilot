"""账户注册接口及敏感请求的校验错误处理。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg.errors import UniqueViolation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_session
from app.dependencies import get_current_user
from app.models import User
from app.schemas import (
    TokenResponse,
    UserLoginRequest,
    UserRegisterRequest,
    UserResponse,
)
from app.security import hash_password, verify_password
from app.tokens import create_access_token

router = APIRouter(prefix="/auth", tags=["auth"])
# 账户不存在时也执行密码哈希校验，减少快速返回暴露账户存在性的差异。
# 这只是虚构占位密码，不是任何真实账户的密码。
_DUMMY_PASSWORD_HASH = hash_password("FlowPilot-dummy-password!")


async def handle_auth_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """认证输入非法时返回安全提示，其他接口沿用默认错误响应。

    Notes:
        不回显或打印原始输入、请求正文和异常内容。
    """
    path = request.url.path.rstrip("/")

    if path == "/auth/register":
        return JSONResponse(
            status_code=422,
            content={"detail": "注册参数不合法"},
        )

    if path == "/auth/login":
        return JSONResponse(
            status_code=422,
            content={"detail": "登录参数不合法"},
        )

    return await request_validation_exception_handler(request, exc)


@router.post("/register", status_code=201, response_model=UserResponse)
def register_user(
    payload: UserRegisterRequest,
    session: Annotated[Session, Depends(get_session)],
) -> UserResponse:
    """创建账户，提交成功后返回公开信息。

    Args:
        payload: 已完成邮箱规范化和密码校验的注册输入。
        session: 当前请求独立使用的同步数据库会话。

    Returns:
        已提交账户的编号、邮箱和创建时间。

    Raises:
        HTTPException: 邮箱唯一约束冲突时返回 409。
        IntegrityError: 其他数据库完整性错误继续抛出。

    Notes:
        密码哈希在业务事务开始前计算。
        插入、刷新与响应构造处于同一事务，异常时一起回滚。
        当前只创建账户，不签发令牌，也不授予项目权限。
    """
    password_hash = hash_password(payload.password.get_secret_value())

    try:
        with session.begin():
            user = User(
                email=str(payload.email),
                password_hash=password_hash,
            )
            session.add(user)
            session.flush()
            session.refresh(user)
            response = UserResponse.model_validate(user)
    except IntegrityError as exc:
        original_error = exc.orig

        # UniqueViolation 对应 PostgreSQL 唯一冲突，继续核对具体约束。
        if (
            isinstance(original_error, UniqueViolation)
            and original_error.diag.constraint_name == "uq_users_email"
        ):
            raise HTTPException(
                status_code=409,
                detail="邮箱已被注册",
            ) from None

        # 其他约束失败不能冒充邮箱重复。
        raise

    return response


@router.post("/login", response_model=TokenResponse)
def login_user(
    payload: UserLoginRequest,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
) -> TokenResponse:
    """验证邮箱密码并返回短期访问令牌。

    Args:
        payload: 已完成格式校验和邮箱规范化的登录输入。
        response: 用于设置令牌响应的缓存控制头。
        session: 当前请求独立使用的同步数据库会话。

    Returns:
        登录成功后签发的访问令牌。

    Raises:
        HTTPException: 账户不存在或密码不匹配时返回相同的 401。
        RuntimeError: 签名密钥配置无效。

    Notes:
        本接口只查询账户，不修改用户，也不授予项目权限。
        已存储哈希损坏等内部异常继续抛出，不冒充普通密码错误。
    """
    user = session.scalar(select(User).where(User.email == str(payload.email)))

    stored_hash = _DUMMY_PASSWORD_HASH if user is None else user.password_hash
    password_matches = verify_password(
        payload.password.get_secret_value(),
        stored_hash,
    )

    if user is None or not password_matches:
        raise HTTPException(
            status_code=401,
            detail="邮箱或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = create_access_token(user.id)

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return TokenResponse(access_token=token)


@router.get("/me", response_model=UserResponse)
def read_current_user(
    current_user: Annotated[UserResponse, Depends(get_current_user)],
    response: Response,
) -> UserResponse:
    """返回认证依赖已经构造好的当前用户公开信息。"""
    response.headers["Cache-Control"] = "no-store"
    return current_user
