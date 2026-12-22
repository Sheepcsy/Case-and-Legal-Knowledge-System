# CourtListener 后端 · Phase 1–7

在项目根目录执行。使用 Python 3.11+，本次在 Windows Python 3.14.3 实测。依赖已在本机可用，新环境先执行 python -m pip install -r backend/requirements.txt。

## 本地复现

```powershell
python -m backend.pilot import
python -m backend.pilot sample --limit 30
python -m backend.report
python -m pytest -q backend
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

默认 sample 只预览。report 从当前 SQLite 生成报告，未运行的文书会显示待处理。

服务启动后访问 http://127.0.0.1:8000 查看简版案例库，/docs 查看接口。首页、查询和详情接口只读取 SQLite。关键词查询支持案号和空格分词，日期为文书日期。刑事类型和手法概览使用刑事库，专题概览使用补充材料。首次使用须先生成 learning_catalog。

## 真实抽取

先配置 DEEPSEEK_API_KEY，或在项目根目录的 llm_api.txt 中写 api_key = 你的密钥。程序只读取该文件的 api_key，固定请求官方 https://api.deepseek.com/chat/completions，模型为 deepseek-flash。切勿提交密钥文件或运行库。

以下命令会按需将公开样本文书全文发送至 DeepSeek，产生费用。只使用预选样本。请求次数上限含重试，不等于金额硬上限。

```powershell
python -X utf8 -m backend.pilot sample --limit 3 --allow-paid --max-calls 6
python -X utf8 -m backend.pilot sample --limit 30 --allow-paid --max-calls 60
python -m backend.report
```

样本前 3 份用于连通性测试，完整 30 份按案号前缀选取。每阶段按正文哈希和版本复用成功结果。失败后重复同一命令，仅处理未完成项。调整筛选或抽取提示词时分别更新 model.py 的 VERSION 或 EXTRACT_VERSION。若改变筛选口径，建议另建试验库，避免旧版抽取仍出现在 cases 视图。

## 结果和边界

- data/pilot.sqlite3 包含 sources 来源映射、docs 去重原文、jobs 分阶段结果、calls 调用记录和 cases 十字段视图。cases 选取每份文书最近一次成功抽取，数组以 JSON 文本保存。
- data/试抽取报告.md 汇总筛选、主类变化、重试与用量，data/试抽取明细.json 给出每份的结果和来源。按 id 关联 docs.original_text。引用以 Python Unicode 字符索引记录，左闭右开。匹配时允许空白差异。语义仍需复核。
- 样本按预期 20 份刑事材料、5 份民事干扰项、5 份简短程序材料定向选择。首轮出现证据混入前科、手法混入侦查动作和两份涉枪案归为盗抢的问题。第二版强化区分主行为、证据与量刑背景，仅重新抽取通过筛选的文书。

## Phase 3 批量任务与业务库

在根目录运行以下命令，第一条预览，第二条按需付费补跑，第三条只在本地生成快照和报告。不要同时启动多个批次。已完成的版本无需再请求。每次补跑或调整 aliases.json 后重新执行第三条。

```powershell
python -X utf8 -m backend.batch
python -X utf8 -m backend.batch --allow-paid --workers 12 --max-calls 1000
python -X utf8 -m backend.catalog
```

本批 31 份长文均可整篇处理。超过 300000 UTF-8 字节的未来文书会单独提示并留待处理，禁止静默截断。连接失败、限流、格式错误最多重试两次。首个批次后的用量以 calls 的行号为界累计，切换任务时另建数据库。

后续列表、统计和检索统一读取 catalog（10 字段），不要直接使用 cases。/health 中 cases 是抽取记录数，catalog_count 是已筛选的业务快照数。selection 保留全部文书的处理去向及当前版本结果。case_tags 的 doc 对应 catalog.id，idx 是从 0 开始的原始标签位置。查证据时通过 selection.result 的 refs.mo_tags[idx] 定位原文，不能按去重后的标签下标回查。统计同一标签时用 count(distinct doc)。

本次 793 份已完成模型筛选，104 份完成抽取，86 份进入业务库。附带程序、家事及缺少可定位信息的 18 份保留待核，另有 3 份初筛无法判断。按文书计数，重复案号不自动合并。数据目录下有全量处理报告、案例索引、筛选台账、标签映射及待复核清单。全量处理结果未逐案人工核验。

## 按学习价值补充收录

使用 `learning_catalog` 查询合并后的学习库。确认的民事及刑事关联程序材料，以及通过学习价值复筛的材料，写入 `related_cards`。补充材料的 `category` 为空，使用 `material_kind`、`topic` 和 `learning_question` 展示。刑事类型和手法统计继续使用 `catalog`。Phase 3 导出的全量处理报告和待复核清单记录旧批次口径，当前补收状态以补充案例与复筛台账为准。

```powershell
python -X utf8 -m backend.batch --related
python -X utf8 -m backend.batch --related --allow-paid --workers 12 --max-calls 780
python -X utf8 -m backend.learning_catalog
```

复筛选择原先判定为非刑事、无有效案情或无法判断的文书，使用文书原文评估具体复盘价值。确认的 9 份旧记录复用既有抽取。复筛输出的原文位置与原始正文核对，自动入选与用户确认在收录依据列区分。调用量按 calls 的 related 阶段统计。

## Phase 5 本地语义检索

使用 multilingual-e5-small 的 ONNX 量化模型，在本机编码现有中文摘要、手法和证据信息。模型适配现有的 NumPy、ONNX Runtime 和 Tokenizers 环境。首页搜索融合关键词与向量召回，案号走精确或字面查询。筛选先于排序。详情可按案情或手法查看相似案例，同案号文书不作为推荐。推荐理由来自向量匹配的字段和共同标签。

模型文件已放在本工作区的 `backend/data/e5/`。模型来源为 [multilingual-e5-small 模型卡](https://huggingface.co/intfloat/multilingual-e5-small)和 [Xenova ONNX 文件](https://huggingface.co/Xenova/multilingual-e5-small/tree/761b726)。迁移时将对应的 `tokenizer.json` 和 `onnx/model_quantized.onnx` 放入该目录，后者保存为 `model.onnx`。更新案例内容后运行 `python -X utf8 -m backend.build_semantic_index`，生成 `backend/data/semantic_index.npz`。本机请求期间只执行推理和 SQLite 查询。模型文件或索引缺失时走关键词搜索和共同标签推荐。

检索范围是已处理结果，原文继续用于详情和复核。语义结果按本地样本试调分数阈值，排序和无结果判断存在误差。

如需对照硅基流动 Qwen3-Embedding-8B，将接口地址、模型名和密钥保存在项目根目录的本地配置文件 `embedding_api.txt`。默认照常使用本地 E5。以下命令前两步只预览，带 `--allow-paid` 才发送请求。资料索引仅发送已有摘要、标题和相关抽取字段，独立保存 Qwen 向量。中断后可复用已成功缓存的结果。

```powershell
python -X utf8 -m backend.build_semantic_index --qwen
python -X utf8 -m backend.compare_embedding
python -X utf8 -m backend.build_semantic_index --qwen --allow-paid --max-requests 60
python -X utf8 -m backend.compare_embedding --allow-paid
```

完成对照后，如需启用在线 Qwen 搜索，从新的 PowerShell 设置 `$env:CASE_SEARCH_PROVIDER='qwen'` 再启动服务。非案号查询会发送到向量服务并可能产生费用。相似案例用已保存的向量计算，远端服务异常时文本查询回退到本地 E5。对照报告保存到 `backend/data/Qwen检索对照.md`。

融合试验可将 `CASE_SEARCH_PROVIDER` 设为 `fusion`。查询先查已缓存的 Qwen 向量，未缓存的查询使用 E5。仅显式将 `CASE_SEARCH_ALLOW_REMOTE` 设为 `1` 时才为未缓存的查询调用远程向量服务。手法推荐使用已有向量，并检验候选的整体案情是否接近。默认仍支持用原有启动命令进入 E5 模式。

运行 `start.bat fusion` 可以启动只读 Qwen 查询缓存的融合模式，脚本会关闭在线补齐向量。现有 7 条对照题已缓存。证据类查询提高 E5 权重，Qwen 领先候选分数较高的案情查询使用更窄的候选范围。规则根据这批对照题试调，需用新增样本验证泛化效果。

## Phase 6 对照学习和笔记

从案例详情加入 2 至 5 份文书，在「对比与学习记录」中查看案情、手法、证据和原文摘录。学习要点通过规则从已存案情摘要摘取裁判认定或案情片段，并展示已有关键证据信息。证据有对应引文时可单独展开。学习问题沿用入库时保存的复盘问题。专题草稿整理选中文书的摘要、证据、共有标签和复盘问题，保留来源文书，可在保存前编辑。收藏、笔记和专题分别写入同一 SQLite 文件的学习记录表。取消收藏会保留笔记。

## Phase 7 离线作案手法聚类

运行 `python -X utf8 -m backend.method_clusters` 会复用本地手法向量，通过 HDBSCAN 比较六组参数，在 `backend/data/` 生成《手法聚类报告》和《手法聚类成员》。CSV 中簇号为空表示离群。按文书 ID 和引用区间可以回到原文。分组结果用于人工复核，试验无需调用模型 API。
