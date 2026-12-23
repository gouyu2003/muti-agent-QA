# Multi-Agent QA

基于 LangGraph 的多智能体协同问答系统，已实现运行轨迹持久化、配置驱动的协作流程、用户材料导入与知识源版本管理、阶段 4.0 的问答修复与最小 HotpotQA 批量评测、阶段 4.1 的用户问答系统配置管理，以及阶段 4.2 的动态智能体实例与配置编辑。当前自适应方法标识为 `multi_agent_adaptive_v1`。

阶段 4.3 已接入用户协作协议的草稿/不可变版本管理、受约束的阶段与路由编辑，以及共用校验与编译入口的固定流水线、反馈重试流水线、单专家问答、多专家汇总、Lead Agent 和 Debate 六种起始模板。离线验证通过；真实模型验收待授权，阶段 4.2/4.3 的浏览器人工验收合并进行，详见 [阶段 4.3 实现与验收](docs/stage43-validation.md)。

默认流程使用 Planner、Retriever、Answer-Validator 三个智能体，保留“固定流水线”和“反馈重试”。用户系统另支持单专家问答、多专家串行或并行汇总，可创建 1～5 个独立实例。知识源可选择预置 HotpotQA 记录，也可通过界面或 CLI 导入一组中文、英文或混合的 UTF-8 TXT/MD 文件。用户可以选择知识源及版本、测试问答，并从实时结果和历史记录追溯到具体文件与原文位置。

原 V0 的真实 HotpotQA `bridge` 样本仍作为默认演示与回归基线保留。反馈重试流程支持证据不足时补充检索、证据冲突时重新规划；固定流程在一次验证后结束。

阶段 4.0 的 Planner 允许 1–4 个必要子问题；Retriever 继续使用本地 BM25，有命中时显示“待验证”，由 Validator 判断能否回答原问题。`system-design/agents/retriever.json` 的 `retrieval_config.top_k` 默认 3，必须是正整数。第二跳优先检索从前一步原文中识别的新实体对应材料。HotpotQA 最终引用包含标题与零起始句子索引，TXT/MD 引用保留文件、版本和行号；服务器只回填能唯一定位的原文。

阶段 4.0 的验收与复跑说明见 [docs/stage4-validation.md](docs/stage4-validation.md)。最小实验入口为 `python -m src.evaluation.batch`，输入数据与实验数据库保存在被 Git 忽略的 `data/experiments/`，固定样本清单和可审阅报告保存在 `docs/`。

阶段 5～6 新增六组基线实验入口 `python -m src.evaluation.experiment`：固定数据用途与样本、冻结方法配置、断点恢复、首次尝试与补跑分开统计，并导出 Joint 指标、配对比较与人工错误审阅表。配置位于 `experiments/`，完整命令见 [六组实验终端操作说明](docs/stage5-6-usage.md)，工程验证见 [阶段 5～6 验证记录](docs/stage5-6-validation.md)。真实模型试跑和正式实验均由用户手动启动；工具开发完成不代表已有论文实验结果。

运行历史现可只读查看已登记的独立实验库：在“入口筛选”选择“批量实验”，再选择 V0 或 V1，可查看每组十题及失败记录的答案、证据、用量和轨迹。登记表为 `system-design/experiments/history.json`；本地需保留对应实验数据。接口、存储隔离和验收说明见 [docs/experiment-history-validation.md](docs/experiment-history-validation.md)。

平台新增“批量评测”：上传并版本化问题库，比较标准六组或已发布用户系统，冻结任务后由独立后台进程执行，查看进度、逐题轨迹和比较报告。创建任务不调用模型；启动和补跑需在页面明确确认。数据独立保存在 `data/evaluations/`，使用说明与限制见 [平台批量评测](docs/platform-evaluation.md)。

### 阶段零：实验隔离与兼容性保护

为后续功能演进保护已有实验与历史数据，平台已完成应用/科研双服务与独立环境隔离，并为新冻结任务启用分层校验（旧实验继续沿用原校验，未知格式仅保留历史查看并阻止执行）。详细记录见：

- [阶段零 0A 验收记录](docs/阶段零-0A.md)：资产盘点、备份恢复演练与基线摘要
- [阶段零 0B 验收记录](docs/阶段零-0B.md)：双服务统一入口、存储与环境隔离验证
- [阶段零 0C 验收记录与六项强制验收汇总](docs/阶段零-0C.md) 记录了 GSM8K 正式准入补验（零模型请求）和协议隔离边界。已登记的独立模块可单独更新，修改共享执行文件仍会阻止相关冻结任务续跑。

