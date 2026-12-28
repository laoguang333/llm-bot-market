# 五股私人分红市场

这个市场研究一个问题。**有了真实的持股收付动机，交易者会怎样报价、换仓和承接，又会怎样回应一笔外来的买卖？**

S1 至 S5 各有一本订单簿。部分账户能从持股获得私人分红，也可能承担负收入。其他参与者靠交易获利。分红改变持有理由，价格由实际成交形成。项目只维护这一个世界，默认运行 `dividend-lab --five-world`。

[产品需求](PRD.md) · [市场与表里象](docs/dividend/design/README.md) · [研究索引](docs/dividend/README.md) · [脚本指南](script/README.md) · [旧世界设计与恢复](archive/README.md)

## 先运行一局

从仓库根目录运行。需要 Rust 和 Cargo。快捷入口另需 Python。Windows 可双击 [启动分红市场.cmd](script/launcher/启动分红市场.cmd)。

```powershell
python -B -m script demo
```

首次会构建 release。演示使用 800 个普通账户、4 个研究席、3 家大资金、单线程和 2,400 tick，结果放进 `runs/dividend-lab/demo-时间戳/`。两日演示用于检查开局、成交和结果文件。日线策略尚未预热，短局的增长日程也会随总时长调整。

只用 Rust 可运行同样的演示。每次指定一个新目录。

```powershell
cargo run --release --locked -j 4 -- --ticks 2400 --learners 800 --threads 1 --seed 569999045 --out runs/dividend-lab/first
```

只给 `--out` 时，当前预设采用 **4,000 个普通账户、600,000 tick，共 500 个交易日**。每日开市 1,080 tick，休市 120 tick。显式 `--five` 是基础对照。场景文件中的起始参数还会应用预设，查看本局有效设置应读 `summary.json`。

安装[研究依赖](script/README.md)后，可以把上面生成的局导出为[离线看板](docs/dividend/replay/README.md)。Windows 也可以把局目录拖到[打开复盘看板.cmd](script/launcher/打开复盘看板.cmd)。

```powershell
python -B -m script board runs/dividend-lab/first --open
```

| 想看什么 | 从这里进入 |
| --- | --- |
| 开局与收盘、现金和股份变化、策略成绩 | 本局 `summary.json` |
| 10、60、360 tick 同列，查看 MACD、净买入和逐笔成交 | [五股复盘看板](docs/dividend/replay/README.md) |
| 5 tick 行情和净流向、原场景 | 本局 `bars.parquet` 和 `input.toml` |
| 逐户数据、盘口记录、批量查询 | [存储与复验](docs/dividend/architecture/storage.md) |
| 直接看一次市场里发生了什么 | [S1 两次回到 23.97 元](archive/dividend-lab-v4-s1-438209/index.html) · [离线回放](archive/dividend-lab-v4-s1-438209/replay.html) |
| 为什么出现中枢、怎样突破 | [市场状态](docs/dividend/research/center-study/README.md) · [目标仓位与真实行动](docs/dividend/research/center-study/motives.md) |
| 同额买入的效果 | [即时冲击、延续、企稳](docs/dividend/research/buy-study/README.md) · [大区间与股票联动](docs/dividend/research/buy-study/ranges/README.md) |

## 开发入口

- [五股场景](scenarios/dividend-five.toml)与[预设](crates/cli/src/bin/dividend_lab/five.rs)决定实验参数。[架构](docs/dividend/architecture/README.md)说明撮合、结算、账户和策略如何连接。
- [项目规则](AGENTS.md)规定唯一主线、信息边界和验证范围。按[脚本指南](script/README.md)安装研究依赖后，用 `python -B -m script check` 运行回归，加 `--full` 覆盖审计构建及 release 结果读写。
- Windows 上构建、测试和实验合计使用至多一半可用逻辑核心，向下取整且至少 1 个。示例中的 `-j 4` 在较小机器上应调低。
