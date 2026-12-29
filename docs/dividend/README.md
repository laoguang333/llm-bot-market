# 五股私人分红世界

研究从一件可以核对的事开始。一个账户今天如果多持一股，下一期到底多收还是少收多少钱？再往下追，才能分清它为什么愿意出价、是否真的成交，以及这笔交易怎样改变别人的机会。

[快速运行](../../README.md) · [产品需求](../../PRD.md) · [设计与表里象](design/README.md) · [引擎和账本](architecture/README.md) · [策略与权限](bots/README.md) · [脚本](../../script/README.md)

## 按问题查研究

| 想弄清楚的问题 | 可以直接看的材料 |
| --- | --- |
| 只有普通分红户时市场是否成交，如何设置同席位对照 | [固定名单实验](research/evolution.md) |
| 同一时刻在 10、60、360 tick 上怎样表现，最低价是谁主动成交 | [五股复盘看板](replay/README.md) |
| 中枢为什么出现，怎样离开、回试和迁移 | [行情分类和干预对照](research/center-study/README.md) |
| 轮动户前面在卖，为什么后来又补买 | [跟踪 S4 的 101 号账户](research/center-study/motives.md) · [动机记录方法](research/center-study/motive-method.md) |
| 什么样的背离容易反弹 | [MACD 背离](research/macd.md) · [成交与背离的形成](research/formation.md) · [退出和再入场](research/reentry.md) |
| 三买拉升能守住多少，长跌再砸会不会反弹 | [流畅拉升与打压](research/wave/README.md) · [逐例对照](research/wave/index.html) |
| 逆势和顺势哪种更容易，节奏与用量有何影响 | [顺逆势配对实验](research/wave/trend/README.md) · [原局、顺势、逆势三图联动](research/wave/trend/index.html) |
| 同样的钱能推多远，停手后是否站稳 | [八个开局的同额买入](research/buy-study/README.md) · [区间下沿、上沿与突破](research/buy-study/ranges/README.md) |
| 没有固定配对的股票为什么也有关联 | [共同收入与跨股交易](research/buy-study/ranges/links.md) |
| 大额卖单能否压住涨势，谁来承接 | [卖出与回补成本](research/sell.md) · [S1 谁接走了卖盘](research/swing.md) |
| 三家大资金如何交易和判断对手 | [公开种子对战](research/open-seed.md) · [对手识别](research/intent.md) · [资金回放](replay/funds.html) |

## 沿一个案例看证据

先看 [S1 两次回到 23.97 元的原图和盘口](../../archive/dividend-lab-v4-s1-438209/index.html)，再看[中枢与买卖双方](research/episodes/v4-s1-438209/centers.md)、[分支演化](research/episodes/v4-s1-438209/evolution.md)和[跨股破底回收](research/episodes/v4-s1-438209/bottom-context.md)。[离线回放说明](replay/README.md)列出了独立档案和继续研究的版本。

## 想自己做实验

先读[研究方法](research/method.md)和[操盘实验](manipulation/README.md)，再选[保存档位](architecture/storage.md)。表格和图保留在各专题旁边。批量复算所需的原始局通常在本机 `runs/dividend-lab/`，下载源码不会自动获得全部原局。

[分红世界版本与复现边界](versions/README.md) · [六个归档世界的设计](../../archive/README.md)
