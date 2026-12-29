# 开发阶段的公开行情诊断

A30 制度复核后可以另行生成更新的公开行情，仍使用相同的 3 个开发种子。校准版保留用于检查长期行为相似性。以下命令应按顺序执行，各轮 screen 用各自的行情文件，不能直接比较不同环境中的持仓向量。

~~~text
python -B -m script.dividend.league_diagnostic.probe --round 30 --revision fa651b099dad627608aa2d68ed99bbc8c873501c --amplitude 42 --center 50 --root runs/evo/probe30
python -B -m script.dividend.league_diagnostic.signals --root runs/evo/probe30
python -B -m script.dividend.league_diagnostic.screen 30 --root runs/evo/probe30
~~~

只为缩短开发反馈，所有入场判定都由 [league.py](../league.py) 在实时撮合的独立种子上完成。开发数据与验证分开。使用 Python 3.11 以上、Rust 和 numpy，从仓库根目录运行。首先人工审查提交的函数体，之后才可编译。

~~~text
python -B -m script.dividend.league_diagnostic.probe
python -B -m script.dividend.league_diagnostic.signals
python -B -m script.dividend.league_diagnostic.screen 21
python -B -m script.dividend.league_diagnostic.screen 22 runs/evo/inbox/a22.txt
~~~

probe 只需运行一次。将校准版 61b6b4e 的源码导出到新的 runs/evo/probe 目录，编译单独的 public-lab，从开发种子 811–813 的 A20 市场提取每开市 tick 第一份可见行情。每条记录包括 tick、股号、滚动市价、末笔、两侧最优价与前两档量以及最近可见成交摘要。无身份、账户、资格、分红信号和隐藏状态。5 股 × 32,400 个开市 tick，15 个小端 i64 字段。原始文件不入库。

signals 只在历史样本上统计条件变化。以当时卖一买进一股，以指定间隔后的买一卖出，双侧各扣一分，限两端连续开市且价差一至三分。时间窗重叠，成交量、等待和自身冲击均未建模。未来变动只作事后诊断，不回流至策略。三局中，中价超过滚动市价 8 分时，100 tick 后扣费均值为每股 +26.77 分，低于 8 分时为 −44.64 分。30 tick 中价涨超 12 分时，同口径为 +20.31 分。仅描述开发场景。

screen 无文件参数时读取该轮已录取的策略，提供文件时读取已审查的候选。用固定的 8 组错峰窗口、简化挂单穿价规则和历史报价估算走势，没有逐笔排队及市场反馈。每列依次为第一天、第四天和期末平均收益百分数、户均最大回撤百分数和户均成交股数。每 30 tick 记录持仓市值相对初始净值，剔除最初 240 tick，按三局、时刻和股票展开，报告同一诊断数据下与此前已回放策略的最高相关性。相似只触发检查，审查经济假设、入场、退出、仓位与实际成交后再判断是否重复。未达到正收益的候选可以在开发阶段退回。回放结果永远不能用于录取。
