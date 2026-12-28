# 私人分红市场的实验记录

从 [S1 两次回到 23.97 元](../../../archive/dividend-lab-v4-s1-438209/README.md) 能看到两种需求。筛选中枢时，5 tick 行情和资金净买入很有用。要知道同一价格是谁主动成交，还要有逐笔委托。默认保留前一层，指定 `--record-book` 才为新局额外保存逐笔。

[复盘看板](../replay/README.md)在局后将底层 5 tick 行情聚合为 10、60 和 360 tick。当前预设 `--sessions 1200:120:70` 每天开市 1,080 tick，休市 120 tick。V4 使用 `--sessions 1200:240:70`，开市 960 tick。两者同一种子也会产生不同成交路径，复验时应同时核对程序版本和 `activity.settings.sessions`。单独选择 `--output legacy` 只改变保存格式。

## 选择保留内容

| 参数 | 场景 | 保存内容 |
|---|---|---|
| `--output summary`，L0 | 扫参数、看成绩 | 输入场景 `input.toml` 和结算汇总 `summary.json` |
| `--output market`，L1，默认 | 筛选可研究的走势 | L0 加 `bars.parquet`，包含 5 tick 开高低收、成交量、笔数、成交额和净买入 |
| `--output research`，L2 | 查账户、持仓、收付和任期 | L1 加逐户、活动、排班、分红资格、换人和每 50 tick 的分组余额等适用记录 |
| `--output full`，L3 | 重建盘口与对手成交 | L2 加 `book.parquet`，等同于 `--output research --record-book` |

- `--audit` 单独控制逐账户逐 tick 核对、每 200 tick 及收局时的守恒检查和适用的成交复核。普通运行的 `audits`、`audited_account_ticks` 均为 0。旧版本普通局可能有一次结束检查，读历史结果应查 `storage.audit` 或 `audited_account_ticks`。开审计不会把 L0、L1 升到高档。
- `--record-book` 可叠加在 L0、L1、L2 上。它和 L3 都要求 `--five-world --threads 1`。`--full-tape` 只控制进程内完整成交带。逐笔记录使用有界缓冲和临时事件流，收盘后按各股撮合顺序配对被动方，完成后移除临时流。单独开逐笔不触发结算审计。
- `--compression zstd` 是新模式的默认值。行情与委托用 Parquet，研究明细直接写成 `.json.zst` 或 `.jsonl.zst`。`--compression none` 关闭压缩，行情和委托仍为 Parquet。汇总和场景始终可以直接阅读。
- 需要三家大户的事前判断时，加 `--fund-intent`，使用 `--output research` 或 `full` 和单线程。`--purpose` 记录用途，`--retention` 记录保存标签。标签默认 `keep`，不会触发删除。
- `--output legacy` 沿用旧 JSON、CSV 和二进制布局，不压缩。新版程序另存 `storage.json`，普通局的审计计数变化也会体现在摘要里。复核历史指纹时使用对应的封存程序。旧研究脚本只为其子进程选择这一模式，保留原命令参数。旧的 `--liquidity-audit`、`--book-study`、`--sell-study` 等专用命令继续按各自要求运行。旧版 `--fund-intent --audit` 未指定档位时也保留原文件。老脚本如需 `learning.csv`、`session.json` 或 `fund_days.json`，用 `--output legacy --audit`。旧程序不认识新参数，在封存代码下仍按原命令运行。

## 运行与查找

在仓库根目录执行。Rust 单局不依赖 Python 或数据库。批次和索引需要 Python 3.11 以上及 `duckdb`，旧行情转换另需 `pyarrow`。本机验证使用 Python 3.14、DuckDB 1.5.5、PyArrow 26。每次使用新目录。

```powershell
cargo build --release --locked -j 4 -p cli --bin dividend-lab
.\target\release\dividend-lab.exe --version
.\target\release\dividend-lab.exe --five-world --threads 1 --learners 800 --ticks 2400 --seed 569999045 --purpose "中枢筛选" --out runs/dividend-lab/sample
python -B -m script.dividend.market.store index runs/dividend-lab/sample
python -B -m script.dividend.market.store run --out runs/dividend-lab/screen --seeds 601501 601502 --purpose "两局筛选" -- --five-world --learners 800 --ticks 2400
python -B -m script.dividend.market.store list --limit 5
```

批次命令在 `--` 前放档位、压缩、线程数、用途、审计和逐笔开关，在后面放市场参数。默认串行，每局默认单线程。批次结束才更新索引。直接调用 Rust 时可用 `index 目录` 增量登记。`summary.json` 在其他文件完成后发布，中断留下的 `.partial` 不参与索引。

`runs/dividend-lab/experiments.duckdb` 保存元数据和指向分局数据的视图。`runs` 每局一行，`run_dir` 是完整路径，同一种子可以有多套参数。`bars`、`book` 仅读取已登记的 Parquet。历史 JSON 局先登记摘要，需要查看某一局时再生成缓存。目录移动后可用 `python -B -m script.dividend.market.store --db 新索引路径 index 实验目录` 重建，保留原局和缓存。缓存的 `projection.json` 绑定原局路径和摘要哈希，原局迁移时要从新路径重建缓存。

