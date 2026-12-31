# R08a · 设计迭代记录

对应 UC08、W78-08，依赖 [R04c](../R04c/README.md)。历史按项目分开。一个版本由候选输出、完整配置的摘要、运行和有效尝试、父版、取舍、理由与评语共同标识。版本号是规范化记录的 SHA-256。设计父版只表示参考关系，实际模型输入仍按运行请求追溯。只接收本机 R04c 已成功的模拟输出，记录中保留模拟标志。

## 使用

在仓库根目录运行单元测试。包含从空库和上一版升级、重复迁移、空表回退、已有数据时拒绝降级、并发重复提交、历史重开、双分支、缺件、迟到回执与撤权。

```sh
python -B -m pytest -q -p no:cacheprovider packages/A/R08a
```

在可信后台传入已经核对归属的工作区和本机运行号。下面示例中的 root 是独立测试库的目录。只对已备份的隔离库使用迁移，不能将升级后的库交给旧程序。

```python
from packages.A.R16b.projects import Projects
from packages.A.R04c.workflow import Workflow
from packages.A.R08a.history import History, MIGRATIONS

store = Projects(root)
store.migrate(extensions=MIGRATIONS)
history = History(Workflow(store.for_owner("local")))
base = history.save(pid, config_key, run_id, reason="记录入口方案",
                    comment="保留原开口", decision="keep")
child = history.save(pid, next_key, next_run, parent=base, reason="调整光影",
                     comment="需要复核檐口阴影", decision="revise")
versions = history.tree(pid)
path = history.trace(pid, child)
```

每次提交只插入新行，相同决策返回原号。两次指定同一父版即可分叉。取舍可用 keep、revise、reject。tree 只提供目录、取舍和首次保存时间，不证明文件可读。trace 从根到叶复核配置、图像授权、运行与结果，失效时拒绝返回整条路径。一个分支缺件时仍可读取不依赖该分支的路径。归档项目只读。

迁移 0006 接续 0005，0007 接续 0006。回退仅允许迭代表为空时调用 store.migrate(extensions=MIGRATIONS, rollback=True, target="0005")。非空库从停机时备份的项目根目录整体恢复，包含数据库、文件与配置。版本树没有复制图片。按版本恢复并校验整包由 R17c 负责。

理由和评语须为单行文本，去首尾空白并规范化后各 1 至 1000 个字符，不接受内部换行及控制字符。回溯遇到其他连接提交时会重新核对一次，连续变更则返回 VERSION_STALE。回溯不持有写锁。保存仍在写事务中检查父链，长链并发性能待测。自 0007 起，tree 和 trace 的 recorded_at 是新决策首次写入事务中取得的本机 UTC 时间，精度为微秒，末尾为 Z。它不代表模型生成、人工评审或事务提交时刻。重复保存沿用第一次的值，版本号仍只对原记录求摘要，目录按原有插入顺序排列。

0006 仍可读写，但不会自动升级或采集时间。升级时保留原记录与版本号，旧记录时间返回 None。新时间与项目号、版本号一起计算独立校验值，防止误改或错配。校验值不是签名，无法识别同时清空两个新列或重算校验值的恶意修改。
