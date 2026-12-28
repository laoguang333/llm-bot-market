# 中枢的动机审计与复验

[结论与案例](motives.md) · [中枢识别规则](README.md) · [原局](../intent.md)

## 预测时刻与可见信息

种子 569999045，五股同场。沿用前 330 天拟合，后 165 天检验，末五天统一退出期不用。每根 K 线 5 个开市 tick。此前已经分析过这段历史，未做跨种子检验。

用同一局开启私有决策审计复跑 500 天。逐项比对 bars.json、sessions.json、accounts.jsonl、fund_days.json、roster.json、fund_forecasts.json，六份 SHA-256 均与原局吻合。记录六类方向策略共 115,125,610 次按股评估，前 495 天 114,016,763 次，按人、股、根保留最后一次后为 85,289,644 条。没有把一次评估计作一次实际下单。

| 检验 | 截止时刻 | 正例 |
|---|---|---|
| formation | 第二笔首次出现右邻 | 固定起点和第一笔终点，允许第二笔延长，随后 200 tick 内第三笔首次确认时满足重叠宽度和带内收盘条件 |
| first | 中枢首次确认 | 随后 200 tick 内第一次连续四根收在外沿外，且方向与所问方向相符 |
| attempt | 确认后第 1～37 根中的第一次收出外沿 | 随后三根全部收在同侧外沿之外。首次失败后不因另一次突破而改判 |
| leave | 同一中枢首次确认 | 随后 200 tick 末八根收盘中位数在所问方向的外沿之外 |
| hold | 首次连续四根越界后再过 40 tick | 另等 200 tick，末八根收盘中位数仍在原离开方向的外侧 |

first、leave 各对一个中枢提向上、向下两个问题。没有离开时两个方向都计负例。价格高低按形成全段实际极值，恰好等于边界计区间内。hold 的起点可以晚于原确认后 200 tick。形成和突破是两套样本，完整纳入规则见前篇。

[预测结果](motive-models.csv)逐层加入字段。正则逻辑回归沿用前篇，训练段确定标准化参数，系数惩罚为训练量的 0.02 倍，截距不惩罚。AUC 越大排序越好，Brier 是概率均方误差，越小越好。step_low、step_high 为相对 reference 一栏的 AUC 变化，按五股同期五日块同步重抽 1,000 次，固定模型和测试得分。未计入规则探索、重新训练或不同开局的误差。top_n 取最高约五分之一的候选或方向行，不能当作真实交易胜率。[分股](motive-stock.csv)为同一合并模型在各股的结果。

1. price 使用当时可见的位置、距边缘距离、波动和量价，分别加入折返幅度与两笔重叠密度、完整形态与背景，或突破后的回试。方向按问题统一。
2. book 追加全场主动买卖差、买一抬高和卖一下压的差、撤单引发的最优价变化、成交扫档和新增挂单差。来自匿名化的全量逐笔，不假定普通账户能还原整份账本。
3. roles 追加轮动、订单流、趋势、大户合计、折价和价差组各自的净成交、被动净成交和报价变化。按当时实际任职者归属。
4. private 追加轮动、订单流、趋势和折价账户的仓位缺口、目标方向、偏向变化、风险缩减、仓位上限截断、购买力缺口、打分等。轮动另算固定当前状态、去掉五股趋势项时的分数及其与原分数差。只改打分计算，不用它下单。未读取大户内部目标、真实分红中心或未来行情作为预测输入。表中另列 targets，对照只给量价、匿名盘口和私有目标，去掉按身份拆分的成交和报价。

形成用前两笔和最近四根，离开用全段、第三笔起点后和最近四根，维持用四根越界和后八根。每段左开右闭。私有字段每人每股每根仅保留最后一次参与该方向策略目标计算的记录，按记录平均，未评估不当作中立投票。跨根可以重复出现，不能把目标差累加成尚需买卖的股数。新任经营者另计。方向打分与下单分开，目标在风控和持仓限额之后、容忍区间和分批执行之前记录。实际成交仍按成交账本。

