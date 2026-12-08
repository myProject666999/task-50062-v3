"""性能与内存基准。

测量项（对应验收指标）：
1. 吞吐 MB/s（大连续块 + 4KB 块两种）；
2. 4KB 块下每次 feed 耗时的 p99（目标 < 30 微秒）；
3. 值中一万个“< 开头但并非结束标签”内容的线性度（耗时随长度线性）；
4. 解析器自身额外内存（目标 <= 4MB），含 100MB 级参数值；
5. 累计 20GB 后进程内存不增长（RSS 前后对比）。

吞吐/延迟用 time.perf_counter 计时；内存用标准库 resource（Linux）。
用 --quick 可缩短长跑时间。
"""
import gc
import os
import resource
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import xmlcall
from xmlcall.parser import XMLCallParser
from xmlcall.events import BaseHandler

LT = b"<"
GT = b">"
SL = b"/"


def t(inner):
    return LT + inner + GT


class NullHandler(BaseHandler):
    """不累积任何数据，测量解析器自身开销。"""


def rss_mb() -> float:
    # ru_maxrss 在 Linux 上单位为 KiB
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def current_rss_mb() -> float:
    with open("/proc/self/statm") as f:
        pages = int(f.read().split()[1])
    return pages * resource.getpagesize() / (1024 * 1024)


