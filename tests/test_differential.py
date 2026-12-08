"""切分无关性对拍：随机切法 / 逐字节切分 vs 整段一次性解析。

所有标记用拼接构造（见 harness / build 辅助），被测字节与真实 XML 风格标记一致。
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from harness import (
    RecordingHandler,
    assert_events_equal,
    random_splits,
    run_chunked,
    run_reference,
)
import xmlcall

LT = b"<"
GT = b">"
SL = b"/"


def t(inner: bytes) -> bytes:
    return LT + inner + GT


FC_O = t(b"function_calls")
FC_C = t(SL + b"function_calls")
INV_C = t(SL + b"invoke")
PAR_C = t(SL + b"parameter")


def invoke_open(name: bytes, quote: bytes = b'"', extra: bytes = b"") -> bytes:
    return t(b"invoke " + extra + b" name=" + quote + name + quote)


def param_open(name: bytes, type_decl: bytes | None = None,
               quote: bytes = b'"', extra: bytes = b"",
               self_closing: bool = False) -> bytes:
    parts = [b"parameter ", extra, b"name=" + quote + name + quote]
    parts = [p for p in parts if p]
    if type_decl is not None:
        parts.append(b"type=" + quote + type_decl + quote)
    inner = b" ".join(p for p in parts if p.strip())
    if self_closing:
        inner = inner + b" /"
    return t(inner)


def build_cases():
    """构造一批有代表性的字节流。"""
    cases = []

    # 1. 纯正文，无任何标记
    cases.append(b"just plain text, no tags at all <<< >>>")

    # 2. 单个完整 invoke，多类型参数
    body = FC_O + invoke_open(b"tool")
    body += param_open(b"s", b"string") + "中文值 hello".encode() + PAR_C
    body += param_open(b"i", b"int") + b"  -17 " + PAR_C
    body += param_open(b"f", b"float") + b"3.5e2" + PAR_C
    body += param_open(b"b1", b"bool") + b"true" + PAR_C
    body += param_open(b"b2", b"bool") + b"false" + PAR_C
    body += param_open(b"j", b"json") + b'{"k": [1, 2, true]}' + PAR_C
    body += param_open(b"raw") + b"untyped <div> & raw" + PAR_C
    body += INV_C + FC_C
    cases.append(body)

    # 3. 并行多 invoke，参数各归各
    body = b"pre " + FC_O
    for k in range(4):
        body += invoke_open(("tool%d" % k).encode())
        body += param_open(b"p") + ("v%d" % k).encode() + PAR_C
        body += INV_C
    body += FC_C + b" post"
    cases.append(body)

    # 4. 值中大量 < 开头但并非结束标签
    tricky = b"<div>" * 50 + b"</param" + b"<" * 30 + b"<parameterx>" * 10
    body = FC_O + invoke_open(b"x") + param_open(b"z") + tricky + PAR_C + INV_C + FC_C
    cases.append(body)

    # 5. 单引号、属性乱序、多余空白、多余属性
    body = FC_O
    body += t(b"invoke\t name='spaced'  ")
    body += t(b"""parameter  type='int'  name='n'  id='9' """) + b"7" + PAR_C
    body += t(b'parameter name = "q" type ="string"') + b"w" + PAR_C
    body += INV_C + FC_C
    cases.append(body)

    # 6. 属性值里含 >
    body = FC_O + t(b"invoke name='a>b'") + param_open(b"p") + b"x" + PAR_C + INV_C + FC_C
    cases.append(body)

    # 7. 自闭合 parameter（空值）
    body = FC_O + invoke_open(b"sc") + param_open(b"e", self_closing=True) + INV_C + FC_C
    cases.append(body)

    # 8. 各种截断：在结构中间结束
    full = FC_O + invoke_open(b"cut") + param_open(b"p", b"int") + b"123" + PAR_C + INV_C + FC_C
    for cut in range(0, len(full) + 1, 7):
        cases.append(full[:cut])
    # 额外的关键截断点
    for anchor in (FC_O, invoke_open(b"cut"), param_open(b"p", b"int"),
                   PAR_C, INV_C, FC_C):
        idx = full.find(anchor)
        for delta in range(0, len(anchor)):
            cases.append(full[:idx + delta])

    # 9. 非法/形似标签混在正文
    cases.append(b"a <DIV> b <invok name='x'> c <?xml v?> d <!doctype html> e")
    cases.append(b"<invoke>no name</invoke>")  # invoke 缺 name -> 正文
    cases.append(FC_O + b"<invoke name=x>unquoted</invoke>" + FC_C)  # 无引号 -> 正文

    # 10. 结束标签带空白 / 名字后多余字符
    body = FC_O + invoke_open(b"w") + param_open(b"p") + b"v" + t(SL + b"parameter  ") + INV_C + FC_C
    cases.append(body)
    cases.append(FC_O + invoke_open(b"w") + param_open(b"p") + b"v" +
                 t(SL + b"parameterx") + PAR_C + INV_C + FC_C)

    # 11. 多字节 UTF-8 被任意切开（正文与值都有）
    mb = "前缀 🚀 后缀 ".encode() * 3
    body = mb + FC_O + invoke_open(b"u") + param_open(b"p") + mb + PAR_C + INV_C + FC_C + mb
    cases.append(body)

    # 12. 标签紧贴、无空白
    cases.append(FC_O + invoke_open(b"t") + param_open(b"a") + b"1" + PAR_C +
                 param_open(b"b") + b"2" + PAR_C + INV_C + FC_C)

    # 13. 空 function_calls、空 invoke
    cases.append(FC_O + FC_C)
    cases.append(FC_O + invoke_open(b"e") + INV_C + FC_C)

    # 14. 类型转换失败的各种值（调用保留）
    body = FC_O + invoke_open(b"bad")
    for nm, ty, val in [
        (b"i", b"int", b"12abc"),
        (b"f", b"float", b"n/a"),
        (b"b", b"bool", b"yes"),
        (b"j", b"json", b"{not json"),
        (b"s", b"string", b"\xff\xfe bad utf8"),
        (b"u", b"weird", b"x"),
    ]:
        body += param_open(nm, ty) + val + PAR_C
    body += INV_C + FC_C
    cases.append(body)

    return cases


def main() -> int:
    cases = build_cases()
    rng = random.Random(20261209)
    total = 0
    for ci, data in enumerate(cases):
        ref = run_reference(data)
        # 逐字节
        got = run_chunked(data, [1] * len(data))
        assert_events_equal(ref, got, f"case{ci} byte-split len={len(data)}")
        # 两块的所有切法
        for cut in range(1, len(data)):
            got = run_chunked(data, [cut, len(data)])
            assert_events_equal(ref, got, f"case{ci} cut@{cut}")
        # 随机小块
        for _ in range(40):
            sizes = random_splits(len(data), rng, rng.choice([1, 2, 3, 5, 8, 13]))
            got = run_chunked(data, sizes)
            assert_events_equal(ref, got, f"case{ci} random {sizes[:8]}")
        total += 1
    print(f"differential OK: {total} cases, all splits match one-shot parse")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
