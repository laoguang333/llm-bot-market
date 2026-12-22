# 解套与 A 杀的实验设计

[研究结论与 K 线](dividend-pressure.md) · [离线逐例对照](dividend-lab/pressure.html) · [上一轮止盈研究](dividend-reversals.md) · [原始分红机制](dividend-lab.md)

## 世界和信息

所有实验用 `llm-bot-market` 的私人分红世界。十只股票均从 12 元开盘，每股发行 402,000 股。4,000 名普通账户各持 12,000 元和每种股票 100 股。1,600 名领息者分四组，各 400 人。2,400 名零分红普通账户包括趋势 780、逆向 420、单边价差 449、做市 151、订单流 600。做市比例设为价差类的 25%，按几个子组分别取整，所以实际是 151 人。另有四名零分红研究席位。

主实验把每个人的每股分红固定，关掉个人重抽、支付噪声和外部事件。个体之间的差别、负分红和真实现金结算都保留。两名研究席位了解当期分红，两名只看行情。非领息者始终没有持有收益。十只股票共享同一批账户和交易预算，各有独立连续订单簿。普通账户不读取他人的成本、预算、持仓或隐藏分红。时间按个人 tick 记，一局 2,000 tick，长跑 6,000 tick。保留各自的随机活跃窗口与休息，已成交的订单会扣减同一档真实数量。

- S5 的基础分红中心为负，保留其交易和资金影响。主形态统计沿用上一轮九股口径，排除 S5。分红扩散的专门实验只以 S3 为目标，另把 S5 基准调为正值，消除结构性负均值股票的干扰。各组用同一个 S5 设定。
- 每个账户按原有的可用资金、持仓、单笔数量和仓位上限执行。没有主动卖空、借款、无限买墙或直接改价。策略使用浮点信号，实际成交、费用与支付走原有整数路径。新策略不增加决策时隙，不改变撮合优先级。
- 行情研究都用单线程。相同种子可重放同一段历史。四线程只用于审计和计时，允许不同的并发成交顺序。统计不会增加逐 tick 全场等待。

## 持有人怎样记住自己买贵了

实现在 [cost.rs](../crates/bots/src/dividend_lab/styles/cost.rs) 和 [profit.rs](../crates/bots/src/dividend_lab/styles/profit.rs)。每人每股只需要一个流动的买入成本和一份受保护的旧持仓。开局赠股没有成交成本。买入时把实际手续费计入成本，内部向上保留到百万分之一分，判断解套时再向上取整到分。卖出优先消耗未受保护的后来买入股，超出部分可来自初始持股。心理成本没有扣掉累计分红，领息者即使总收益为正也可能认为买价尚未收回。

1. 长期持有、轮动、折价、趋势和逆向五类账户独立抽取参与者，主设置为合资格 2,400 人中的约 50%。防守型、价差、做市、订单流和特殊席位不参与。参与资格固定到人，每只股票分别记账。
2. 在本人实际关注该股时，如果扣除预估卖费后的标记价低于买入成本 1%～2.5%，把这部分购入股数单独留出。每人的门槛不同。后续买入有自己的成本，不摊薄这批旧股。允许交易其余仓位。
3. 至少再过 40～100 tick 并再次观察到亏损，才确认为套牢。确认前已经回本就合并。休息期间不补造观察，所以两次观察之间未必连续亏损。防守或等到个人耐心上限 500～1,200 tick，会解开限制并冷却 60～150 tick。
4. 确认后检查能实际卖给别人的买价，剔除只有本人的挂单。净卖价覆盖成本再多 0～30 个基点时，常规对照 `hold` 把旧股交回原策略，主动组 `sell` 在原决策位置发出有最低价格的即时卖单。吃不完的部分撤单。价格又掉下来时不强卖，仍留着未成交的旧股，等待下次机会。先到达门槛、实际卖出和完整卖清是三件事。
5. `--release-premium-bps 200` 把主动卖出门槛再上移 2 个百分点。`--freeze-locked` 会连这只股票的其他买卖也冻结，仅用于压力测试。默认只限制那批旧持仓。

图上的待回本股数在第一次出现合格买价、风控中断或到期时减少。部分成交后仍待卖的量不再计入待回本曲线。成交额外跟到每份原持仓，按账户、股票和该轮首次受保护的 tick 识别。每次卖出的数量、费用、价格和来源都要对上实际成交回报。

