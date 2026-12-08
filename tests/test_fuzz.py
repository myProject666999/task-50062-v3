"""随机 fuzz 对拍：随机生成混合标记流，随机切分喂入，与一次性解析比对。

生成器会产出：随机正文（含形似标签的干扰字节）、随机数量的并行 invoke、
随机属性（单/双引号、乱序、多余空白、多余/重复属性）、随机类型与值
（值中随机插入 <div>、残缺 </param、嵌套尖括号等）、以及随机截断。
所有用例都同时做一次性解析与随机切分解析，事件序列必须一致。
"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import (
    assert_events_equal,
    random_splits,
    run_chunked,
    run_reference,
)

LT = b"<"
GT = b">"
SL = b"/"


def t(inner):
    return LT + inner + GT


PARAM_TYPES = [None, b"string", b"int", b"float", b"bool", b"json", b"bogus"]
QUOTES = [b'"', b"'"]
# 值里的干扰内容，都不应终止 parameter 值
VALUE_NOISE = [b"<div>", b"</param", b"<", b">", b"</parameterx>",
               b"<parameter name='fake'>", b"a < b && c > d", b"<<<>>>",
               "中文🚧".encode(), b"\\u003c not escaped"]
TEXT_NOISE = [b"<DIV>", b"<?xml v='1'?>", b"<!doctype>", b"<invok>",
              b"plain < text >", b"<<>>", "random body 文本".encode()]


def rand_param(rng):
    name = ("p%d" % rng.randrange(1000)).encode()
    ty = rng.choice(PARAM_TYPES)
    q = rng.choice(QUOTES)
    # 属性乱序：有时先 type 再 name
    attrs = []
    if ty is not None and rng.random() < 0.5:
        attrs.append(b"type=" + q + ty + q)
    attrs.append(b"name=" + q + name + q)
    if ty is not None and rng.random() >= 0.5:
        attrs.append(b"type=" + q + ty + q)
    if rng.random() < 0.2:
        attrs.append(b"id=" + q + b"x" + q)  # 多余属性
    if rng.random() < 0.2:
        # 属性值含 '>'，验证引号感知的标签闭合定位
        attrs.insert(0, b"note=" + q + b"a>b<c" + q)
    inner = (b" " * rng.randrange(1, 4)).join(
        [attrs[0]] + [b" " * rng.randrange(0, 3) + a for a in attrs[1:]])
    self_closing = rng.random() < 0.05
    open_tag = t(b" " * rng.randrange(0, 3) + inner + (b" /" if self_closing else b""))
    if self_closing:
        return open_tag  # 自闭合：空值参数，无结束标签
    # 值：若干噪声 + 随机字节
    nparts = rng.randrange(0, 4)
    chunks = []
    for _ in range(nparts):
        if rng.random() < 0.6:
            chunks.append(rng.choice(VALUE_NOISE))
        else:
            chunks.append(("v%d" % rng.randrange(100000)).encode())
    value = b"".join(chunks)
    close = t(SL + b"parameter" + b" " * rng.randrange(0, 3))
    return open_tag + value + close


def rand_invoke(rng):
    q = rng.choice(QUOTES)
    name = ("tool%d" % rng.randrange(100)).encode()
    head = t(b"invoke " + b" " * rng.randrange(0, 3) + b"name=" + q + name + q)
    nparams = rng.randrange(0, 4)
    body = b"".join(rand_param(rng) for _ in range(nparams))
    return head + body + t(SL + b"invoke")


def rand_stream(rng):
    out = b""
    if rng.random() < 0.7:
        out += rng.choice(TEXT_NOISE)
    if rng.random() < 0.85:  # 大多数用例含 function_calls
        out += t(b"function_calls")
        ninv = rng.randrange(0, 4)  # 含并行多 invoke
        for _ in range(ninv):
            out += rand_invoke(rng)
            if rng.random() < 0.3:
                out += rng.choice(TEXT_NOISE)
        out += t(SL + b"function_calls")
    if rng.random() < 0.5:
        out += rng.choice(TEXT_NOISE)
    # 随机截断：有时在任意位置切断（模拟回复被截断在调用中间）
    if rng.random() < 0.3:
        out = out[:rng.randrange(0, len(out) + 1)]
    return out


def main() -> int:
    rng = random.Random(0xC0FFEE)
    iterations = 3000
    for it in range(iterations):
        data = rand_stream(rng)
        ref = run_reference(data)
        # 三种切法：随机小块、逐字节、随机 1..16 步长
        for _ in range(3):
            sizes = random_splits(len(data), rng, rng.choice([1, 2, 4, 7, 16]))
            got = run_chunked(data, sizes)
            assert_events_equal(ref, got, f"fuzz#{it} sizes={sizes[:6]}")
        if len(data) > 1:
            got = run_chunked(data, [1] * len(data))
            assert_events_equal(ref, got, f"fuzz#{it} byte-split")
    print(f"fuzz differential OK: {iterations} random streams, all chunkings match")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
