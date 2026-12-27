# S1 两次回到 23.97 元，成交方向相反

[看图与盘口解读](index.html) · [多周期复盘](replay.html) · [原图 PNG](rebound.png) · [前后走势与 MACD](s1.png) · [版本和校验清单](manifest.json)

**私人分红市场 V4，五股原局，第 365～366 天。** 市场从 26.07 跌至 23.58，反弹中两次打到 23.97。第一次是卖方往下打，第二次是买方把低挂的卖单吃掉。单看两根 K 线的最低价，分不出这两种过程。保留这个案例，是为了研究资金怎样在同一价位换手，又怎样离开中枢。

![S1 原图，5 tick 全景、1 tick 局部和累计净买入](rebound.png)

## 看图时先分清三个问题

1. **谁主动成交？** T438347 撤买后，轮动户向买一卖出 6 股。T438402 买一曾落到 23.85，价差户把卖一降到 23.97，北辰买入 10 股，再买 23.99 的 8 股。6 和 10 只算 23.97 元的成交，两根 1 tick 总量分别为 34、71 股。[委托原序](data/touches.csv)中看各 tick 的第 9～10、47～65 条。成交行的 `rest_side` 是挂单方，`actor` 是主动方。
2. **筹码到了谁手里？** 以 T438390 收完为零，至 T438442，三家大户净买 1,230 股，轮动组净卖 1,253 股，其中轮动组直接卖给大户 655 股，反向为零。两组净额还包含与其他人交易的部分。[逐 tick 数据](data/ticks.csv)和[分段账本](data/s1-flows.csv)均以分、股计，分段左开右闭。
3. **离开了哪一层中枢？** T438486 回踩 24.26，守住小中枢 24.07～24.23，仍在原中枢 24.10～24.48 内。T438541 回踩 24.68，已在两层上方。到 T438699，连续四根 5 tick 收在 26.07 以上。可在复盘中按「5 / 1 tick 对照」，再按「回到观察点」从 T438442 往后看。

## 这段是怎样找到的

三家大户潮汐、北辰、回澜与 800 个普通账户、4 个研究席位同场，共 807 户。五股同时交易，只有 S5 的分红中心升至十倍。这里看的是零外部干预的 S1 原局。后续研究的第 367 天 22.03 元属于另一条干预路径。

先跑满 500 天，再用前 495 天的五股 5 tick K 线筛选。以相邻八个转折点为候选，要求下跌至少 5%，三笔重叠，至少一半中间收盘在重叠带内，跌破两低后反弹回到带内或更高，回踩守住最低价。再要求低点后 140 根内回踩完成并连续四根收在前高以上，180 根内未再触底，末 20 根收盘中位数高于前高。逐项条件见源码中的 `dividend_swing.screen`。

**全部条件只筛出这一段。** 它用到了后续收盘，不能据此估计实时见底概率。再放大到 1 tick，选持续离开 24.48 前最后一组有重叠的下、上、下三笔。两层均按各自周期的三笔重叠近似划分。

原局 T 从 0 起计，每天 1,200 tick，开市 960，休市 240。23.58 的真实成交在 T438207，所属 5 tick 收线在 T438209，因此用 438209 命名。上图覆盖 T437575～438704 共 178 根，局部 T438315～438549 共 235 格，保留两格无成交时隙。5 tick 的第二次 23.97 收线为 T438404，1 tick 实际成交在 T438402。

## 版本与参数

档案标签为 `dividend-lab-v4-s1-438209`。可以整目录复制，脚本只读本目录封存材料，输出写入新目录。无须原仓库、当前分支或历史 `runs`。

正式赛和逐笔版分别打了 `dividend-lab-v4-s1-438209-market`、`dividend-lab-v4-s1-438209-audit` 两个源码标签。[封稿记录](data/draw.json)中的 `base` 是合入三席前的开发起点，`release` 是上一届。复验本局请用下表列出的提交。

| 用途 | Git 提交 | 归档内容 |
|---|---|---|
| 正式赛 | `994c413` | `sources.zip` 内的 `official/`，在 `9e34248` 上合入三席封稿 |
| 逐笔复验 | `3a23b18` | `audit/`，额外记录五股委托事件和被动成交账户 |
| 发现与画图 | `4de5cc0`、`a1223c7` | `analysis/tools/`，两个提交的选段程序相同 |
| 多周期复盘 | `71c6b98` | 原版单文件 [replay.html](replay.html)，另有六个观察入口 |

场景为 [dividend-five.toml](data/dividend-five.toml)。**命令行覆盖模板里的 6,000 tick 和种子 552001。** 不要截短到第 366 天，较短的总期限会改变交易日历与退场安排。完整启动参数见两个原始摘要的 `args` 字段和 [manifest.json](manifest.json)。

在解压后的 `official/` 根目录可按下列命令复验正式赛。用 `audit/` 编译时，按清单的审计命令额外启用 `--liquidity-audit`，详细账本才能区分主动方和挂单方。

```powershell
cargo build --locked --release -j 3 -p cli --bin dividend-lab
.\target\release\dividend-lab.exe --five-world --learners 800 --ticks 600000 --threads 1 --seed 569999045 --audit --fund-size 30 --fund-rotation 0 --fund-intent --out ..\new-official
```

## 在独立档案目录中复现

