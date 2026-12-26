# R06b · Grasshopper 参数变体与读回

状态：B 线实现，A 线宿主实测主流程通过，**核对工具整改后待 A 线复验，未签收**。B 线没有运行过 Rhino 或 Grasshopper。

对应条款 W910-04、用例 UC06。基线 main `82a4283`，契约 [IF 1.0.1](../../../contracts/v1/README.md)，只新增本目录，未改动契约和其他包。

通过条件：改变一项后在 Rhino 核对对应尺寸，记录定义版本及缺失组件。

## 文件

|文件|内容|
|---|---|
|`gh_host.py`|在 Rhino 里运行。用原生组件搭出定义，逐个写参、求解、读回、烘焙并做一次缺件试验，只记录，不下结论|
|`variant.py`|离线命令。`prepare` 生成请求，`check` 核对读回并产出 IF 的 Variant 记录|
|`spec.json`|本定义的参数规格，供 R06a 校验。范围沿用 R06a 示例，**不是设计规范**|
|`fake_gh.py`、`test_r06b.py`|手写替身与自测|

定义沿用 [W710-Prep 的组件清单](../W710-Prep/GH-Readback.md)，全部是原生组件，不用插件和脚本组件。只有一处不同：标高个数用到的加数 1 改为单独的 Number 参数 `ONE`，共 29 个组件实例。

## 宿主实测

