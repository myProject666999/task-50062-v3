"""端到端：collector 组装、大值自动落盘、转换失败隔离、完成回调。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xmlcall
from xmlcall import XMLCallParser, CollectingHandler
from xmlcall.spool import SpooledValue

LT = b"<"
GT = b">"
SL = b"/"


def t(i):
    return LT + i + GT


def test_spool_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        v = SpooledValue(threshold=1024, tmp_dir=d)
        payload = b"z" * (5 * 1024)
        for i in range(0, len(payload), 500):
            v.write(payload[i:i + 500])
        assert v.size == len(payload)
        assert v.spooled_path is not None and os.path.exists(v.spooled_path)
        assert v.getvalue() == payload
        path = v.spooled_path
        v.close()
        assert not os.path.exists(path)  # 关闭即清理临时文件
    print("test_spool_roundtrip OK")


def test_collector_large_value_spills():
    # 5MB 参数值，threshold 1MB，应落盘但结果正确，且不爆内存
    with tempfile.TemporaryDirectory() as d:
        h = CollectingHandler(spool_threshold=1024 * 1024, tmp_dir=d)
        p = XMLCallParser(h)
        big = b"A" * (5 * 1024 * 1024)
        stream = (t(b"function_calls") + t(b'invoke name="up"') +
                  t(b'parameter name="file"') + big + t(SL + b"parameter") +
                  t(SL + b"invoke") + t(SL + b"function_calls"))
        # 4KB 分块喂
        for i in range(0, len(stream), 4096):
            p.feed(stream[i:i + 4096])
        p.finish()
        inv = h.invokes[0]
        assert inv.complete and inv.name == b"up"
        prm = inv.parameters[0]
        assert prm.raw == big and len(prm.raw) == len(big)
        # 落盘路径曾被记录，且临时文件在参数收口后已清理
        if prm.spooled_path is not None:
            assert not os.path.exists(prm.spooled_path)
        assert os.listdir(d) == []  # 临时目录无残留
    print("test_collector_large_value_spills OK")


def test_complete_callback_and_failure_isolation():
    done = []
    h = CollectingHandler(on_invoke_complete=lambda inv: done.append(inv.name))
    p = XMLCallParser(h)
    stream = (t(b"function_calls") +
              t(b'invoke name="a"') +
              t(b'parameter name="ok" type="int"') + b"3" + t(SL + b"parameter") +
              t(b'parameter name="bad" type="int"') + b"x" + t(SL + b"parameter") +
              t(SL + b"invoke") +
              t(b'invoke name="b"') + t(SL + b"invoke") +
              t(SL + b"function_calls"))
    p.feed(stream)
    p.finish()
    assert done == [b"a", b"b"], done  # 每个完整 invoke 立即回调
    a = h.invokes[0]
    ok, bad = a.parameters
    assert ok.ok and ok.value == 3
    assert not bad.ok and bad.error and bad.raw == b"x"
    assert a.complete  # 转换失败不丢弃调用
    assert h.invokes[1].name == b"b" and h.invokes[1].parameters == []
    print("test_complete_callback_and_failure_isolation OK")


def test_parse_convenience():
    data = (b"hi " + t(b"function_calls") + t(b'invoke name="t"') +
            t(b'parameter name="j" type="json"') + b'{"k":1}' + t(SL + b"parameter") +
            t(SL + b"invoke") + t(SL + b"function_calls"))
    h = xmlcall.parse(data)
    assert h.invokes[0].parameters[0].value == {"k": 1}
    assert b"".join(d for d, _ in h.text) == b"hi "
    print("test_parse_convenience OK")


if __name__ == "__main__":
    test_spool_roundtrip()
    test_collector_large_value_spills()
    test_complete_callback_and_failure_isolation()
    test_parse_convenience()
    print("all end-to-end tests OK")
