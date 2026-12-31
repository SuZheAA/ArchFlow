# R02b · 住宅提示词编译

[W34-03](../../../docs/requirements/Weekly-Coverage.csv) · UC02 · A 编写，B 复核。基准 revision，输入 [R02a](../R02a/README.md) revision 和 [IF 1.0.0](../../../contracts/v1/README.md)。使用 CI 中的 Python、jsonschema、rfc8785 与 pytest。在根目录执行 `python -B -m pytest -p no:cacheprovider -q packages/A/R02b`。

- `compile_brief(brief, capability)` 接收完整 IF DesignBrief 与 Capability。字段名遵循冻结版，使用 source_view_id。带源图时调用者必须先核授权并提供同项目 source 和实际原件 asset_sha256。本版有意收紧，已绑定视图的类型和投影未知时须先补核，原相机缺失时不能锁定，绑定源图不推定任务已授权。
- 返回带字段路径和四组版本标识的独立快照。prompt 匹配 Run 的提示结构，正负文本分别保存。编译器 1.0.1 使用 zh-2，orthographic 显示为平行投影，透视和正投影按样例组词，非显式相机写“沿用原相机”或“未指定相机”，不补内参。保留项列表为空时省略该段，avoid 只进负提示。错误抛出 InvalidBrief，problems 为字段路径到补全建议的映射。
- 英文须由调用者传入已确认的 en-1 全部分段、对应中文段的 RFC 8785 摘要和确认标志。标点包含在英文段内，空格连接。核签身份及译词表一致性由人工审批流程负责。示例测试只验证快照，不代表人已批准译稿。replay 需同时提供历史能力、原始引用及当时译稿，编译器或摘要不符即拒绝。
- 该模块只编译草稿。排队前单独调用 check_lengths 并传入 segments=snapshot["segments"] 以逐段定位超限位置，按分词器和修订号注入已核验的 token ID 函数。长度检查结果由调用方写入 Run，不能以未测数组报告通过。测试用定长序列仅核分支，未下载分词器，未运行真实模型。自由文本语义冲突仍须人工确认。
- 无外部调用或数据库写入。回退时停用本包，保留历史版本及其摘要。

## SDXL 1.0 本机分词预检

已有 [PE 环境](../../B/PE/README.md) 与固定的 [SDXL 文件清单](../GPU/models.json) 时，可在本机受信进程里调用下列接口。普通编译、模板保存与 CI 不需要安装模型依赖。

```python
from packages.A.R02b.sdxl import checked_prompt

prompt = checked_prompt(snapshot, capability, pe_python=python_path,
                        model_dir=base_dir, **replay_inputs)
```

- `snapshot` 必须是按当前能力编译并可原样重放的快照。`replay_inputs` 与 replay 相同，含必要的源图核对信息及已确认的译稿。切换能力应重新编译，不改历史快照。函数不签署译文。
- 两个路径均由本机操作者在启动时指定，使用受信本地磁盘及受信临时目录。前者为 PE Python 绝对路径，后者为含 tokenizer、tokenizer_2 的底模目录绝对路径。不得从网页请求、项目数据或外部配置接收解释器与模型路径。
- 只使用固定修订 462165984030d82259a11f4367a4eed129e94a7b 的八个分词文件。子进程核对 SHA-256 后仅在临时目录加载这些字节，未列文件不参与。沿用技术组 Transformers 4.55.4、Tokenizers 0.21.4、无 ftfy 的常规 CLIPTokenizer。启用离线加载并禁用模型框架。输入通过标准输入传递，词元在进程间回传，请勿记录原文、词元或原始进程输出。
- 正负文本分开计数，包含起止符，不填充或截断。负提示缺省时保持 null。两组校验结果写入返回值的 token_checks，不改变原快照。两套分别核对，编号和计数可以不同。例如半角感叹号在第二套会映射为特殊词元，即使编号为 0 也计入未填充正文。任一套超限就拒绝。超出 77、环境不符、分词进程超时、文件不匹配时抛出 InvalidBrief。检查通过只代表当前文本长度可用。此接口不做翻译、排队、授权、模型加载或生成，不会把模拟请求转成真实请求。
- 基础测试用 `python -B -m pytest -q -p no:cacheprovider packages/A/R02b`，使用自造词元覆盖拒绝和边界分支，并用合成脚本验证解释器隔离与临时目录清理。实际环境另用 test_compiler 中显式相机的中文向量与 LIVE 能力预检，应报告正向 168、首次超限在 camera。另测 75 和 76 个空格分隔的 house，含起止符应分别为 77 和 78。请勿将成批填充后的长度用作原始计数。停用时移除调用，保留历史快照及检查记录。

### 仅预览跨模型长度

长度预览与提交前核对共用当前服务进程内的一个分词槽。槽忙时立即拒绝，不排队，不自动重试。分词子进程返回 Windows 访问冲突码 0xC0000005 时，当前服务两种入口均停止启动新的分词进程。普通非零退出、超时和输入错误不触发持续停用。错误键仍为 /tokenizers，不能把分词不可用当作提示超长或长度核对成功。

停用状态只覆盖当前进程，重启后会重置。应先排查环境，在隔离环境中通过合成检查后再恢复服务。这里只管理分词，不负责图像和条件张量预处理。

`sdxl.preview_lengths(snapshot, capability, pe_python=python_path, model_dir=base_dir, **replay_inputs)` 用保存时的能力重放原模板，再按固定 SDXL 词表测同一段文字。原模板可以使用模拟能力。路径与环境要求同上。

结果标记为 `length_preview`。按 tokenizer、tokenizer_2 顺序分别列出从开头至当前字段的累计计数，另列负提示或 null。不相加各段，不假定两套计数相同。超长时仍可查看受影响段落。结果不含正文、词元编号或文件路径，也不修改快照。它不能代替真实能力的编译、授权和排队前 checked_prompt 复核。

分词槽正忙及已停用时分别抛出 TokenizerBusy 和 TokenizerStopped。两种异常均继承 InvalidBrief，保留原字段，不传递子进程输出。调用方按异常类型区分状态。

核对已登记项目时，受信调用方通过 before_measure 在取得分词槽后复核授权。该参数仅用于进程内检查，不进入提示、模板或子进程。

带有源视图的简报在编译和重放时均须提供非空白的登记引用。只有空格、换行或其他空白字符的引用会被拒绝。有效引用按原值核对，不改写快照或提示内容。

译文必须在逐段清洗后仍有内容。仅由空白和 Unicode 格式字符（Cf）组成的正向段、排除项译文或来源登记引用会在编译和重放时被拒绝。错误指向对应译段或登记字段。登记引用仅借用文本清洗规则判空，保留原值和原摘要。旧记录不自动改写，遇到拒绝时须核对原登记或重新确认译稿。
