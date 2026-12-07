# 第三版期货世界的实验记录

[研究报告](../retail-v3.md) · [离线图表](lab.html) · [Rust 市场](../../crates/market/src/bin/retail-lab.rs) · [训练和统计脚本](../../tools/neural)

## 直接运行

在仓库根目录使用 Python 3.11 以上、Rust 和随仓库提交的权重。单组复跑不需要行情库、PyTorch 或 GPU。输出文件和批次目录请使用新名字。下例最后一行按 PowerShell 7 的参数规则传入 JSON。

```powershell
python tools/neural/activity_replay.py v calibrated 82001 runs/v-event.json
python tools/neural/activity_replay.py v calibrated 83001 runs/v-trip.json '{"qty":300,"minutes":30,"hold":15,"band":0,"joint":true,"peg":true}'
```

每个文件由三部分组成，依次为请求、30 分钟前史和分支。事件记录含静默、单分钟买卖、连续买卖；使用参与度网络的 flow 和 calibrated 还附带四条锁定参与频率的分支。进出实验返回各阶段成交、对照波幅、未平仓量和逐分钟记录。`trace.fresh`、`add`、`reversal` 按发起成交前的净仓位区分从空仓开仓、加仓和反手后新开。成交数组下标 0 为主动买，1 为主动卖。大户挂单被击中时，同时记在散户主动成交和大户净成交中，统计全市场手数只能算一次。

| 字段 | 含义 |
|---|---|
| qty | 正数先买后卖，负数先卖后买。退出只处理实际仓位 |
| minutes / hold | 建仓和退出各自时限 / 中间不下单的分钟数 |
| band | 以训练期分钟振幅中位数为单位的对称半宽。−1 取消实验价带，0 限定同价。保留撮合引擎的模拟价格边界 |
| joint | 两段是否共用最初的建仓起点价。默认每段单独确定 |
| peg | 是否将整笔委托挂在指定价等待，单段结束撤销剩余。仅支持 band 为 0 |
| release | 100 表示按时限均匀释放目标，80 表示在前八成时间释放完，0 表示首个时点就允许成交全部。只影响主动下单 |
| flat | 仅用于全市场固定价格的反例实验，要求 joint 为真、band 为 0 |
| entry / exit | lots 是成交量，passive 是其中挂单成交量，first 和 last 分别存储成交价下界和上界。无成交时两者为零，需要同时读取 lots |

## 实验顺序和保存结果

所有批次都用 Release 模式，每个品种单进程、五品种并行，Windows 20 个逻辑核心共用 10 核亲和性预算。各表列出的墙钟对应一次完整批次，含原始记录写入，不含构建、训练和另算统计的时间。种子编号跨品种共享。同一起点会按实验条件分叉，每条路径不是一个独立样本。

| 阶段 | 种子 | 内容 | 墙钟 |
|---|---|---|---:|
| [参与度和记忆](attention.json) | 77001–77064 | 1,600 个起点，9,280 条路径 | 31.13 秒 |
| [初次进出](pilot.json) | 78001–78064 | 960 个起点，45,760 组执行条件 | 65.46 秒 |
| [执行时限与固定价格](checks.json) | 79001–79048 | 480 个起点，13,440 组执行条件 | 25.94 秒 |
| [无干预长时间运行](stability.json) | 80001–80064 | 4 个配置，每个配置 320 个世界，各观察 480 分钟 | 24.16 秒 |
| [方向校准长时间运行](calibration.json) | 81001–81064 | 3 个配置，每个配置 320 个世界，各观察 480 分钟 | 17.95 秒 |
| [主动开平仓与新区间](responses.json) | 82001–82064 | 960 个起点，7,360 条路径，含锁定参与频率的对照 | 22.67 秒 |
| [校准后进出](execution.json) | 83001–83064 | 320 个起点，各 99 组执行条件，共 31,680 组 | 38.46 秒 |
| [同种子复核](timing.json) | 83001–83064 | 2 个配置，12,800 组，包含与上一行重复的条件 | 31.67 秒 |

[主方案](../retail-v3-plan.toml)中的开发种子 76001–76008 只用来检查实现和校准活跃度截距。开发时条件参与度平均约 128 次，和固定组 180 次相差较大。因此用开发样本的平均决策机会做截距二分搜索，每个品种 9 次，不使用涨跌或大户成败。正式组仍有偏差，77001 组 flow 平均为 152.65 次，82001 组 calibrated 为 184.13 次。两组不能直接当作完全等量的流动性实验。

[执行敏感性](../retail-v3-checks.toml)来自初次进出实验发现的最后一批未成交问题。[长时间检查](../retail-v3-validation.toml)发现长实体之后存在过强的立即回撤，随后加入[方向校准](../retail-v3-direction.toml)，并在 82001 组补跑了锁定活跃度的分支。[最终进出](../retail-v3-final.toml)换新种子验证，看到结果后再对 83001 组做同种子时限和模型对照。后续检查是探索性分析，未做多重检验校正。表内区间按相同种子聚类，以均值加减 1.96 个标准误计算，不包含模型设定、训练数据选择或真实市场的不确定性。

## 重跑批次