## 趋势后段的买家和卖家

实现在 [rush.rs](../crates/bots/src/dividend_lab/styles/rush.rs)。把原有的零分红订单流交易者中的一部分改成会集中注意力的交易者。默认选项关闭。主实验开启时覆盖该组 600 人，占普通账户 15%。他们仍然参加原来的交易。只在条件满足时，才从自己的同一个时隙中挪出一次行动。

- 每次有决策机会时对十只股票更新本人见到的最新成交价与标记价的均值。两次观察间隔越长，旧观测权重衰减越多。快线参数为 14，个人慢线为 110～270，突破模式乘 5。突破模式还要求当前价格信号不低于本人见过的快线最高值，初始值为开盘价。
- 价格高于慢线 2.5%～6.5%，并且也高于快线，才可能入选。快线门槛原为 30～85 个基点，突破模式减为四分之一。在剩余至少 5 tick、未进入防守且有资金时，选偏离慢线幅度加两倍短期速度最高的一只。门槛固定到人，股票和进入时刻不预设。
- 每轮对这只股票最多增加 40～95 股，受原有资金和仓位规则进一步限制。主设置按照最新成交价上浮约 29～71 个基点报价，至少一分，并限制在公开标记价上方约 2.35%～3.64% 以内。限价按分向下取整。标记价上限可能将报价压至上笔以下。成交价仍由对手和簿上优先顺序决定。
- 主比较只改变未成交的数量是否留在买盘。挂单会占用现金，休息时仍可能被卖家打到。同价即撤组 `--rush-ioc` 使用同样的报价函数，未成交即取消。两边成交后路径分开，以后的报价和仓位自然会不同。直接把 `--rush-post-bps` 设为 0 会切换到另一套即撤报价，不用于这个比较。
- 观察到最新成交从近期最高价回撤 45～125 个基点，或 7～22 tick 没再创新高，或自己的组合进入防守，就停止追价。慢退出交还普通订单流策略，仍然可能卖出。快退出集中处理本轮增持数量，卖价最多向下让约 40～100 个基点，每次受单笔数量限制。无买家时卖不掉。退出后冷却 100～240 tick。`--rush-fast-pct` 对同一批人做嵌套随机抽样，其他个体参数保持不变。
- 达到仓位上限只会限制继续买入。跌多少、涨多久、究竟会不会出现反转，全都留给连续成交决定。

## 在当时就能识别的切换时点

[触发与结果计算](../tools/dividend_pressure_metrics.py)只从母实验已经结束的 20 tick 成交量加权均价中选第一次机会。最早可用第 259 tick，末尾保留完整 200 tick，同时满足时取股票序号较小的一只。每个市场每种问题至多选一个事件。用同一种子从头重放，在下一 tick 切换。全部十只股票切换前的每根 5 tick 行情、分红、成交归属、行为和盘口统计都逐项比较。计划中的切换时刻来自既有历史，未用未来下跌确认筛选。

| 实验 | 切换前的必要条件 | 下一 tick 起改变什么 |
|---|---|---|
| 解套 | 已确认且尚未首次回本的持仓至少 10,050 股。股价在这批持仓平均成本的 97% 到 100% 之间，未到成本。过去 60 tick 至少涨 1% | 回本时恢复常规、主动卖、额外等 2% |
| 追价 | 相比开盘价和 100 tick 前均至少涨 2.5% | 不追价、同价即撤、留单。补充改变抬价幅度及退出速度 |
| 退出 | 已达到下文的宽口径加速条件，价格至少比开盘高 5%，最近 60 tick 追价买入成交至少 1,000 股 | 在不改变历史追价过程的前提下，让不同占比的人快速退出 |
| 高位退出 | 在退出条件上，要求加速前段也满足高位判据。固定分红仍取九只股票里的第一次，扩散只看 S3 且最后一根均价从 tick 500 起算或更晚 | 对同一次高位加速，分别让追价账户中 0%、约 50%、100% 采用快退 |

退出规则对全部追价者生效。高位对照只根据观察到的前段趋势和追价成交选样，最早从 tick 260 切换，扩散组最早从 520 切换。界定切换时刻的那根均价记作第 i 根。允许第 i 到 i+5 根中任一根成为峰值。六种峰值的前段都包含 i−7 至 i−3 这五根已知均价，最低值列入 `pairs.csv` 的 `common_floor_cents`。只要它低于 1,164 分，即开盘价 1,200 分的 97%，此后的交易就无法让这次窗口通过高位条件。高位对照为解决宽口径样本中这一问题而追加。

