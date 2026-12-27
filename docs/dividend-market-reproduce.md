# 五股市场的复现与核对

[结果](dividend-market.md) · [实验方案](dividend-market-plan.md) · [五股回放](dividend-lab/market.html) · [原有 116 局](dividend-cycle-reproduce.md) · [场景文件](../scenarios/dividend-five.toml)

## 直接运行完整五股世界

下面的复现命令会把原始 JSON 交给旧版核对和画图工具，因此指定 `--output legacy`。日常批量运行可省略它，见[输出档位与 DuckDB 查询](dividend-storage.md)。

```powershell
cargo run --release -j 1 -p cli --bin dividend-lab -- --output legacy --five-world --threads 1 --seed 601501 --out runs/dividend-lab/world-601501
```

`--five-world` 默认 4,000 个普通户、60 万期，五股同时交易。只有 S5 的分红中心分段升到十倍。每股分红资格单独轮换。保留跟踪止盈、择优补位、新人带资 3,000 元和跨股做市预算。默认加入[四种经典策略](dividend-classics.md)。想看完 55 日海龟预热，可加 `--learners 400 --ticks 96000 --audit`。复现第二版封板使用 `--five-world-legacy`，分红回流版用 `--five-world-v2`，初版用 `--five-world-v1`。单独使用 `--five` 仍按场景文件开局。

