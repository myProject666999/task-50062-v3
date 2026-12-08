"""XML 风格工具调用的增量字节流解析器（核心状态机）。

设计要点见 docs/DESIGN.md。关键性质：

* 任意字节边界切分，事件序列与整段一次性解析一致；
* 每个字节最多被线性扫描一次（待定前缀延续扫描，无 O(n²) 回退）；
* 参数值不在解析器内累积，扫描到即通过 on_value 交出，解析器常驻内存有界；
* 热路径零拷贝：缓冲使用不可变 bytes，普通字节切片直接交给 handler；
* 纯标准库、不依赖事件循环，同步与 asyncio 两种用法共用本状态机。
"""

from __future__ import annotations

from . import syntax
from .events import BaseHandler

GROUND = 0
CALLS = 1
INVOKE = 2
VALUE = 3

# 待定前缀（疑似未闭合标签）上限。超过即判定不可能是合法结构标签，
# 待定字节按普通字节交出。
MAX_PENDING = 1 << 20  # 1 MiB

_FC = b"function_calls"
_INV = b"invoke"
_PAR = b"parameter"
_NAME = b"name"
_TYPE = b"type"

_ORD_SLASH = ord("/")
_ORD_GT = ord(">")
_WS_BYTES = frozenset(b" \t\r\n")
_CLOSE_PARAM = b"</parameter"  # VALUE 状态快速识别用的结束标签前缀


