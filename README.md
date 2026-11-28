# 配对码的唯一合法释读

纯本地、纯标准库（Python 3.12）的离线登记台模拟。题面见
`task/PROMPT.txt`；`fixture.json` 是随仓库附带的合成输入。所有设备号、授权
码本、受领者均为虚构数据，唯一的时间来源是可注入的 `LogicalClock`。

## 快速开始

```powershell
python -m unittest discover -s tests -v   # 单元 + 反例测试
python -m acceptance.harness              # 短词穷举 + 20 万条合成码验收
```

验收输出会打印每个查询的访问状态（`visited / total` 节点数、覆盖率、裁剪次数、
耗时）和构建峰值内存；同时写入 `artifacts/acceptance.json`（已被 `.gitignore`
忽略）。

## 模型

### 带代价的有限纠错规则（`pairing/rules.py`）

只允许三类规则，均有非负整数代价，因此「合法释读」是有限集合：

| 规则 | 含义 | 默认代价 |
|------|------|----------|
| `confusion` | 可混淆字形（`0/O`、`1/I`、`2/Z`、`5/S`、`6/G`、`8/B`、`9/q`） | 0（可配置） |
| `omission` | 漏写一个规范字形 | 2 |
| `transposition` | 相邻两字互换 | 2 |

插入（出现规范码里没有的字形）不是合法规则，因此观察串比规范码长时必然无法
释读。零代价混淆是刻意保留的：它会让「两个不同凭据同成本」真实发生。

### 授权码本（`pairing/codebook.py`）

每条 `Credential` 绑定：规范码 `code`、登记台 `desk`、领用轮次
`issue_round`、受领者 `recipient`、有效期 `[valid_from, valid_until)`
（半开区间），以及稳定身份 `token`。

`PairingResolver` 把规范码压进扁平数组前缀树（`pairing/trie.py`），在
`(观察串位置 i, 树节点)` 状态上跑 Dijkstra：

- 全局最低代价，而不是贪心或字典序；
- 代价相同且命中 **多个不同活跃凭据** 时返回 `SolveAmbiguous`，绝不按字典序
  挑一个；
- 前缀裁剪：剩余观察串长度超过子树最大深度时该分支不可行，直接剪掉；
- 可选 `max_cost` 预算，超出即剪枝。

`valuation_cost()` 是对单个候选码的参考 DP，用于与搜索交叉验证（测试中另用
穷举递归再验证一次）。

### 登记台状态（`pairing/store.py`）

- `LogicalClock`：手动推进/回拨的逻辑时钟，便于站在有效期边界上测试。
- `PairingStore.redeem()`：解析、活跃性/范围校验、账本写入全部在同一把
  `threading.Lock` 下完成，保证**唯一释读也只消费一次**，并行兑换只有一个赢家。
- `Ledger`：只追加、按 `token` 建索引。`import_codebook()` 只替换可搜索码本，
  从不改动账本，因此重导新轮次码本不会丢失上轮兑换结果。
- 失败返回 `RedemptionExit(ok, reason, at)`，**不含** token/码/设备号/候选；
  `SolveAmbiguous` 同样只带 `status/cost/count/stats`。错误输出不会泄露另一
  台设备的候选信息。

## 验收内容

`acceptance/harness.py`：

1. **短词穷举完备性**：小码本 + 小字母表，枚举长度 0..5 的全部观察串，逐条与
   暴力枚举所有候选码比较（三种代价配置），断言状态与最小代价一致、平局判为
   歧义。
2. **20 万条合成码前缀裁剪**：确定性生成 200,000 条 12 字符码，对精确/变异/
   截断/缺失/空串查询输出访问节点数、覆盖率、裁剪次数、耗时与峰值内存。

`tests/test_pairing.py` 覆盖任务点名的反例：

- 零代价近似字符跨登记台；
- 完全相同的抄写在时钟边界（交接 tick、重叠窗口）；
- 候选到期后另一凭据重新成为唯一释读；
- 并行兑换（8 线程，注入延迟）恰好一个赢家；
- 唯一释读原子消费一次；
- 导入新码本不丢失上轮兑换；
- 歧义不按字典序、歧义结果不含身份；
- 错误输出不泄露候选信息。