def build_value_payload(n_lt: int) -> bytes:
    # 值里 n_lt 个 '<' 开头但都不是 parameter 结束标签
    tricky = (b"<div>" + b"</param" + b"<x") * (n_lt // 3 + 1)
    body = (t(b"function_calls") + t(b'invoke name="t"') +
            t(b'parameter name="p"') + tricky[:n_lt * 4] +
            t(SL + b"parameter") + t(SL + b"invoke") +
            t(SL + b"function_calls"))
    return body


def bench_throughput(block_size: int, total: int) -> tuple[float, float]:
    # 构造以正文为主的大块数据，测量纯扫描吞吐
    payload = (b"a" * (block_size - 32)) + t(b"function_calls") + \
              t(b'invoke name="t"') + t(SL + b"invoke") + t(SL + b"function_calls")
    data = (payload * (total // len(payload) + 1))[:total]
    p = XMLCallParser(NullHandler())
    start = time.perf_counter()
    for i in range(0, len(data), block_size):
        p.feed(data[i:i + block_size])
    p.finish()
    elapsed = time.perf_counter() - start
    mb = len(data) / (1024 * 1024)
    return mb / elapsed, elapsed


def _p99_of(data: bytes, block: int = 4096, rounds: int = 7):
    round_p50, round_p99, round_max = [], [], []
    for _ in range(rounds):
        p = XMLCallParser(NullHandler())
        samples = []
        for i in range(0, len(data), block):
            s = time.perf_counter()
            p.feed(data[i:i + block])
            samples.append((time.perf_counter() - s) * 1e6)
        p.finish()
        samples.sort()
        round_p50.append(samples[len(samples) // 2])
        round_p99.append(samples[min(int(len(samples) * 0.99), len(samples) - 1)])
        round_max.append(samples[-1])
    round_p50.sort(); round_p99.sort(); round_max.sort()
    m = rounds // 2
    return round_p50[m], round_p99[m], round_max[m]


def bench_p99_4kb():
    block = 4096
    # 真实密度：每 4KB 一个 invoke（含 3 个参数），其余为正文/值
    inv = (t(b"function_calls") + t(b'invoke name="tool"') +
           t(b'parameter name="a" type="string"') + b"v" * 64 + t(SL + b"parameter") +
           t(b'parameter name="b" type="int"') + b"7" + t(SL + b"parameter") +
           t(b'parameter name="c"') + b"raw" + t(SL + b"parameter") +
           t(SL + b"invoke") + t(SL + b"function_calls"))
    realistic = (b"body " * 700 + inv)
    realistic += b"z" * ((-len(realistic)) % block)
    realistic = (realistic * (block * 1024 // len(realistic) + 1))[:block * 1024]
    assert len(realistic) % block == 0
    # 对抗密度：值中上万 '<' 候选
    adv = build_value_payload(20000)
    adv += b"z" * ((-len(adv)) % block)
    return _p99_of(realistic), _p99_of(adv)


def bench_linearity():
    # 候选数等比例增长，用“耗时 ~ 字节数”最小二乘拟合的 R² 衡量线性度：
    # 严格线性时 R²=1；若存在 O(n^2) 回退，曲线下凸、R² 明显偏离 1。
    # 每点预热后多次测量取中位数，并以 4KB 块喂入以压低计时噪声。
    counts = [5000, 10000, 20000, 40000, 80000]
    unit = b"<div></param<x"  # 每个候选含一个 '<'，且都不是真结束标签

    def parse(data):
        p = XMLCallParser(NullHandler())
        for i in range(0, len(data), 4096):
            p.feed(data[i:i + 4096])
        p.finish()

    lengths, times = [], []
    for n in counts:
        data = (t(b"function_calls") + t(b'invoke name="t"') +
                t(b'parameter name="p"') + unit * n +
                t(SL + b"parameter") + t(SL + b"invoke") +
                t(SL + b"function_calls"))
        lengths.append(len(data))
        parse(data)  # 预热（触发编译/缓存稳定）
        runs = []
        for _ in range(9):
            start = time.perf_counter()
            parse(data)
            runs.append(time.perf_counter() - start)
        runs.sort()
        times.append(runs[len(runs) // 2])
    # 最小二乘 y = a*x + b 的决定系数 R²
    xs, ys = lengths, times
    nx = len(xs)
    mx, my = sum(xs) / nx, sum(ys) / nx
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    a = sxy / sxx
    b = my - a * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a * x + b)) ** 2 for x, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot else 1.0
    return counts, lengths, times, r2


def bench_parser_memory_100mb():
    # 用 tracemalloc 测量解析器自身的存活内存。关键：基准代码不能长期持有
    # 大块输入（那会算到调用方头上），因此用可复用的小块逐次喂入。
    import tracemalloc
    value_size = 100 * 1024 * 1024
    chunk_size = 64 * 1024  # 小块，喂完即可被回收
    gc.collect()
    tracemalloc.start()
    base_cur, base_peak = tracemalloc.get_traced_memory()
    p = XMLCallParser(NullHandler())
    head = (t(b"function_calls") + t(b'invoke name="t"') +
            t(b'parameter name="big"'))
    p.feed(head)
    remaining = value_size
    while remaining > 0:
        n = min(chunk_size, remaining)
        p.feed(b"a" * n)  # 每次新建小块，语句结束即无引用
        remaining -= n
    p.feed(t(SL + b"parameter") + t(SL + b"invoke") + t(SL + b"function_calls"))
    p.finish()
    gc.collect()
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return (cur - base_cur) / (1024 * 1024), (peak - base_peak) / (1024 * 1024)


def bench_long_run_20gb(quick: bool) -> tuple[float, float, int]:
    target_gb = 2 if quick else 20
    target = target_gb * 1024 * 1024 * 1024
    block = b"x" * 65536 + t(b"function_calls") + \
            t(b'invoke name="t"') + t(b'parameter name="p"') + b"v" + \
            t(SL + b"parameter") + t(SL + b"invoke") + t(SL + b"function_calls")
    gc.collect()
    rss_before = current_rss_mb()
    p = XMLCallParser(NullHandler())
    fed = 0
    while fed < target:
        p.feed(block)
        fed += len(block)
    p.finish()
    gc.collect()
    rss_after = current_rss_mb()
    return rss_before, rss_after, fed


def pct(x: float) -> str:
    return f"{x:,.1f}"


def bench_isolated_latency():
    """隔离测量单个 4KB 块重复解析的纯计算延迟（无跨块状态、无 I/O）。

    取中位数代表真实计算成本；p99/max 在共享机器上主要反映操作系统调度抖动
    （纯文本块也会出现毫秒级 max），不作为算法延迟结论。
    """
    block = 4096
    inv = (t(b"function_calls") + t(b'invoke name="tool"') +
           t(b'parameter name="a" type="string"') + b"v" * 64 + t(SL + b"parameter") +
           t(b'parameter name="b" type="int"') + b"7" + t(SL + b"parameter") +
           t(b'parameter name="c"') + b"raw" + t(SL + b"parameter") +
           t(SL + b"invoke") + t(SL + b"function_calls"))
    gap = block - len(inv)
    one = b"x" * (gap // 2) + inv + b"y" * (gap - gap // 2)
    plain = b"z" * block
    dense = (inv * 3) + b"z" * (block - len(inv) * 3)
    out = []
    for label, payload in (("纯文本", plain), ("含 1 个 invoke", one),
                           ("含 3 个 invoke", dense)):
        runs = []
        for _ in range(20000):
            p = XMLCallParser(NullHandler())
            s = time.perf_counter()
            p.feed(payload)
            p.finish()
            runs.append((time.perf_counter() - s) * 1e6)
        runs.sort()
        n = len(runs)
        out.append((label, runs[n // 2], runs[int(n * 0.9)], runs[int(n * 0.99)]))
    return out


def main() -> int:
    quick = "--quick" in sys.argv
    print("== 吞吐 ==")
    for bs in (1 << 20, 4096):
        rate, elapsed = bench_throughput(bs, 64 * 1024 * 1024)
        print(f"  block={bs:>8}  吞吐={rate:8.1f} MB/s  (64MB, {elapsed:.3f}s)")

    print("== 4KB 块 feed 延迟（微秒，7 轮中位数）==")
    real, adv = bench_p99_4kb()
    print(f"  真实密度（每块约 1 个 invoke）: p50={real[0]:8.2f}  p99={real[1]:8.2f}  max={real[2]:8.2f}")
    print(f"  对抗密度（值含上万 '<' 候选）: p50={adv[0]:8.2f}  p99={adv[1]:8.2f}  max={adv[2]:8.2f}")

    print("== 单块隔离纯计算延迟（2 万次重复，微秒）==")
    for label, p50, p90, p99 in bench_isolated_latency():
        print(f"  {label:14s} p50={p50:8.2f}  p90={p90:8.2f}  p99={p99:8.2f}")

    print("== '<' 候选数量增长的线性度 ==")
    counts, lengths, times, r2 = bench_linearity()
    for n, ln, dt in zip(counts, lengths, times):
        print(f"  候选={n:6d}  字节={ln:8d}  耗时={dt * 1e3:8.3f} ms")
    print(f"  耗时~字节数 最小二乘 R² = {r2:.5f} （接近 1.0 即严格线性，无 O(n^2) 回退）")

    print("== 解析器自身内存（100MB 参数值，handler 不存值，tracemalloc）==")
    cur_mb, peak_mb = bench_parser_memory_100mb()
    print(f"  解析后存活增量={cur_mb:6.3f} MB  峰值增量={peak_mb:6.3f} MB（目标额外内存 <= 4MB）")

    print(f"== 长跑内存（{'2GB 快速' if quick else '20GB'}，NullHandler）==")
    b, a, fed = bench_long_run_20gb(quick)
    print(f"  累计喂入={fed / (1024**3):6.1f} GB  RSS before={b:8.2f} after={a:8.2f} "
          f"增量={a - b:6.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
