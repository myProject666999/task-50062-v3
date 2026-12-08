"""结构标签内部语法解析（纯字节、无正则）。

只处理已经定位到完整 ``< ... >`` 的标签（不含尖括号本身），直接作用于大缓冲
的下标区间，避免复制标签内部字节。支持：单/双引号属性、属性任意顺序、标签内
多余空白、自闭合斜杠。任何不符合语法的情况返回 None，由状态机按普通字节处理。
"""

from __future__ import annotations

_WS = frozenset(b" \t\r\n")
_NAME_CHARS = frozenset(
    b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)

# 256 项整数查找表：索引即字节值，1 表示属于该类别。
# 整数索引比 frozenset 哈希判断更快，是热路径优化。
_WS_TABLE = bytes(1 if c in _WS else 0 for c in range(256))
_NAME_TABLE = bytes(1 if c in _NAME_CHARS else 0 for c in range(256))


def _skip_ws(buf: bytes, i: int) -> int:
    table = _WS_TABLE
    n = len(buf)
    while i < n and table[buf[i]]:
        i += 1
    return i


def match_open_name(buf: bytes, lo: int, gt: int, name: bytes) -> int:
    """若 buf[lo:] 的标签名恰为 ``name``（后接空白或 '/'，且其后有 '>'），
    返回名字之后、属性区之前的游标；否则返回 -1。不解析属性，O(len(name))。
    """
    end = lo + len(name)
    if not buf.startswith(name, lo) or end > gt:
        return -1
    if end == gt:
        return end  # 无属性，名字紧贴 '>'
    c = buf[end]
    if c in _WS or c == 0x2F:  # 空白或自闭合斜杠
        return end
    return -1


def match_close_name(buf: bytes, lo: int, gt: int, name: bytes) -> bool:
    """判断结束标签 buf[lo:gt] 的名字是否恰为 ``name``（允许尾部空白）。"""
    end = lo + len(name)
    if not buf.startswith(name, lo) or end > gt:
        return False
    i = end
    n = gt
    while i < n and buf[i] in _WS:
        i += 1
    return i == n


def parse_open_buf(buf: bytes, lo: int, gt: int,
                   name_end: int | None = None):
    """解析开始标签，标签名起点为 buf[lo]，闭合 '>' 在 buf[gt]。

    若已知标签名结束游标 ``name_end``（由 match_open_name 提供），直接复用，
    跳过标签名的重复扫描。返回 ``(name, attrs, self_closing)``，非法返回 None。
    属性值为缓冲切片（零拷贝），重复属性保留第一个。
    """
    n = gt
    if name_end is None:
        i = _skip_ws(buf, lo)
        start = i
        while i < n and _NAME_TABLE[buf[i]]:
            i += 1
    else:
        start = lo
        i = name_end
    name = buf[start:i]
    if not name:
        return None
    attrs: dict[bytes, bytes] = {}
    self_closing = False
    while True:
        i = _skip_ws(buf, i)
        if i >= n:
            break
        if buf[i] == 0x2F:  # '/'
            j = _skip_ws(buf, i + 1)
            if j != n:
                return None
            self_closing = True
            break
        astart = i
        while i < n and _NAME_TABLE[buf[i]]:
            i += 1
        if i == astart:
            return None
        attr_name = buf[astart:i]
        i = _skip_ws(buf, i)
        if i >= n or buf[i] != 0x3D:  # '='
            return None
        i = _skip_ws(buf, i + 1)
        if i >= n or buf[i] not in (0x22, 0x27):  # '"' 或 "'"
            return None
        quote = buf[i]
        vstart = i + 1
        # C 级查找闭合引号，替代逐字节 Python 循环（属性值可能很长，如含 >）
        end = buf.find(quote, vstart, n)
        if end < 0:  # 引号未闭合
            return None
        value = buf[vstart:end]
        i = end + 1
        if attr_name not in attrs:  # 重复属性取第一个
            attrs[attr_name] = value
    return name, attrs, self_closing
