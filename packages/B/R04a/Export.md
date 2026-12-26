# R04a · Rhino 导出与离线核对

状态：0.1 版（`41b50b3`）在 Rhino 9.2 真机跑通过整包，见 [#63 评审](https://github.com/flaggielover/ArchFlow/pull/63)，但冷启动时会出线框。0.2 版改为截图时显式传入 Shaded，**整个脚本尚未在真实宿主复测**，步骤见[冷启动复测](#冷启动复测)。自测使用手写替身，只能证明字段、文件格式和所用截图接口没有退回。

脚本在空白文档里生成一栋自制住宅（11400 × 9600 × 6000 mm，门洞偏在南墙一侧），导出透视和平行各一张图。相机位置和四个定位点沿用 [W710-Prep](../W710-Prep/README.md)，视角与缩放以宿主读回值为准，因此像素坐标不与该表相同。

## 步骤

1. 新建空白文档，视口调成横向。文档里有任何物件时脚本会拒绝运行。
2. 建一个空文件夹，可用环境变量 `ARCHFLOW_EXPORT_DIR` 指定，否则运行时弹窗选择。
3. 用 `RunPythonScript`（Rhino 7）或 `ScriptEditor`（Rhino 8、9）运行 `export_rhino.py`，成功时输出 `OK` 和批次号。
4. **立即**把 `registration.json` 复制到独立台账。以后核对都用台账里的那份，不用导出文件夹里的。它登记了两张图、两份视图说明和模型文件的摘要。
5. 在两张 PNG 上量出四个定位点，填入 `measured.json`。左上角为原点，像素 i 覆盖 `[i, i+1)`，所以像素中心要加 0.5。没量的留 `null`。
6. 在仓库根目录、CI 锁定环境中运行：

```bash
python -B -m packages.B.R04a.intake <导出文件夹> <台账中的 registration.json>
```

默认核对**整包**，全部成立时 `status` 为 `complete`，退出码为 0。加 `--view PERSP` 只核**单图**，结果不代表整包齐全。命令只读文件并打印结果。

透视固定用 24 mm 镜头。镜头设不上，或有定位点落在图外时，脚本会报错停止，此时换一个空文件夹重来。

脚本不联网，会改动当前文档的单位、显示模式、网格与坐标轴显示和相机，不保存或关闭原文档，只在所选文件夹写入文件。用完直接关闭文档，不保存。

## 冷启动复测

宿主实测（Rhino 9，相同相机）：`ViewCapture` 和 `view.CaptureToBitmap(size, False, False, False)` 即使等重绘仍是线框，`view.CaptureToBitmap(size, mode)` 显式传入 Shaded 时两种投影的面内都有填充，两次截图字节一致。下面复测的是整个脚本。

1. 退出所有 Rhino 窗口，在任务管理器确认没有 Rhino 进程。
2. 启动 Rhino，新建空白文档，视口调成横向。不要手动切换显示模式，也不要先运行别的脚本。
3. 按上面第 2 到 4 步，导出到空文件夹 1。
4. 打开 `PERSP.png` 和 `PARALLEL.png`，两张都须满足：屋顶、南墙、西墙的面内有填充色，不是背景色；没有网格和坐标轴。
5. 不保存，退出 Rhino，窗口大小保持不变，从第 1 步重做一次，导出到空文件夹 2，同样看图。
6. 比较两次的图片摘要并记录：

```powershell
Get-FileHash <文件夹1>\*.png, <文件夹2>\*.png -Algorithm SHA256
```

7. 两个文件夹都量点并运行 `intake`，应为 `complete`。`PERSP.view.json` 的 `half_vertical_angle` 应约为 0.463648。

第 4、7 步两次都满足才算通过。第 6 步跨进程的字节是否一致还没有实测过，不一致时先核对两次的 `image_size` 和 `camera_location`，再如实记录，不单凭它判失败。仍出线框时保留整个文件夹，并记下 Rhino 完整版本号。

`intake` 不检查着色，线框图也可能得到 `complete`，所以第 4 步必须看图。

## 怎样看结果

|整包状态|含义|
|---|---|
|`complete`|两张图都为 `verified`，且同宿主、同版本、同批次、同模型；透视和平行各一；模型文件、视图说明与台账摘要一致；宿主对照点无异常|
|`pending`|缺文件、缺登记、缺宿主对照点，或对照点偏差过大待人工核查|
|`rejected`|两图的批次或模型不同，文件与台账或模型摘要不符，或单图被拒|

|单图字段|含义|说明了什么|
|---|---|---|
|`status`|四种结果，见 [README](README.md)|只看这一张图。1 像素容差按 1024 归一图计算|
|`host_vs_if_px`|宿主自己算出的点位，与按 IF 相机算出的点位相差多少原图像素|字段换算是否正确。没有可用数据时为 `null`，不是 0|
|`host_check`|`near`、`needs_review` 或 `missing`|后两种都使整包为 `pending`|
|`measured_vs_if_px`|图上量得的点位与 IF 相机相差多少|导出图是否镜像、裁切或变形，也含量点误差|

`needs_review` 的提示线是 2 个原图像素。**这不是验收标准**，只用来提醒人工查看。真实宿主的正常偏差还不知道，须由 A 线实测后另定。

`complete` 也只说明文件和数值对得上，不代表真实宿主验收。

`host_points` 不能抄进 `measured.json`。它没有看过图，抄进去就查不出导出图的错误。

## 依据与待核

|用到的接口|官方文档|待宿主核实|
|---|---|---|
|`ViewportInfo` 的 `Frustum…`|[ViewportInfo](https://developer.rhino3d.com/api/rhinocommon/rhino.docobjects.viewportinfo)|四边是否在近平面量取。公开的 openNURBS（rhino3dm 9.2.0）中成立|
|`CameraAngle`|同上，写明是较小视角的一半|文档没写单位。同类方法 `GetCameraAngles` 的参数名带 `Radians`，rhino3dm 9.2.0 中为弧度|
|`ChangeToPerspectiveProjection`、`Camera35mmLensLength`|同下。前者写明原本就是透视时忽略镜头参数，所以另行设置镜头|读回值是否为 24|
|`WorldToClient`、相机与投影|[RhinoViewport](https://developer.rhino3d.com/api/rhinocommon/type/rhino.display.rhinoviewport/)|高分屏下与截图像素是否一致|
|`RhinoView.CaptureToBitmap(Size, DisplayModeDescription)`|[RhinoView](https://developer.rhino3d.com/api/rhinocommon/rhino.display.rhinoview)，5.0 起提供。没有网格和坐标轴参数，所以先在视口上关掉|整个脚本冷启动后是否着色、无网格，同尺寸截图是否保持视锥|

半角与视锥对不上时，相机记为未知，单图和整包都为 `pending`。这时请保留整个文件夹，不要改数值。
