# R04b · SketchUp 导出与离线核对

状态：**尚未在真实 SketchUp 中完整跑通**。A 线在 27.0.300 的新建空白模型中运行旧版脚本，停在 `save_copy`，报 `Model must be saved before copying`。现已改用 `save`，待 A 线复测。自测使用手写替身，只能证明字段和文件格式衔接得上。

脚本在空白模型里生成一栋自制住宅（450 × 380 × 240 英寸，门洞偏在南墙一侧），导出透视和平行各一张图。相机位置和四个定位点沿用 [W710-Prep](../W710-Prep/README.md)。透视视角设为 45 度，与该表的 45.24 度略有不同，所以透视图的像素坐标不与该表相同。

## 步骤

1. 需要 SketchUp 2017 以上。新建空白模型，**不要先保存**，删除模板自带的人物，视口保持横向，宽高比建议 1.2 以上。模型里有任何物件、当前模型是已有文件或视口不是横向时，脚本会拒绝运行。
2. 建一个空文件夹。
3. 在 Ruby 控制台运行，成功时输出 `OK` 和批次号：

```ruby
load 'D:/…/packages/B/R04b/export_sketchup.rb'
ArchFlowExport.run('D:/…/空文件夹')
```

4. **立即**把 `registration.json` 复制到独立台账。
5. 在两张 PNG 上量出四个定位点，填入 `measured.json`。坐标约定、不能抄 `host_points` 的原因和结果含义，见 [R04a 的说明](../R04a/Export.md)。
6. 在仓库根目录、CI 锁定环境中运行：

```bash
python -B -m packages.B.R04a.intake <导出文件夹> <台账中的 registration.json>
```

默认核对整包，须两张图齐全且同批同模型。加 `--view PERSP` 只核单图，不代表整包齐全。

有定位点落在图外时脚本会报错停止，此时调宽视口，换一个新建模型和空文件夹重来。

脚本不联网，会在当前模型中建模并改动相机，只在所选文件夹写入文件。脚本会把当前模型存为所选文件夹里的 `house.skp`，之后窗口里打开的就是这个文件，并且相机已变。用完直接关闭模型，提示保存时选**不保存**，否则 `house.skp` 与台账摘要不符，整包会被判为 `rejected`。同一个模型不能导出第二次，重来须新建模型。

## 依据与待核

|用到的接口|官方文档|待宿主核实|
|---|---|---|
|`write_image`、`screen_coords`、`device_width`|[View](https://ruby.sketchup.com/Sketchup/View.html)，2025.0 起 `vpwidth` 和 `screen_coords` 改用逻辑像素|高分屏下两者换算后是否与导出图一致|
|相机字段|[Camera](https://ruby.sketchup.com/Sketchup/Camera.html)|`fov_is_height?` 的实际取值。官方测试 [TestUp](https://github.com/SketchUp/testup-2/blob/main/tests/SketchUp%20Ruby%20API/TC_Sketchup_Camera.rb) 写明 `aspect_ratio` 为 0 时应为 true，脚本的相机即为 0|
|`save`、`path`|[Model](https://ruby.sketchup.com/Sketchup/Model.html)。不用 `save_copy`，它在未保存过的模型上会报错|新模型首次 `save` 是否弹窗或另存 `.skb`|

2025 以前的版本在高分屏上，`vpwidth` 是物理像素，脚本据此直接使用。

自测需要 `ruby` 命令，没有时会跳过。SketchUp 自带的 Ruby 不算。

```bash
python -B -m pytest -q -rs -p no:cacheprovider packages/B/R04a packages/B/R04b
```