解套的主比较从时点起对全市场生效。附加的 `--release-existing Sx` 只给选中股票在切换前已经确认、尚未解套的那批持仓开启解套卖单。其余股票和后来确认的持仓继续按常规处理。每个人只用自己的确认时间与股票编号判断资格。其他股票可能经由现金和仓位变化受到间接影响。该实验同时跟踪 20 至 1,000 tick 的效果，末尾不足的时距不填数，另列随访满 800 tick 的同一组市场。

每段的最大再涨以切换前最后的均价为起点，包含起点本身。最大 40 tick 跌幅是在后续 200 tick 内比较所有相隔两根的均价。60 tick 内回撤 6% 表示其间至少有一根均价比此前的区间最高均价低 6% 或更多。它不能单独确认高位 A 杀。分叉的形态要求峰在切换前最后一根或随后 100 tick 内，确认窗口再向后 100 tick。穿过成本带采用切换前冻结的平均成本加 1% 作比较。

**跌回冲刺起点的两种量法。** `high.csv` 的 `erase40/100/200` 在分叉前就把起点固定为 60 tick 前的均价，用之后相应时间内最低的 20 tick 均价与它比较。无论是否又创新高或确认 A 杀，所有入选市场都保留。`retraced40/100` 则从事后判定的第一次高位峰往前数 60 tick 定起点，再从峰值开始计回落。三条路径的真正高点可以出现在不同时间，后者的起点也会跟着变化。

## A 杀判据

图表按实际成交先后取开高低收，红涨绿跌。形态识别固定使用不重叠的 20 tick 成交量加权均价，5 tick 数据用成交额、成交量重新合并。没有成交时不填平价格。以下形态只用于事后分类，交易者不会看到这些标记。

1. 前 180 tick 涨幅至少 3%，九次相邻变化至少五次向上。
2. 再用 60 tick 至少涨 4%，按各段起价归一化的单位时间涨速至少为前段的 1.5 倍。峰值不低于前 240 tick 内任一均价。
3. 未来 100 tick 不再创新高，且至少连续两根均价低于或等于峰值的 94%。
4. 高位组另要求前 180 tick 这段没有均价低于开盘价的 97%，加速开始不低于开盘价，峰值至少比开盘高 5%。这三个条件用来排除一部分深跌反抽，不能保证更早历史中没有深跌。宽口径去掉这三个条件，包含高位组。
5. 更严的一组把最后上冲和回落改为 6% 与 10%。另看 2% / 3% / 5% 的低门槛，以及把确认延长至 160 tick。延长确认也要求这段时间不能再创新高，尾部可检验样本同步改变，计数未必单调增加。

为检查 K 线切分的影响，把同一份逐 5 tick 成交汇总向后错开 5、10、15 tick，重新合并成完整的 20 tick 均价并套用原判据。主切法取每条价格路径上的首次高位 A 杀，其余切法只要能在该峰前后 20 tick 内找到一次合格峰就记为同一个。四种切法都数一次事件的总次数另列，不能加起来当作四批新市场。扩散组仍只看 S3，要求峰所在的整根均价从 tick 500 或以后开始。另看随后 40 和 100 tick 内有无一根均价跌回冲刺前的价位，及是否跌回前段上涨起点。只回落 6% 不一定吐尽最后一涨。

每股每局每种形态只计一次。主表的分母为全部九股路径，另列至少出现一只的市场数。配对统计用整个市场种子作重抽单位，在同一个种子的两组结果之间先求差，再做 10,000 次有放回重抽，报告分位区间。九只股票没有被当作九个独立市场。这些区间描述种子间波动，未校正多重比较，也不覆盖策略规则本身的选择误差。

额外检查“趋势后期”的含义时，先要求满足完整的高位 A 杀判据，再向前看。最后 60 tick 的上冲完全不算入前段。此前 300 tick 的累计涨幅要达到 5%，五段彼此不重叠的 60 tick 中，至少三段各上涨 0.5% 或更多。`lead300` 按任意一个峰满足这个加强条件计一次。`lead300_retraced` 还要求在同一个峰后 40 tick 内跌回冲刺前。若前段不足 300 tick 或中间缺一根成交均价，该峰不能通过。此项、回吐幅度和分组起点都是看过主结果后追加的敏感性检查。

