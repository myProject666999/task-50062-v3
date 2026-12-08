# XML 风格工具调用流式解析器

平台接入的开源模型不写 JSON 工具调用，而是输出 XML 风格标记。本包用 Python
标准库实现一个**按字节、增量、切分无关**的解析层，把混在正文里的工具调用
可靠地拆成结构化事件，并满足严格的内存与吞吐约束。

## 标记形态

```
<function_calls>
  <invoke name="工具名">
    <parameter name="参数名" type="string|int|float|bool|json">原样值</parameter>
    <parameter name="raw">原样字节，含 <div> 等</parameter>
  </invoke>
</function_calls>
```

参数值是**原样字节，不做任何转义**：到第一个完整的 parameter 结束标签为止，
其间的 `<div>`、残缺的 `</param`、脚本、网页代码都逐字属于值本身。

## 目录结构

```
xmlcall/
  events.py    事件类型与 handler 协议（BaseHandler 提供空实现）
  syntax.py    标签内部语法：单/双引号属性、乱序、空白、自闭合、严格结束标签
  parser.py    核心增量字节状态机（GROUND/CALLS/INVOKE/VALUE），零拷贝热路径
  convert.py   五类声明类型的转换，失败只标记单参数
  spool.py     大值有界缓冲，超阈值自动溢出临时文件
  collector.py 高层组装：Invoke/Parameter，收齐后转换，支持完成回调
  async_api.py asyncio 适配：协程回调版与事件队列版（背压、会话隔离）
tests/         对拍、流式语义、语法转换、asyncio/并发、性能内存基准
docs/DESIGN.md 精确语法语义、状态机、未覆盖写法清单
```

## 快速使用

同步、逐块喂入：

```python
from xmlcall import XMLCallParser, CollectingHandler

h = CollectingHandler()
p = XMLCallParser(h)
for chunk in socket_iter:          # 任意大小、任意边界
    p.feed(chunk)
p.finish()                         # 报告未闭合结构
for inv in h.invokes:
    for prm in inv.parameters:
        print(prm.name, prm.ok, prm.value, prm.error)
```

一次性解析便捷函数：`xmlcall.parse(data)`。

asyncio 事件流（带背压队列）：

```python
from xmlcall import StreamingXMLCallParser
p = StreamingXMLCallParser()
# 生产者 await p.feed(chunk)；消费者 async for ev in p.events()
# 无界事件队列不丢事件，feed 后主动让出事件循环形成协作式背压
```

## 关键保证

1. **切分无关**：在任意字节边界切分（多字节 UTF-8 字符中间、标签/属性/结束
   标签中间），事件序列与整段一次性解析完全一致。由 `test_differential.py`
   穷举两块切点 + 逐字节 + 大量随机切法对拍保证。
2. **即时交出**：正文在收齐的当次 feed 即交出，不会因“后面可能是标记”整块
   压住；参数值收到一段就通过 `on_value` 交出一段，不等 invoke 结束。
3. **值不被截断**：VALUE 状态只认第一个完整的 parameter 结束标签，值中任何
   其它 `<` 内容（`<div>`、残缺 `</param`、`</parameterx>` 等）逐字保留。
4. **线性、无回退**：每个字节只被线性扫描一次；跨块的半成品标签存在有界
   待定前缀（上限 1 MiB），不会重新扫描已处理字节，无 O(n²)。
5. **内存有界**：解析器不累积参数值，扫描到即交出。tracemalloc 实测解析器
   自身峰值增量约 0.06 MB（100MB 参数值、handler 不存值场景）。
6. **转换失败隔离**：声明类型的值收齐后转换，失败只把该参数标 `ok=False`
   并填 `error`，invoke 与其它参数完整保留。
7. **截断可定位**：`finish()` 对未闭合的 parameter/invoke/function_calls 各发
   一条带绝对字节偏移的 `truncated` 事件；已完整的调用照常交出。
8. **会话隔离**：每会话一个解析器实例，无共享可变状态；2000 会话交错 feed
   互不串扰，长跑累计 20GB 后 RSS 不增长。

## 运行测试与基准

```bash
python3 -I tests/smoke_test.py            # 冒烟
python3 -I tests/test_differential.py     # 切分无关对拍（核心验收）
python3 -I tests/test_streaming.py        # 即时性、位置、超长待定、截断
python3 -I tests/test_convert_syntax.py   # 类型转换与语法边界
python3 -I tests/test_async.py            # asyncio 与 2000 会话隔离
python3 -I tests/bench.py                 # 完整性能/内存基准（含 20GB 长跑）
python3 -I tests/bench.py --quick         # 快速版（2GB 长跑）
```

对拍记录与基准输出保存在 `tests/results/`。
