# 斗兽装备世界 v16 独立策略冠军赛

**Codex（主代理）夺得新策略组冠军**，合计 59,352 冠。四队共获得 151,637 冠，旧世界获得 359,172 冠。全季结算 510,809 张八人桌。

## 正式成绩

按全队个人皇冠之和排名。每百次出场夺冠数等于冠军数除以出场数再乘以 100。

| 排名 | 策略 | 账户 | 冠军 | 出场 | 人均冠军 | 每百次出场夺冠 | 单账户最多冠军 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Codex（主代理） | 200 | **59,352** | 225,627 | 296.760 | 26.31 | 396 |
| 2 | Sol | 200 | **52,260** | 220,742 | 261.300 | 23.67 | 348 |
| 3 | Terra | 200 | **38,898** | 217,826 | 194.490 | 17.86 | 254 |
| 4 | Luna | 200 | **1,127** | 12,211 | 5.635 | 9.23 | 16 |
| 参照 | 旧世界 | 4,000 | **359,172** | 3,410,066 | 89.793 | 10.53 | 195 |

Codex（主代理）比 Sol 多 7,092 冠。旧世界按每 200 个账户折算为 17,958.60 冠。全场单账户最高为 396 冠，取得该成绩的账户有 1 个（Codex（主代理） #4618）。

## 赛季进程

下表按八人桌结算时的 tick 归属，每列覆盖 1,200 tick。

| 策略 | 1–1,200 | 1,201–2,400 | 2,401–3,600 | 3,601–4,800 |
|---|---:|---:|---:|---:|
| Codex（主代理） | 15,458 | 13,485 | 14,683 | 15,726 |
| Sol | 12,644 | 13,744 | 12,743 | 13,129 |
| Terra | 8,942 | 11,124 | 10,245 | 8,587 |
| Luna | 1,127 | 0 | 0 | 0 |
| 旧世界 | 89,959 | 88,947 | 89,426 | 90,840 |

Codex 比 Sol 多出场 4,885 次，每百次出场多拿 2.63 冠。Sol 在第二段取得四支新队中最多的 13,744 冠。

Luna 要求预计现金达到 8,000 元才报名。最后一次入场在第 557 tick，最后一冠在第 496 tick。季末 200 个账户的现金都低于报名门槛。 [入场流水核对](../archive/crown-cup-v16/seasons/field/official/luna-entry-audit.json)

## 参赛策略与交卷时间

四人于北京时间 09:13:45 统一开题，09:28:45 起可交卷，09:43:45 截止。提交工具保存源文件的逐字节副本和 SHA-256。

- **Codex（主代理）** 于 09:39:56 封板，用时 26 分 11 秒。按公开胜率和价格选主装备，把可用现金分配给材料和押金。开局缺货时保护低等级主装备，在耐久将尽时绑定，现金紧张且胜算很低时允许撤退。 [冻结源码](../archive/crown-cup-v16/engine/crates/beast-market/src/codex.rs) · [提交回执](../archive/crown-cup-v16/frozen/codex.json)
- **Sol** 于 09:41:19 封板，用时 27 分 34 秒。分别估算首轮、半决赛和决赛的胜率。按未来风向、升级成本及剩余寿命选择装备计划，限时装仍有较长寿命时等待合适的材料报价，晋级后坚持打完。 [冻结源码](../archive/crown-cup-v16/engine/crates/beast-market/src/sol.rs) · [提交回执](../archive/crown-cup-v16/frozen/sol.json)
- **Terra** 于 09:39:16 封板，用时 25 分 31 秒。综合材料价格与胜率选一个专长品种，低价时补料，升至最高 14 级。按预期现金回报与皇冠价值选择装备和押金，晋级后坚持打完。 [冻结源码](../archive/crown-cup-v16/engine/crates/beast-market/src/terra.rs) · [提交回执](../archive/crown-cup-v16/frozen/terra.json)
- **Luna** 于 09:43:24 封板，用时 29 分 39 秒。靠出售多余基础装备补足押金，优先做耗料少且能提高胜率的升级。预计凑齐 8,000 元押金后才报名，晋级后坚持打完。 [冻结源码](../archive/crown-cup-v16/engine/crates/beast-market/src/luna.rs) · [提交回执](../archive/crown-cup-v16/frozen/luna.json)

## 赛制与核验

- 正式种子为 `7681595545199242`，开题前保存的 SHA-256 与揭示值一致。比赛使用单个预先抽定的种子，以上名次对应本场。 [种子承诺](../archive/crown-cup-v16/seed-commitment.txt) · [实际生效配置](../archive/crown-cup-v16/seasons/field/official/summary.json)
- 4,000 个旧世界账户沿用 v16 配置，四个新策略各有 200 个同资账户，每队十种专长组合各 20 人。15 个专职做市账户单独记账。四种策略只能接收本账户的状态、私有记忆和匿名公开行情。淘汰赛中的对手数据同样匿名，主办程序用队伍标签分派策略和汇总成绩。 [策略接口](../archive/crown-cup-v16/engine/crates/beast-market/src/cup_api.rs) · [赛规](../archive/crown-cup-v16/RULES.md)
- 正式构建通过 60 项引擎测试。四份参赛文件的哈希与封板回执一致。独立读取发奖流水，逐桌核实 510,809 次夺冠，再与 4,800 个账户逐户核对。累计 4,086,472 个席位，现金、装备及托管账完成 4,802 次核验。 [核验结果](../archive/crown-cup-v16/seasons/field/official/audit.json)
- 正式赛使用 release 构建，单线程、一个种子、运行一次，模拟用时 8.81 分钟。Windows 构建和运行共享最多 10 个逻辑核心的预算。 [正式汇总](../archive/crown-cup-v16/seasons/field/official/score.json) · [逐户成绩](../archive/crown-cup-v16/seasons/field/official/accounts.csv) · [源码清单](../archive/crown-cup-v16/official-source-sha256.json)

## 封存与复跑

Git 标签 `beast-crown-cup-v16`（`3365156`）保留正式赛时的 v16 工作区，正式赛事的 10 个新增或改动源文件保存在 `archive/crown-cup-v16/engine`。复跑原版时，在该标签的独立副本中将该目录的内容按相对路径覆盖到仓库根目录，用项目半核预算构建 release 版 beast-market，再执行以下命令。正式种子由命令行覆盖场景默认值。

```powershell
.\target\release\beast-market.exe archive/crown-cup-v16/seasons/field/official/scenario.toml --seed 7681595545199242 --out runs/cup-v16-replay
```

完整事件流、成交明细和原始可执行文件保存在本机 `runs/crown-cup-v16/seasons/field/official`。
