"""asyncio 适配与多会话并发隔离测试。

* AsyncXMLCallParser 的协程回调；
* StreamingXMLCallParser 的事件队列；
* 2000 个会话交错 feed，结果互不串扰；
* 同步核心在交错调度下的隔离性。
"""
import asyncio
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xmlcall
from xmlcall.async_api import AsyncXMLCallParser, StreamingXMLCallParser
from xmlcall.events import BaseHandler

LT = b"<"
GT = b">"
SL = b"/"


def t(inner):
    return LT + inner + GT


def make_stream(session_id: int) -> bytes:
    # 每个会话有独特可识别的调用名与值
    sid = str(session_id).encode()
    out = b"pre-" + sid
    out += t(b"function_calls")
    for k in range(3):
        out += t(b'invoke name="s' + sid + b"_" + str(k).encode() + b'"')
        out += t(b'parameter name="p" type="int"') + str(k * 100 + session_id).encode() + t(SL + b"parameter")
        out += t(b'parameter name="raw"') + b"<div>" + sid + b"</param>x" + t(SL + b"parameter")
        out += t(SL + b"invoke")
    out += t(SL + b"function_calls") + b"post-" + sid
    return out


class AsyncRecording(BaseHandler):
    def __init__(self):
        self.events = []

    async def on_text(self, data, pos):
        self.events.append(("text", pos, bytes(data)))

    async def on_invoke_begin(self, name, pos):
        self.events.append(("invoke_begin", pos, bytes(name)))

    async def on_parameter_end(self, type_decl, pos):
        self.events.append(("parameter_end", pos, bytes(type_decl) if type_decl else None))

    async def on_truncated(self, structure, detail, pos, name):
        self.events.append(("truncated", pos, structure))


async def test_async_callback():
    h = AsyncRecording()
    p = AsyncXMLCallParser(h)
    data = make_stream(7)
    # 切碎喂入
    for i in range(0, len(data), 11):
        await p.feed(data[i:i + 11])
    await p.finish()
    names = [e[2] for e in h.events if e[0] == "invoke_begin"]
    assert names == [b"s7_0", b"s7_1", b"s7_2"], names
    print("test_async_callback OK")


async def test_streaming_queue():
    p = StreamingXMLCallParser(max_queue=8)
    data = make_stream(3)

    async def producer():
        for i in range(0, len(data), 7):
            await p.feed(data[i:i + 7])
        await p.finish()

    got = []
    prod = asyncio.create_task(producer())
    async for ev in p.events():
        got.append(ev)
    await prod
    invokes = [e.name for e in got if e.kind == "invoke_begin"]
    assert invokes == [b"s3_0", b"s3_1", b"s3_2"], invokes
    print("test_streaming_queue OK")


async def test_session_isolation(session_count=2000):
    rng = random.Random(99)
    streams = [make_stream(i) for i in range(session_count)]
    # 每个会话独立解析器与收集器，交错调度喂入
    parsers = []
    handlers = []
    for _ in range(session_count):
        h = xmlcall.CollectingHandler()
        handlers.append(h)
        parsers.append(xmlcall.XMLCallParser(h))
    # 为每个会话维护随机步长的喂入游标
    cursors = [0] * session_count
    order = list(range(session_count))
    while any(c < len(s) for c, s in zip(cursors, streams)):
        rng.shuffle(order)
        for sid in order:
            if cursors[sid] >= len(streams[sid]):
                continue
            step = rng.randint(1, 16)
            end = min(cursors[sid] + step, len(streams[sid]))
            parsers[sid].feed(streams[sid][cursors[sid]:end])
            cursors[sid] = end
    for sid, p in enumerate(parsers):
        p.finish()
    # 逐会话校验：调用名、数量、参数值都只能含本会话的数据
    for sid, h in enumerate(handlers):
        s = streams[sid]
        sid_b = str(sid).encode()
        assert len(h.invokes) == 3, (sid, len(h.invokes))
        for k, inv in enumerate(h.invokes):
            assert inv.name == b"s" + sid_b + b"_" + str(k).encode(), (sid, inv.name)
            assert inv.complete
            int_param = inv.parameters[0]
            assert int_param.ok and int_param.value == k * 100 + sid, (sid, int_param.value)
            raw_param = inv.parameters[1]
            assert raw_param.raw == b"<div>" + sid_b + b"</param>x", (sid, raw_param.raw)
        text = b"".join(d for d, _ in h.text)
        assert text.startswith(b"pre-" + sid_b) and text.endswith(b"post-" + sid_b), sid
        assert not h.truncations, (sid, h.truncations)
    print(f"test_session_isolation OK: {session_count} sessions, no cross-talk")


async def _amain():
    await test_async_callback()
    await test_streaming_queue()
    await test_session_isolation()


if __name__ == "__main__":
    asyncio.run(_amain())
    print("all async/concurrency tests OK")
