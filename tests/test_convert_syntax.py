"""类型转换与语法边界测试。

覆盖：五类合法转换、各类转换失败只标记单参数且调用保留、属性引号/顺序/
空白/重复/自闭合、不识别标签按正文、结束标签严格匹配等。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xmlcall

LT = b"<"
GT = b">"
SL = b"/"


def t(inner):
    return LT + inner + GT


FC = t(b"function_calls")
EFC = t(SL + b"function_calls")
EINV = t(SL + b"invoke")
EPAR = t(SL + b"parameter")


def parse_one(body):
    return xmlcall.parse(FC + body + EFC)


def test_successful_conversions():
    body = t(b'invoke name="t"')
    body += t(b'parameter name="s" type="string"') + "héllo".encode() + EPAR
    body += t(b'parameter name="i" type="int"') + b" -42 " + EPAR
    body += t(b'parameter name="f" type="float"') + b"-0.5" + EPAR
    body += t(b'parameter name="bt" type="bool"') + b"true" + EPAR
    body += t(b'parameter name="bf" type="bool"') + b"false" + EPAR
    body += t(b'parameter name="j" type="json"') + b'[1, "x", null]' + EPAR
    body += t(b'parameter name="raw"') + b"\x00\x01 bytes" + EPAR
    body += EINV
    h = parse_one(body)
    p = {x.name: x for x in h.invokes[0].parameters}
    assert p[b"s"].value == "héllo" and isinstance(p[b"s"].value, str)
    assert p[b"i"].value == -42 and isinstance(p[b"i"].value, int)
    assert p[b"f"].value == -0.5 and isinstance(p[b"f"].value, float)
    assert p[b"bt"].value is True and p[b"bf"].value is False
    assert p[b"j"].value == [1, "x", None]
    assert p[b"raw"].type_decl is None and p[b"raw"].value == b"\x00\x01 bytes"
    assert all(x.ok for x in h.invokes[0].parameters)
    print("test_successful_conversions OK")


def test_failed_conversions_keep_invoke():
    cases = [
        (b"i", b"int", b"12x"),
        (b"f", b"float", b"1.2.3"),
        (b"b", b"bool", b"TRUE"),       # 只认小写
        (b"j", b"json", b"{bad"),
        (b"s", b"string", b"\xff\xff"),
        (b"u", b"unknown", b"x"),
    ]
    body = t(b'invoke name="bad"')
    for nm, ty, val in cases:
        body += t(b'parameter name="' + nm + b'" type="' + ty + b'"') + val + EPAR
    # 同 invoke 里放一个合法参数，证明它不受影响
    body += t(b'parameter name="good" type="int"') + b"7" + EPAR + EINV
    h = parse_one(body)
    inv = h.invokes[0]
    assert inv.complete is True, "invoke 必须保留"
    by_name = {x.name: x for x in inv.parameters}
    for nm, ty, val in cases:
        param = by_name[nm]
        assert param.ok is False, nm
        assert param.error and isinstance(param.error, str), nm
        assert param.raw == val, nm
    assert by_name[b"good"].ok and by_name[b"good"].value == 7
    print("test_failed_conversions_keep_invoke OK")


def test_attribute_quote_order_ws_dup():
    # 单引号、属性乱序、多余空白、重复属性取第一个、多余属性忽略
    body = t(b"invoke  name='tool'  ")
    body += t(b"parameter\t type='int'  name='n' id='z' ") + b"5" + EPAR
    body += t(b'parameter name="first" name="second"') + b"v" + EPAR
    body += EINV
    h = parse_one(body)
    inv = h.invokes[0]
    assert inv.name == b"tool"
    n_param = inv.parameters[0]
    assert n_param.name == b"n" and n_param.type_decl == b"int" and n_param.value == 5
    assert inv.parameters[1].name == b"first"  # 重复属性取第一个
    print("test_attribute_quote_order_ws_dup OK")


def test_unrecognized_tags_are_text():
    data = (b"a <DIV> b <invok name='x'> c <?xml v?> d <!doctype> e "
            b"<invoke name=unquoted> f")
    h = xmlcall.parse(data)
    assert not h.invokes, "无引号属性的 invoke 不应被识别"
    text = b"".join(d for d, _ in h.text)
    assert text == data, text
    print("test_unrecognized_tags_are_text OK")


def test_close_tag_strictness():
    # 名字后紧跟字符 -> 不是结束标签，继续作为值，直到真正的结束标签
    body = (t(b'invoke name="t"') + t(b'parameter name="p"') +
            b"v " + t(SL + b"parameterx") + b" tail" + EPAR + EINV)
    h = parse_one(body)
    raw = h.invokes[0].parameters[0].raw
    assert t(SL + b"parameterx") in raw and raw.endswith(b" tail"), raw
    # 结束标签允许 '>' 前空白
    body2 = (t(b'invoke name="t"') + t(b'parameter name="p"') +
             b"v" + t(SL + b"parameter   ") + EINV)
    h2 = parse_one(body2)
    assert h2.invokes[0].parameters[0].raw == b"v"
    print("test_close_tag_strictness OK")


def test_self_closing_parameter():
    body = t(b'invoke name="t"') + t(b'parameter name="e" /') + EINV
    h = parse_one(body)
    p = h.invokes[0].parameters[0]
    assert p.name == b"e" and p.raw == b"" and p.value == b"" and p.ok
    print("test_self_closing_parameter OK")


def test_value_first_close_wins():
    # 值里出现看似结束标签但名字不符的内容，只有第一个真正的结束标签终止值
    inner = b"</param >" + b"</parameter " + b"<div>"
    body = (t(b'invoke name="t"') + t(b'parameter name="p"') +
            inner + EPAR + t(b'parameter name="q"') + b"q" + EPAR + EINV)
    h = parse_one(body)
    params = h.invokes[0].parameters
    assert params[0].raw == inner, params[0].raw
    assert params[1].raw == b"q"
    print("test_value_first_close_wins OK")


def test_gt_inside_quoted_attribute():
    # 属性值里的 '>' 不能提前结束标签（引号感知的标签闭合定位）
    body = (t(b"invoke name='a>b'") +
            t(b"parameter name='x>y' type='int'") + b"9" + EPAR + EINV)
    h = parse_one(body)
    inv = h.invokes[0]
    assert inv.name == b"a>b", inv.name
    p = inv.parameters[0]
    assert p.name == b"x>y" and p.type_decl == b"int" and p.value == 9
    print("test_gt_inside_quoted_attribute OK")


if __name__ == "__main__":
    test_successful_conversions()
    test_failed_conversions_keep_invoke()
    test_attribute_quote_order_ws_dup()
    test_unrecognized_tags_are_text()
    test_close_tag_strictness()
    test_self_closing_parameter()
    test_value_first_close_wins()
    test_gt_inside_quoted_attribute()
    print("all conversion/syntax tests OK")
