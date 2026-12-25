# 五股市场简报

[打开五股同屏回放](dividend-lab/market.html) · [启动五股世界](dividend-market-reproduce.md) · [已有实验记录](dividend-market-notes.md) · [盘口复演](dividend-market-orderbook.md)

4,000 名普通交易者，60 万期，初价均为 12 元。五股分别撮合，持股共用账户现金。**只有 S5 的分红中心从 25 升到 250。** 以下是按股轮换资格的主局 601501。

| 股票 | 关联 | 收盘（元） | 最大回撤 | 期末有资格的持股占比 |
|---|---|---:|---:|---:|
| S1 | 同持 S2 奖励 | 84.64 | −35.61% | 42.74% |
| S2 | 同持 S1 奖励 | 80.77 | −31.29% | 41.80% |
| S3 | 同持 S4 扣减 | 71.04 | −47.77% | 41.18% |
| S4 | 同持 S3 扣减 | 67.42 | −47.06% | 38.23% |
| S5 | 独立 | 140.40 | −35.03% | 50.81% |

- **分红资格会失效。** 每股有 1,200 个名额，从 2,000 个候选户中轮换。主局期末持有 S5 的 3,893 户里，1,198 户有资格。[4 号账户曾连续 902 期五股都没有资格](dividend-lab/market.html#market=rolling-10x-601501&stock=S1&t=28412&id=4&own=28412)。
- **十倍分红怎样影响股价？** 主局 S5 最后 3 万期成交均价是[同开局一倍组](dividend-lab/market.html#market=rolling-10x-601501&stock=S5&compare=rolling-1x-601501&side=center)的 2.91 倍。最急的 30 期跌 13.70%，没有明确止盈成交。把分红增长改成中途两次回落，三个开局共六段回落中，股价五次仍涨，相对其余四股却六次走弱。[五股局部放大](dividend-lab/market/five-rolling-601501.png)
- **止盈会加速部分下跌。** 另开跟踪止盈后，[S5 的 150 户卖出 2,031 股](dividend-lab/market.html#market=trailing-10x-601501&stock=S5&event=burst&side=pressure)，同期跌 5.54%。只去掉这批委托，仍跌 1.75%。这次出现在长期增长之前。增长期间另有 [S4 的 201 户止盈](dividend-lab/market.html#market=trailing-10x-601501&stock=S4&event=profit&phase=lift&side=tag)，同期跌 7.38%，去掉止盈单仍跌 3.71%。
- **瓶颈是接盘能力。** 主局候选户占普通户期末现金的 95.99%。双边做市户人均可用现金从能买五股各 100 股降至各约 2 股。[购买力变化](dividend-lab/market/power-601501.png)
- **新人带钱入场后，现金仍然集中。** 同一开局另启[分段增长、跟踪止盈和择优带资](dividend-lab/market.html#market=inflow-10x-601501&stock=S5&side=shares)，1,596 次补位带入 478.8 万元。[防守户从 500 增至 674，趋势户从 500 降至 365](dividend-lab/market/hiring.csv)。[分红候选户](dividend-lab/market/wealth.csv)期末仍持有普通户现金的 95.77%。

新的 `--five-world` 入口同时启用分段十倍、资格轮换、跟踪止盈、择优带资补位和跨股做市预算。这个组合已通过 400 户、6,500 期的账务审计。上面的长局没有开启新做市预算，其长期效果尚未验证。
