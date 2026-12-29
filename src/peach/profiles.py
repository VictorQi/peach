"""单人部署使用的本机用户标识。"""
import json

DEFAULT_PROFILE_ID = 'local-default'


def read_settings(connection):
    """读取当前 profile 的设置对象，不改变存储。"""
    row = connection.execute("SELECT settings_json FROM profile WHERE id=?", (DEFAULT_PROFILE_ID,)).fetchone()
    if row is None:
        return {}
    try:
        value = json.loads(row[0] or "{}")
    except (ValueError, TypeError):
        value = {}
    return value if isinstance(value, dict) else {}


def personal_id(value):
    """兼容旧页面传入的十进制字符串，不把布尔量和小数截成另一部影片的 ID。"""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 < value < 2 ** 63:
        raise ValueError("id must be a positive integer")
    return value


def begin_profile_edit(connection):
    """进程内写锁不能挡住另一条 SQLite 连接，读成员或配置前先取得写事务。"""
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
