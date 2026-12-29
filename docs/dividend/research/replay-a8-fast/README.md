# A8 首版 fast 纯挂单失败实验：源代码复现材料

此文件夹是历史反例的独立复现材料，**未注册进最终 A1–A10 的可执行策略**。最终 A8 是另一种主动成交策略。首版 fast 的冻结源码和专项测试均从 `runs/a8/first/` 复制入补丁，监控方已将补丁应用到精确基线的独立临时目录，并逐字节验证重建源码及测试；未重新执行历史 60000 tick 模拟，因此这份源代码复现材料不等于新一次行为复验。

## 基线、工具链和校验

- 基线远端 A7 验收提交 `64f840fb3b8e7c4931eacbb34d55b7b20b8d6404`，与原本地 `0a8e3086338fd639fbc3c6fdc7da64a7f9a52498` 同 tree `9b251e4bde86bde1d2ac37af0f58de9fd9f5833c`；原始记录的 revision 为本地基线加 `-dirty`。
- 原始冻结源码 SHA256 `2b9e71e6f0bc40073c026adc1fd5e43316c2e43cd584fb57086a0a9eb8dc5031`，测试 SHA256 `d7ce8f78fee7b41132d8e0ca720617d967a11f7a23a033edaba5d8510bedc769`；原冻结 Linux 二进制 SHA256 `d0400ffbdf9ec0dfed3acd56dc33da89be9ccb91886b86c3abda49bf8f759268` 与开发记录一致。不把二进制当作其他 OS 的可执行交付。
- Cargo.lock 的 Git blob 为 `dd2b4e4fa4df2605749c8cb2d90421a9f531243a`。原云端工具链 Rust 1.101.0 (4fe83d837, 2026-12-22)，Linux x86_64，release locked 构建。不同平台与编译器的二进制摘要不要求一致。保存 [input.toml](input.toml) 的 SHA256 `83e269585ca9b85e8a3be4ddb2ccc1adb96a9698e99e28db626d1c264c1ad9dd`，是两臂输出中相同的原始配置快照。实际 60000 ticks、账户数和策略由命令行覆盖，不能把快照里 6000 的缺省值视为运行长度。

## 只在独立工作树中复现

在已获取最终实验分支的仓库执行（Bash）：

```bash
git fetch origin experiment/dividend-bot-evolution
git show origin/experiment/dividend-bot-evolution:docs/dividend/research/replay-a8-fast/fast-maker.patch > /tmp/a8-fast.patch
git worktree add --detach ../llm-bot-market-a8-fast 64f840fb3b8e7c4931eacbb34d55b7b20b8d6404
cd ../llm-bot-market-a8-fast
git apply --check /tmp/a8-fast.patch
git apply /tmp/a8-fast.patch
cargo build --release --locked --bin dividend-lab
python -B -m script.dividend.experiment.evolution runs/fast-full --seed 552001 --learners 4000 --ticks 60000 --audit \
  --cohort a1:200 --cohort a2:200 --cohort a3:200 --cohort a4:200 \
  --cohort a5:200 --cohort a6:200 --cohort a7:200 --cohort a8:200 \
  --control runs/fast-full-hold
python -B -m script.dividend.experiment.evolution_risk runs/fast-full
python -B -m script.dividend.experiment.evolution runs/fast-small --seed 552001 --learners 800 --ticks 60000 \
  --cohort a1:40 --cohort a2:40 --cohort a3:40 --cohort a4:40 \
  --cohort a5:40 --cohort a6:40 --cohort a7:40 --cohort a8:40 \
  --control runs/fast-small-hold
```

若是浅克隆且基线提交缺失，请先获取基线历史；Windows PowerShell 可用 `git show ... | Set-Content` 但应避免编码变换，建议 Git Bash 或从 GitHub 下载原始 patch；Windows 可执行与 Python 依赖按仓库既有安装方式处理。其他开发种子为 615823、774391，小局同理。完整局 seed552001 原结果 −57.43%（hold +24.53%）、回撤 63.02%，小局 seed552001 +23.21%，首版三个小局排名第一。原始失败数据及二进制已保留在开发机器，未将大批原始数据提交到 Git。这份补丁只用于反例，不要应用到最终 A10 分支。详见 [A8 报告](../evolution-a8.md)。
