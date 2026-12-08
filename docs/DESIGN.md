# XML 风格工具调用流式解析器 — 设计与语义说明

## 1. 被解析的标记语法

模型输出的正文与工具调用标记混在同一字节流中（解析器按字节工作，不假设整块是
合法 UTF-8；消费方按 UTF-8 解码即可，切在多字节字符中间也不会出错）。

结构标签只有 4 类，**小写、逐字节精确匹配**：

- `<function_calls>` / `</function_calls>`
- `<invoke ...>` / `</invoke>`
- `<parameter ...>` / `</parameter...>`（含自闭合 `<parameter .../>`）

开始标签内部规则：

1. 属性用单引号或双引号，两种引号等价；属性顺序任意；标签名、属性、`=`
   两侧允许任意空白（空白仅指空格/制表/CR/LF）。
2. 属性值允许包含 `>`，引号内的 `>` 不会结束标签——标签闭合定位是引号
   感知的：只有引号外的 `>` 才终止开始标签，引号未闭合时按跨块待定处理。
3. invoke 必须带 `name`；parameter 必须带 `name`，`type` 可选，
   合法值为 `string/int/float/bool/json`。无法识别的多余属性忽略；
   重复属性取第一个。

参数值规则（核心）：

4. **参数值是原样字节，不做任何转义、不解实体、不改写大小写。** 值在对应
   parameter 开始标签之后开始，到**第一个完整的 parameter 结束标签为止**。
   结束标签允许 `>` 前有空白，但名字必须逐字节是 `parameter`，例如
   `</parameterx>` 不算。结束标签本身不属于值。
5. 值中出现的任何其它内容——包括 `<div>`、被截断的 `</param`、未闭合的
   `<`、脚本、网页代码——都逐字是值的一部分。
6. 一个 function_calls 中可有多个并行 invoke，每个 invoke 的参数互相隔离；
   一个 invoke 中可有多个 parameter。
7. 结构标签之外的一切字节都是正文（包括 `<DIV>`、`<?xml?>`、`<!doctype>`、
   拼错的 `<invok>` 等），以正文事件原样交出，不被吞掉。

## 2. 流式状态机与切分无关性

解析器是字节驱动的增量状态机，4 个状态：

- `GROUND`：function_calls 之外，一切均为正文，只识别 function_calls 开始；
- `CALLS`：function_calls 之内、invoke 之外，识别 invoke 开始/结束与 calls 结束；
- `INVOKE`：invoke 之内、parameter 之外，识别 parameter 开始与 invoke 结束，
  invoke 之间的空白作为正文交出；
- `VALUE`：parameter 值内部，只认真正的 parameter 结束标签。

**切分无关性**：在任意字节边界切分（多字节 UTF-8 字符中间、标签中间、属性
中间、结束标签中间），产出的事件序列与整段一次性喂入完全一致。跨块的半成品
标签保存在有界的“待定前缀”缓冲区（上限 `MAX_PENDING = 1 MiB`），下一块到达
后从断点继续扫描——**已扫描字节不会被重新扫描**，因此标签被切成大量碎片时
总耗时仍随总字节数线性增长，无 O(n²) 回退。超过 1 MiB 仍未闭合的“标签”不
视为合法结构标签：待定前缀按正文/值字节逐字交出，扫描继续，解析器自身内存
因此在任意输入下都有界。

## 3. 事件语义

解析器通过 handler 回调交出事件，全部带相对整个流的绝对字节偏移 `pos`：

| 事件 | 时机 | 关键字段 |
|---|---|---|
| `on_text(data, pos)` | 正文字符收齐的当次 feed 内立即交出，不为“后面可能是标记”而整块压住 | data: bytes |
| `on_calls_begin(pos)` | 完整收到 function_calls 开始标签 | pos |
| `on_calls_end(pos)` | 完整收到其结束标签 | pos |
| `on_invoke_begin(name, pos)` | 完整收到 invoke 开始标签并解析出 name | name: bytes |
| `on_invoke_end(pos)` | 完整收到 invoke 结束标签 | pos |
| `on_parameter(name, type, pos)` | 完整收到 parameter 开始标签（值开始之前） | name/type: bytes |
| `on_value(data, pos)` | 参数值数据，**收齐一段就立刻交出一段**，不等 invoke 结束，可多次 | data: bytes |
| `on_parameter_end(conv, pos)` | parameter 结束标签收齐；conv 为类型转换结果 | 见下 |
| `on_truncated(kind, pos, detail)` | 流结束时仍有未闭合结构 | kind/detail/pos |