直接打开 `index.html` 看介绍，打开 `replay.html` 看盘。下列命令按需选用。前两条只用 Python 标准库。选段和绘图在本机用 Python 3.14.10 验证，可在独立环境中运行 `python -m pip install -r requirements.txt` 安装[固定版本的依赖](requirements.txt)。

```powershell
python -B reproduce.py check
python -B reproduce.py orders T438402
python -B reproduce.py scan
python -B reproduce.py draw new-drawing
```

- `check` 从 [orders.zip](orders.zip) 里的期初 28 档买卖盘开始，按 47,721 条订单事件逐步更新挂单，复核 T437575～439349 共 1,295 个开市 tick 的最优报价、近端买盘、量价和资金。期间共成交 10,121 笔。
- `orders` 后接开市时刻，输出该 tick 的原序 CSV。价格单位为分，账户号和任期共同标识交易者。第二次的主动买入在第 63 条。也可解压 `orders.zip` 直接看表。完整价位的期初汇总不含每笔挂单的排队顺序。
- `scan` 从 [five.npz](five.npz) 重筛五股。数组 `bars` 为 5 股 × 96,000 根 × 8 列，依次是开、高、低、收、成交量及潮汐、北辰、回澜各自净买量。保留 500 天，筛选排除最后 5 天。
- `draw` 从 CSV 重新划分两层价带和资金曲线，输出 `new-drawing/rebound.png`。重新绘图不会覆盖归档原件。

若要从第一个 tick 重跑并重新得到原图，**只需选择下面的审计命令**。单独复验当时的计分局才需要 `official`。

```powershell
python -B reproduce.py audit new-audit
python -B reproduce.py official new-match
```

脚本解出指定版本，按原参数运行。审计版会从五股重新选段，从订单还原 `ticks.csv`、`touches.csv`，再从首日累积挂单还原窗口开始时的盘口 `opening-depth.csv` 和窗口内的委托 `orders.csv`，重画到 `new-audit/figure/rebound.png`。已有 Cargo 缓存可加 `--offline`。审计版单次输出约 4.48 GB，另需构建空间。

已有完整结果可直接用 `python -B reproduce.py verify 结果目录`。解压独立账本包后，用 `python -B reproduce.py extract 账本目录/result new-figure` 从订单重画，不再跑市场。

### 如何判断复现成功

**2026-12-27 已从两份源码分别编译，按原始参数各跑满 500 天。** 正式赛的 16 份文件、逐笔版的 26 份文件均与各自的历史原件逐字节一致。从新账本重建的 480,000 根 K 线和三席净量全部吻合，原条件仍只选出这一段。逐 tick 数据和两次触价记录逐行一致，期初 28 档盘口、47,721 条委托事件及重画的 `rebound.png` 均与原件逐字节一致。记录见 [manifest.json](manifest.json) 的 `reproduction` 项。新编译程序本身的 SHA-256 与历史程序不同，D 盘另存了两份历史程序。

正式赛共 24,176,436 笔成交，审计 484,200,000 个账户 tick。逐笔版多出的 10 份文件记录五股委托和成交对手。摘要单独比较，参数按名称匹配，排除输出路径、运行耗时和超时计数。`ticks.csv` 和 `touches.csv` 允许不同平台换行。PNG 分别报告文件一致、像素一致或像素有差异。

验证环境为 Windows 10 x64、Rust/Cargo 1.100.0、MSVC、Python 3.14.10、NumPy 2.5.4、Matplotlib 3.11.2、FreeType 2.14.3、微软雅黑。Python 3.11 以上可做基础校验。首次编译需要 Rust、链接器和 Cargo 依赖，重画需要相应 Python 包和字体。字体与渲染环境变化可能影响像素。原图和离线复盘随包保存，不依赖这些工具。

### 如果原实验目录已清理

本机另存于 `D:\llm-bot-market-data\archive\dividend-lab-v4-s1-438209\`。日常只要 `S1-23.97.zip`。完整原始账本单独放在 `V4-ledgers.zip`，包含审计原件、正式赛摘要和封稿依据。两版相同的 16 个文件只存一份。两包均保存在本地，复制给下一位研究者时记得其中含参赛策略源码。

**离线恢复。** D 盘的 `S1-23.97.zip` 另含两份原始 Windows x64 程序、11 个 Python 安装包和 44 个 Rust 依赖。解压后，使用已安装的标准 CPython 3.14 x64，在 PowerShell 执行以下命令。最后一行用原始逐笔程序重跑，若只重画已保存的图，执行到倒数第二行即可。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --find-links wheels --require-hashes -r wheels/requirements-win314.txt
.\.venv\Scripts\python.exe -B reproduce.py draw new-drawing
.\.venv\Scripts\python.exe -B reproduce.py audit new-audit --binary windows/audit.exe
```

复验原计分局可用 `official new-match --binary windows/official.exe`。程序启动前会核对 SHA-256。需要从源码离线编译时，将 `--binary windows/audit.exe` 换成 `--offline`，脚本会将 `cargo-vendor.zip` 放入本次新建的源码目录。Python 解释器、Rust/MSVC 工具链、系统字体由本机提供。

从本地 Git 独立导出这个档案，无须切换分支。Git 版带源码，不带 Windows 程序或完整大账本。

```powershell
git -c core.autocrlf=false archive --format=zip --prefix=S1-23.97/ --output=S1-from-git.zip 'dividend-lab-v4-s1-438209:archive/dividend-lab-v4-s1-438209'
```
