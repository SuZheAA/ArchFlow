# PM · 峰值与耗时基线（离线部分）

工作包 PM · B（Claude）制作 · A（Codex）审查并在 Windows 本机代跑 · 验收要求“空载和分阶段采样可复查”

规格见[原计划第三节](../../../docs/management/Phase-02-PoC.md)和 [PX 第二、五节](../../../docs/management/Phase-02-PoC-Supplement.md)。记录格式 `pm-record 0.1` 是草案，不是共享契约。

**当前状态：只有离线部分，在 Linux 上用自造数据测过。没有真实推理入口，没有任何 GPU 数据，PM 不能签收。**

## 命令

从仓库根目录运行，沿用 PE 的 Python 3.11.9，只用标准库。`$W` 是仓库外的工作目录。

```powershell
& $P -B -m unittest packages.B.PM.test_baseline
& $P -B -m packages.B.PM.baseline rehearse --out "$W\out\pm-rehearsal.json"
& $P -B -m packages.B.PM.baseline verify "$W\out\pm-rehearsal.json"
# 以下须先满足前置条件
& $P -B -m packages.B.PM.baseline idle --pe "$W\out\pe-2.json" --pw "$W\out\pw-1.json" --out "$W\out\pm-idle.json"
& $P -B -m packages.B.PM.baseline verify "$W\out\pm-idle.json" --pe "$W\out\pe-2.json" --pw "$W\out\pw-1.json"
```

|命令|做什么|接触显卡|
|---|---|---|
|`rehearse`|用虚构设备走完冷启动和热复验，检验计时、采样、失败记录和复算|否|
|`idle`|核对前置条件，再每秒读一次 `nvidia-smi`，共 30 次|只读查询，不分配显存|
|`verify`|只凭记录复算|否|

退出码：0 为 `ready` 或 `rehearsal_ok`，1 为不通过、数据不全或复算不符，2 为拒绝执行。两种结论都不是 PM 通过。

## 真实运行的前置条件

|条件|现状|处理|
|---|---|---|
|PE、PW 回执能用当前脚本复算，且环境编号相同|两者已通过。`check_weights.py` 若再改动，PW 须重新采集|`idle` 自动核对|
|[预约表](../../../docs/management/Sprint-Reservations.csv)有覆盖当前时段的 PM 独占行|**未满足，空表**|`idle` 自动核对，缺少时拒绝|
|空闲显存足够|**未满足**，PE 采集时约 1.6 GB|使用者腾出显存，`idle` 复核。脚本不关闭任何程序|
|本机推理入口|**未满足**，`packages/A/GPU/run.py` 只接受服务器显卡|待下一个 PR，见末节|

预约行的“状态”须填 `已预约`，“独占”须填 `是`，时间写成带时区的 ISO 格式，例如 `2027-01-14T10:00:00+08:00`。

## 怎样测量

- **阶段。** 预处理、文本、编码、加载、去噪、解码、落盘。热复验可沿用文本、编码和加载的结果，记为 `reused`。
- **耗时。** 用单调时钟，起止前都同步设备。去噪另记 12 步各自的耗时。
- **两种峰值。** PyTorch 的已分配和保留峰值在每个阶段开始时清零，单位是字节。设备总占用由父进程采样，包含其他程序，单位是 MiB。
- **采样可能漏峰。** 每行给出采样数。短于采样间隔的阶段可能是 0 次，此时设备峰值为空。读取期间换了阶段的样本不归入任何一个。
- **失败。** 子进程崩溃或卡死时，由父进程补记类别和最后阶段，只终止自己启动的子进程。记录不含错误文字、路径和进程名。

## 判定

|检查项|要求|
|---|---|
|`idle_sampled`、`sampling`|读数齐全，相邻采样不超过 3 秒|
|`idle_quiet`|占用率不超过 10%，与 PE 相同|
|`idle_free`|每次空闲都不低于 3103 MiB|
|`stages`|冷、热各走完全部阶段和 12 步|
|`no_spill`|后续步中位数不超过第 2 步的 3 倍，去噪时设备占用没有连续 3 次高于 98%|

- 3103 MiB 是 PX 推算的去噪权重驻留量，不含激活值。低于它一定不够，高于它也不保证够。
- 3 秒和“连续 3 次”是初始设定，须用本机数据校准。
- `verify` 核对字段、来源摘要、汇总、检查项和结论。它能发现前后不一致，不能证明记录来自哪台机器。
- 演练记录恒为 `synthetic: true`，不能绑定真实回执。改成真实记录会被拒绝。

## 未完成

1. **真实阶段。** 把 `worker.py` 的虚构阶段换成 PX 的 S0 分阶段加载，`Meter` 可直接接 `torch.cuda`。这部分无法在不运行模型的情况下验证，因此没有写进来。
2. **显存上限比例。** 须按真实空载基线算定，三臂共用。
3. **Windows 实测。** 子进程、`nvidia-smi` 采样和本包测试都还没有在 Windows 上跑过。