`conv`：未声明 type 时为 `("raw", 原始 bytes)`；声明类型且转换成功为
`(类型名, 转换后的值)`；转换失败为 `("error", 异常信息字符串)`——**只标记这
一个参数，invoke 与其它参数照常保留**。类型转换在整个值收齐后执行一次，
避免分段转换的歧义。

## 4. 类型转换语义

| type | 转换方式 | 失败条件 |
|---|---|---|
| string | UTF-8 解码为 str | 非法 UTF-8 序列 |
| int | `int(text, 10)`，允许首尾空白与正负号 | ValueError |
| float | `float(text)` | ValueError |
| bool | 仅接受 `true/false`（小写，去首尾空白） | 其它一切写法 |
| json | `json.loads`（标准库） | JSONDecodeError |

未声明 type：不转换，事件里给原始 bytes。转换失败只影响该参数的 conv 字段，
不产生异常、不丢弃 invoke。

## 5. 截断处理（`finish`）

所有数据喂完后调用 `finish()`。若当时仍处于 CALLS/INVOKE/VALUE 等结构内部，
已完整交出的 invoke/parameter 不受影响；未完成部分各产生一条 `on_truncated`，
带字节位置与说明：例如“parameter 'x' 的值在偏移 N 处未闭合”“invoke 在偏移 N
处未闭合”“function_calls 在偏移 N 处未闭合”。待定前缀中残留的已确定属于
正文/值的字节会先作为 text/value 交出，再报截断。

## 6. 内存、并发与性能设计

- 参数值**不在解析器内累积**：扫描到的值字节通过 `on_value` 立即交出，由
  handler 决定如何拼合。因此单个参数值支持 100MB 甚至更大，而解析器自身的
  常驻内存只有状态、少量计数器和有界待定前缀（≤1 MiB）+ 当前 feed 块，
  额外内存控制在 4MB 以内。
- 每个会话一个 `XMLCallParser` 实例，实例之间不共享任何可变状态，2000 个
  会话交错 feed 互不串扰；实例不含全局注册表、不做线程本地存储，长期运行
  不产生只增不减的结构（累计 20GB 后进程内存不增长，靠测试实测验证）。
- 热路径只用 bytes 的 C 实现方法（`find`、切片、startswith、索引比较），
  VALUE 状态一次 `find` 跳到下一个候选 `<`；值中一万个“`<` 开头但并非结束
  标签”的内容，每个候选仅做常数次比较，耗时随长度线性。
- 纯标准库、纯 Python；asyncio 适配层提供 `feed` 异步入口与异步队列事件
  分发，但核心状态机本身不依赖事件循环，也可同步使用。

## 7. 明确不支持 / 未覆盖的属性写法

以下写法**不在支持范围内**，测试也不覆盖，交付清单中逐项列明：

1. 大写或混写标签名（`<INVOKE>`、`<Function_Calls>`）——只认精确小写。
2. 不带引号的属性值（`name=tool`）、属性名前带命名空间前缀（`x:name=`）。
3. 实体引用（`&lt;`、`&#60;`、`&amp;`）——值与属性都不解实体，原样保留。
4. CDATA 段、XML 声明、DOCTYPE、注释、处理指令——均按正文/普通字节处理。
5. 布尔属性（无 `=` 的属性）、单引号/双引号以外的引号（反引号等）。
6. 标签名中带命名空间、空白，或 `<` 与名字之间出现空白（`< invoke>`）。
7. 结束标签带属性（`</parameter name="x">`）——只允许名字加可选空白。
8. 嵌套同名结构（parameter 中再出现 function_calls 等）——结构标签在 VALUE
   状态不被识别，只认 parameter 自己的结束标签。
9. 除 string/int/float/bool/json 之外的 type 值——按转换失败处理（标记该
   参数 error），而不是静默当字符串。
