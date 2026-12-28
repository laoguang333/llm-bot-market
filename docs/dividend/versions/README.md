# 版本、原局和封存边界

主干的 `--five-world` 会继续演进。下表中的 V1 至 V4 是历史封版或研究阶段，同名命令不能保证重新构建出当时的程序。

| 阶段 | 留下的东西 | 可复现范围 |
| --- | --- | --- |
| [V1 清单](../../../archive/dividend-lab-v1/manifest.json) | 早期私人分红十股与估值期限实验，代码 `b6ded3e` | 对应场景、参数和关键文件校验值 |
| [V2 清单](../../../archive/dividend-lab-v2/manifest.json) | 五股封版，代码 `2508931` | [原场景](../../../archive/dividend-lab-v2/dividend-five.toml)与[原校验脚本](../../../archive/dividend-lab-v2/check.py)。当前程序用 `--five-world-legacy` 可选择冻结阵容 |
| [V3 清单](../../../archive/dividend-lab-v3/manifest.json) | 公开种子大资金实验，代码 `72d65b7` | [比赛与压力实验](../research/open-seed.md)。清单提到的本地数据包需另有原件 |
| [V4 S1 独立档案](../../../archive/dividend-lab-v4-s1-438209/README.md) | 对手识别赛，正式版 `994c413`，逐笔审计版 `3a23b18` | 含现场回放、逐笔材料、源码包和校验脚本。重建全局按档案自身说明执行 |

## 哪些东西需要另找

- 打开本仓库的专题、CSV、图和[离线回放](../replay/README.md)无需重新模拟。V4 的封存资料能独立做哪些核验，以[原清单](../../../archive/dividend-lab-v4-s1-438209/manifest.json)为准。
- 复算当前脚本引用的整局、跨种子分支或指定程序，可能需要 `runs/dividend-lab/` 下的完整逐笔、账户记录、分支目录和特定可执行文件。部分程序会核对哈希和原始命令行。缺原件时先区分复核已发表数据和另开一轮新研究。
- 整理前的原始目录、早期五股实验、旧 PRD 和其他市场完整代码见[仓库快照](../../../archive/README.md)。封版脚本、清单、源码包里的路径属于原版本，主线迁移时不改它们。
- 预设选项 `--five-world-v1`、`--five-world-v2` 是早期五股机制的对照开关。不要按名字把它们当作上表中同编号的 Git 标签。
