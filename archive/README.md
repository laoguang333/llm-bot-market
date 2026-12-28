# 历史市场与封存版本

主干只开发[五股私人分红市场](../docs/dividend/README.md)。下面六个世界的程序、模型、脚本、原始 PRD、实验和启动器都在整理前的仓库快照中。它们不参与主干构建、回归或后续维护。需要借鉴某段设计时，先说明它能回答当前世界的什么问题，再单独验证。

## 六个旧世界留下了什么

| 世界与历史入口 | 当时怎样造市场 | 可以借鉴的部分与局限 |
| --- | --- | --- |
| 神经网络期货 `neural-market` | 从历史盘口和成交学习委托流，用大量背景账户生成行情，追求 K 线、量和盘口的相似性。 | 可借鉴行情分布与流动性的比较方法。实操中，外观接近仍不足以解释玩家下单后谁会承接、为何承接。 |
| 四周期期货 `retail-lab` | 多周期检索历史片段并制定盘中计划，加入有持仓、成本和行为偏好的交易者，玩家也进同一本订单簿。 | 可借鉴四周期独立收线、手动盘、原局和干预局对照。历史片段如何延续和人群心理都需要额外假设。 |
| 传统股票 `llm-market` | 新闻分层披露，股票和组合分红，闲置费与终局估值引导资金使用。后期继续研究资本分布、派息和策略生态。 | 可借鉴消息时差与策略对照。规则奖励、终局兑付和闲置费都可能直接制造交易需求。 |
| 集中筹码 `inventory-v1` | 把股份集中给四家交易者，其他账户带现金入场，每户有自己的持有合同。 | 可借鉴开局筹码集中度与库存转移的测量。开局持股和合同设置强烈影响卖压。 |
| 单股流动性 `liquidity-lab` | 在一只股票上让普通交易者与大资金相遇，观察大单、排队、成交冲击与恢复。 | 可借鉴盘口压力实验。单股试验无法检验多股换仓带来的联动。 |
| 斗兽市场 `beast-market` | 装备能在比赛中使用，胜负、奖励和消耗改变交易需求。 | 可借鉴可使用资产的需求来源，以及如何区分使用收益和交易收益。比赛规则属于这个世界。 |

早期私人分红十股实验和旧五股方案的完整报告、网页、复现工具也留在快照。主线保留仍在使用的五股研究、测试夹具和[分红封版资料](../docs/dividend/versions/README.md)。封存包内脚本按原路径解释，不能拿主干脚本覆盖。

## 恢复整理前的仓库

- 本地 Git 标签为 `pre-dividend-mainline`，对应提交 `79b87dd64c2fd8694183c9561bb929aa2fae26fb`。该提交包含当时受版本控制的 2,366 个文件。
- 在含完整历史的仓库根目录运行以下命令。它会在旁边建立独立目录，当前主干不切换版本。没有标签时也能用完整提交号。

```powershell
git worktree add --detach ../llm-bot-market-legacy 79b87dd64c2fd8694183c9561bb929aa2fae26fb
```

本机另存一份 `archive/local/pre-dividend-mainline.bundle`，包含该标签及其可达历史，不随主干提交。SHA-256 为 `7E3AFBD1BB40B89E4FB0E0A0B45BF34CB935E8E3AC713F8D8C88DAF378814993`。下面是脱离原仓库恢复的方法，目标目录应当尚未使用。

```powershell
$bundle = (Resolve-Path archive/local/pre-dividend-mainline.bundle).Path
Get-FileHash -Algorithm SHA256 -LiteralPath $bundle
git -c core.longpaths=true clone --config core.longpaths=true --branch pre-dividend-mainline --single-branch $bundle ../llm-bot-market-restored
git -C ../llm-bot-market-restored rev-parse HEAD
git -C ../llm-bot-market-restored fsck --full
```

恢复后先读该版本的 README、PRD 和对应世界的文档。旧的目录、导入关系和复现脚本保持当时的样子。快照不含被 Git 忽略的 `runs/` 原始实验局、编译缓存、外部数据盘或未跟踪文件。某些研究仍需另行保留对应原局。