| 新版默认项 | 作用 |
|---|---|
| `--fund-size 30` | [三家大资金](dividend-classics.md#大资金对战)各带 30 倍普通户的现金和股票，只看行情与自身账户。设为 0 复现引入大资金前的日线策略版。 |
| `--sessions 1200:240:70` | 每日 1,200 期，前 960 期可交易，其余 240 期休市。每个普通账户有 70% 的概率固定在早、中、尾三段之一，其他账户在全日内安排活跃窗口。时段可重叠。 |
| `--earnings-cycles` | 默认分段持续 900 至 8,400 期，叠加全市场需求、行业轮动及公司业绩。S1、S2 与 S3、S4 的行业项方向相反，S5 不受行业项影响。公司业绩在休市时变动，并持续到下一次更新。 |
| `--dividend-divisor 10` | 每期个人分红、组合奖励和扣减均为原来的十分之一。开局中心按完整交易日折合 0.03 元／股，S5 最终为 0.30 元。传 1 恢复原金额。 |
| `--income-days 6` | 有分红信号的账户分策略估算未来约半天到六天的收入，远期部分采用较慢的个人均值。失去资格会清除该股的预计收入。传 0 恢复短期估值。 |
| `--entry-stock-pct 35` | 35% 的新人用入场本金的一部分带股，余下为现金。传 0 全部带现金。 |
| `--investor-pct 70` | 70% 的任期有个人出入金偏好，可追加本金或提取部分利润。传 0 关闭。分红归有资格的持有人。 |
| `--hold-pct 35` | 达到退出条件且仍有持股时，35% 的任期可以先撤单等待价格回升。传 0 直接执行原退出流程。 |

以上收入估值和分红金额分开设置。复验本页历史 500 日试验，把上方命令的 `--five-world` 换成 `--five-world-legacy` 并加 `--learners 800`。只降低分红的中间版本加 `--income-days 0`，同一资金机制下的原金额组再加 `--dividend-divisor 1`。每次选择新输出目录。此前的委托回流实验仍可通过 `--five-world-v2` 运行，具体见[资金规则](dividend-capital.md#现金从哪来到哪去)。

完整日历按原有决策总预算排班，收班前最后一次决策可用于撤单。休市不重置订单簿，已有委托不会凭空消失。个人时钟、资格轮换和逐期结算继续。复市后的头五期内，交易者可以根据自己的估值变化和公开盘口重新报价。首笔价格来自真实的连续撮合。没有集合竞价或预先指定的跳幅。要让不同时段连续衔接可改用 `--sessions 1200:0:70`。固定时钟 `--activity fixed` 会关闭预设交易时段。

终端打印五股、等待人数及资金摘要。`summary.json` 的 `outside` 分列新人现金、带股市值、追加和提现。`roster.waits` 区分价格恢复、到期解除、到期止损和仍在等待。`accounts.jsonl` 的 `outside.issues` 和 `outside.transfers` 可逐户核对。`sessions.json` 记录每日首末实价、前收、最高、最低、成交量及开盘后 30 期内的最后成交价。`gap_bps` 为首笔相对前收的基点数，`open_outside` 为首笔超出昨日区间的有符号价差（分），`range_gap` 为两个完整交易日成交区间之间的有符号价差（分）。空日不沿用旧价，当日收盘前不能确认全天缺口。

用 `python -B tools/dividend_five_check.py runs/dividend-lab/world-601501` 离线核对。用 `python -B tools/dividend_market_panels.py --source runs/dividend-lab/world-601501 --out runs/dividend-lab/world-601501/daily.png` 查看五股日线和同一开盘前后，图中第 331 日用 `--start 396000` 选中。

## 重跑报告中的主局

在仓库根目录用 PowerShell。Rust 使用 release 构建，Python 分析用 NumPy，出图另用 Matplotlib 和中文字体。每次 `--out` 选择新目录。每个市场的 `--threads 1` 便于逐笔复核，仍保留各账户的个人时钟、原有决策间隔、限价单优先级和休息时的挂单。Windows 下所有同时运行的作业合计不超过可用逻辑核的一半。

```powershell
$env:CARGO_BUILD_JOBS = "1"
$env:RUST_TEST_THREADS = "1"
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
$root = "runs/dividend-lab/recheck-$(Get-Date -Format yyyyMMdd-HHmmss)"
cargo build --release --locked --offline -p cli --bin dividend-lab -j 1
target/release/dividend-lab.exe --output legacy --five --threads 1 --ticks 600000 --learners 4000 --seed 601501 --growth S5=10 --rights 60:12000 --cycle --out "$root/ordinary"
```

| 选项 | 实际含义 |
|---|---|
| `--maker-budget` | 双边做市户跨股安排可用买入资金，见[报价规则](dividend-capital.md)。 |
| `--five` | 启动五只股票。每只股票有独立订单簿，五股占用同一账户的现金。 |
| `--rights 60:12000` | 每只股票从私人候选池中抽取 60%，例中为每股 1,200 户。按股交接，每段资格平均约 12,000 个人 tick。 |
| `--rights 60:0` | 固定完全相同的初始名单。省略整个选项才恢复全体候选户同时有五股资格的历史规则。 |
| `--growth S5=10` | S5 有资格户的当期每股平均分红中心最终为开局的十倍。`S5=1` 关闭长期增量，保留同一短波动。 |
| `--growth-waves` | 改变上述长期增量的时间分布，增加两段横盘和两段回落。另四只股票的中心、私有噪声和资格日历沿用原开局。 |
| `--trail-pct 40` | 未使用被套成本规则的私人候选交易者各自有 40% 的机会采用持仓跟踪止盈。传 0 关闭。原 `--five` 不传时关闭。原趋势增仓止盈另由 `--take-profit-bps` 控制。 |
| `--cycle` | 输出逐户收付、分股净额及角色交易流。单独开启不注入新资金、不提取分红、不返还手续费。 |
| `--entry-cash 3000 --succession merit` | 如需带资补位并按近期表现抽取策略，再加这两个选项。金额为元。此次分红路径主对照保持补位规则不变。 |

资格依附账户而非操作者。纯交易户、技术席和全知席均不领分红。没有资格的股票仍可自由买卖。私人户能获知自己的资格和当期样本。真实中心、未来变动时间、他人账本、事后图表均不送入策略。组合收付还要求两腿当期都有资格。资格变化不撤旧单、不强平、不追补过去的分红，保留历期有符号的未满一分余数。策略在自己的决策时点更新估值。

## 单独构建成交诊断

```powershell
cargo build --release --locked --offline -p cli --bin dividend-lab --features dividend-profit-audit --target-dir target/profit-study -j 1
$exe = "target/profit-study/release/dividend-lab.exe"
python -B tools/dividend_market_check.py --exe $exe --keep "$root/check" --parallel-check 2
```

`--profit-study` 只在上述专项构建中可用。它按委托编号核实止盈指令的真实成交、卖费和成本。另传 `--rights-window 12000` 时，按成交时间统计资格变动前后买卖。对于固定组，生成相同的**对照时点**，市场不会照这个清单换权。两项均不产生额外策略观察。逐户逐期的 `--audit` 另行开启。账务与报价诊断都不要求正常局保留完整逐笔流水。

短测用 400 个普通户、6,500 期和更快的换权，核对相同开局的正常、诊断和完整审计路径、关掉跟踪止盈、冻结名单、原规则、分段增长与跟踪止盈。还要检验局部撤掉止盈委托时，干预前的五股 K 线与盘口未变。可选的多线程复验只要求现金与股份、活动、收付和资格合规，不要求撮合顺序等同单线程。

## 只跑新实验

下面的循环不依赖旧局文件。`rights` 是主开局四局，`trailing` 是跟踪止盈两局，`waves` 是主开局分段十倍一局。`replication` 复核 603001，`waves-check` 在 603001、603002 复查分段十倍。603002 的分段局没有配套的一倍组。`joint` 与 `inflow` 共三局检验机制合用与择优带资。再用 `withdraw90`、`refund100`、`both90` 做提取九成、全额返费和两者合用的六局资金对照。只复核最初的主开局时可只列前三个批次。

```powershell
$old = "runs/dividend-lab/long-cycle"
foreach ($name in @("rights","trailing","waves","replication","waves-check","joint","inflow","withdraw90","refund100","both90")) {
    python -B tools/dividend_market_run.py --batch $name --exe $exe --out $root --jobs 1
    if ($LASTEXITCODE -ne 0) { throw "run failed" }
    python -B tools/dividend_market_study.py --root $root --original $old --batch $name
    if ($LASTEXITCODE -ne 0) { throw "study failed" }
}
python -B tools/dividend_market_results.py --root $root --partial --out "$root/tables"
python -B tools/dividend_market_export.py --cache "$root/tapes" --out "$root/web" --portable "$root/alone.html"
node --v8-pool-size=1 tools/test_dividend_market.js "$root/web"
```

若只有一个主开局，也能直接打开 `alone.html`。它嵌入 601501 的全部已导出对照、账户时间带和本地 ECharts。多文件版打开 `web/market.html`，每次只加载选中局和所选对照。磁盘中的原始输出、分析缓存和打包页面分别保存。不要用单独一份多文件版 HTML 代替整个目录。

## 连同历史资料重建报告

此段还需要历史原始记录。`$old` 下按 [原始批次](dividend-lab/cycle/batches.json) 的目录名保留 `summary.json`、`bars.json`、`accounts.jsonl` 等文件。重放会比较存档指纹、所有五股 K 线与交易流、余额、账户、活动日历、分红过程和退出补位。缺少历史原始文件时，上一节仍能独立完成。

```powershell
python -B tools/dividend_market_tapes.py --source $old --cache "$root/tapes"
python -B tools/dividend_market_run.py --batch attribution --exe $exe --out $root --jobs 1
python -B tools/dividend_market_study.py --batch attribution --root $root --original $old
python -B tools/dividend_market_results.py --root $root --out "$root/tables"
python -B tools/dividend_market_figures.py --cache "$root/tapes" --out "$root/tables"
python -B tools/dividend_market_book.py --root $root --original $old --exe $exe --jobs 1 --out "$root/tables/book"
python -B tools/dividend_market_book.py --root $root --original $old --exe $exe --jobs 1 --primary --out "$root/tables/book-rolling"
python -B tools/dividend_market_book.py --root $root --original $old --exe $exe --jobs 1 --trailing --out "$root/tables/book-trailing"
python -B tools/dividend_market_impact.py --tables "$root/tables"
python -B tools/dividend_market_export.py --cache "$root/tapes" --out "$root/web" --portable "$root/alone.html"
node --v8-pool-size=1 tools/test_dividend_market.js "$root/web"
python -B -m unittest discover -s tools -p "test_dividend*.py"
```

`dividend_market_book.py` 默认用原 24 万期日历，加 `--primary` 对应 601501 的 60 万期轮换主局。两者都从头重放 S5 最多止盈和最快下跌两个窗口。加 `--trailing` 则检验跟踪止盈组的三段 S5 与一段 S4。主局盘口核对不带 `--cycle`，因为盘口诊断不能同时做资金策略实验。逐个检查五股 K 线、公开交易流、原有人数与交易员事件、相同的分红名单及所有交接时点。`net_roles` 先验算为相同的策略分组净额，核对时仅排除长局特有的归因、估值与考核字段。只在 `--audit --book-study` 的单线程诊断里改变指令。`no-profit:all` 从指定股票、指定时段剔除带专用止盈标记的即时卖单，保留其他指令及撤单。再跑分析时去掉 `--exe`，直接读取已完成分支。原有盘口干预的定义见[急跌复查](dividend-book-check.md)。

`dividend_market_export.py --compact` 仅将未追踪的非主开局合并为 100 期一根。其余逐笔核对局与主开局仍为 5 期。页面标明当前分辨率。逐股收盘回撤、末段成交均价始终先在原始 5 期数据上计算。

## 文件口径

- 回放目录的 `market/prices.csv` 对每局每只股票各列一行。配对倍数为十倍组该股末段均价除以对应一倍组同一股末段均价。五只股票分别对照。表中的 `close_yuan` 是期末最后成交，`mark20_yuan` 是最后 20 期成交均价截取到整分的账户估值价，`vwap_last_yuan` 用最后 5% 的成交计算。
- `markets.csv` 记录资金来源和去向、进退场及最低人数。`stocks.csv` 记录五股名额、实际持有、净分红和价格。`wealth.csv` 按开局账户分组，保留所有退出者的账务。交易毛差价加上相对原仓多得的分红，再减净费用，得到超额。
- `wealth.csv` 中 `ordinary` 是 4,000 个普通账户，`all` 还包括四个研究席位。按开局账户分组，即使后来换了操作者也不更改。对普通账户，用终局场内净值减去按估值价重买开局五股所需金额，负值记入 `below_basket`。只在账面加回净费用再比较，得到 `below_before_cost`。分红提取不算场内现金，已到账的外部本金计入购买力。计算投资收益时加回提取、剔除新增本金。`gross_bps`、`net_bps` 是交易毛差价、扣净费用后的差价占买卖成交总额的万分比，均不含分红。
- `power.csv` 与策略表一起输出，每过全程的 5% 取一次个人时钟采样。按采样时的策略和人数统计人均可用现金、五股分别持股及各自的买入能力。假设把这笔可用现金全用于一种股票，`free_in_S1` 至 `free_in_S5` 各自以当时该股收盘价折算，五列不能相加。`free_baskets` 按每股各买一股折算成套数。均不计费用和冲击。`share_of_free` 为该组占普通户全部可用现金的比例。采样可能遗漏在途成交回报，正式终局值以结清后账本为准。
- `operators.csv` 按实际任期汇总交易、业绩和进退。`ticks` 为每局期数，`seat_ticks` 按该策略实际占据的席位累加任期期数，`mean_seats` 为两者之比。`operators.csv` 和 `subscriptions.csv` 沿用原资金研究的元口径，`_per_1k` 表示每千席位期的金额。`hiring.csv` 分开列最后一次分派、未离场与仍在交易的人数。`probation.csv` 检查新人的首次考核。`subscriptions.csv` 单独核算本金。正式汇总自动复核这四表，阶段性汇总可以传 `--partial --staff`。
- `openings.csv` 按同一机制、倍数、股票、阶段列出每个开局的统计值和等权平均、最小、最大。平均价格倍数先按各开局配对计算，不按成交量加权。开局数只计独立种子。
- `orders.csv` 列完整局、抬升时段、抬升前后两半、后六成、后四成及中心稳定期。字段 `abs30_p95` 是所有 30 期绝对收益率的第 95 百分位，`abs_cents30_p95` 则以分计算绝对价格差。`concentration.csv` 分 30 期和 5 期，分别检验 10%、20%、30% 三个门槛。主判断使用 30 期、至少 5 户、至少 20%。相邻 30 期窗口高度重叠。`worst_mass_*` 取满足人数和占比要求的窗口中收益最低的一次，仍可能上涨。`after200` 为窗口结束 200 期后的收盘价，允许跨过阶段边界，不越过终局。
- `events.csv` 取各股自己的时点。`simultaneous.csv` 将 S5 的时点对齐到全部五只股票。`segments.csv` 在每个 6 万期节点取此前 1,000 期成交均价。`growth.csv` 和 `contrasts.csv` 分开比较增长倍数与机制。相对比价的分母为 S1 到 S4 各自同期成交均价的算术平均。
- `coverage.csv` 按每个候选账户同时有资格的股票数（0 至 5）统计。合并同一账户同一期的所有变动，再合并相邻且股数不变的时段。完整时段排除开局已经处于该状态或收盘仍处于该状态的两端。零股一行的 `initially_eligible_with_complete` 统计开局有资格、后来五股全部失权且又获权的账户数。仅统计候选户。
- `switches.csv` 和 `switch_comparison.csv` 记录单次交接前后每户每股的平均成交。剔除时段不完整或同一账户同一股在观察区间内另有交接的事件。
- `book/depth.csv` 和 `book-rolling/depth.csv` 分别将两次急跌及各条诊断分支细拆为每五期一行。`bid_5c` 指距当时买一价五分以内的期末待买股数在这五期的平均数。`bid_empty_hit` 数的是主动卖出吃空买盘的次数，`missing_bids` 列出期末买盘依然为空的期数。`bid_lower_fill` 和 `bid_lower_cancel` 按分累计有前后报价时的买一降幅，不抵扣重新挂高的部分。
- 各盘口目录的 `receipts.csv` 分别列出窗口前、窗口内、随后 50 期和再之后 150 期的明确止盈成交。另列窗口内的六个 5 期小段。`next200` 合并随后 200 期，`overall` 合并窗口与随后 200 期。`original_sellers` 固定以原样分支窗口内实际止盈的账户为样本，在所有对照中使用相同账户编号。不同期段可能包含同一人，人数不可相加。仅看去掉止盈单的分支时，干预结束后的止盈仍然允许。
- `book_effects.csv` 每行比较一条干预路径与它对应的原样重放。价格差按干预组减原样组，除以共同的窗口起点价，再乘 100，单位为百分点。`changed_decisions` 指干预组被改变的决策次数，包含再次尝试。不能作为原样组的止盈单数。每条记录都核对时点、首次改动前的逐期成交价以及原窗口实际止盈股数。
- 价格与金额默认使用分。带 `_yuan` 的金额为元。持股和成交用股。比率 0.01 表示 1%，带 `_pct` 的字段按百分数。分红中心用每股每期千分之一分。订单流和只在事后可见的数据不会影响普通账户决策。
