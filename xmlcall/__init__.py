"""XML 风格工具调用流式解析器（纯标准库）。

公开入口：

* :class:`XMLCallParser` —— 同步增量状态机，handler 回调；
* :class:`CollectingHandler` —— 把事件组装成 Invoke/Parameter 结构；
* :class:`AsyncXMLCallParser` / :class:`StreamingXMLCallParser` —— asyncio 适配；
* :func:`parse` —— 一次性解析整段字节的便捷函数。
"""

from __future__ import annotations

from .async_api import AsyncXMLCallParser, StreamingXMLCallParser
from .collector import CollectingHandler, Invoke, Parameter, Truncation
from .convert import convert
from .events import (
    BaseHandler,
    CallsBegin,
    CallsEnd,
    Event,
    InvokeBegin,
    InvokeEnd,
    ParameterBegin,
    ParameterEnd,
    Text,
    Truncated,
    ValueChunk,
)
from .parser import CALLS, GROUND, INVOKE, VALUE, MAX_PENDING, XMLCallParser

__all__ = [
    "XMLCallParser",
    "CollectingHandler",
    "AsyncXMLCallParser",
    "StreamingXMLCallParser",
    "parse",
    "convert",
    "BaseHandler",
    "Event",
    "Text",
    "CallsBegin",
    "CallsEnd",
    "InvokeBegin",
    "InvokeEnd",
    "ParameterBegin",
    "ValueChunk",
    "ParameterEnd",
    "Truncated",
    "Invoke",
    "Parameter",
    "Truncation",
    "GROUND",
    "CALLS",
    "INVOKE",
    "VALUE",
    "MAX_PENDING",
]


def parse(data: bytes, *, spool_threshold: int = 2 * 1024 * 1024,
          tmp_dir: str | None = None) -> CollectingHandler:
    """一次性解析整段字节，返回组装好的 CollectingHandler。"""
    handler = CollectingHandler(spool_threshold=spool_threshold,
                                tmp_dir=tmp_dir)
    p = XMLCallParser(handler)
    p.feed(data)
    p.finish()
    return handler