[首次试探](motive-touch.csv)从 2,168 个中枢中取 1,399 个有合格试探的，每个只问一次。另 769 个没有在限时内试探并留下三根观察期。380 个一次成功，另有 324 个首次失败后才出现四根突破。[试探模型](motive-touch-models.csv)使用越界幅度、方向、用时、当根量价变化及可见形态。除量价外只读首根。角色表里 state1、state0、state-1 为上涨、震荡、下跌，side1 和 side-1 为上试、下试。分组是观察对比，没按其他变量配平。

用相同的训练段逐组移除私有字段并重新拟合，保留所有交易字段，分别列出[形成](motive-drop-formation.csv)、[先往哪一侧离开](motive-drop-first.csv)和[首次试探](motive-drop-attempt.csv)。difference 为完整模型 AUC 减去移除该组后的 AUC。不同策略的信号可能重复，不能直接相加。未对多次比较作校正。

[阶段变化](motive-phases.csv)只看 704 个实际突破。以事后方向统一正负，计算每段净额除以本段成交量，再对每个窗口等权平均。center 是中枢全段，last 是确认前含当根共四根，pre 为突破四根的前四根，exit 为突破四根，follow 为随后八根。gap 是轮动目标与持仓之差除以基准仓位，截到 ±3 后求平均。bias 为锁定方向均值，momentum 为原评分与去趋势评分各除以门槛后的差值均值。各阶段均按分组汇总，不能把组的变化当成一个人的转向。

## 盘口如何归因

[同人追踪](motive-people.csv)按每次成交的实际经营者归属，换人后另计。每人先算两段净买，统一为顺突破方向为正。只保留突破四根内净额为正的轮动户，再按形成期净额分为 opposite、flat、same。flat 含没成交和净额为零。people 为人次，同一人在不同窗口重复出现，shares 为这批人的净额之和。没有扣减其他方向交易者的净额。不同窗口等权的阶段表和这里按股数加总的表口径不同。

[S4 个案](motive-case.csv)逐笔列出 T18154 至 T18439 轮动户 101 的成交和偏向切换，另列 T18421 订单流户 54、64 的决策和主动成交。成交 net 以买入为正，价格单位分。每根收盘自 T18199 起列出。时间相同的记录按决策、成交、收盘排列，只保留成交之间的撮合次序。

[后段 704 例](motive-cross.csv)和[早段 36 个分支对应的原局](motive-fork-cross.csv)分别列出。先固定第一次连续四根收在外面的窗口，找其中第一根内首笔越外沿的实际成交。取其被动一侧，向前找该侧最优价最近一次由界内或空档变到界外的事件。前面可能还有失败的越界，不能称作全段首次触价。actor 是改变报价的账户所属策略，taker 和 maker 才是这笔成交两方。before 为零表示该侧曾空。只有同 tick、同席位、同股票确有方向目标记录时才解释下单方向，保留未覆盖记录。

- hit 表示某档被成交消耗后最优价越界，post 表示有新报价，cancel 和 pull 分别为撤单和移除。along 为 1 表示首笔成交主动方与离开同向。
- move_shares 是改变最优价的事件股数，hit_shares 是首笔越界成交股数。center_ 为该任账户在中枢内最后一次目标记录，switch_ 为确认后到改变报价前含当次、最近一次转到突破方向的策略偏向记录。空白表示没有匹配。204/704 次缺少对应的方向记录或为撤单移除，保留为 unobserved。opposite_quote 表示在空的一侧挂出了与离开方向相反的单。
- held_shares、neutral、target 为当前、基准和目标股数。score、threshold、income_only 以基点尺度记录。轮动按自己的收益估计和五股相对排名打分，收入估计也受价格和持有门槛影响。income_alone 表示去掉趋势项仍过同方向开仓阈值，needs_trend 表示去掉后不过。两者都要求目标沿该方向越过基准、当前打分过阈值。restore 表示目标没有越过基准。latched_or_scaled 表示当前未过开仓阈值但目标仍偏离基准，可能有保留原方向等原因。other 表示目标方向不支持该动作，unobserved 表示无对应记录。未从成交推断心理动机。

