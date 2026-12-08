"""流式语义测试：

1. 正文字符当次 feed 即交出，不会因为“后面可能是标记”整块压住；
2. 参数值收到一段就交出一段，不等 invoke 结束；
3. 绝对位置在多块喂入下始终正确、连续；
4. MAX_PENDING 超长待定前缀降级为普通字节后仍能恢复扫描。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import RecordingHandler
import xmlcall
from xmlcall.parser import XMLCallParser, MAX_PENDING

LT = b"<"
GT = b">"
SL = b"/"


def t(inner):
    return LT + inner + GT


def test_text_emitted_immediately():
    h = RecordingHandler()
    p = XMLCallParser(h)
    # 一块纯正文（不含 '<'）必须在本次 feed 内同步交出
    p.feed(b"hello world")
    assert len(h.events) == 1 and h.events[0] == ("text", 0, b"hello world"), h.events
    # 一个疑似标签开头 '<' 可以等下一块，但前面的正文仍要交出
    h2 = RecordingHandler()
    p2 = XMLCallParser(h2)
    p2.feed(b"abc<")
    kinds = [(e[0], e[2]) for e in h2.events]
    assert ("text", b"abc") in kinds, h2.events
    p2.feed(b"x>d")  # '<x>' 不是结构标签，整段按正文
    p2.finish()
    joined = b"".join(e[2] for e in h2.events if e[0] == "text")
    assert joined == b"abc<x>d", joined
    print("test_text_emitted_immediately OK")


def test_value_streamed_before_invoke_end():
    h = RecordingHandler()
    p = XMLCallParser(h)
    fc = t(b"function_calls")
    inv = t(b'invoke name="t"')
    par = t(b'parameter name="p"')
    p.feed(fc + inv + par)
    h.events.clear()
    p.feed(b"chunk1")  # 值的第一段
    value_events = [e for e in h.events if e[0] == "value"]
    assert value_events and value_events[0][2] == b"chunk1", h.events
    # 此时 invoke 尚未结束，但值已经交出
    assert not any(e[0] == "invoke_end" for e in h.events)
    p.feed(b"chunk2")
    p.feed(t(SL + b"parameter"))
    p.feed(t(SL + b"invoke") + t(SL + b"function_calls"))
    p.finish()
    vals = b"".join(e[2] for e in h.events if e[0] == "value")
    assert vals == b"chunk1chunk2", vals
    print("test_value_streamed_before_invoke_end OK")


def test_absolute_positions_continuous():
    # 逐字节喂入，所有 value/text 分片拼起来位置必须无缝覆盖
    data = (b"ab " + t(b"function_calls") + t(b'invoke name="t"') +
            t(b'parameter name="p"') + b"xyz" + t(SL + b"parameter") +
            t(SL + b"invoke") + t(SL + b"function_calls") + b" cd")
    h = RecordingHandler()
    p = XMLCallParser(h)
    for ch in data:
        p.feed(bytes([ch]))
    p.finish()
    # 校验每段 text/value 的 pos 与长度衔接
    for ev in h.events:
        if ev[0] in ("text", "value"):
            _, pos, payload = ev
            assert data[pos:pos + len(payload)] == payload, (ev, data[pos:pos+len(payload)])
    print("test_absolute_positions_continuous OK")


def test_oversized_pending_recovers():
    h = RecordingHandler()
    p = XMLCallParser(h)
    # 一个超长且永不闭合的 '<' 段，超过 MAX_PENDING
    big = b"<" + b"a" * (MAX_PENDING + 100)
    p.feed(big)
    # 应已作为正文交出，解析器没有把整段无限缓存在待定缓冲
    assert len(p._buf) == 0, p._buf
    text = b"".join(e[2] for e in h.events if e[0] == "text")
    assert text == big, (len(text), len(big))
    # 降级后仍能识别后续合法标记
    h2 = RecordingHandler()
    p2 = XMLCallParser(h2)
    p2.feed(b"<" + b"a" * (MAX_PENDING + 10))
    p2.feed(b"> tail " + t(b"function_calls") +
            t(b'invoke name="ok"') + t(SL + b"invoke") +
            t(SL + b"function_calls"))
    p2.finish()
    names = [e[2] for e in h2.events if e[0] == "invoke_begin"]
    assert names == [b"ok"], names
    print("test_oversized_pending_recovers OK")


def test_truncation_reports_positions():
    data = (t(b"function_calls") + t(b'invoke name="t"') +
            t(b'parameter name="p"') + b"abc")
    h = RecordingHandler()
    p = XMLCallParser(h)
    p.feed(data)
    p.finish()
    trunc = [e for e in h.events if e[0] == "truncated"]
    assert [e[2] for e in trunc] == ["parameter", "invoke", "function_calls"], trunc
    # 每个截断事件都带绝对位置
    assert all(isinstance(e[1], int) and e[1] >= 0 for e in trunc)
    # 值已完整交出
    assert b"".join(e[2] for e in h.events if e[0] == "value") == b"abc"
    print("test_truncation_reports_positions OK")


if __name__ == "__main__":
    test_text_emitted_immediately()
    test_value_streamed_before_invoke_end()
    test_absolute_positions_continuous()
    test_oversized_pending_recovers()
    test_truncation_reports_positions()
    print("all streaming tests OK")