## 实验批次

| 批次 | 设计 |
|---|---|
| `core` 与 `repeat` | 48 个主种子，24 个独立复验种子。每个种子七组，固定每人每股支付。原策略、保护旧股后常规交易、回本卖、同价即撤、追价慢退出、追价快退出、追价快退加回本卖 |
| `forks` 与 `repeat-forks` | 上述三种切换，分别从常规解套、原策略和追价慢退出起步。先看主样本，再看同规则的新种子 |
| `existing` | 在同一个解套时点，只改变目标股原有套牢持仓。分别测回本和多等 2% |
| `bids` 与 `repeat-bids` | 从追价切换点增加名义 1、25 个基点的报价步长，并补做慢退出时的留单与即撤。主步长为 50 个基点。名义 1 个基点在通常价格下实际只加 1 分，仍受标记价上限约束 |
| `mix` | 从已经加速的同一历史切换。追价人群中快退比例为 0%、10%、25%、50%、75%、100%。比较两个端点与之前的慢退出和全员快退是否逐文件一致 |
| `high` | 固定分红的 72 个慢退母市场选出 19 个，扩散的 48 个母市场选出 22 个。每个起点重放三组，零快退对照和原母市场比对，其他组比对切换前十股历史。`pooled` 只合并固定分红，`diffusion` 独立汇总。`retraced40` 为同一观察窗口内首次高位 A 杀且 40 tick 内吐尽冲刺涨幅，两项缺一即记零 |
| `sensitivity` | 另 24 个种子，检查短记忆、小预算、半数追价者、报价上限、原趋势止盈及套牢参与比例。短记忆组同时取消历史突破门槛并提高快线偏离要求，不能视为单独修改记忆长度 |
| `transfer` | 同一组 24 个种子。`quiet` 保留支付噪声和个人变化，关闭外部冲击。`flat` 与 `step` 固定个人合约、去掉支付噪声和知情席位，只在后者提高 S3 的分红 |
| `diffusion` | 另 48 个独立种子，每个 10 组。S5 的基础中心由 −32 改成 +26，四席均只看行情。S3 不变、同步上调或逐步扩散。全部只用上调，其他股票不变 |
| `depth` | 对同一批 48 个市场的逐步扩散情形，分别令 600 个价差账户全部做单边交易或全部做双边报价。在每种配置下分开跑追价留单与同价即撤，原有 151 个做市账户的结果直接取自 `diffusion`。其余身份、时间窗口和支付保持配对。这个对照换了交易规则，没有直接指定挂单深度 |
| `long` | 敏感性样本前 8 个种子，连续 6,000 tick，分三段等长统计，形态的前后窗口都必须完整落在该段 |
| `participation` 与 `persistence` | 前者补齐长跑八组对照，后者用另 8 个种子复验。分别在追价关闭和开启下比较无保护、50% 保护且回本恢复常规、25% 或 50% 保护且主动解套。比较九股第三段总成交量相对各自对照的变化，配对重抽整个市场，再取总量之比 |
| `checks` 与 `timing` | 经济输出一致性、审计和单独串行计时。不同策略改变了真实订单量和成交量，不用总耗时比推断同工作量加速 |

**扩散的时钟。** 在 `step` 里，S3 于 tick 500 对 30% 领息者上调 20 个千分之一分，60% 的增量延迟 60 tick 后分 240 tick 达到同一水平，剩下 10% 不变。专门的 `diffusion` 试验把上调幅度改为 35 个单位，扩散期改为 550 tick。整数增量从 tick 560 起累计，第一次非零在 575，1109 达到全额，平均累计增加 31.5 个单位。同步组在 tick 500 对同样的 90% 同时调完。逐步组在过渡期累计收到的现金更少，最终每股每期支付相同。不能把两者差异全归因于信息传播。

扩散幅度先在 85201～85204 上探索，再冻结设定，用新种子复验。扩散表只统计峰值位于 tick 500 起的 S3 形态，另列完整前段也在变化后，以及完整前段和回落都位于扩散期的子集。主实验、复验、敏感性和扩散的种子清单在 [批处理代码](../tools/dividend_pressure.py)。额外的步长、人群混合和指定持仓试验源于看到主结果后的机制追问，继续使用对应的母样本，不能另外当成独立复验。

### 末段反转的独立验证

