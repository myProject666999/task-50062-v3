"""声明类型的参数值转换。

转换在参数值完整收齐后执行一次。任何失败都收敛为 ``(False, 错误信息)``，
不抛异常，调用方据此只标记这一个参数，invoke 本身保留。
"""

from __future__ import annotations

import json

STRING = b"string"
INT = b"int"
FLOAT = b"float"
BOOL = b"bool"
JSON = b"json"

KNOWN_TYPES = frozenset((STRING, INT, FLOAT, BOOL, JSON))


def convert(type_decl: bytes | None, raw: bytes):
    """按声明类型转换完整参数值。

    返回 ``(ok, value)``：
    - type_decl 为 None：``(True, raw)``（原样 bytes，不转换）；
    - 成功：``(True, 转换后的值)``；
    - 未知 type 或转换失败：``(False, 错误信息 str)``。
    """
    if type_decl is None:
        return True, raw
    try:
        if type_decl == STRING:
            return True, raw.decode("utf-8")
        if type_decl == INT:
            # int() 自身允许首尾空白与正负号，拒绝浮点样式
            return True, int(raw, 10)
        if type_decl == FLOAT:
            return True, float(raw)
        if type_decl == BOOL:
            text = raw.strip()
            if text == b"true":
                return True, True
            if text == b"false":
                return True, False
            return False, f"bool 参数只接受 true/false，收到 {raw[:64]!r}"
        if type_decl == JSON:
            return True, json.loads(raw.decode("utf-8"))
        return False, f"未知类型 {type_decl.decode('utf-8', 'replace')!r}"
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return False, f"{type_decl.decode('utf-8', 'replace')} 转换失败: {exc}"