class XMLCallParser:
    def __init__(self, handler: BaseHandler):
        self._h = handler
        self._state = GROUND
        # 普通字节（正文或值）的挂起区间：在 _buf 中的 [_txt_lo, _txt_hi)。
        # 不拷贝，flush 时一次性切片交给 handler。
        self._txt_lo = 0
        self._txt_hi = 0
        self._txt_has = False
        # 待定缓冲（不可变 bytes）与其首字节的绝对偏移
        self._buf = b""
        self._buf_pos = 0
        self._total = 0
        # 结构栈，每项 (kind, 起始绝对偏移, name|None)
        self._stack: list[tuple[str, int, bytes | None]] = []
        self._cur_param: bytes | None = None
        self._cur_param_type: bytes | None = None
        self._finished = False

    # ------------------------------------------------------------------ #
    # 公共入口
    # ------------------------------------------------------------------ #
    def feed(self, chunk: bytes) -> None:
        if self._finished:
            raise RuntimeError("finish() 之后不能再 feed")
        if not chunk:
            return
        self._total += len(chunk)
        if self._buf:
            # 不可变 bytes 拼接。待定前缀通常很短（只有被切开的标签），
            # 不构成线性放大。_buf_pos 由 _pump 在消费时持续维护，这里不动。
            self._buf += bytes(chunk)
        else:
            self._buf = bytes(chunk)
            self._buf_pos = self._total - len(chunk)
        self._pump()

    def finish(self) -> None:
        """流结束：交出残留普通字节，并对未闭合结构发截断事件。"""
        if self._finished:
            return
        self._finished = True
        if self._buf:
            # 残留字节不可能再组成完整标签，按当前状态作为正文/值交出
            self._txt_lo = 0
            self._txt_hi = len(self._buf)
            self._txt_has = True
            self._flush_text()
            self._buf = b""
        else:
            self._flush_text()
        h = self._h
        while self._stack:
            kind, pos, name = self._stack.pop()
            if kind == _PAR:
                h.on_truncated("parameter",
                               "parameter 值在流结束时仍未闭合", pos, name)
            elif kind == _INV:
                h.on_truncated("invoke",
                               "invoke 在流结束时仍未闭合", pos, name)
            else:
                h.on_truncated("function_calls",
                               "function_calls 在流结束时仍未闭合",
                               pos, name)

    # ------------------------------------------------------------------ #
    # 普通字节区间（零拷贝）
    # ------------------------------------------------------------------ #
    def _mark_text(self, lo: int, hi: int) -> None:
        """把 _buf[lo:hi] 记入待交出的普通字节区间。"""
        if hi <= lo:
            return
        if not self._txt_has:
            self._txt_lo = lo
            self._txt_hi = hi
            self._txt_has = True
        else:
            # 正常情况下区间连续；防御性地在不连续时先冲刷再重开
            if lo != self._txt_hi:
                self._flush_text()
                self._txt_lo = lo
            self._txt_hi = hi

    def _flush_text(self) -> None:
        if not self._txt_has:
            return
        data = self._buf[self._txt_lo:self._txt_hi]
        abs_pos = self._buf_pos + self._txt_lo
        self._txt_has = False
        if self._state == VALUE:
            self._h.on_value(data, abs_pos)
        else:
            self._h.on_text(data, abs_pos)

    # ------------------------------------------------------------------ #
    # 主扫描循环（严格单遍）
    # ------------------------------------------------------------------ #
    @staticmethod
    def _find_tag_end(buf: bytes, i: int, n: int) -> int:
        """从标签名起点 i 找到闭合 '>' 的位置，引号内的 '>' 不算。

        遇到单/双引号则跳到配对闭合引号之后继续；引号未在本缓冲闭合或根本
        没有 '>' 时返回 -1（调用方按“可能被切到下一块”保留待定后缀）。
        """
        while i < n:
            c = buf[i]
            if c == 0x22 or c == 0x27:  # '"' 或 "'"
                q = c
                j = buf.find(q, i + 1, n)
                if j < 0:
                    return -1  # 引号未闭合，标签不可能在本缓冲结束
                i = j + 1
                continue
            if c == _ORD_GT:
                return i
            i += 1
        return -1

    def _pump(self) -> None:
        buf = self._buf
        n = len(buf)
        cur = 0
        while cur < n:
            if self._state == VALUE:
                # VALUE 快速路径：从 cur 起扫描，返回新游标。
                # 若它消费了结束标签并把状态切回 INVOKE，下一轮自动走通用路径。
                new_cur = self._pump_value(buf, cur, n)
                if new_cur == cur:
                    break  # 待定后缀，等待下一块
                cur = new_cur
                continue
            lt = buf.find(b"<", cur)
            if lt < 0:
                self._mark_text(cur, n)
                cur = n
                break
            gt = self._find_tag_end(buf, lt + 1, n)
            if gt < 0:
                # 标签可能被切到下一块（含属性值中的 '>' 或未闭合引号）：
                # lt 之前的普通字节先交出，lt 起保留为待定后缀
                if lt > cur:
                    self._mark_text(cur, lt)
                cur = lt
                break
            if gt == lt + 1:  # "<>" 空标签，普通字节
                self._mark_text(cur, gt + 1)
                cur = gt + 1
                continue
            if lt > cur:
                self._mark_text(cur, lt)
            tag_pos = self._buf_pos + lt
            # 标签之前挂起的普通字节属于“进入该标签之前”的状态，
            # 必须在分发（可能切换状态）之前按当前状态冲刷掉。
            self._flush_text()
            if self._dispatch(buf, lt, gt, tag_pos):
                cur = gt + 1
            else:
                # 非法/不识别标签：整段按普通字节，从 '>' 之后继续
                self._mark_text(lt, gt + 1)
                cur = gt + 1
        # 先冲刷本次已确认的普通字节（此刻 _buf 还未裁剪，区间有效）
        self._flush_text()
        self._consume_tail(buf, cur)

    def _consume_tail(self, buf: bytes, cur: int) -> None:
        # 即使 cur==0（整个缓冲都是待定后缀）也要重设切片并维护基准：
        # 切片结果内容不变，但 _buf_pos 必须始终等于当前 _buf 首字节的
        # 绝对偏移，否则下一块拼接后位置基准错位会丢字节。
        self._buf = buf[cur:]
        self._buf_pos += cur
        if len(self._buf) >= MAX_PENDING:
            # 超长且无法闭合，不可能是合法结构标签：降级为普通字节并继续
            data = self._buf
            pos = self._buf_pos
            self._buf = b""
            self._buf_pos += len(data)
            if self._state == VALUE:
                self._h.on_value(data, pos)
            else:
                self._h.on_text(data, pos)

    def _pump_value(self, buf: bytes, start: int, n: int) -> int:
        """VALUE 状态从 ``start`` 起扫描，返回新游标。

        对每个 '<' 用最长前缀匹配判断它是否可能是结束标签：
        - 完整匹配且到 '>' 只有空白 -> 结束标签，切回 INVOKE 并返回标签后游标；
        - 已经分歧（确定不是）-> 该 '<' 是值，继续；
        - 仍是结束标签前缀但缓冲到此结束（可能被切分）-> 返回 start 表示待定。
        这样 '<div>' 在第二个字符与结束前缀的 '/' 分歧时立即归为值，
        只有真正形如 '</par...' 的片段才会跨块保留。
        """
        cur = start
        prefix = _CLOSE_PARAM
        plen = len(prefix)
        slash = _ORD_SLASH
        while cur < n:
            lt = buf.find(b"<", cur)
            if lt < 0:
                self._mark_text(start, n)
                return n
            # 快速拒绝：结束标签以 '</' 开头。
            if lt + 1 >= n:
                # '<' 是缓冲最后一个字节，下一个字节未知，可能正是 '/'：待定
                self._mark_text(start, lt)
                return lt
            if buf[lt + 1] != slash:
                # '<' 后确定不是 '/'，不可能是结束标签，跳过该候选继续扫描
                cur = lt + 1
                continue
            seg = buf[lt:min(n, lt + plen)]
            if prefix.startswith(seg):
                if len(seg) == plen:
                    kind = self._value_close_at(buf, lt + plen, n)
                    if kind == 1:
                        # 完整结束标签：start..lt 是值，标签切回 INVOKE
                        gt = buf.find(b">", lt + plen)
                        self._mark_text(start, lt)
                        self._flush_text()
                        self._on_close(_PAR, self._buf_pos + lt)
                        return gt + 1
                    if kind == -1:
                        # 完整前缀但 '>' 可能在下一块：待定
                        self._mark_text(start, lt)
                        return lt
                    # kind == 0：名字后紧跟非空白字符（'</parameterx>'），
                    # 不是结束标签，落到下方作为值继续
                else:
                    # 前缀尚未收齐，可能被切分：待定
                    self._mark_text(start, lt)
                    return lt
            # 已与结束前缀分歧（或完整前缀但名字不符）：这个 '<' 确定是值，
            # 推进游标继续找下一个候选；整个 start.. 区间在返回点统一标记
            cur = lt + 1
        # 跑完所有候选都没有结束标签：start..n 全部是值
        self._mark_text(start, n)
        return n

    @staticmethod
    def _value_close_at(buf: bytes, i: int, n: int) -> int:
        """检查 '</parameter' 之后到下一个 '>' 的内容。

        返回 1：其间只有空白且 '>' 存在（合法结束标签）；
        返回 -1：到缓冲结尾都只有空白，'>' 可能被切到下一块（待定）；
        返回 0：出现非空白字符，不是 parameter 结束标签（属于值）。
        """
        j = i
        while j < n and buf[j] in _WS_BYTES:
            j += 1
        if j >= n:
            return -1
        return 1 if buf[j] == _ORD_GT else 0

    # ------------------------------------------------------------------ #
    # 标签分发（带快速拒绝路径）
    # ------------------------------------------------------------------ #
    def _dispatch(self, buf: bytes, lt: int, gt: int, pos: int) -> bool:
        """处理完整候选标签 buf[lt:gt+1]，尖括号已定位。"""
        first = buf[lt + 1]
        if first == _ORD_SLASH:
            # 结束标签：按状态期望的名字做定长快判，命中才严格校验
            name_lo = lt + 2
            stack_top = self._stack[-1][0] if self._stack else None
            if stack_top is not None and syntax.match_close_name(
                    buf, name_lo, gt, stack_top):
                return self._on_close(stack_top, pos)
            return False
        if first in (ord("!"), ord("?")):
            return False
        # 开始标签：按当前状态只可能接受一种名字，先定长快判再解析属性
        name_lo = lt + 1
        state = self._state
        want = _FC if state == GROUND else _INV if state == CALLS else _PAR if state == INVOKE else None
        if want is None:
            return False
        after = syntax.match_open_name(buf, name_lo, gt, want)
        if after < 0:
            return False
        parsed = syntax.parse_open_buf(buf, name_lo, gt, name_end=after)
        if parsed is None:
            return False
        name, attrs, self_closing = parsed
        if name == _FC:
            if self_closing:
                return False
            self._state = CALLS
            self._stack.append((_FC, pos, None))
            self._h.on_calls_begin(pos)
            return True
        if name == _INV:
            if self_closing:
                return False
            inv_name = attrs.get(_NAME)
            if inv_name is None:
                return False
            self._state = INVOKE
            self._stack.append((_INV, pos, inv_name))
            self._h.on_invoke_begin(inv_name, pos)
            return True
        # parameter
        pname = attrs.get(_NAME)
        if pname is None:
            return False
        ptype = attrs.get(_TYPE)
        if self_closing:
            self._h.on_parameter_begin(pname, ptype, pos)
            self._h.on_parameter_end(ptype, pos + 1)
            return True
        self._state = VALUE
        self._cur_param = pname
        self._cur_param_type = ptype
        self._stack.append((_PAR, pos, pname))
        self._h.on_parameter_begin(pname, ptype, pos)
        return True

    def _on_close(self, name: bytes, pos: int) -> bool:
        # 结束标签必须与栈顶结构严格匹配，否则按普通字节处理
        if not self._stack or self._stack[-1][0] != name:
            return False
        if name == _PAR:
            self._flush_text()  # 交出值的最后一段（若有）
            ptype = self._cur_param_type
            self._h.on_parameter_end(ptype, pos)
            self._cur_param = None
            self._cur_param_type = None
            self._stack.pop()
            self._state = INVOKE
            return True
        if name == _INV:
            self._stack.pop()
            self._state = CALLS
            self._flush_text()
            self._h.on_invoke_end(pos)
            return True
        # function_calls
        self._stack.pop()
        self._state = GROUND
        self._flush_text()
        self._h.on_calls_end(pos)
        return True
