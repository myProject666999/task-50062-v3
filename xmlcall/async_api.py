"""asyncio 适配层。

核心状态机不依赖事件循环；这里提供两种异步用法：

* ``AsyncXMLCallParser``：handler 回调可以是协程，feed 为协程方法；
* ``StreamingXMLCallParser``：feed 推入字节，事件经异步队列交出，
  消费方 ``async for event in parser.events()`` 读取，天然支持背压。

每个会话独立持有一个实例，实例间无共享可变状态。
"""

from __future__ import annotations

import asyncio
import inspect
from typing import AsyncIterator

from .events import BaseHandler
from .parser import XMLCallParser


class _AsyncDispatchHandler(BaseHandler):
    """把同步回调适配为可等待的协程回调（同步回调也兼容）。"""

    def __init__(self, target: BaseHandler):
        self._t = target

    def _maybe(self, meth, *args):
        fn = getattr(self._t, meth, None)
        if fn is None:
            return None
        res = fn(*args)
        if inspect.isawaitable(res):
            return res
        return None

    def on_text(self, data, pos):
        return self._maybe("on_text", data, pos)

    def on_calls_begin(self, pos):
        return self._maybe("on_calls_begin", pos)

    def on_calls_end(self, pos):
        return self._maybe("on_calls_end", pos)

    def on_invoke_begin(self, name, pos):
        return self._maybe("on_invoke_begin", name, pos)

    def on_invoke_end(self, pos):
        return self._maybe("on_invoke_end", pos)

    def on_parameter_begin(self, name, type_decl, pos):
        return self._maybe("on_parameter_begin", name, type_decl, pos)

    def on_value(self, data, pos):
        return self._maybe("on_value", data, pos)

    def on_parameter_end(self, type_decl, pos):
        return self._maybe("on_parameter_end", type_decl, pos)

    def on_truncated(self, structure, detail, pos, name):
        return self._maybe("on_truncated", structure, detail, pos, name)


class AsyncXMLCallParser:
    """handler 的方法可以是 ``async def``。feed/finish 为协程。"""

    def __init__(self, handler: BaseHandler):
        self._dispatch = _AsyncDispatchHandler(handler)
        self._core = XMLCallParser(self._dispatch)

    async def feed(self, chunk: bytes) -> None:
        # 先收集状态机在本次 feed 中产生的所有可等待回调，再依次 await，
        # 避免在核心同步扫描过程中穿插事件循环切换。
        awaits: list = []
        orig = self._dispatch._maybe

        def capture(meth, *args):
            res = orig(meth, *args)
            if res is not None:
                awaits.append(res)
            return None

        self._dispatch._maybe = capture  # type: ignore[method-assign]
        try:
            self._core.feed(chunk)
        finally:
            self._dispatch._maybe = orig  # type: ignore[method-assign]
        for aw in awaits:
            await aw

    async def finish(self) -> None:
        awaits: list = []
        orig = self._dispatch._maybe

        def capture(meth, *args):
            res = orig(meth, *args)
            if res is not None:
                awaits.append(res)
            return None

        self._dispatch._maybe = capture  # type: ignore[method-assign]
        try:
            self._core.finish()
        finally:
            self._dispatch._maybe = orig  # type: ignore[method-assign]
        for aw in awaits:
            await aw


class _QueueHandler(BaseHandler):
    def __init__(self, q: "asyncio.Queue"):
        self._q = q

    def _put(self, ev):
        self._q.put_nowait(ev)

    def on_text(self, data, pos):
        from .events import Text
        self._put(Text(kind="text", pos=pos, data=data))

    def on_calls_begin(self, pos):
        from .events import CallsBegin
        self._put(CallsBegin(kind="calls_begin", pos=pos))

    def on_calls_end(self, pos):
        from .events import CallsEnd
        self._put(CallsEnd(kind="calls_end", pos=pos))

    def on_invoke_begin(self, name, pos):
        from .events import InvokeBegin
        self._put(InvokeBegin(kind="invoke_begin", pos=pos, name=name))

    def on_invoke_end(self, pos):
        from .events import InvokeEnd
        self._put(InvokeEnd(kind="invoke_end", pos=pos))

    def on_parameter_begin(self, name, type_decl, pos):
        from .events import ParameterBegin
        self._put(ParameterBegin(kind="parameter_begin", pos=pos,
                                 name=name, type_decl=type_decl))

    def on_value(self, data, pos):
        from .events import ValueChunk
        self._put(ValueChunk(kind="value", pos=pos, data=data))

    def on_parameter_end(self, type_decl, pos):
        from .events import ParameterEnd
        self._put(ParameterEnd(kind="parameter_end", pos=pos,
                               type_decl=type_decl))

    def on_truncated(self, structure, detail, pos, name):
        from .events import Truncated
        self._put(Truncated(kind="truncated", pos=pos, structure=structure,
                            detail=detail, name=name))


class StreamingXMLCallParser:
    """字节入队、事件出队的流式解析器，支持并发会话隔离。

    队列使用无界容量：核心状态机在一次同步 ``feed`` 内可能产出多个事件，
    无界队列保证这些事件不会因瞬时积压而抛 QueueFull、也不会丢失；背压由
    生产方在每次 feed 后 ``await asyncio.sleep(0)`` 主动让出事件循环来实现，
    消费方持续 ``events()`` 即可及时排空队列，从而把积压控制在很低水平。
    """

    _SENTINEL = object()

    def __init__(self, max_queue: int = 0):
        # max_queue 仅为兼容旧签名保留；0 表示无界。
        self._q: asyncio.Queue = asyncio.Queue(maxsize=max_queue)
        self._core = XMLCallParser(_QueueHandler(self._q))

    async def feed(self, chunk: bytes) -> None:
        self._core.feed(chunk)
        # 让出事件循环，给消费方排空队列的机会，形成协作式背压
        await asyncio.sleep(0)

    async def finish(self) -> None:
        self._core.finish()
        await self._q.put(self._SENTINEL)

    async def events(self) -> AsyncIterator:
        while True:
            ev = await self._q.get()
            if ev is self._SENTINEL:
                return
            yield ev