```powershell
python -B -m script.dividend.market.store sql "SELECT run_dir,seed,revision,purpose,output_level,audit,record_book,book_scope FROM runs WHERE seed=569999045"
python -B -m script.dividend.market.store sql "SELECT run_dir,stock,sum(volume) AS shares,sum(net_rotation) AS rotation FROM bars WHERE purpose='两局筛选' GROUP BY ALL ORDER BY 1,2"
```

`summary.json` 记录种子、线程、命令参数和实际场景设置，`storage` 包含构建时 Git 提交、编译特性、档位和完成时间。`-dirty` 表示构建时源码有未提交改动，`source-archive` 表示没有可用 Git 信息。历史版本未知时索引留空。复演需要相同代码、场景、参数及相应的运行环境。多线程场次不承诺逐笔重现，单线程缩短总时长也可能改变分红路径和账户预算。

## 核对 S1 原局

本机已有 `runs/dividend-lab/columnar/v4-s1-438209`。原局为 600,000 tick、五股共 600,000 根 5 tick K 线，含休市和空窗。逐笔摘录只覆盖 S1 的 T437575～T439349，共 47,721 条盘口事件，查询范围见 `book_scope`。两次 23.97 元都落在摘录内。

```powershell
python -B -m script.dividend.market.store sql "SELECT tick,resting_side,role,maker_role,price,sum(qty) AS shares FROM book WHERE stock='S1' AND seed=569999045 AND event='hit' AND price=2397 AND tick IN (438347,438402) AND book_scope LIKE 'S1 %' GROUP BY ALL ORDER BY tick"
```

| tick | 挂单方向 | 主动方 | 被动方 | 该价成交 |
|---|---|---|---|---|
| 438347 | bid | 轮动户 | 价差户 | 6 股 |
| 438402 | ask | 北辰 | 价差户 | 10 股 |

若需从原始文件重建这一缓存，使用新的 `--out` 目录。转换器校验原始行情和委托摘录的 SHA-256，并复核各股时钟和总成交笔数。它不启动模拟，不改原局，登记缓存也不增加实验局数。

```powershell
python -B -m script.dividend.market.store cache runs/dividend-lab/intent/official --episode archive/dividend-lab-v4-s1-438209 --out runs/dividend-lab/columnar/s1-copy
```

### 读数约定

- 价格、成交额均为分，数量为股。`end_tick` 是从零开始的窗口末 tick，未成交的价格为 NULL。开收取股内真实撮合顺序。`net_rotation` 是轮动组净买入，`net_fund_tide`、`net_fund_north`、`net_fund_south` 对应潮汐、北辰和回澜。策略净流量按下单时任职者的实际角色记账。角色、槽位和分红组是不同分法，不能相加。旧十股和部分五股配置只有相应的分组列。
- `book` 按 `run_dir, stock, seq` 排序。`post` 是挂单，`cancel` 和 `pull` 分别表示逐单撤销和批量撤回，`hit` 是成交。`resting_side` 代表静置单方向，所以成交时 `bid` 表示主动卖出。`actor` 是行为账户，成交时 `maker` 为对手账户。`order_id` 是行为账户提交的订单号。买卖一价为零表示该侧为空。这里记录实际盘口变化，不含未改变盘口的失败委托。
- S1 缓存另带原分析的 `tick_seq`、角色和任期，缺失的原始订单号和委托年龄留空。新生成的完整账本用账户号与 `roster.json.zst` 的任期记录核对角色。只留 5 tick K 线的历史局无法从汇总恢复每一笔委托。
- 明细可直接用 DuckDB 查询，例如 `SELECT count(*) FROM read_json_auto('某局/accounts.jsonl.zst')`。固定名称的旧分析程序使用 `legacy`。单局无需数据库服务，`.duckdb` 文件也不包含原始账本副本。

## 历史文件无损归档

Windows NTFS 上用 `script.common.market_archive` 调用系统的 LZX 透明压缩。文件仍按原路径打开，逻辑长度不变，释放量用文件句柄读取的分配字节统计。此操作节省本地空间，不提供异盘备份。请限定在已停止写入的历史批次，清单放在实验根目录外。

```powershell
python -B -m script.common.market_archive plan dividend-lab/旧批次 --completed-only
python -B -m script.common.market_archive --jobs 3 pack dividend-lab/旧批次 --completed-only --out D:\market-manifests\旧批次
python -B -m script.common.market_archive check D:\market-manifests\旧批次 --out D:\market-manifests\旧批次复核
python -B -m script.common.market_archive restore D:\market-manifests\旧批次 --out D:\market-manifests\旧批次还原
```

默认跳过小于 256 KiB、只读、已节省空间、符号链接、硬链接和构建目录等文件。`--completed-only` 要求文件同目录有 `summary.json`。归档时先写入 `before.jsonl`，再核对每个文件的 SHA-256、长度和修改时间，成功后写入 `verified.jsonl` 和 `complete.json`。还原前确认有足够磁盘空间，日常读取无需还原。

## 独立复演构建和回归

```powershell
cargo build --release --locked -j 4 -p cli --bin dividend-lab --features dividend-branch-audit --target-dir target/dividend-branch-audit
$env:DIVIDEND_TEST_EXE = (Resolve-Path target/release/dividend-lab.exe).Path
python -B -m unittest script.tests.test_dividend_store script.tests.test_market_archive
```

原局干预脚本优先沿用实验内封存的程序，其次使用明确指定的 `--binary` 或独立复演构建。`--audit` 与 `--sell-study` 仍须显式传入。常规构建无需开启该编译特性。