在上面两批长跑发现末段差异后，另定 37,100,001 至 37,100,016 共 16 个未使用的种子，每个市场 6,000 tick。冻结判据后在固定个人支付、保留个人变化与支付噪声两种设置下分别运行。两类都关闭外部事件，固定分红的主批次与新增种子分开报告。每种设置包含四条路径，均保留趋势止盈、600 名可留单的追价者及快退。

- 第一组不保护购入股份。第二组让约一半的合资格者惜售，回本后恢复原策略。第三组采用相同的惜售规则，回本即主动卖。第四组沿用第二组 4,000 tick，从 tick 4000 起才采用第三组的主动卖出规则。后两组对所有符合条件的股票都有效。
- 主要比较最后 2,000 tick 九股的高位 A 杀、冲刺前有 300 tick 趋势且 40 tick 内全部回吐的次数、成交股数。补充看相邻 K 线切法、成交笔数和每 20 tick 价格变化。每个市场有九条路径，每条每个判据只计一次。配对分析仍按整个市场重抽。
- 惜售后恢复常规与无保护比较，考察采用成本保护的总体影响。第四组和第二组必须有相同的前 4,000 tick 行情与行为账，分叉后对比两者考察当下主动卖的影响。第四组和第三组到末段都主动卖，两者的差异反映前 4,000 tick 不同交易历史的后果，资金、仓位、挂单和观察记录都可能参与。
- 对照图从每个市场的九股中选 tick 3999 已确认尚未回本股数最多的一只，并列时按股票序号取第一只。每个市场都入图，选股不看后面的走势。计数和估计仍用全部九股。

追加的[阶段分解](dividend-lab/pressure/late_stages.csv)只看每局的最后 2,000 tick，共 1,152 条股票路径。每一列沿用上一列的合格时点。`trend` 为冲刺前 300 tick 有持续上涨，`high_level` 要求前段最低均价不低于开盘的 97% 且起冲时不低于开盘，`ready` 要求前 180 tick 再满足涨幅和上涨次数，`surge` 加入最后 60 tick 的加速和新高要求。最后两列再检查事后确认和迅速回吐。各列计数均以每条路径是否至少出现一次为准，不把后面的另一段上涨接在前面充数。阶段分解在独立验证后提出，属于解释性检查。

## 从成交中识别买家、卖家和创新高的价格

- `--pressure-log` 开启[成交归属和盘口采样](../crates/cli/src/bin/dividend_lab/pressure.rs)，同时启用 `--attribution`。实际成交数量由委托、回报和成交带核对。追价买入拆为接受卖价和挂在买盘等待成交，挂买可能正好接到快速退出单。同一笔的两侧不能相加当作总量。普通模式不收集这些记录。
- 对活跃观察轮换抽取约 1/64 的样本，记录买卖各前两档的数量。空边深度记零，只有双边都有报价才统计价差。图中是决策加权的样本。全市场健康度用另一套每 10 tick 的独立盘口采样，分母不同。
- 做市人数实验的 S3 盘口也采用整局独立采样。两侧都有报价时，分别加总中间价上下 2% 以内的股数，每侧最多检查前 100 档，取两侧较小值，最后在每局内取均值。这一口径和峰值附近决策时看到的前两档股数不能直接比较。后者另取 S3 在事件后首次满足高位判据的峰，记录前段 180 tick、冲刺 60 tick、峰值所在 20 tick 和峰后 40 tick，先取各市场内采样均值，再按市场等权汇总。没有峰的市场不填阶段深度。
- `--inspect-stock S8` 额外重建[单股逐 tick 明细](../crates/cli/src/bin/dividend_lab/inspection.rs)。对每个快退或慢退市场，各取第一只出现高位 A 杀的股票，每市场最多一只。冲刺从加速前的最后一笔成交价开始，依次只计超过此前最高价的部分。下跌从均价峰所在 K 线的收盘开始，只计跌破此前最低价的部分。与前文 20 tick 均价收益的口径不同。挂单回报按账户、时刻、价格及数量匹配。重复成交签名无法区分时保守列入未知。创新高的最后一笔并不独自造成前面所有的订单变化。
- [回放核对](../tools/dividend_pressure_inspect.py)检查开高低收、金额、成交量、十类账户净持仓、解套申报与逐批卖出。另把开关前后 `bars.json`、`flows.json`、`pressure.json`、`accounts.jsonl`、`activity.json` 的文件摘要逐项比较。每批原持仓的分组表按成本从低至高列出数量。离线图的成本直方图每 0.05 元合并一档。
- 统计所用成交以撮合结果为准。分红账户净买入包含四个领息组，趋势、逆向、做市、订单流、单边价差和特殊席位均单列。盈亏按各自开局持有到终点的组合作对照，包含持仓按终局标记价估值。账面差额不等于已兑现的现金。

