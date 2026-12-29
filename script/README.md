# 分红世界脚本

在仓库根目录运行模块。交互示例和检查命令用 `python -B -m script`，研究程序用 `python -B -m script.dividend.market.store` 等完整模块名。直接运行子目录中的文件会失去项目包的导入上下文。

## 体验和回归

需要 Rust 和 Cargo。快捷演示只额外使用 Python 标准库。研究和回归建议 Python 3.14、[研究依赖](requirements.txt)及带有内置测试模块的 Node.js。

```powershell
python -B -m script demo
python -m pip install -r script/requirements.txt
python -B -m script demo --board
python -B -m script check
python -B -m script check --full
```

- `demo` 运行两个交易日，固定单线程，每次自动选择新目录。可选 `--out 新目录`、`--seed 种子`。Windows 入口为[启动分红市场.cmd](launcher/启动分红市场.cmd)。
- `demo --board` 结算后额外导出[五股复盘看板](../docs/dividend/replay/README.md)。已有原局可用 `python -B -m script board 局目录 --open` 或拖至[打开复盘看板.cmd](launcher/打开复盘看板.cmd)。默认显示 10、60、360 tick 和 MACD，按本局日历跳过休市。
- `check` 串行执行默认 Rust 测试、Python 用例和 Node 离线图表验证。默认 Python 单测可能跳过需要指定 release 程序或可选数据库的用例。
- `check --full` 还会验证 Rust 全部审计特性，并用普通 release 程序测试各档输出、盘口、缓存和批量查询。完整检查已包含普通检查。两种模式均不启动整组历史长局。

## 脚本在哪里

| 目录 | 用途 |
| --- | --- |
| [dividend/market](dividend/market/) | 建立本地索引、批量开局、查询与历史缓存 |
| [dividend/audit](dividend/audit/) | 核对分红权、每期收付、个人时钟、会话、资金和换人 |
| [dividend/analysis](dividend/analysis/) | 流动性、背离、再入场、策略及[单段行情](dividend/analysis/episodes/) |
| [dividend/experiment](dividend/experiment/) | [中枢和动机](dividend/experiment/center/)、[买入与区间](dividend/experiment/buy/)、[卖出与回补](dividend/experiment/sell/)、[流畅波段](dividend/experiment/wave/)和[顺逆势对照](dividend/experiment/trend/) |
| [dividend/replay](dividend/replay/) | 对战回放、S1 专题页面和绘图 |
| [common](common/) · [tests](tests/) | 历史批次存储工具、离线图表依赖及回归用例 |

## 用同一份结果审计和生成回放

下例新建一份短局。这里选用 `legacy` 文件布局，让审计和回放程序可以直接读到原始明细。默认日常运行仍使用 `market`。若目录已经存在，更换 `$out` 即可。

```powershell
$out = "runs/dividend-lab/example"
cargo run --release --locked -j 4 -- --five-world --learners 800 --ticks 2400 --seed 569999045 --threads 1 --output legacy --audit --fund-intent --out $out
python -B -m script.dividend.audit.five $out
python -B -m script.dividend.replay.funds $out --html "$out/funds.html"
```

批量与存储看[运行指南](../docs/dividend/architecture/storage.md)。中枢研究看[动机核验](../docs/dividend/research/center-study/motive-method.md)，同额买入看[分支协议](../docs/dividend/research/buy-study/protocol.md)。这些研究需要对应原局、种子、计划和程序，不能把短局直接代入历史资料的目录。封存脚本仍由各自档案管理。
