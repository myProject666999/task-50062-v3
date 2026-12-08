"""测试公共工具：事件录制 handler、随机切分喂入、参考一次性解析。

对拍原理：同一段字节流，分别
  A) 一次性 feed 给一个解析器；
  B) 按随机（或穷举）边界切成多块，逐块 feed 给另一个解析器；
两者产出的事件序列（kind/pos/数据/名称/类型）必须逐项完全相等。
"""
from __future__ import annotations

import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xmlcall
from xmlcall.events import BaseHandler


class RecordingHandler(BaseHandler):
    """把事件录制成可比较的轻量元组列表。"""

    def __init__(self):
        self.events: list[tuple] = []

    def on_text(self, data, pos):
        self.events.append(("text", pos, bytes(data)))

    def on_calls_begin(self, pos):
        self.events.append(("calls_begin", pos))

    def on_calls_end(self, pos):
        self.events.append(("calls_end", pos))

    def on_invoke_begin(self, name, pos):
        self.events.append(("invoke_begin", pos, bytes(name)))

    def on_invoke_end(self, pos):
        self.events.append(("invoke_end", pos))

    def on_parameter_begin(self, name, type_decl, pos):
        self.events.append(("parameter_begin", pos, bytes(name),
                            None if type_decl is None else bytes(type_decl)))

    def on_value(self, data, pos):
        self.events.append(("value", pos, bytes(data)))
    def on_parameter_end(self, type_decl, pos):
        self.events.append(("parameter_end", pos,
                            None if type_decl is None else bytes(type_decl)))

    def on_truncated(self, structure, detail, pos, name):
        self.events.append(("truncated", pos, structure,
                            None if name is None else bytes(name), detail))


def coalesce(events: list[tuple]) -> list[tuple]:
    """合并相邻的 text / value 分片。

    流式解析按 feed 边界交出正文/值分片是预期行为；切分无关性要求的是
    “拼起来的字节序列与结构事件完全一致”，因此对拍前合并同类分片，
    并校验分片位置连续、无重叠无空洞。
    """
    out: list[tuple] = []
    for ev in events:
        if ev[0] in ("text", "value") and out and out[-1][0] == ev[0]:
            prev = out[-1]
            _, ppos, pdata = prev
            _, cpos, cdata = ev
            if cpos != ppos + len(pdata):
                raise AssertionError(
                    f"{ev[0]} 分片位置不连续: {ppos}+{len(pdata)} != {cpos}")
            out[-1] = (prev[0], ppos, pdata + cdata)
        else:
            out.append(ev)
    return out


def run_reference(data: bytes) -> list[tuple]:
    """整段一次性解析（参考基准），返回合并后的事件。"""
    h = RecordingHandler()
    p = xmlcall.XMLCallParser(h)
    p.feed(data)
    p.finish()
    return coalesce(h.events)


def run_chunked(data: bytes, sizes, finish: bool = True) -> list[tuple]:
    """按给定块大小序列切分喂入。"""
    h = RecordingHandler()
    p = xmlcall.XMLCallParser(h)
    i = 0
    si = 0
    n = len(data)
    while i < n:
        if si >= len(sizes):
            s = n - i
        else:
            s = sizes[si]
            si += 1
        s = max(1, min(s, n - i))
        p.feed(data[i:i + s])
        i += s
    if finish:
        p.finish()
    return coalesce(h.events)


def random_splits(n: int, rng: random.Random, max_chunk: int = 8):
    """生成覆盖 n 字节的随机块大小序列。"""
    sizes = []
    total = 0
    while total < n:
        s = rng.randint(1, max_chunk)
        sizes.append(s)
        total += s
    return sizes


def assert_events_equal(a: list[tuple], b: list[tuple], ctx: str) -> None:
    if a != b:
        # 找出第一个分歧点，便于定位
        for k, (x, y) in enumerate(zip(a, b)):
            if x != y:
                raise AssertionError(
                    f"{ctx}: 事件在第 {k} 条分歧\n  参考: {x!r}\n  切分: {y!r}"
                )
        raise AssertionError(
            f"{ctx}: 事件数量不同 参考={len(a)} 切分={len(b)}")