## 如何读结果表

| 对照 | 文件 | 口径 |
|---|---|---|
| 从相同开局出发 | [frequency.csv](dividend-lab/pressure/frequency.csv)、[seed_differences.csv](dividend-lab/pressure/seed_differences.csv) | 前者是路径条数与市场数，主实验与复验合并为 `pooled`。后者按每个市场九股中满足条件的比例算差异 |
| 保持相同历史，在某一时点才切换 | [pairs.csv](dividend-lab/pressure/pairs.csv)、[effects.csv](dividend-lab/pressure/effects.csv)、[bid_effects.csv](dividend-lab/pressure/bid_effects.csv) | `before` 为对照路径，`after` 为规则切换路径，两者都观察切换之后。`tick` 是切换前最后一刻。`runup200` 为随后 200 tick 最大再涨，`drop40` 为其中最急的 40 tick 跌幅，数值越大表示跌得越多 |
| 只改变旧仓和快退人群 | [duration_effects.csv](dividend-lab/pressure/duration_effects.csv)、[mix_effects.csv](dividend-lab/pressure/mix_effects.csv)、[high_effects.csv](dividend-lab/pressure/high_effects.csv) | `balanced800` 每个时距用同一批市场。`pct` 是 600 人中会快退的目标百分比，`mean_fast_desks` 为实际抽中人数均值 |
| S3 定向实验 | [diffusion_mean.csv](dividend-lab/pressure/diffusion_mean.csv)、[depth_summary.csv](dividend-lab/pressure/depth_summary.csv) | `high` 和 `retraced40` 为 0～1 的比例，乘以市场数得到计数。`standing=1` 表示追价未成交可留单，0 表示即撤。仅在有高位峰的市场内汇总 `crest_` 等阶段的盘口数据 |
| 长跑 | [long_summary.csv](dividend-lab/pressure/long_summary.csv)、[long_effects.csv](dividend-lab/pressure/long_effects.csv) | `block` 的 1、2、3 各为连续 2,000 tick。合并两批的配对差异看 `long_pooled`，成交量变化为相对对照的百分比 |
| 末段独立验证 | [late_summary.csv](dividend-lab/pressure/late_summary.csv)、[late_effects.csv](dividend-lab/pressure/late_effects.csv) | `fixed` 为固定分红，`quiet` 有个人变化和支付噪声。`protect` 惜售后恢复原策略，`joint` 回本主动卖，`switch` 从 tick 4000 起才切换为主动卖。形态列的前后值是总条数，差值是发生率的百分点差。股数和笔数列的前后值为市场均值，差值为相对对照的百分比 |

[整局均值](dividend-lab/pressure/markets_mean.csv)里，十股成交量、按角色净买入和独立盘口抽样包含 S5。`spread` 是单边价差组的净买入，`spread_cents` 是双边有价时的价差。前缀 `nine_` 单列其余九股的行为归因，`nine_spread` 是基于活跃观察样本的九股价差。[长跑分段](dividend-lab/pressure/segments.csv)同样只算九股，`mean_size` 是该市场该段成交股数除以成交笔数，`absolute_move20` 是相邻 20 tick 均价涨跌幅绝对值的平均数，不跨股票、空档和分段边界。`mean_locked` 只统计已确认且还没等到首次合格买价的股数。

有 `estimate` 的表中，该列为实验组减对照组的估计值，`p025` 和 `p975` 为重抽区间端点。收益率或发生比例的差以百分点表示，价格字段名带 `cents` 时为分，成交股数按实际股份计。组名中 `original` 是原策略，`hold` 是保护旧股且回本恢复常规，`release` 是回本卖，`breakout` 是追价留单快退，`rotate` 是慢退出，`ioc` 是同价即撤，`joint` 是追价留单快退叠加回本卖。完整参数见[市场批次](../tools/dividend_pressure.py)。

## 复现

