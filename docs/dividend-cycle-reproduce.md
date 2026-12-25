# 如何重跑五股长局

[结果](dividend-cycle.md) · [实验设计](dividend-cycle-plan.md) · [市场规则](dividend-capital.md) · [急跌复盘](dividend-book-check.md)

本文保留原始资格和长局回放的复现方法。另见[按股轮换资格、分段增长和逐笔止盈核对](dividend-market-reproduce.md)，其中包含一条命令导出五股同屏回放。

## 一对完整行情

在仓库根目录使用 PowerShell。先跑一个开局的一倍与十倍两局，这样能直接对照成交轨迹。默认是 4,000 个普通账户、4 个研究席位，每局单线程。每次批量开局和输出报告都用新目录。若要重用本次结果，可以跳过生成市场的命令，直接对已有批次运行核对和出图。

```powershell
$root = "runs/dividend-lab/reproduce-cycle"
$env:CARGO_BUILD_JOBS = 1
$env:RAYON_NUM_THREADS = 1
$env:OPENBLAS_NUM_THREADS = 1
$env:OMP_NUM_THREADS = 1
$env:MKL_NUM_THREADS = 1
cargo build --release --locked --offline -p cli --bin dividend-lab -j 1
python -B tools/dividend_cycle.py --ticks 240000 --seeds 601001 --workers 1 --out "$root/main"
python -B tools/dividend_cycle_report.py --cache "$root/verified" --batches "$root/main" --out "$root/tables"
python -B tools/dividend_cycle_figures.py --cache "$root/verified" --book docs/dividend-lab/cycle/book --out "$root/tables"
python -B tools/dividend_cycle_publish.py --cache "$root/verified" --book docs/dividend-lab/cycle/book --data-dir "$root/portable" --out "$root/portable"
node tools/test_dividend_cycle.js "$root/portable/data.js" "$root/portable/cycle.html" "$root/charts"
```

`portable/cycle.html` 可独立打开。HTML、图表库和压缩行情全在本地。基础行情每 5 tick 一根，其他机制的交互视图每 50 tick 一根，均保留各自真实成交高低、股数和成交额。可用「对照线」在同一开局下切换分红倍数，或把同倍数的另一种机制叠到主图。后一种比较只提供两组都能展示的周期。「资金与策略」按全局进度列出补位、带资、现金和急跌。回撤和急跌的表格统计始终使用原始 5 tick 数据。首个价格是开局价，结算标记价和最后成交价分开记录。

## 加长时间或换机制

```powershell
python -B tools/dividend_cycle.py --ticks 600000 --seeds 601501 603001 603002 --workers 1 --out "$root/extended"
python -B tools/dividend_cycle.py --ticks 600000 --seeds 601501 603001 603002 --workers 1 --policies closed --out "$root/extended-cash"
python -B tools/dividend_cycle.py --ticks 240000 --seeds 601001 --workers 1 --policies lottery merit funded harvest rebate recycle combined closed payout --out "$root/capital"
python -B tools/dividend_cycle.py --ticks 240000 --seeds 601001 --workers 1 --policies maker horizon reserve adaptive paced --out "$root/quotes"
python -B tools/dividend_cycle.py --ticks 240000 --seeds 601001 --workers 1 --policies early earlyclosed --out "$root/timing"
python -B tools/dividend_cycle_report.py --cache "$root/verified" --batches "$root/main" "$root/extended" "$root/extended-cash" "$root/capital" "$root/quotes" "$root/timing" --out "$root/comparison"
python -B tools/dividend_cycle_funding.py --batches "$root/main" "$root/capital" --cache "$root/verified" --out "$root/comparison"
python -B tools/dividend_cycle_plateau.py --source "$root/timing/early-10x-601001" --record "$root/verified/4000-240000-early-10x-601001.json" --out "$root/comparison"
```

上面演示如何在一个短一些的开局拆开不同机制，再加三组长局。完整复现实验可在全新目录中按下表分别调用 `tools/dividend_cycle.py`。每行一个批次，`--seeds` 后的数字用空格分隔，`--policies` 后粘贴第三列。每行使用不同输出目录。每个开局、每种机制都跑一倍和十倍，合计 58 对、116 局。批次拆分不影响单局参数。原始批次和墙钟见 [batches.json](dividend-lab/cycle/batches.json)。