### MMLU-Pro 固定题单

从 [TIGER-Lab/MMLU-Pro](https://huggingface.co/datasets/TIGER-Lab/MMLU-Pro) 的修订 `b189ec765aa7ed75c8acfea42df31fdae71f97be` 下载 `test-00000-of-00001.parquet` 和 `validation-00000-of-00001.parquet`，放入 `data/experiments/mmlu-pro/raw/`。将 `hyparquet@1.33.1` 的 npm 包解压到 `data/experiments/mmlu-pro/.deps/`，保留包内的 `package/src/node.js` 路径。

在仓库根目录用 Python 3.13.17 运行 `python scripts/prepare_mmlu_pro_manifests.py`。脚本生成 5 题调试、60 题难度校准、100 题开发和 100 题四组对照清单。四组对照从化学、经济学、法律和哲学各抽 25 道新题，排除已使用的题号与重复题干。平台加载时检查题单指纹。四组对照启动后先运行 Single，完成后暂停，确认继续后运行其余三组。

## 系统结构

阶段 4.1 可在“我的系统”创建多套系统，组合现有流程与工作区共享的知识源固定版本，保存草稿、试运行并发布不可覆盖的 v1/v2。问答与历史记录关联当时的完整配置，原入口保留为“临时问答”。阶段 4.1 的历史验收记录见 [docs/stage41-validation.md](docs/stage41-validation.md)。

阶段 4.2 可从角色模板新增、复制、删除实例，包括从其他系统复制；修改名称、提示词、模型参数和检索材料。Expert 使用自己的固定材料检索并调用 LLM，Retriever 仍是本地 BM25 节点。多专家结果按实例隔离，全部完成后统一审核；已发布版本只读。实现、接口与验收说明见 [docs/stage42-validation.md](docs/stage42-validation.md)。浏览器人工验收由用户稍后进行。

```text
React + TypeScript (frontend/, :5173)
  ├─ 实时问答、运行历史、知识源、我的系统、协作协议
  └─ 批量评测 / 实验历史 / 分析与笔记
          │ HTTP / SSE (/api/v1/*)
          ▼
应用服务 backend.app (:8000, .maqa-env/application)     科研服务 backend.research (:8001, .maqa-env/research)
  ├─ 知识库、系统发布、协作协议、交互对话                  ├─ /api/v1/evaluations/*（由应用服务代理，不可用返回 503）
  ├─ data/runtime/, knowledge/, systems/, protocols/     ├─ data/evaluations/, data/experiments/
  └─ 仅通过内部受控接口提供已发布系统不可变快照 ──────────▶ └─ 独立管理题库、实验冻结、账本、分析与笔记
```

前端通过统一 API 入口访问平台，由应用服务将 `/api/v1/evaluations` 代理至科研服务（内部凭证仅在服务端回环通信使用，不传给浏览器）。两个服务各自使用独立的 Python 环境（`.maqa-env/application` 与 `.maqa-env/research`）与独立 SQLite 数据库，互不跨库写入；智能体、路由、Runtime 和知识源导入逻辑位于 `src/`，现有命令行入口 `python main.py` 保持可用。

## 环境要求

- Python 3.12
- Node.js 22
- npm 10+
- 可访问的 OpenAI 兼容模型接口及其 API Key；项目示例使用阿里云百炼托管的 DeepSeek

项目不会提交 `.env`。先复制 `.env.example`，再在本机填写真实配置。

## 安装

### Python

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --timeout 120 --retries 10 -r requirements-api.txt
Copy-Item .env.example .env
```

`requirements-api.txt` 会继承现有核心依赖，并增加 FastAPI、Uvicorn 与 multipart 文件上传依赖。

### 模型配置

在项目根目录的 `.env` 中填写以下变量，变量名保留现有 DeepSeek 命名：

| 变量 | 用途 |
| --- | --- |
| `DEEPSEEK_API_KEY` | 模型接口的真实 API Key |
| `DEEPSEEK_BASE_URL` | OpenAI 兼容接口地址，按服务提供方填写 |
| `DEEPSEEK_MODEL` | 智能体配置未指定模型名时的备用值 |

生成模型默认使用 `deepseek-v4.1-flash-1017`。模型名优先使用智能体 `model_config.model_name`，缺省时从 `DEEPSEEK_MODEL` 读取。新提交的问答和新建评测会将旧别名 `deepseek-v4.1-flash` 固定为 `deepseek-v4.1-flash-1017`，执行配置会记录具体 ID。已保存的历史运行和已冻结的评测继续按原配置追溯。语义检索的 embedding 由知识源单独配置。

后端与 CLI 启动时加载 `.env`。单纯导入材料和本地检索不调用外部模型；执行问答需要模型连接配置。

### 前端

```powershell
Set-Location frontend
npm install
```

## 启动与使用

在仓库根目录执行单入口启动命令（需已准备项目 `venv` 及 `frontend/node_modules`）：

```powershell
.\venv\Scripts\python.exe -B -m scripts.launch
```

启动器会核对 `environments/application.lock` 与 `environments/research.lock`，在 `.maqa-env/` 下准备并分别启动两个独立的后端服务（应用服务默认 `:8000`、科研服务默认 `:8001`，均仅监听回环地址）及前端（默认 `:5173`）。可通过环境变量 `MAQA_WEB_PORT`、`MAQA_APP_PORT`、`MAQA_RESEARCH_PORT` 覆盖端口。

每个 Python 服务的就绪检查最多等待 180 秒，前端为 60 秒。首次创建服务环境时，启动解释器的依赖须与对应锁文件一致。已有独立环境时直接校验该环境。若原 `venv` 需保留其他版本，见 [0B 的隔离初始化说明](docs/阶段零-0B.md)。

- 科研服务不可用时，评测接口返回 `503`，不会自动改用应用环境执行实验，交互对话仍可正常访问。
- 应用服务单独重启时不会终止正在运行的科研任务。
- 整体退出前请先等待实验结束或在界面暂停，再按 `Ctrl+C`。
- 开发调试如需在三个终端分别启动（看独立日志、支持 `--reload`），可直接使用两个 `uvicorn` 加 `npm run dev`（两个后端终端须使用相同的 `MAQA_SERVICE_TOKEN` 与端口，并保留科研端的目录隔离）：

```powershell
# 终端 1：应用后端（:8000，在仓库根目录执行）
$env:MAQA_APP_PORT="8000"; $env:MAQA_RESEARCH_PORT="8001"; $env:MAQA_SERVICE_TOKEN="local-dev-token"
.\.maqa-env\application\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --reload

# 终端 2：科研后端（:8001，在仓库根目录执行）
$env:MAQA_ROLE="research"; $env:MAQA_APP_PORT="8000"; $env:MAQA_RESEARCH_PORT="8001"; $env:MAQA_SERVICE_TOKEN="local-dev-token"
$env:MAQA_KNOWLEDGE_DIR="data\evaluations\runtime\knowledge"; $env:MAQA_SYSTEMS_DIR="data\evaluations\runtime\systems"; $env:MAQA_PROTOCOLS_DIR="data\evaluations\runtime\protocols"; $env:MAQA_RUN_DB_PATH="data\evaluations\runtime\runs.sqlite3"
.\.maqa-env\research\Scripts\python.exe -m uvicorn backend.research:app --host 127.0.0.1 --port 8001 --reload

# 终端 3：前端（:5173）
Set-Location frontend
npm run dev
```

*(也可改用 `.\venv\Scripts\python.exe -B -m scripts.launch --role app|research|web`，会自动共享 `.maqa-env/.service-token` 并注入上述隔离变量。)*

- 完整启动说明与隔离边界见 [阶段零 0B 验收记录](docs/阶段零-0B.md)。

浏览器打开 <http://127.0.0.1:5173>。页面会自动加载 HotpotQA 示例问题，点击“开始协同问答”即可实时查看三个智能体的执行轨迹、问题拆解、检索证据和最终验证结果。

前端页面使用独立路由：`/run`（实时运行）、`/history`（运行历史）、`/knowledge`（知识源）、`/systems`（我的系统）和 `/protocols`（协作协议）。访问根路径会跳转到 `/run`，支持直接打开页面和浏览器前进、后退。系统历史筛选保存在地址参数中，例如 `/history?systemId=sys_a`；清除系统筛选会移除此参数。

应用内切页会保留实时问答状态，以及系统、协议编辑器中尚未保存的内容。实时问答已与页面连接分离，整页刷新可按保存的运行 ID 继续查看轨迹和结果；系统/协议编辑器仍不提供未保存草稿恢复。

生产部署需将前端页面路径回退到 `index.html`，并单独处理 `/api/` 与静态资源。Vite 开发服务器和预览服务器默认支持 SPA 回退。

使用自己的材料时，进入“知识源”页面，创建知识源并上传文件，再点击“用于问答”。在实时运行页选择流程、核对知识源版本并输入与材料相符的问题。HotpotQA 示例继续使用英文问题；用户材料支持中文、英文或混合查询。切换知识源会保留已输入的问题；用户文档不提供自动生成的示例题。运行期间流程、知识源和版本选择会锁定。

后端交互文档位于 <http://127.0.0.1:8000/docs>。

## 选择流程与知识源（阶段 2）

系统清单位于 `system-design/systems/default.json`。默认流程 `multi_hop_qa_v0` 保留反馈重试；`multi_hop_qa_fixed` 在一次验证后结束。默认知识源 `hotpotqa_fixture` 使用真实 V0 样本；`demo_fixture_002` 是用于验证知识源切换的**合成演示材料**，不能用于论文评测。

命令行可以选择流程和知识源：

```powershell
.\venv\Scripts\python.exe main.py --workflow-id multi_hop_qa_fixed --source-id demo_fixture_002 "Which city contains Westhaven University?"
```

`POST /api/v1/qa/stream` 的 JSON 请求可以增加可选的 `workflow_id` 和 `source_id`；只传 `question` 使用当前默认配置。`multi_hop_qa_v0` 保留为兼容流程 ID，当前执行 V1，实际方法以快照中的 `method_id` 和协议版本为准。原始 V0 需要从冻结源码独立复跑。也可通过 `MAQA_SYSTEM_CONFIG_PATH` 指向另一份系统清单，命令行还支持 `--system-config`。清单中的文件路径相对于清单所在目录解析。未知流程、知识源、组件或非法连线会在开始运行前报错。

运行历史、详情、统计和 JSONL 导出分别通过 `/api/v1/runs`、`/api/v1/runs/{run_id}`、`/api/v1/stats/summary` 和 `/api/v1/exports/runs.jsonl` 访问。
每条运行记录保存实际执行的流程与知识源配置快照、配置 SHA-256 和知识文件 SHA-256。`code_version` 默认包含 Git 提交和当前 Python 运行时代码的 SHA-256；即使代码尚未提交，指纹也会随代码内容变化。无 Git 仓库时仍记录源码指纹；部署构建也可通过 `MAQA_CODE_VERSION` 增加构建标识，源码指纹始终保留。历史详情页展示这些标识，便于核对运行所用版本。

运行记录与轨迹默认保存到 `data/runtime/runs.sqlite3`，可通过 `MAQA_RUN_DB_PATH` 指定数据库路径。问答 API 与 CLI 使用同一数据库时，其运行记录会出现在同一历史列表中；默认数据库及其 SQLite 辅助文件已加入 Git 忽略规则。

## 导入用户材料（阶段 3）

在“知识源”页面填写名称并上传中文、英文或混合的 UTF-8（可带 BOM）`.txt`、`.md` 文件。
一份知识源可以包含多个文件：最多 10 个文件，单文件 2 MiB，总计 10 MiB，最多 20,000 个片段。
导入完成后可查看文件清单和带行号的片段预览，点击“用于问答”选择该知识源及版本。
材料无需包含题目、标准答案或支撑事实；实时页会展示文件数和片段数，不生成 HotpotQA 指标或示例题。

TXT 按空行分段，Markdown 识别以 `#` 至 `######` 加空白开头的标题并保留其层级；代码围栏内的标题标记按正文处理。下划线式标题（Setext）暂不识别为标题层级。正文作为普通文本解析，不执行 HTML、不读取外部链接。
长段落在空白边界切分，每片段最多 600 字符，不重叠；单个超长词按字符切分。
行号从 1 开始；字符位置基于去除 BOM、统一换行后的文本，采用起始包含、结束不包含的区间。
原始文件同时保留，证据正文始终从实际索引片段回填。

更新知识源时选择“导入新版本”，上传整套材料。旧版本保留；失败版本不能运行，上一个成功版本继续可用。
删除时，在知识源列表选中一项，点击详情标题旁的“删除知识源”并确认。删除会移除该来源及全部版本的列表与新绑定入口，禁止继续导入版本；已保存系统快照和历史记录引用的本地原件、片段及索引仍保留，以支持旧版本运行和追溯。这不是磁盘文件的永久擦除。正在导入的来源需等待完成后再删除，失败记录可以删除。
问答开始前固定所选版本，实时证据和运行历史显示知识源版本、文件、标题位置和行号。
普通文档导入后即可使用本地 BM25。为支持很小的语料，普通文档的非正 IDF 使用正数下限。

知识库试查、临时问答和新建系统默认使用 Hybrid，也可以选择 BM25 或 Embedding。首次使用向量模式时，在当前知识源版本点击「构建向量索引」。系统草稿需在索引就绪后保存，再试运行或发布。已发布系统和会话使用各自冻结的检索配置。

向量化复用 `.env` 中面向百炼的 `DEEPSEEK_API_KEY` 和业务空间域名，调用 `text-embedding-v4`。构建时提交材料片段，检索时提交查询。启用前确认该 Key 具备向量模型权限，并在「临时问答」为预置演示材料构建索引。

HotpotQA 六组实验 CLI 的新配置使用 `"schema_version": 2`，可显式设置 `"retrieval_mode": "hybrid"`、`"embedding"` 或 `"bm25"`。已有 v1 配置继续使用 BM25。网页评测的逐题材料模式在任务启动后构建并复用逐题向量。
`verified` 是模型的内部验证结果，不能代替标准答案准确率。

CLI 使用同一个导入服务。在项目根目录执行：

```powershell
$knowledgeImport = .\venv\Scripts\python.exe -m src.knowledge.cli create --name "Cedar Institute notes" data/examples/stage3/people.md data/examples/stage3/institute.txt | ConvertFrom-Json
$knowledgeImport.source_id
.\venv\Scripts\python.exe -m src.knowledge.cli list
.\venv\Scripts\python.exe main.py --workflow-id multi_hop_qa_fixed --source-id $knowledgeImport.source_id --source-version 1 "Which city hosts the institute founded by Mara Vale?"
.\venv\Scripts\python.exe -m src.knowledge.cli add-version $knowledgeImport.source_id data/examples/stage3/people.md data/examples/stage3/institute.txt
```

上述材料是自建合成演示语料。预期多跳答案为 Northbridge，开设年份为 2008，材料没有提供 Mara Vale 的配偶信息。

使用用户知识源运行 CLI 问答时必须明确提供英文问题；不传问题的默认 HotpotQA 演示行为只适用于原有入口。

默认存储为 `data/knowledge/knowledge.sqlite3` 和 `data/knowledge/<source_id>/<version>/`，已加入 Git 忽略规则。
可用 `MAQA_KNOWLEDGE_DIR` 指定目录；CLI 导入也支持全局 `--knowledge-dir` 和 `--system-config`。
自定义目录时，问答 API/CLI 需使用同一个 `MAQA_KNOWLEDGE_DIR`；CLI 全局参数放在 `create`、`add-version` 或 `list` 子命令之前。用户知识源属于本机工作区，不同系统和实例可引用同一材料的固定版本。
支持本地单用户、单 Web 后端及独立运行 worker；导入为同步操作，重启后中断的导入标记为失败，可重新导入。

HTTP 接口：

| 接口 | 用途 |
| --- | --- |
| `POST /api/v1/knowledge/sources` | multipart 字段 `name`、多个 `files`，创建知识源 |
| `GET /api/v1/knowledge/sources` | 查看知识源列表 |
| `GET /api/v1/knowledge/sources/{source_id}` | 查看版本、文件概况和错误 |
| `DELETE /api/v1/knowledge/sources/{source_id}` | 删除可选来源，保留快照材料；重复删除返回成功，导入中返回 409 |
| `POST /api/v1/knowledge/sources/{source_id}/versions` | multipart 多个 `files`，导入整套材料的新版本 |
| `GET /api/v1/knowledge/sources/{source_id}/versions/{version}/chunks` | 使用 `limit`、`offset` 分页预览片段 |

已创建版本的导入失败返回 HTTP 422，`detail` 包含 `source_id`、`version`、`code` 和 `message`。名称校验等创建前错误没有版本 ID；缺少必填表单字段时使用 FastAPI 的请求校验错误格式。访问不存在的知识源返回 HTTP 404。
问答请求可增加正整数 `source_version`；省略时使用最新成功导入的版本。预置 HotpotQA 记录没有文档版本，向其提交 `source_version` 会被拒绝；不存在或未就绪的用户文档版本也不能运行。
`/api/v1/system/options` 返回已绑定且可用的文档源和版本；普通文档的题型、标准支撑事实与示例题为 `null`。

## 验证

后端与现有核心测试：

```powershell
.\venv\Scripts\python.exe -m pytest
```

常规测试默认排除 `integration` 标记的真实模型测试。`pytest.ini` 已固定 `--basetemp=.pytest-tmp`，直接运行上面的命令即可，不需要再手动补 `--basetemp`。

全项目只用两个 basetemp 名：离线回归 `.pytest-tmp`，真实模型测试 `.pytest-live`。`--basetemp` 每次运行会清空目标目录，固定复用即可。仓库根的 `conftest.py` 会忽略其他 `.pytest-tmp-*` 名字（打印一条 UserWarning 后改用 `.pytest-tmp`），所以不要再另起新名字——那样只会堆积残留目录（曾累积 22 个、约 125 MB）。需要留证据时，把结果 JSON 归档到 `docs/` 下（既有 `*-results.json` 即此做法），不要依赖 basetemp 目录长期保存。

前端：

```powershell
Set-Location frontend
npm run type-check
npm run test
npm run build
```

真实模型集成测试会产生外部调用，默认不执行；需要时显式运行：

```powershell
.\venv\Scripts\python.exe -m pytest -m integration -v
```

当前包含两个真实模型测试：

- 原有 API/CLI 回归：分别通过流式 API 和实际 CLI 进程执行一题，核对答案、相同 `run_id` 的 SSE/轨迹/历史详情，以及两个流程模板和两个预置知识源。
- 用户文档验收：通过上传 API 导入两份英文材料，固定文档版本后执行单跳、跨文件多跳和材料无答案三题，并检查结果及引用来源字段。

缺少模型连接配置时测试会跳过；跳过不代表完成真实模型验收。测试使用临时运行数据库；文档验收还使用独立临时知识目录。

只运行用户文档真实模型验收时，在项目根目录执行：

```powershell
.\venv\Scripts\python.exe -m pytest tests/test_integration_deepseek.py -m integration -k document --basetemp .pytest-live -v
```

阶段 3 的已记录验收结果和人工证据核对见 [阶段 3 验收记录](docs/stage3-validation.md)，实际模型输出见 [验收结果 JSON](docs/stage3-live-results.json)。该记录注明执行日期与验收限制，不代表每次复验都会产生相同模型输出。

## 诊断、生命周期、耗时与中文检索

实时问答使用独立后台进程，页面断连后继续执行；刷新后可找回同一运行，明确停止会等待执行端确认。实时页、运行历史和逐题评测提供统一诊断与耗时分析，批量 worker 继续保留首次成绩和单独补跑。知识源详情提供本地“检索试查”；新中文材料使用独立的混合索引版本，旧英文索引保持原语义。

接口、迁移备份、故障恢复、中文检索范围和验收边界见 [本轮能力说明](docs/platform-capabilities-20261106.md)。代码变化后，先前冻结的评测任务仍受原源码指纹约束，修改执行条件需复制配置、重新预检并新建任务。

## 当前边界

当前支持 Planner、Retriever、Expert、Validator、Lead 五类注册角色，保留四种原有执行模板的兼容入口；协作协议页提供六种可保存和版本化的起始模板，新系统统一选择个人协议的明确发布版本或草稿修订。每套系统 1～5 个实例，支持 HotpotQA 单条记录和中文、英文或混合 TXT/MD 多文件知识源。前端提供实例/协议配置、实时问答、运行历史和材料版本管理。
每个检索角色首版绑定一个材料版本；多专家可以分别绑定不同材料，由审核者汇总证据。DOCX/PDF、OCR、向量检索和单个实例联合检索多个知识源尚未实现。
首版用户协议支持顺序、单层并行汇合、白名单条件路由和有限循环。独立智能体库、跨运行记忆、自进化学习、系统包导出、异机启动、任意嵌套图和稳定的非流式对外问答 API 属于后续阶段。
