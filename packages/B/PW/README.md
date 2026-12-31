# PW · 权重逐件核验

工作包 PW · B（Claude）制作 · A（Codex）审查并在 Windows 本机代跑 · 负责人批准下载清单

本包把本机目录与固定清单逐件比对，写出可复算的回执。**它不下载、不联网、不加载模型，也不改动被检目录。** 规格见 [PX 第七节](../../../docs/management/Phase-02-PoC-Supplement.md)，验收要求是“逐文件字节和摘要匹配，未授权不获取”。

**当前状态：当前版本只在 Linux 上用自造小文件测过。A 须在 Windows 上重跑测试并重新采集，PW 才能提交签收。**

- 清单只有一份，取自 [`packages/A/GPU/models.json`](../../A/GPU/models.json)，共 26 件、11,945,498,291 字节。其中 6 件权重核 SHA-256，20 件配置、分词器和说明核 Git 对象号。
- 清单读取和路径规则复用 `packages/A/GPU/weights.py`，环境编号和写回执的规则复用 [PE](../PE/README.md)。
- 本包不判断下载是否获准。批准与许可回执（LIC）另行留存，缺少时不得获取权重。

## 运行（A）

先审查 `check_weights.py`，再从仓库根目录运行。只用标准库，沿用 PE 的 Python 3.11.9。`$M` 是权重目录，下面须是三个仓库名目录，例如 `stable-diffusion-xl-base-1.0/unet/…`。Hugging Face 缓存目录的布局不适用。

```powershell
& $P -B -m unittest packages.B.PW.test_check_weights
& $P -B -m packages.B.PW.check_weights collect --folder $M --pe "$W\out\pe-2.json" --out "$W\out\pw-1.json"
& $P -B -m packages.B.PW.check_weights verify "$W\out\pw-1.json" --pe "$W\out\pe-2.json"
```

退出码 0 为全部通过，1 为有不符，2 为拒绝执行。`collect` 会读完约 12 GB 文件，屏幕逐件显示进度。

**交回：** `pw-1.json` 和 `verify` 的输出。屏幕输出可能含多余文件的名字，不必交回。

## 判定

|结果|含义|
|---|---|
|`ok`|字节数和摘要都一致|
|`length`、`digest`|大小不同，或大小相同但内容不同|
|`missing`|缺件|
|`link`|文件或上级目录是链接、目录联接，或指向目录外|
|`unreadable`|读取失败，或读取期间大小变化|

- 一次运行列出全部问题，不在第一处停止。
- 清单外的任何文件或链接都使结论为 `fail`，包括 `.partial` 残件。工具只报告，不删除。名字只在屏幕显示，回执只记数量。
- `--pe` 只接受复算一致、位置为 `windows-gpu`、结论为 `pass` 的 PE 回执。
- 回执记录脚本、清单和 PE 工具的摘要，以及核验时的磁盘余量。余量只作记录，不参与判定。
- `verify` 先查结构再复算。字段须恰好齐全，时间须为 UTC，计数、字节和磁盘余量须为非负整数，摘要须为小写十六进制。不合要求时退出码为 1，并指出字段名。文件不是有效 JSON 或含重复字段时，退出码为 2。
- 有缺件或不符的回执只要如实完整，仍可复算，结论保持 `fail`。
- 回执绑定脚本摘要。脚本更新后，旧回执不能当作新版回执，须重新采集。
- 回执不含本机路径。它须写到仓库和权重目录之外，已有文件不覆盖。

## 限制

- 普通文件只按 Git 对象号判定。回执里的 SHA-256 只查格式，不能由对象号反推。
- `verify` 能发现回执前后不一致，不能证明回执来自哪台机器，也不能证明之后文件没有变化。加载前仍须重新核验。
- 清单本身没有在本包内向官方重新查询。PX 要求在批准下载前再核一次元数据。
- 通过只说明文件正确，不说明显存够用。
- `packages/A/GPU/run.py` 只接受服务器显卡，本机的 PM 须另有入口。