| tick | 开局 | 机制参数 | 配对数 |
|---|---|---|---:|
| 24 万 | 602001 | `baseline lottery merit combined funded harvest reserve adaptive` | 8 |
| 24 万 | 601001、601002 | `baseline early earlyclosed lottery merit combined funded harvest rebate recycle payout closed maker horizon reserve adaptive paced` | 34 |
| 24 万 | 602002、602003 | `baseline lottery merit reserve adaptive` | 10 |
| 60 万 | 601501、603001、603002 | `baseline closed` | 6 |

24 万 tick 中 601001、601002 用于观察，602001 至 602003 用于复核。60 万 tick 中 601501 用于观察，603001、603002 用于复核。不同期限的开局和分红抬升速度都变了，不能把时间拉长本身解释为两组差异的原因。复核开局沿用原参数，未重复全部探索性组合。行情、账户与资金规则的对照都在同一开局和期限内进行。下表另列 `cycle` 与 `pacelearn` 两种可用参数，未单独计入以上长局。

| 名称 | 作用 |
|---|---|
| `baseline`、`cycle` | 原机制、原机制加详细资金与任期账 |
| `early`、`earlyclosed` | 按总时长四分之一设置 `--growth-ticks`，后一组还启用全部提取与全部返费 |
| `lottery`、`merit` | 随机或择优补位 |
| `funded`、`harvest`、`rebate` | 补位时带入 3,000 元、提取 50% 净分红或返还 50% 成交费 |
| `recycle`、`combined` | 带资和提取同时启用，后一组再启用择优 |
| `payout`、`closed` | 提取 100%，后一组再返还 100% 成交费。现金仍可能因冻结资金或分红回落偏离开局 |
| `maker`、`horizon`、`adaptive` | 做市户按分调价、做市户按基点调价、两类报价户都按分调价 |
| `reserve` | 按库存资金余量要求更大的做市报价距离，仅调整增加偏离的一侧 |
| `paced`、`pacelearn` | 薄盘时分批卖出，后一组再让两类报价户按分调价 |

每个批次的 `manifest.json` 保留全部参数和可执行文件、场景的校验值，`wall.json` 记录每局墙钟。生产模拟不跑逐期审计。一次开多局时要合计构建、实验和分析进程所占用的核心，Windows 不超过机器逻辑核心数的一半。一次只取一个已结束的市场做离线核对，较长的局需要较大内存。多机或多进程同时运行的耗时只用于安排计算，不能当成性能比较。

## 盘口和持仓审计

```powershell
python -B tools/dividend_cycle_replay.py --cache "$root/verified" --sources "$root/main/baseline-1x-601001" --out "$root/first"
python -B tools/dividend_cycle_replay.py --report "$root/first" --points --out "$root/first-summary"
python -B tools/dividend_cycle_replay.py --cache "$root/verified" --sources "$root/main/baseline-1x-601001" --bid-controls --out "$root/bids"
python -B tools/dividend_cycle_replay.py --report "$root/bids" --points --out "$root/bids-summary"
python -B tools/dividend_cycle_replay.py --cache "$root/verified" --sources "$root/main/baseline-10x-601001" --sellers --out "$root/ramp"
python -B tools/dividend_cycle_replay.py --report "$root/ramp" --points --out "$root/ramp-summary"
python -B tools/dividend_cycle_publish.py --cache "$root/verified" --book docs/dividend-lab/cycle/book --events "$root/first-summary" "$root/bids-summary" "$root/ramp-summary" --data-dir "$root/events" --out "$root/events"
python -B tools/dividend_pacing.py --workers 1 --out "$root/risk"
python -B tools/dividend_pacing.py --report "$root/risk" --plot --out "$root/risk-summary"
```

