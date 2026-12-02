"""验证密码哈希、密码匹配和异常数据的处理行为。"""

import pytest
from pwdlib.exceptions import UnknownHashError

from app.security import hash_password, verify_password


def test_password_hash_round_trip() -> None:
    """正确密码能够验证，错误密码不能通过。"""
    password = "FlowPilot-test-password-2026!"
    stored_hash = hash_password(password)

    assert stored_hash != password
    assert verify_password(password, stored_hash) is True
    assert verify_password("wrong-password", stored_hash) is False


def test_random_salt_preserves_verification() -> None:
    """相同密码独立生成的哈希不同，但均可用于验证。"""
    password = "FlowPilot-salt-test-2026!"

    first_hash = hash_password(password)
    second_hash = hash_password(password)

    assert first_hash != second_hash
    assert verify_password(password, first_hash) is True
    assert verify_password(password, second_hash) is True


def test_unknown_hash_raises_error() -> None:
    """无法识别的存储值应暴露数据异常，而不是返回密码不匹配。"""
    with pytest.raises(UnknownHashError):
        verify_password("any-password", "not-a-password-hash")
