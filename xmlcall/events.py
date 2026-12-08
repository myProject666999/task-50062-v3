"""解析器交出的事件类型与 handler 协议。

所有事件均为不可变 dataclass，``pos`` 是相对于整个字节流的绝对字节偏移。
解析器不缓存任何事件，事件在产生的当次 feed 调用中同步交给 handler。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

# 事件 kind 常量，便于对拍时按名字比较
TEXT = "text"
CALLS_BEGIN = "calls_begin"
CALLS_END = "calls_end"
INVOKE_BEGIN = "invoke_begin"
INVOKE_END = "invoke_end"
PARAMETER_BEGIN = "parameter_begin"
VALUE = "value"
PARAMETER_END = "parameter_end"
TRUNCATED = "truncated"


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    pos: int


@dataclass(frozen=True, slots=True)
class Text(Event):
    data: bytes = b""


@dataclass(frozen=True, slots=True)
class CallsBegin(Event):
    pass


@dataclass(frozen=True, slots=True)
class CallsEnd(Event):
    pass


@dataclass(frozen=True, slots=True)
class InvokeBegin(Event):
    name: bytes = b""


@dataclass(frozen=True, slots=True)
class InvokeEnd(Event):
    pass


@dataclass(frozen=True, slots=True)
class ParameterBegin(Event):
    name: bytes = b""
    type_decl: bytes | None = None  # 未声明 type 时为 None


@dataclass(frozen=True, slots=True)
class ValueChunk(Event):
    data: bytes = b""


@dataclass(frozen=True, slots=True)
class ParameterEnd(Event):
    # 解析器核心不做转换，这里只回传声明的类型；转换由 collector/convert 完成
    type_decl: bytes | None = None


@dataclass(frozen=True, slots=True)
class Truncated(Event):
    structure: str = ""       # function_calls / invoke / parameter
    detail: str = ""
    name: bytes | None = None  # 涉及的 invoke/parameter 名（若已知）


@runtime_checkable
class Handler(Protocol):
    """handler 可以只实现关心的方法，基类 ``BaseHandler`` 提供全部空实现。"""

    def on_text(self, data: bytes, pos: int) -> Any: ...
    def on_calls_begin(self, pos: int) -> Any: ...
    def on_calls_end(self, pos: int) -> Any: ...
    def on_invoke_begin(self, name: bytes, pos: int) -> Any: ...
    def on_invoke_end(self, pos: int) -> Any: ...
    def on_parameter_begin(self, name: bytes, type_decl: bytes | None,
                           pos: int) -> Any: ...
    def on_value(self, data: bytes, pos: int) -> Any: ...
    def on_parameter_end(self, type_decl: bytes | None, pos: int) -> Any: ...
    def on_truncated(self, structure: str, detail: str, pos: int,
                     name: bytes | None) -> Any: ...


class BaseHandler:
    """全部方法为空操作的 handler 基类，子类按需覆盖。"""

    def on_text(self, data: bytes, pos: int) -> None:
        pass

    def on_calls_begin(self, pos: int) -> None:
        pass

    def on_calls_end(self, pos: int) -> None:
        pass

    def on_invoke_begin(self, name: bytes, pos: int) -> None:
        pass

    def on_invoke_end(self, pos: int) -> None:
        pass

    def on_parameter_begin(self, name: bytes, type_decl: bytes | None,
                           pos: int) -> None:
        pass

    def on_value(self, data: bytes, pos: int) -> None:
        pass

    def on_parameter_end(self, type_decl: bytes | None, pos: int) -> None:
        pass

    def on_truncated(self, structure: str, detail: str, pos: int,
                     name: bytes | None) -> None:
        pass
