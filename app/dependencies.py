"""提供接口复用的身份认证依赖。"""

from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import InvalidTokenError
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import User
from app.schemas import UserResponse
from app.tokens import read_access_token

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(_bearer_scheme),
    ],
    session: Annotated[Session, Depends(get_session)],
) -> UserResponse:
    """验证身份，在读事务结束后返回独立的用户信息。

    Args:
        credentials: 请求头中的 Bearer 凭据，缺失时为 None。
        session: 当前请求使用的数据库会话。

    Returns:
        由数据库用户构造的身份快照，不依赖 ORM 属性继续加载。

    Raises:
        HTTPException: 凭据缺失、令牌无效或用户不存在时返回 401。

    Notes:
        认证读事务在返回前结束，后续接口自行开启业务事务。
        不在此处进行业务写入或检查项目权限。
        数据库故障、配置错误继续抛出。
    """
    credentials_error = HTTPException(
        status_code=401,
        detail="身份凭据无效或已过期",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if credentials is None or credentials.scheme.lower() != "bearer":
        raise credentials_error

    try:
        user_id = read_access_token(credentials.credentials)
    except InvalidTokenError:
        raise credentials_error from None

    with session.begin():
        user = session.get(User, user_id)
        if user is None:
            raise credentials_error

        # 事务结束前复制公开字段，避免之后读取 ORM 属性再触发查询。
        authenticated_user = UserResponse.model_validate(user)

    return authenticated_user