现在 `dividend_pressure.py` 默认关闭逐账户审计。复验本轮的审计结果时，仅对 `--plan checks` 批次显式加 `--audit`。[10 局长时间运行](dividend-horizon.md)使用独立的 `horizon` 批次，保留成交归因和压力统计。

在仓库根目录执行。用新的输出目录。Windows 环境同时运行的作业共享半数逻辑核心的上限。脚本默认一个工作进程，计时和核对批次须单独串行执行。以下 PowerShell 示例在任一步失败时停止。图表只需用本地浏览器打开 [pressure.html](dividend-lab/pressure.html)，不用启动服务。重新生成静态图另需 Matplotlib 和中文字体。

```powershell
cargo build --locked --release -j 4 -p cli --bin dividend-lab
if ($LASTEXITCODE) { throw "build" }
$lab = "target/release/dividend-lab.exe"
& $lab --out runs/dividend-lab/replay-s8 --population adaptive --variant fixed --trader-pct 60 --trend-share 65 --maker-pct 25 --take-profit-bps 150 --rush-pct 100 --rush-post-bps 50 --rush-breakout --rush-exit fast --seed 982229213 --threads 1 --inspect-stock S8
if ($LASTEXITCODE) { throw "replay" }
& $lab --out runs/dividend-lab/replay-s9 --population adaptive --variant fixed --trader-pct 60 --trend-share 65 --maker-pct 25 --take-profit-bps 150 --holders-pct 50 --release sell --release-from 1000 --release-existing S9 --seed 899664957 --threads 1 --inspect-stock S9
if ($LASTEXITCODE) { throw "replay S9" }
& $lab --out runs/dividend-lab/replay-s3 --scenario docs/dividend-lab/pressure/s3.toml --seed 1961358464 --threads 1 --variant chart-only --population adaptive --trader-pct 60 --trend-share 65 --maker-pct 25 --take-profit-bps 150 --attribution --pressure-log --rush-pct 100 --rush-post-bps 50 --rush-cap-bps 300 --rush-budget-pct 100 --rush-exit fast --rush-breakout --inspect-stock S3
if ($LASTEXITCODE) { throw "replay S3" }
& $lab --out runs/dividend-lab/replay-s7 --population adaptive --variant fixed --trader-pct 60 --trend-share 65 --maker-pct 25 --take-profit-bps 0 --rush-pct 100 --rush-post-bps 50 --rush-breakout --rush-exit fast --seed 630974221 --threads 1 --inspect-stock S7
if ($LASTEXITCODE) { throw "replay S7" }
```

第一条模拟在固定分红下运行追价和快退。要看同价即撤版本，另选输出目录并加 `--rush-ioc`。第二条只改变 S9 在 tick 1000 前已经确认的套牢股。要看全市场回本卖版本，另选输出目录并去掉 `--release-existing S9`。第三条用[扩散实验的输入](dividend-lab/pressure/s3.toml)，种子和线程数由命令行覆盖。第四条回看关闭原趋势止盈的 S7。四条都写入 `inspection.json`，可逐笔检查对应股票。

复现整套研究需要运行大量独立市场。建议先用上面的单个样例。主表由批次生成，不要求事先保留本次原始文件。

```powershell
function Invoke-DividendStudy {
    param([string]$ScriptName, [string[]]$ScriptArgs)
    python -B "tools/$ScriptName.py" @ScriptArgs
    if ($LASTEXITCODE) { throw $ScriptName }
}
$base = "runs/dividend-lab/pressure-reproduction"
$study = "$base/study"
$inspections = "$base/inspections"
foreach ($plan in "checks","timing","core","forks","repeat","repeat-forks","sensitivity","bids","repeat-bids","transfer","diffusion","depth","long","participation","persistence") {
    Invoke-DividendStudy dividend_pressure @("--plan",$plan,"--out",$study)
}
foreach ($plan in "forks","repeat-forks") {
    Invoke-DividendStudy dividend_pressure_inspect @("--plan",$plan,"--runs",$study,"--out",$inspections)
}
foreach ($plan in "existing","mix") {
    Invoke-DividendStudy "dividend_pressure_$plan" @("--runs",$study,"--out",$study)
}
Invoke-DividendStudy dividend_pressure_mix @("--runs",$study,"--out",$study,"--high")
Invoke-DividendStudy dividend_pressure @("--plan","late","--out",$study)
Invoke-DividendStudy dividend_pressure_late @("--runs",$study)
Invoke-DividendStudy dividend_pressure_report @("--runs",$study,"--out","$base/report")
Invoke-DividendStudy dividend_pressure_tables @("--report","$base/report","--inspections",$inspections,"--mix","$study/mix","--high","$study/high","--late","$study/late","--existing","$study/existing","--out","$base/pressure")
Invoke-DividendStudy dividend_pressure_charts @("--runs",$study,"--report","$base/report","--inspections",$inspections,"--out","$base/pressure-data.js")
Invoke-DividendStudy dividend_pressure_preview @("--runs",$study,"--inspections",$inspections,"--out",$base,"--effects")
node tools/test_dividend_pressure_charts.js "$base/pressure-data.js"
node tools/test_dividend_pressure_render.js "$base/pressure-data.js"
```

