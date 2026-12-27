# R17c　按版本重开

版本包保存在项目内，由 R08a 的版本号、设计父链和原有的不可变引用组成。保留整个项目库，包括数据库、配置和文件。只有一个摘要无法恢复。只支持本机 R04c 模拟任务。

```python
from packages.A.R17c.reopen import Version

version = Version(flow, project_id, version_id)
saved = version.restore()
original = saved["images"]["original"][1]
result = saved["images"]["output"][1]
```

flow 是已验证项目归属的 Workflow。版本号来自 History.save 或 History.tree。每次恢复都按父链核对运行、相机、素材、归属及授权，逐版回放固定模板并校验模型声明和提示摘要。返回 chain、template、request、capability、view、images 和模拟标记。三种图像按原图、标准图和结果提供元数据与字节。只在授权有效的本地流程中即时使用，不缓存、不外发。恢复不调用模型，不提交或重试任务。缺件或数据错误返回 ProjectError。读取时若发生并发写入，可能返回 VERSION_STALE，可重新读取。

在项目根目录使用 CI 环境，按顺序打开同一项目的一个或多个版本。

```text
python -B -m packages.A.R17c.reopen ABSOLUTE_PROJECT_ROOT PROJECT_ID VERSION_ID [VERSION_ID ...] --port 8721
```

项目库路径须包含 archflow.db。默认所有者 local。省略端口仅打印各版摘要、提示版本、模型和参数。指定端口时打开终端打印的完整本机链接，按 Ctrl+C 结束。链接含临时令牌，请勿共享。网页复用 R17b 对照，按传入顺序切换版本。只读模式拒绝重试。缺少原编译器时拒绝恢复。版本包不包含模型权重。只读预览按版本提供核验后的提示版本号、模型标识与修订、请求参数，不返回提示正文、授权或整条历史。命令行通过 R16b 的只读连接打开既有 WAL 库。不会创建主库、切换日志模式或自动迁移。旧库缺版本表、日志模式不符及空库会提示核对目录与完整备份。请在专用工作副本上使用，SQLite 仍可能维护同目录的 WAL 和共享内存文件。网页菜单仅显示短摘要，核对时以详情中的完整版本号为准。

命令行和只读预览元数据按所选版本返回 decision（keep、revise 或 reject）和 recorded_at（R08a 首次保存的 UTC 时间）。旧库未采集时间时返回 null，不使用运行时间替代。只输出取舍与时间，不附带理由、评语、父版或整条历史。受信任调用者仍可通过 restore 在本机查看完整回溯。

## 一起重开直接父版

默认仍只打开明确列出的版本，命令行不会自动列出父版。需要对照时，在受信任的本机终端只指定一个子版并明确加上完整参数名。此模式允许同时查看该子版和它的直接父版。先核对两者均可在本机查看。

```text
python -B -m packages.A.R17c.reopen ABSOLUTE_PROJECT_ROOT PROJECT_ID CHILD_VERSION --with-parent --port 8721
```

任务 1 为当前子版，任务 2 为直接父版。两者必须来自同一已登记视图。无父版、视图不一致、缺件、撤权或原模板无法回放时整批拒绝，不退回为单版。没有增列更早版本或兄弟分支，理由、评语与提示正文仍不进入网页、终端摘要或 URL。省略端口仅输出两版摘要。

对所有多版本调用，启动前跨整批检查数据库变动并复查已选的图像文件和授权。期间其他连接有提交时可能需要重试。此检查不能锁定外部文件系统或保证之后的持续授权，请在停写副本上核对。网页每次请求仍单独核验对应版本。
