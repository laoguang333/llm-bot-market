# 私人分红股票世界 · 第二版封板

2026-12-26　·　Git 标签 `dividend-lab-v2`　·　引擎与策略 `2508931`

[五股 500 日日线](dividend-lab/market/open-601501.png) · [封版场景](../archive/dividend-lab-v2/dividend-five.toml) · [参数与文件指纹](../archive/dividend-lab-v2/manifest.json)

**封版程序使用 `--five-world`，当前程序重放本版时改用 `--five-world-legacy`。** `--five-world-v2` 仍指早期分红回流实验。五股同时交易，只有 S5 的分红中心从每日每股 0.03 元升至 0.30 元。各股资格独立轮换，分红归有资格的持有人。保留分时交易、个人出入金、新人带现金或股票入场，以及部分亏损者撤单等待回升的选择。

封版主局显式使用 800 个普通账户，另有 4 个特殊席位。省略 `--learners` 时默认有 4,000 个普通账户。本次核对了 500 日主局原始结果，共 41,425,718 笔成交。另用封存程序重放 21 日审计局，共 971,738 笔成交，13 份结果文件逐字节一致。

## 查看和重放

Windows 运行包解压后，在含 `START-HERE.txt` 的目录运行 `python -B archive/dividend-lab-v2/check.py baseline` 即可核对随包主局。仅有 Git 仓库时，可另建工作目录编译封版源码。

```powershell
git worktree add --detach ../dividend-lab-v2 dividend-lab-v2
Set-Location ../dividend-lab-v2
cargo build --release --locked -j 4 -p cli --bin dividend-lab
```

以下命令适用于运行包和上述封版工作目录。使用当前源码时，把两处 `--five-world` 换成 `--five-world-legacy --output legacy`。每次重跑使用新输出目录。

```powershell
.\target\release\dividend-lab.exe --five-world --learners 400 --ticks 25200 --threads 1 --seed 601501 --audit --out runs/audit-601501
python -B archive/dividend-lab-v2/check.py runs/audit-601501

.\target\release\dividend-lab.exe --five-world --threads 1 --learners 800 --seed 601501 --ticks 600000 --out runs/replay-601501
python -B archive/dividend-lab-v2/check.py runs/replay-601501
```

校验依据是封存的 Windows 程序和单线程结果。摘要比对排除命令行、耗时和超时计数，其余列入清单的文件按 SHA-256 逐一比对。跨平台重编译或多线程运行可能产生不同结果。
