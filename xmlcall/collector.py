"""高层 collector：把底层事件组装成结构化的调用结果。

解析器核心只保证流式、有界、切分无关；本模块负责把分片的值拼成完整参数、
在值收齐后做声明类型的转换，并维护调用列表。转换失败只标记单个参数。

大值通过 SpooledValue 自动溢出临时文件，避免 100MB 参数撑爆内存。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .convert import convert
from .events import BaseHandler
from .spool import SpooledValue


@dataclass(slots=True)
class Parameter:
    name: bytes
    type_decl: bytes | None
    raw: bytes = b""
    spooled_path: str | None = None
    ok: bool = True
    value: Any = None          # 转换成功后的值；未声明类型时为原始 bytes
    error: str | None = None
    begin_pos: int = 0
    end_pos: int = 0


@dataclass(slots=True)
class Invoke:
    name: bytes
    parameters: list[Parameter] = field(default_factory=list)
    begin_pos: int = 0
    end_pos: int = 0
    complete: bool = False


@dataclass(slots=True)
class Truncation:
    structure: str
    detail: str
    pos: int
    name: bytes | None


class CollectingHandler(BaseHandler):
    """组装调用。可传 on_invoke_complete 回调，在一个 invoke 完整结束时立即收到。"""

    def __init__(self, spool_threshold: int = 2 * 1024 * 1024,
                 tmp_dir: str | None = None,
                 on_invoke_complete: Callable[[Invoke], None] | None = None):
        self.invokes: list[Invoke] = []
        self.text: list[tuple[bytes, int]] = []   # (data, pos) 正文片段
        self.truncations: list[Truncation] = []
        self.calls_open = 0
        self._cur_invoke: Invoke | None = None
        self._cur_param: Parameter | None = None
        self._sink: SpooledValue | None = None
        self._spool_threshold = spool_threshold
        self._tmp_dir = tmp_dir
        self._on_done = on_invoke_complete

    # ---- 正文 ----
    def on_text(self, data: bytes, pos: int) -> None:
        self.text.append((data, pos))

    def on_calls_begin(self, pos: int) -> None:
        self.calls_open += 1

    def on_calls_end(self, pos: int) -> None:
        self.calls_open -= 1

    # ---- invoke ----
    def on_invoke_begin(self, name: bytes, pos: int) -> None:
        inv = Invoke(name=name, begin_pos=pos)
        self.invokes.append(inv)
        self._cur_invoke = inv

    def on_invoke_end(self, pos: int) -> None:
        inv = self._cur_invoke
        inv.complete = True
        inv.end_pos = pos
        self._cur_invoke = None
        if self._on_done is not None:
            self._on_done(inv)

    # ---- parameter ----
    def on_parameter_begin(self, name: bytes, type_decl: bytes | None,
                           pos: int) -> None:
        p = Parameter(name=name, type_decl=type_decl, begin_pos=pos)
        self._cur_invoke.parameters.append(p)
        self._cur_param = p
        self._sink = SpooledValue(self._spool_threshold, self._tmp_dir)

    def on_value(self, data: bytes, pos: int) -> None:
        if self._sink is not None:
            self._sink.write(data)

    def on_parameter_end(self, type_decl: bytes | None, pos: int) -> None:
        p = self._cur_param
        sink = self._sink
        raw = sink.getvalue()
        p.raw = raw
        p.spooled_path = sink.spooled_path
        p.end_pos = pos
        ok, result = convert(p.type_decl, raw)
        p.ok = ok
        if ok:
            p.value = result
        else:
            p.error = result
        sink.close()
        self._sink = None
        self._cur_param = None

    # ---- 截断 ----
    def on_truncated(self, structure: str, detail: str, pos: int,
                     name: bytes | None) -> None:
        self.truncations.append(Truncation(structure, detail, pos, name))
        # 未闭合 parameter 的已到值也要收口
        if structure == "parameter" and self._sink is not None:
            p = self._cur_param
            sink = self._sink
            raw = sink.getvalue()
            p.raw = raw
            p.spooled_path = sink.spooled_path
            ok, result = convert(p.type_decl, raw)
            p.ok = ok
            p.value = result if ok else None
            p.error = None if ok else result
            sink.close()
            self._sink = None
            self._cur_param = None
