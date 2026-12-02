"""提供用户密码的哈希生成与校验能力。"""

from pwdlib import PasswordHash

_password_hasher = PasswordHash.recommended()


def hash_password(password: str) -> str:
    """生成用于数据库存储的密码哈希。

    Args:
        password: 用户提交的原始密码，不在这里裁剪空格或改变内容。

    Returns:
        包含算法参数、随机盐和哈希结果的字符串。

    Raises:
        pwdlib.exceptions.HashGenerationError: 底层算法无法生成哈希。

    Notes:
        由密码库生成随机盐，不手动指定。
        本函数不保存密码，也不负责注册请求的密码策略校验。
    """
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """校验输入密码是否匹配已保存的密码哈希。

    Args:
        password: 本次输入的原始密码。
        password_hash: 数据库保存的完整密码哈希字符串。

    Returns:
        匹配返回 True，密码不匹配返回 False。

    Raises:
        pwdlib.exceptions.UnknownHashError: 无法识别已保存的哈希。
        pwdlib.exceptions.HashVerificationError: 哈希格式损坏或底层校验异常。

    Notes:
        数据异常继续抛出，由后续接口层统一处理，不转换为密码错误。
    """
    return _password_hasher.verify(password, password_hash)