生成新目录时使用 `activity_run.py`。汇总使用 NumPy。只有参与度和方向响应汇总需要下面的真实行情特征目录。进出和时限实验可以仅用已保存的权重复跑。交互页面由最终矩阵重新提取 5 个品种 × 64 个种子 × 6 种下单方式，每次提取都检查汇总与复跑相同。`export` 会更新仓库里的 lab.html。

```sh
python tools/neural/activity_run.py runs/new-final final
python tools/neural/activity_report.py runs/new-final
python tools/neural/activity_replay.py generate runs/new-final
python tools/neural/activity_replay.py export runs/new-final
python tools/neural/activity_run.py runs/new-paired paired
python tools/neural/activity_report.py runs/new-paired
python tools/neural/activity_run.py runs/new-pilot replication
python tools/neural/activity_report.py runs/new-pilot
python tools/neural/activity_run.py runs/new-checks checks
python tools/neural/activity_report.py runs/new-checks
```

在本机有 `Z:/期货数据下载` 的快照、DuckDB 和 NumPy 时运行以下命令。长时间检查会在目录中保留每个品种的压缩数组，再次指向已完整运行的目录会重算统计。

```sh
python tools/neural/activity_data.py runs/new-activity
python tools/neural/activity_run.py runs/new-events evaluation
python tools/neural/activity_report.py runs/new-events runs/new-activity
python tools/neural/activity_validate.py runs/new-long runs/new-activity
python tools/neural/activity_validate.py runs/new-calibration runs/new-activity direction
python tools/neural/activity_run.py runs/new-response direction
python tools/neural/activity_report.py runs/new-response runs/new-activity
```

## 训练细节与可选重训

[原有网络](../../models/retail-v2)及 Tick 代理标签、不同账户的风险偏好、1／5／30 分钟量价和 BOLL 等沿用[第二版](../retail-v2.md)。新增[参与度网络](../../models/retail-v3)为每个品种独立拟合的 6 输入、12 隐层单元、1 输出的 tanh 网络。输入为过去 1、5、20 分钟的对数成交量均值和对数振幅均值。振幅含前收盘，目标为下一分钟相对训练期平均成交量的对数。换日、休市、跳分钟或换合约时重置历史窗口。

数据快照为 `causal-main-20261108-v1`。从 2022 年初到 2025 年末有 1,267,707 个训练样本，2026 年上半年 151,202 个验证样本，7–10 月 107,269 个评估样本。模型按验证集均方误差选轮次。后两段在早期研究中已经接触过。2021 年历史窗口未用于训练，用于另一个市场时期的对照。它早于训练期，不构成前瞻测试。

| 按品种预测下一分钟对数成交量的均方根误差 | 上一分钟 | 过去 5 分钟均值 | 网络 |
|---|---:|---:|---:|
| V | 0.904 | 0.837 | 0.811 |
| L | 0.784 | 0.732 | 0.718 |
| PP | 0.794 | 0.742 | 0.731 |
| P | 0.831 | 0.783 | 0.755 |
| BU | 0.571 | 0.520 | 0.490 |

模拟时用第二版静默样本搭建单位换算，训练残差按 256 个分位点抽取。活跃度先取指数并乘以 180，限制在每分钟 30 至 720 次决策机会。前 20 分钟沿用 180。每分钟 30 个大户尝试时点不变，散户挂单仍在 48 次决策后或本人再次观察时撤销。因此活跃期单位时间内的委托寿命会缩短。分支按模拟分钟重新对齐随机数位置，繁忙分支不会提前取走下一分钟的随机包。活跃度不同的分钟里，两边的实际下单人次可以不同。

`fixed` 保留第二版。`memory` 在固定参与度上加个人记忆。`iid` 从训练期边际成交量分布独立抽取活跃度。`flow` 使用有历史条件的活跃度。`adaptive` 同时启用个人记忆。`neutral` 仅关掉 K 线方向输出。`calibrated` 使用[方向权重](../../models/retail-v3-reliability.json)，为本版报告和图表的最终模型。每个预测周期用验证期预测与实际变化的内积除以预测平方和，截到 [0,1]。不会将负相关信号反向交易。零变动预测是附加基准。

如需重新训练，以下命令写入独立输出目录。参与度训练需要 PyTorch，最后一步需要[第二版生成的特征](../retail-v2.md)。模拟默认读取仓库已保存的模型。若要试验新权重，可用新目录直接启动 `target/release/retail-lab.exe models/retail-v2 v runs/new-weights`，经标准输入逐行传 JSON 请求。校准文件应在新权重目录的同级，名为 retail-v3-reliability.json。

```sh
py -3.11 tools/neural/activity_train.py runs/new-activity runs/new-weights
python tools/neural/activity_center.py runs/new-weights
python tools/neural/activity_reliability.py runs/retail-v2 runs/retail-v3-reliability.json
python tools/neural/test_activity.py
```

本轮检查了未来数据隔离、首个事件的窗口边界、分支 FIFO、反手拆分、同价排队、严格价格区间、固定价格下的拒单、私人记忆、随机序列重新对齐、挂单归属和仓位账本守恒。五个品种各取第二版种子 74001，原来九条路径及第三版固定模式的对应路径逐分钟一致。原始行情和批量临时文件仅留在本机。
