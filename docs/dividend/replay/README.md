# 离线回放

## 五股复盘看板

在仓库根目录安装[研究依赖](../../../script/README.md)后运行。第一条会新开一局，后续命令只读取已有数据。每次默认在 `runs/dividend-lab/` 下生成一个新的独立 HTML。用支持 gzip 解压的现代浏览器打开，数据和图表库都在文件内。

```powershell
python -B -m script demo --board
python -B -m script board runs/dividend-lab/first --open
python -B -m script board runs/dividend-lab/first runs/dividend-lab/sample --days 30
python -B -m script board --latest --stock S3 --days 60 --open
python -B -m script board runs/dividend-lab/columnar/v4-s1-438209 --days 60 --open
```

- 可选一个或多个原局目录、`summary.json` 或[历史列式缓存](../architecture/storage.md)。`--latest` 和 `--seed` 使用已登记的只读索引，可用 `--db` 指定索引。同一种子有多局时改用目录。Windows 可把目录拖到[打开复盘看板.cmd](../../../script/launcher/打开复盘看板.cmd)，直接双击会打开索引中最新有行情或逐笔的局。
- `--at 438402` 设置首局打开时刻，仍可往后看。其他局独立定位到各自的案例或收盘，允许混合不同时长和日历。`--through 438402` 对所有局生效，只打包截至该时刻的行情和逐笔，去掉案例标注。它保留研究用的来源和账户身份，不能给 bot 当作公开观察。
- `--days N` 限定显示天数。默认取最近 N 日，指定定位点或有案例锚点时取附近 N 日。指标先在原局前史预热，再裁剪。逐笔默认每股最多 2,160 个开市 tick，用 `--book-ticks N` 调整，设为 0 可减小文件。`--html 路径` 只写新文件。

### 看同一刻的三个周期

默认同列显示 **10、60、360 tick**。每日从开盘重新计时，新局 T0 至 T1079 开市，可容纳 108、18、3 个窗口，下一日从 T1200 开始。旧局按摘要中的原日历对齐，开市 960 tick 时最后一根 360 tick 标为 240 tick 短柱。整段无成交不造价，模拟中途截止不补收线。

三图共享回放时刻，各图单独缩放和平移。悬停联读，点击 K 线回到收盘。左右方向键按上方选定周期推进或回退，按住 Shift 移动一个开市 tick。每张图只用该时刻已经收线的柱。可单独切到日线、原始粒度或逐笔覆盖内的 1 tick。MACD 默认为 24、52、9，支持 12、26、9。价格为元，MACD 为分，成交与净买入为股。

### 从价格回到成交

在「相邻两根对照」中点击有买卖方向的最低价。第一张图会临时切到 1 tick，右侧高亮首笔触价的成交。点「返回对照」会恢复点入前的时刻，方便接着查另一根。

在 V4 样例选 S1 和「第二次 23.97」。下方两根 60 tick 柱分别在 T438359、T438419 收线。点左侧最低价回到 T438347，轮动户主动卖 6 股。点右侧最低价回到 T438402，北辰主动买 10 股。两笔只隔 55 tick。**单笔主动方向与整段净买入是两种读数**，这两根里轮动户分别净买 929 股、净卖 512 股。仅凭低点的一笔成交无法认定整段由谁推动，更无法确定交易动机。

| 保存内容 | 能看到的证据 |
| --- | --- |
| 默认 `market` 或 `research` | 行情、成交量、分组净买入，包含主动和被动成交 |
| 加 `--record-book` | 实际逐笔、主动买卖差、改变最优报价的事件。缺少任期记录时，普通户只显示账户号 |
| `full` 或带身份的历史缓存 | 按成交时的任期核对双方，计算轮动户和三家大资金直接互为对手的数量 |
| 仅 `summary` | 显示收盘汇总。另存逐笔时只能从摘录内完整覆盖的窗口恢复行情和指标 |

没有记录用「—」表示。历史 V4 的逐笔只覆盖 S1 的局部区间。可在「数据与口径」查看具体时段、版本和摘要指纹。生成看板无需开审计，也不改变撮合、结算或 bot 决策。

### 复用相同的聚合口径

新研究可以直接使用 [Source.periods](../../../script/dividend/market/history.py) 和 [周期与指标](../../../script/dividend/analysis/periods.py)。输入为保存了 `bars.parquet` 的原局或缓存，返回按周期分组的数组。字段由 `COLUMNS` 定义，时间是原局收线 tick，价格为分，数量为股，缺少的流向列加掩码。

```python
import duckdb
from script.dividend.market.history import Source
from script.dividend.analysis.periods import macd

source = Source.read("runs/dividend-lab/first")
with duckdb.connect(config={"threads": 2}) as con:
    bars = source.periods(con, "S1", through=1079)
dif, dea, histogram = macd(bars[60][:, 4])
```

## 专题回放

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
