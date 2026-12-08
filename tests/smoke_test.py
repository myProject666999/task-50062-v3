"""快速冒烟测试：基本调用、原始值、类型转换、并行 invoke。

为避免源码传输层对类标签文本的改写，所有结构标签用 LT + 片段拼接构造，
被测解析器收到的字节与真实标记完全一致。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xmlcall

LT = b"<"
GT = b">"
SL = b"/"


def tag(inner: bytes) -> bytes:
    return LT + inner + GT


FC_O = tag(b"function_calls")
FC_C = tag(SL + b"function_calls")
INV_O = tag(b'invoke name="t"')
INV_C = tag(SL + b"invoke")
PAR_O = tag(b'parameter name="a" type="int"')
PAR_C = tag(SL + b"parameter")


def main() -> int:
    data = (b"hello body " + FC_O + INV_O + PAR_O + b"42" + PAR_C
            + INV_C + INV_O.replace(b'"t"', b"'u'")
            + tag(b'parameter name="raw"') + b"<div>x</param> weird"
            + PAR_C + tag(SL + b"invoke") + FC_C + b" tail")
    h = xmlcall.parse(data)
    failures = []

    # 正文
    text = b"".join(d for d, _ in h.text)
    assert b"hello body " in text and b" tail" in text, text

    assert len(h.invokes) == 2, h.invokes
    inv0 = h.invokes[0]
    assert inv0.name == b"t" and inv0.complete
    p0 = inv0.parameters[0]
    assert p0.name == b"a" and p0.ok is True and p0.value == 42, p0
    assert isinstance(p0.value, int)

    inv1 = h.invokes[1]
    assert inv1.name == b"u", inv1.name  # 单引号属性
    p1 = inv1.parameters[0]
    # 未声明类型：原样 bytes，值里的 <div> 和残缺 </param 完整保留
    assert p1.type_decl is None
    assert p1.raw == b"<div>x</param> weird", p1.raw
    assert p1.value == b"<div>x</param> weird"

    # 截断场景
    cut = FC_O + INV_O + tag(b'parameter name="x" type="int"') + b"12"
    h2 = xmlcall.parse(cut)
    assert len(h2.truncations) == 3, h2.truncations
    kinds = [t.structure for t in h2.truncations]
    assert kinds == ["parameter", "invoke", "function_calls"], kinds
    # 未完成 parameter 的已到值仍然保留并尝试转换
    px = h2.invokes[0].parameters[0]
    assert px.raw == b"12" and px.value == 12 and px.ok, px
    print("smoke OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