2026-12-27（台北）A 线 Codex 在 [PR #71 评审](https://github.com/flaggielover/ArchFlow/pull/71#pullrequestreview-6516267503)中直接回传，对象为 `cf289ab`，原始证据留在 A 线授权的本地范围，B 线没有看到：

- Rhino 与 Grasshopper 程序集均为 9.2.26342.13001，`Grasshopper.Versioning.Version` 返回 1.0.0009。
- 11 次正常求解，缺件那一次记录 `COMPONENT_MISSING`，没有残留几何。R00 与 R10 几何相同。
- 29 个节点、48 条连线逐端核对无误。定义重开前后摘要相同。
- 标注与实体边界量得宽 11400、深 9600，总高由 6000 变为 6600 mm。
- 关闭求解器和米制文档的首个错误分别在 `/solver_enabled` 和 `/unit`。

同一评审指出 `check` 的 P2：缺件那一行本来就预期失败，因而绕过了证据核对。现已改为先核对证据，见“怎样判定”。`gh_host.py` 没有改动，所以原有证据可以直接用新的 `check` 重核，不必再开 Rhino。它开头“尚未运行过”的说明因此也暂时保留，下次改脚本时更新。

## A 线宿主步骤

目标是 Rhino 8 或 9 的 Python 3，未考虑 Rhino 7。

1. 在仓库根目录生成请求，文件夹须为空：

   ```bash
   python -B -m packages.B.R06b.variant prepare <文件夹>
   ```

2. Rhino 新建**毫米**空白文档。用 `ScriptEditor` 打开并运行 `gh_host.py`，选择上述文件夹，或预先设环境变量 `ARCHFLOW_GH_DIR`。
3. 脚本共跑 12 次：基准 G0，九个单变量变体，改回 G0，最后一次用故意缺件的定义。缺件那次会弹出 Unrecognized Objects 窗口并列出 Series，点 **Close** 继续，不要选择下载或替换。完成后写出 `definition.ghx`、`missing.ghx` 和 `readback.json`。
4. **不要关文档。** 图层 `ARCHFLOW_R00` 和 `ARCHFLOW_R01` 是基准与只改层高的烘焙物件。用 Rhino 的标注工具量总高，应为 6000 和 6600 mm，另量总宽 11400、总深 9600，两版应相同。截图或抄录读数。
5. 离线核对，退出码 0 且 `status` 为 `as_expected` 才算与预期一致：

   ```bash
   python -B -m packages.B.R06b.variant check <文件夹>
   ```

6. 换新文件夹和新文档，再做两次故意出错：把文档改成米，关闭求解器。两次都应得到 `not_as_expected`，首个错误分别在 `/unit` 和 `/solver_enabled`。
7. 用 Grasshopper 打开 `definition.ghx`，看接线是否正常，**不要保存**。

请回传核对结果、第 4 步的读数，以及 Rhino、GH 的完整版本。原始文件留在授权的本地范围。

GH 的版本要记两个：`Versioning.Version` 是记录里的 `grasshopper_version`，9.2 中只返回 1.0.0009，分不清具体构建；程序集版本与 Rhino 一致，须另记，或以记录里的 `rhino_version` 为准。

任何一步与预期不符，保留原文件，不要手改。

脚本不联网，不保存 Rhino 文档，只往所选文件夹写文件。它会打开 Grasshopper 窗口，并在当前文档新增两个图层和烘焙物件。文档非空，或文件夹里有 `request.json` 以外的文件时，拒绝运行。

## 怎样判定

**先核对证据。** 每一行都查，与求解成败无关，预期失败的缺件行也不例外：

|检查|错误码|
|---|---|
|来源为 `host`|`SOURCE_MISMATCH`|
|定义名称与请求相同，且文件存在|`SOURCE_MISMATCH`|
|运行前、运行后与此刻的定义文件摘要三者相同|`DIGEST_MISMATCH`|
|缺件试验缺的恰好是 `LEVELS：Series`|`HOST_FAILED`|
|缺件或求解器关闭时，状态、输入、几何和烘焙都为空|`HOST_FAILED`|

**再判求解。** 按次序检查，报第一个问题：

|次序|检查|错误码|
|---|---|---|
|1|求解器已启用|`HOST_FAILED`|
|2|没有缺失组件|`COMPONENT_MISSING`|
|3|求解状态为 `PostProcess`|`HOST_FAILED`|
|4|没有错误或警告|`HOST_FAILED`|
|5|运行前后定义摘要相同|`DIGEST_MISMATCH`|
|6|文档单位为毫米|`PARAMETER_INVALID`|
|7|四个输入的读回值与请求逐项相等|`PARAMETER_INVALID`|
|8|GH 几何与参数推算一致，个数也须相等|`HOST_FAILED`|
|9|要求烘焙的两版，从 Rhino 物件量得的几何也一致|`HOST_FAILED`|

与 W710-Prep 的次序相比，缺件提到了求解状态之前，因为缺件时脚本不求解，本来就没有状态。W710-Prep 的 31 条读回用例结果不变。

两版都通过后，再核对定义摘要、Rhino 与 GH 版本、几何来源相同，且读回的输入恰有一项不同，否则为 `COMPARISON_INVALID`。坐标容差 0.001 mm 是暂定值，待实测后确定。

`report.json` 的 `script` 说明运行的脚本是否就是本检出中的 `gh_host.py`：`same`、`different` 或 `unknown`。它只作提示，不影响 `status`。报告还逐次列出结果、错误和 `current_variant_id`。失败时后者停在上一个有效变体。`variants.json` 是 Variant 记录，失败的也保留。读回的几何、警告和单位在 IF 中没有字段，只存于 `readback.json`。

## 缺件怎样处理

- **搭建前。** 按标签和名称查找每个组件，少一个或有多个同名的都停止，不写出定义，报告指明是哪一个。
- **载入后。** 逐个对照搭建时登记的组件编号。对象不在、编号变了，或本机组件库查不到该编号，都算缺件。此时不写参数、不求解，几何为空，不会把旧结果当成新结果。
- **怎样试。** 原生组件无法卸载，所以脚本复制一份定义，把 `Series` 的编号换成不存在的值，让 Grasshopper 自己遇到缺件。这份文件是 `missing.ghx`。

## 几处取舍

**用脚本搭定义，不提交手工画的 `.gh`。** 接线能逐行审查，也能和组件清单自动比对。代价是依赖组件名称，名称不符会在搭建前报出。

**定义存为 `.ghx`。** 它是 Grasshopper 的原生 XML 格式，可以直接打开，也才能用文本替换做缺件试验。

**写持久数据，不写临时数据。** W710-Prep 担心全量重算时临时数据被默认值覆盖。改写内存中的持久数据可以避开，且不改动定义文件，两版摘要仍相同。

**同一份定义只载入一次，连续改参。** 每次重新载入会掩盖残留。最后改回 G0，几何须与基准一致，但它不能当作变体对照。

**`real()` 不能省。** Python 3 下按接口返回的对象只露出接口成员，取不到 `PersistentData`。已用公开的 Grasshopper 程序集确认这一点。

## 核对情况

```bash
pip install jsonschema==4.26.0 rfc8785==0.1.4 pytest==9.2.0
python -B -m pytest -q -p no:cacheprovider packages/B/R06b
```

2026-12-26（UTC）在 Linux、Python 3.13.18 上 66 项全部通过，含：几何推算和接线与 W710-Prep 的 CSV 一致，31 条读回用例判定相符，产出的 Variant 通过 `contracts/v1/check.py`。

另用 NuGet 公开发布的 Grasshopper 与 RhinoCommon 9.2.26342.13001 核对了主要接口的名称和签名，并实际调用了参数对象的建立、写值、连线和加入文档。**没有在其中求解**，也没有核对曲线与体块的读取。组件名称、标签和端口次序由上文的宿主实测核实。

替身跑出的记录标为 `synthetic`，默认的 `check` 一律拒绝，只有自测使用的 `--synthetic` 才接受。替身由 B 手写，算法与预期同源，只能说明流程衔接得上，不能证明 GH 真的这样运行。

## 仍未核实

- 只在 Rhino 9.2 上跑过，Rhino 8 未测。
- 坐标容差 0.001 mm 能否适用于其他尺寸和版本。
- `check` 只能发现记录与文件不一致。有人同时改写记录和文件时查不出来，仍要靠 A 线保管原件。
