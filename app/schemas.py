"""正式工单接口的请求校验与响应模型。"""

from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    field_validator,
)


class TicketCreateRequest(BaseModel):
    """创建正式工单的输入，只接受标题和描述。"""

    # 明确拒绝 id、status 等未声明字段，避免客户端误以为能够指定。
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        """拒绝纯空白标题，保留合法标题的原始内容。

        Args:
            value: 已通过字段类型与长度检查的标题。

        Returns:
            原始标题。

        Raises:
            ValueError: 标题全部由空白字符组成。
        """
        if not value.strip():
            raise ValueError("标题不能全部为空白字符")

        return value


class TicketResponse(BaseModel):
    """正式工单响应，包含数据库生成的字段。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    creator_id: int
    title: str
    description: str
    status: Literal["open", "in_progress", "resolved", "closed"]
    created_at: datetime
    updated_at: datetime


class TicketStatusUpdateRequest(BaseModel):
    """修改工单状态的请求，只接受目标状态。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["open", "in_progress", "resolved", "closed"]


class UserRegisterRequest(BaseModel):
    """注册账户的输入，拒绝客户端指定内部字段。"""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: SecretStr = Field(min_length=15, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        """按项目账号规则统一邮箱大小写，并限制最终存储长度。"""
        normalized = value.lower()
        if len(normalized) > 254:
            raise ValueError("邮箱不能超过 254 个字符")
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: SecretStr) -> SecretStr:
        """拒绝全空白密码，保留其他合法密码的原始内容。"""
        if not value.get_secret_value().strip():
            raise ValueError("密码不能全部为空白字符")
        return value


class UserResponse(BaseModel):
    """账户公开信息，不包含密码或密码哈希。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    created_at: datetime


class UserLoginRequest(BaseModel):
    """登录输入，保持与注册一致的邮箱规范化规则。"""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        """按项目账号规则统一邮箱大小写并限制存储长度。"""
        normalized = value.lower()
        if len(normalized) > 254:
            raise ValueError("邮箱不能超过 254 个字符")
        return normalized


class TokenResponse(BaseModel):
    """登录成功后返回的短期访问令牌。"""

    access_token: str
    token_type: Literal["bearer"] = "bearer"


class ProjectCreateRequest(BaseModel):
    """创建项目的输入，不接受用户编号或角色。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """拒绝全空白项目名，保留合法名称原文。"""
        if not value.strip():
            raise ValueError("项目名称不能全部为空白字符")
        return value


class ProjectResponse(BaseModel):
    """项目公开信息。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime


class ProjectMemberAddRequest(BaseModel):
    """添加项目成员的输入，不允许通过此接口授予 owner。"""

    model_config = ConfigDict(extra="forbid")

    user_id: int = Field(gt=0, le=2_147_483_647)
    role: Literal["member", "read_only"] = "member"


class ProjectMemberResponse(BaseModel):
    """项目成员关系的公开信息。"""

    model_config = ConfigDict(from_attributes=True)

    project_id: int
    user_id: int
    role: Literal["owner", "member", "read_only"]
    created_at: datetime
