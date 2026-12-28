# 离线回放

| 入口 | 适合查什么 | 使用范围 |
| --- | --- | --- |
| [三家大资金与五股行情](funds.html) | 切换历届对战、股票、日线和预测对照 | 保留[回放脚本和数据](../../../script/dividend/replay/web/)及仓库内的图表库 |
| [S1 原局独立回放](../../../archive/dividend-lab-v4-s1-438209/replay.html) | 两次在 23.97 元成交前后的盘口和走势 | 封存时的独立 HTML，和[档案](../../../archive/dividend-lab-v4-s1-438209/README.md)配套 |
| [追加研究回放](../research/episodes/v4-s1-438209/replay.html) | S1 案例及 S2、S3 的破底回收，切换周期比较 | 后续研究版，保留原图与分支的差别 |
| [S1 卖盘与回补](../research/sell/s1-detail.html) | 每一时段的价格、成交和外部卖单 | 使用[逐笔数据](../../../script/dividend/replay/web/s1-data.js)和仓库内的图表库 |

从文件管理器打开对应 HTML 即可在本机查看。页面引用本地脚本时，应保留仓库相对目录。只需要一个可单独携带的对战页面，可从已有五股审计局导出。

```powershell
python -B -m script.dividend.replay.funds runs/dividend-lab/example --html runs/dividend-lab/example/funds.html
```

该示例需要已有 `--output legacy --audit` 对战记录。普通 `market` 文件未保存逐户审计数据，不能据此补出交易者的真实意图。