使用一倍组时，选择每个原始长局中最早符合条件的急跌。一倍组添加 `--bid-controls` 后，重放原始路径、缓撤买单、照常撤单但跳过同次新委托三条路径。`keep_vs_skip` 用缓撤组减去照常撤单且跳过新委托组。使用十倍组时，选择抬升段内首个具有完整前后窗口的 S5 急跌。带上 `--sellers` 时，还会分别屏蔽趋势户和防守户的卖出。每次汇总只合并相同的分红倍数和干预集合。短审计通过 `--calendar-ticks` 保留完整个人日历，抬升段另用 `--growth-ticks` 锁定原分红时长，并在提前收盘影响交易前结束窗口。复核五股 K 线、成交量、成交额、角色净买卖和完整的人员事件。开始干预前还核对所有盘口动作。后两条命令包含一个开发开局和十个复核开局，添加 `--seeds` 可自行指定。每次触发后都按触发时的同一组价格重估持仓，并记录 30 与 90 tick 后的实际变化。`--points` 从已经核对的盘口文件提取每个 tick 末的最新成交价、买卖一档和附近五分深度。`case.csv` 中的 `low_tick` 取首次实际成交在窗口最低价的时刻，可能低于同一 tick 的最后成交价。`contrasts.csv` 保留触发时、50 和 200 tick 后及全段最低成交的对照。发布脚本用 `--events` 合并不同种子和不同类型的窗口。若合并一倍组的两批干预，必须通过原始路径和缓撤路径的重复校验。原始 S5 特例的 27 条分支另见[订单复盘](dividend-book.md#复现和证据)。

## 单独追踪拒单

原实验共有 44 条拒单。挑选在同一局中同时出现收息与防守两类拒单的 24 万 tick 开局，按下列命令重放。只需复核时再编译 `dividend-reject-audit`。默认构建不编译拒单观察器，也不会写这份文件。专用构建在启用余额记录的局中写出 `rejections.json`。这项追踪只记录实际有拒单回执的决策，无需开启逐期全账审计。

```powershell
cargo build --release --locked --offline -p cli --bin dividend-lab --features dividend-reject-audit --target-dir target/reject-audit -j 1
python -B tools/dividend_cycle.py --exe target/reject-audit/release/dividend-lab.exe --out "$root/reject-replay" --ticks 240000 --seeds 601002 --policies payout --multiples 10 --workers 1
Get-Content -Encoding utf8 -Raw "$root/reject-replay/payout-10x-601002/rejections.json" | ConvertFrom-Json
```

在 [checksums.json](dividend-lab/cycle/checksums.json) 中选 601002、24 万 tick、`payout`、10 倍一行，对照场景、五股行情、账户、活跃记录、分红路径、资金快照和任期档案共七份文件。单独比对 `summary.json` 时排除输出目录、运行耗时及各组的 `over_budget` 计时次数。将每个实际决策中的 `rejected` 条数加总，与按策略统计的 `rejects` 对照。记录中的金额单位为分，股票编号从零开始。账户和委托只用于事后核查。

单独检查修正后的委托数量可运行 `cargo test --locked --offline -p bots -j 1 rebids_use_only_the_cash_left_after_cancelling_one_order`。也可以用普通构建的 `dividend-lab --five --cash-rebid` 加上实验参数使用新预算。新委托可能改变实际成交。复验本文历史实验保持此开关关闭。

另用 607700、400 名普通户、单线程、12,500 tick、十倍、择优补位、带资 3,000 元、提取一半，比较默认组、加 `--cash-rebid` 组、再加专用拒单构建与 `--audit` 组。三组都记录余额，均有 517,976 笔成交，七份文件完全相同，审计核对了 5,050,000 个账户 tick。该短局原本就没有拒单，用于检查不需要缩量时的交易路径。两笔需要缩量的决策另用上面的订单级测试。

## 表格怎么读

- `markets.csv` 记市场总账，`stocks.csv` 逐股列实际成交、回撤和恢复，`windows.csv` 按全局进度每 5% 列 S5 及其他四股成交均价。
- `timeline.csv` 每 5% 统计停手、正式离场、实际补位和急跌次数。在岗人数按逐次变更后持续的 tick 加权。资金取窗口内最后一份个人时钟快照，可能有在途成交，`markets.csv` 的终局资金已经结清。
- `matched.csv` 同种子同机制比较一倍和十倍。`contrasts.csv` 在同期限、同倍数、同种子比较两种机制。变化均为实验减对照，比例列之差为百分点。种子等权，保留方向计数。
- 提前进入平台期的实验沿用全局最后 5% 成交均价。分红开始抬升之前的共同成交期和 `dynamics.csv` 里的 `pre`、`ramp`、`tail` 按实际分红进度划分。`tail` 覆盖真正固定中心的整个时段。
- `dynamics.csv` 用不重叠的 500 tick 区间，统计分红中心变动与价格对数收益的相关性。每段从该段起点中心开始计，固定中心不报相关系数。缺失收盘时跳过与它相连的两段收益。全局极值信息在各行重复。
- `late_periods.csv` 把 60 万 tick 的市场按前 24 万和后 36 万分开，列出 S5 的实际成交、5 tick 成交覆盖、急跌数量和每 500 tick 的波动。后段用第 239,999 期收盘计算第一段收益。事件归到触发期所在段，跟踪窗口可跨段。只有从开局到统计段结束每根 5 tick 都有成交时才用回放数据计算波动。分别列出对数收益的样本标准差、价格差的样本标准差和普通收益的最小值。
- `horizons.csv` 对原机制 S5 抬升段用不同长度的区间重算波动率。每个可用的 5 tick 收盘都能作为起点。每条记录的 `origin_vol_pct` 从抬升开始前一根收盘起算，后续各段不重叠。`vol_pct` 合并所有起点，`adjacent_corr` 比较首尾相接、长度相同的两段对数收益。跌幅至少 10% 的占比用实际价格，并保留等号。
- `mandates.csv` 按开局策略追踪原账户，`operators.csv` 按实际任期切分损益，`ticks` 为全局期数，`seat_ticks` 为该策略全部任期的累计期数，`financing.csv` 按事后补位次数归类。`hiring.csv` 比较实际抽签和固定空缺机会下的随机抽签，`transitions.csv` 记录前任与新任。交接不当成成交。录用表的 `last_assigned` 把每个账户记在其最后一任的策略下。扣除该类最后离场且没有补位的 `vacant` 才是期末在任 `closing`，再扣除正在撤单减仓者才是在交易的 `trading`。
- `probation.csv` 追踪已能用历史业绩抽签的新人。按资格池比较首轮考核的两套权重，`lottery` 和 `merit` 分别代表随机与择优概率，`effective_n` 为权重和的平方除以权重平方和。它只描述权重的集中度，各账户共用盘口，不能拿这个数字当独立市场数。
- `inventory.csv` 仅分析策略大类不变的账户。用上一时点实际持仓减原仓，再乘下一段价格变动，按账户平均。50、500、2,000 tick 采用个人时钟快照，可能有在途成交。有分策略逐笔归属时，另按 5 tick 的实际净成交重建持仓。最后使用结算标记。无成交区间沿用前价仅用于持仓估值。毛利扣掉持仓贡献的剩余项包含区间内交易及重估。
- `quote_effects.csv` 在同策略接任的市场中，把双边做市或单边价差户的净交易结果之差拆成三项。成交额差乘两组净收益率平均值，再加毛收益率差乘平均成交额，再减净费率差乘平均成交额。净收益率等于毛收益率减去净费率。按种子逐项核对，先分解再求均值。没有成交时跳过，三项都是已实现结果的算术分解。
- `backing.csv` 按开局策略和是否换过人，比较终局资产和开局股数的终局市值。`margin` 是有正有负的户均资金余量，`shortfall` 是将有余量者的缺口记为零后的户均缺口。加回净费用时不重算订单。
- `funding_bridge.csv` 以带资组减原组，或以带资提取组减只提取组。两边必须有相同开局、分红路径、样本和原仓累计分红。签约资金、实际分红、费用、返还、提取、坏账与期末现金的差额按分核对。`holdings_income.csv` 按股重建三类人持仓，以每根 5 tick 成交前后的平均持有股数乘以同期分红中心之和，另列只用期初或期末持仓的估算。两种估算不是上下界。组合分红用实付值，剩余差额还含个人样本、成交与入账时点及取整，不能直接当作选股能力。
- `desk_balances.csv` 每段末次个人时钟快照按当时策略汇总。`free_in_focus_shares` 等于该组普通账户的人均可用现金除以 S5 当期收盘，忽略费用与盘口，仅作购买力量级参考。资金和累计收付款跟随账户流转，不能据此推算当期策略的任内利润。
- `selloff_phases.csv` 按 S5 触发时刻分段。每次的后续 200 tick 可跨段。`fall_*_net` 为各角色在该段所有急跌窗口合计净买入股数，`fall_*_selling` 为其中该角色净卖出的窗口数。
- `plateau-case.csv` 只针对指定的提前抬升局，在中心固定、前后窗口完整的 S5 急跌中，事后选取相对触发前 30 tick 跌幅最深的一次。五股逐根列收盘、成交区间、成交量与策略净买入。`relative` 为该根收盘期相对于触发点的 tick 数。
- `selloffs.csv` 列出五股每次急跌与后续 200 tick，`checksums.json` 保留原始文件、开局和已配对路径的校验值。还在运行时可给汇总脚本传 `--completed-only`，回放页仅发布一倍和十倍都已经验证的组合。