[研究清单](dividend-lab/pressure/summary.json)记录各组程序和输入摘要。本次边做研究边加入逐笔观察与后续干预，因此主批次、追加观察和最终版有各自的程序指纹。追加观察期间还补上了一种并发边界，原挂卖单先于撤单被另一线程打到时，不能把那笔被动成交计入后来的主动解套。经济对照使用单线程，另以输出比对核实跨版本一致性。重新运行时可以全程使用同一个最终版本。

本次命令行示例也用最终程序单独复验。S8 冲顶、S9 仅旧仓、S3 分红扩散和 S7 关闭趋势止盈四个案例的行情、成交归属、私人账户结果、活跃窗口和专用行为记录与各自的正式批次逐字节相同。S9 还核对了单股逐笔文件。运行时偶发的单次决策超预算单列统计，只有持续超时且落后的账户才可能跳过决策。对应的计数和实际跳过次数不同。

图表数据按单个对照压缩，共享的切换前历史只存一份。浏览器按需解压本地 gzip，使用仓库内附带的 ECharts。Node 核对 451 个对照、2,289 条行情的共同历史、不同周期的量价汇总、成本分布和示例读数。渲染测试在内存中模拟按钮与选择框，使用同一份 ECharts 绘制 SVG，检查 15 个分组、周期、缩放、账户行为视图及对照切换。Chrome 扩展的访问策略拒绝工具直接打开本地文件页面，因此没有验证浏览器内的 Canvas 布局和鼠标交互。


## 验证范围

主批次 2,425 次模拟中有 552 条分叉路径。共核对 3,349,431,317 笔成交，零次跳过决策。主批次的四线程计时出现 3 笔拒单，单线程组没有拒单。另做 170 次单股逐笔复核，以及 144 次指定旧持仓、432 次快退比例和 123 次高位配对模拟。快退比例包含 144 次端点复验，高位配对也包含 41 次母市场重放。数量统计中包含多次使用同一市场种子的对照与复验，不能当成独立行情。最终版程序另做 5 次检查和 12 次串行计时，其四线程拒单与耗时单列在[报告](dividend-pressure.md#运行开销)。

- Rust 工作区以 `cargo test --offline --locked --workspace --all-features -j1 --no-fail-fast` 检查，469 项通过，3 项忽略。新增策略和归因覆盖买卖成本、费用、部分成交、已挂卖单与撤单相遇、追价上限、无成交和规则切换。
- 两个修改入口的 rustfmt 及相关库与 CLI 目标的严格 Clippy 通过。全工作区格式检查仍报告 `crates/market/src/lib.rs`、`crates/market/src/report.rs` 和 `crates/market/tests/engine.rs` 的既有排版。全目标严格 Clippy 仍报告 `crates/market/src/social.rs` 测试模块后的条目和 `crates/market/src/bin/retail/lab.rs` 的固定长度分块。没有改动这些文件。
- Python 执行 `python -B -m unittest discover -s tools -p 'test_*.py'`，共 134 项，7 项跳过，其余通过。本轮实验脚本的 Ruff 检查与格式检查通过。上一轮的 K 线数据、窗口、策略和反转图也用原测试复核。
- 独立验证新增 128 局，合计 447,104,277 笔成交，零跳过、零拒单，32 组切换前的十股历史完全相同。计时超过预算的记录有 2,474 次。四组共享同一批市场种子，每个分红设置的独立单位为 16 个市场。
- 首次运行参与比例长跑时，多批模拟同时占用处理器，有一局超过 120 秒。保留失败目录以便诊断，降低并行数后在新目录完整重跑该批次，统计只读取完整清单。性能计时与并发跑样本分开。
