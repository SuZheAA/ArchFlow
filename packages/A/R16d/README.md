# R16d · 预览与缩略图

依赖 #24、#25。GET /api/projects/{pid}/assets/{aid}/preview/full 或 thumb。每次重新检查项目、授权和原件摘要。先纠正 EXIF，再保持比例缩至 320 像素内，原尺寸视图使用 PNG。响应头给出原件编号和摘要。失败时重新 GET，未写缓存或修改原件。回退可卸载路由。

在仓库外的集成副本按依赖叠加各包目录，使用 CI 锁定环境，从根目录运行 python -B -m pytest -p no:cacheprovider packages/A/R16d。Windows 自测使用自制样本。独立复验与合并另计。

原尺寸预览与缩略图在编码完成、交付字节前调用 [R16c](../R16c/README.md) 复核授权和原件版本。编码期间已撤权的图片不再交付，不把授权错误记成图像损坏。已经收到的预览须由使用者主动关闭。