## 分支设计

共复核 1,368 条路径，含 1,008 条干预与 360 条原局及复原对照。只有 36 个第一笔时点和 36 个突破时点。

从第 11 天起，按形成前涨、震荡、跌和两种方向分六格，每格最早六次，每股每天最多一次，去掉同时刻重复，要求同日有完整 320 tick。每个时点先跑原局，再跑限制，最后恢复同一快照重跑原局。核对原局和复原路径、五股历史逐笔、窗口前缀、开仓与结尾持股、主动卖出和盘口变化。试验席位不下单，普通户和大户继续观察和决策。只拦目标股一侧的新订单，原挂单仍能成交和撤销。计入其他人的全部后续反应。每个分支都与自己的原局配对，不把路径条数当样本量。

- [第一笔](motive-turn.csv)只要求第一笔出现右邻，不预选随后会形成中枢的情况。固定原起点，后来极值可以修订。暂停 40 tick，观察 320 tick 内是否确认三笔以及达到密度门槛。此处时钟从第一笔首次确认后开始，和 formation 从第二笔确认后起算的 200 tick 不同。side 是预期折返方向。move40、move200 为相对分支起价顺折返方向的变化，单位分。
- [短暂停单](motive-leave.csv)只选原局已发生的连续四根突破，起点取第一根之前的收盘，必须在外沿之内。分别在第 1～20 或 21～60 tick 操作。[持续停轮动](motive-persist.csv)、[持续停订单流或大户](motive-peers.csv)、[同时停多组](motive-joint.csv)都覆盖第 1～260 tick。side 是原突破方向，order 与其相等表示停同向单。first 要求最初四根全在原方向之外，held 看第 60 tick 收盘，final 看第 221～260 tick 收盘中位数，move20、move60 是相对原外沿顺突破方向的距离，单位分。both 指轮动及订单流，all_three 再加三家大户。每次买卖两侧分开测试。

## 复算

需本机 V4 原局 official、formation 的核验逐笔和分组归档、sell-study/reference 的五股原局逐笔。输出目录在 runs/dividend-lab/intent/center-study。已有实验只需读取，手动生成时用新目录。下面按首次生成顺序列出，普通构建不含动机记录代码。

```powershell
$env:OPENBLAS_NUM_THREADS='1'
python -B -m script.dividend.experiment.center.study
$work='runs/dividend-lab/intent/center-study'
cargo build --locked --offline --release -j 4 -p cli --bin dividend-lab --features dividend-motive-audit
Copy-Item target/release/dividend-lab.exe "$work/motive.exe"
& "$work/motive.exe" --five-world --learners 800 --ticks 600000 --threads 1 --seed 569999045 --audit --fund-size 30 --fund-rotation 0 --fund-intent --output legacy --motive-audit --out "$work/motive"
cargo build --locked --offline --release -j 4 -p cli --bin dividend-lab --features dividend-branch-audit
Copy-Item target/release/dividend-lab.exe "$work/fork.exe"
python -B -m script.dividend.experiment.center.motive_forks --launch
python -B -m script.dividend.experiment.center.motive_trace
python -B -m script.dividend.experiment.center.motive_cross
python -B -m script.dividend.experiment.center.motive_link
python -B -m script.dividend.experiment.center.motive_case
python -B -m script.dividend.experiment.center.motive_models
python -B -m script.dividend.experiment.center.motive_summary
python -B -m script.dividend.experiment.center.motive_phases
```

已有分支去掉 --launch。只跑量价与成交对照可给 models 模块加 --actions-only。运行原始审计需保留充足磁盘空间，逐次私有决策落在本机实验目录，不写入交易策略或普通行情。
