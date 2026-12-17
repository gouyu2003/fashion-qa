# Multi-Agent QA

基于 LangGraph 的多智能体协同问答系统，已实现运行轨迹持久化、配置驱动的协作流程、用户材料导入与知识源版本管理、阶段 4.0 的问答修复与最小 HotpotQA 批量评测、阶段 4.1 的用户问答系统配置管理，以及阶段 4.2 的动态智能体实例与配置编辑。当前自适应方法标识为 `multi_agent_adaptive_v1`。

阶段 4.3 已接入用户协作协议的草稿/不可变版本管理、受约束的阶段与路由编辑，以及共用校验与编译入口的固定流水线、反馈重试流水线、单专家问答、多专家汇总、Lead Agent、Debate 与受控 ReAct 推理检索七种起始模板。离线验证通过；真实模型验收待授权，阶段 4.2/4.3 的浏览器人工验收合并进行，详见 [阶段 4.3 实现与验收](docs/stage43-validation.md)。

在此基础上，面向多轮对话 `/chat` 工作台新增三阶段增强：
1. **知识库能力画像与需求翻译对齐（`profile-v1` / `chat-hybrid-v6`）**：为已导入知识源构建结构与维度画像，将“少女感、通勤平整、不透肉”等宏观设计需求翻译为库内颗粒度检索线索；
2. **默认关闭、按需开启的联网搜索（`web_search`）**。支持本机 Docker SearXNG、`bocha`、`tavily` 和 `serper`。可在 `/chat` 手动开启，或通过获得管理员联网授权的[已发布系统 API](docs/published-api.md) 按轮开启。网络来源与知识库证据分开展示。
3. **受控 ReAct 推理检索协议（`react`）**：在通用协议引擎中新增 `reason_act -> review` 模板，支持多轮拆分 `local_search` / `web_search` 与改词重搜，并具备步数、资源、去重与外网权限四重受控保护。

默认流程使用 Planner、Retriever、Answer-Validator 三个智能体，保留“固定流水线”和“反馈重试”。用户系统另支持单专家问答、多专家串行或并行汇总，可创建 1～5 个独立实例。知识源可选择预置 HotpotQA 记录，也可通过界面或 CLI 导入一组中文、英文或混合的 UTF-8 TXT/MD 文件。用户可以选择知识源及版本、测试问答，并从实时结果和历史记录追溯到具体文件与原文位置。

原 V0 的真实 HotpotQA `bridge` 样本仍作为默认演示与回归基线保留。反馈重试流程支持证据不足时补充检索、证据冲突时重新规划；固定流程在一次验证后结束。

阶段 4.0 的 Planner 允许 1–4 个必要子问题；Retriever 继续使用本地 BM25，有命中时显示“待验证”，由 Validator 判断能否回答原问题。`system-design/agents/retriever.json` 的 `retrieval_config.top_k` 默认 3，必须是正整数。第二跳优先检索从前一步原文中识别的新实体对应材料。HotpotQA 最终引用包含标题与零起始句子索引，TXT/MD 引用保留文件、版本和行号；服务器只回填能唯一定位的原文。

阶段 4.0 的验收与复跑说明见 [docs/stage4-validation.md](docs/stage4-validation.md)。最小实验入口为 `python -m src.evaluation.batch`，输入数据与实验数据库保存在被 Git 忽略的 `data/experiments/`，固定样本清单和可审阅报告保存在 `docs/`。

阶段 5～6 新增七组基线实验入口 `python -m src.evaluation.experiment`（原六组基线已扩展纳入 `react`）：固定数据用途与样本、冻结方法配置、断点恢复、首次尝试与补跑分开统计，并导出 Joint 指标、配对比较与人工错误审阅表。配置位于 `experiments/`，完整命令见 [六组实验终端操作说明](docs/stage5-6-usage.md)，工程验证见 [阶段 5～6 验证记录](docs/stage5-6-validation.md)。真实模型试跑和正式实验均由用户手动启动；工具开发完成不代表已有论文实验结果。

运行历史现可只读查看已登记的独立实验库：在“入口筛选”选择“批量实验”，再选择 V0 或 V1，可查看每组十题及失败记录的答案、证据、用量和轨迹。登记表为 `system-design/experiments/history.json`；本地需保留对应实验数据。接口、存储隔离和验收说明见 [docs/experiment-history-validation.md](docs/experiment-history-validation.md)。

平台新增“批量评测”：上传并版本化问题库，比较标准七组基线（含 `ReAct 智能体`）或已发布用户系统，冻结任务后由独立后台进程执行，查看进度、逐题轨迹和比较报告。创建任务不调用模型；启动和补跑需在页面明确确认。数据独立保存在 `data/evaluations/`，使用说明与限制见 [平台批量评测](docs/platform-evaluation.md)。

## 系统结构

阶段 4.1 可在“我的系统”创建多套系统，组合现有流程与工作区共享的知识源固定版本，保存草稿、试运行并发布不可覆盖的 v1/v2。问答与历史记录关联当时的完整配置，原入口保留为“临时问答”。阶段 4.1 的历史验收记录见 [docs/stage41-validation.md](docs/stage41-validation.md)。

阶段 4.2 可从角色模板新增、复制、删除实例，包括从其他系统复制；修改名称、提示词、模型参数和检索材料。Expert 使用自己的固定材料检索并调用 LLM，Retriever 仍是本地 BM25 节点。多专家结果按实例隔离，全部完成后统一审核；已发布版本只读。实现、接口与验收说明见 [docs/stage42-validation.md](docs/stage42-validation.md)。浏览器人工验收由用户稍后进行。

```text
React + TypeScript (frontend/)
  ├─ 对话工作台 (/chat)：多轮会话、需求对齐、按需联网开关、分段回复、面料/原文侧边栏
  ├─ 实时运行 (/run)：选择流程/系统、知识源和版本
  ├─ 运行历史 (/history)：轨迹、证据、统计、JSONL 导出
  ├─ 知识源 (/knowledge)：多文件上传、版本与画像、片段预览
  ├─ 我的系统 (/systems)：动态实例编辑、协议版本绑定、草稿、试运行、不可变发布版本
  ├─ 协作协议 (/protocols)：阶段/路由编辑、7 种模板配置校验、草稿、不可变发布版本
  └─ 批量评测：版本化问题库、7 组标准基线或已发布系统对比实验
          │ HTTP / SSE
          ▼
FastAPI (backend/)              CLI (main.py / src.knowledge.cli)
          │                               │
          ├─────────── 共用服务 ────────────┤
          │                               │
          ▼                               ▼
RunService + 多协议 Runtime        知识源导入与画像服务
  ├─ chat_context (v6)：分流 + 对齐  解析 → 切分 → 建索引 → 画像 (profile-v1)
  ├─ 协议图引擎（LangGraph）                 │
  │    ├─ Planner/Retriever/Validator       ▼
  │    ├─ Expert / Lead / Debate    知识源 SQLite + 原件/片段/索引
  │    └─ ReAct：reason_act ──► review  data/knowledge/
  │              │      ▲
  │              ▼      │
  │        local_search / web_search (默认关，按需开启，例如本机 Docker SearXNG)
  └─ 后置整理：knowledge + web_evidence 严格隔离 + general 补充
          │
          ▼
运行/会话记录 SQLite         系统 / 协议 / 评测数据
data/runtime/runs.sqlite3    data/systems/ · data/protocols/ · data/evaluations/
```

前端负责用户交互，后端提供接口适配；智能体、路由、Runtime 和知识源导入逻辑位于 `src/`。问答 API 与 CLI 共用 `RunService`，界面上传与 CLI 导入共用知识源导入服务。运行记录库与知识源管理库分别保存，现有命令行入口 `python main.py` 保持可用。

## 环境要求

- Python 3.12（仅本机源码运行或开发时需要；使用 Docker 单容器启动时无需本机配 Python/Node 环境）
- Node.js 22
- npm 10+
- 可访问的 OpenAI 兼容模型接口及其 API Key；项目示例使用阿里云百炼托管的 DeepSeek
- （可选）Docker Desktop：用于 Docker 单容器一键部署整个平台，或启用本机零成本 SearXNG 联网搜索服务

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

### 联网搜索配置（可选）

已发布系统的 API Key 默认禁止联网。管理员可在「我的系统 → 已发布版本 → API 服务 → 密钥管理」直接为已有密钥开启权限。调用方每轮传入 `web_search: true` 才允许按需搜索。API 返回 `web_sources` 与 `web_search_status`，不改变知识库验证结果。

`/chat` 页面的联网搜索开关默认关闭、按需开启。后端 [web_search.py](src/knowledge/web_search.py) 支持多种搜索引擎后端，可在 `.env` 中按需要配置：

| 变量 | 用途 |
| --- | --- |
| `MAQA_WEB_SEARCH_PROVIDER` | 引擎选择：`searxng` / `bocha` / `tavily` / `serper` / `disabled`；默认 `searxng` |
| `SEARXNG_BASE_URL` | SearXNG 地址；本机直连默认 `http://127.0.0.1:8080`，Docker 容器连宿主机 SearXNG 用 `http://host.docker.internal:8080`，使用 Compose `search` profile 用 `http://searxng:8080` |
| `BOCHA_API_KEY` | 选填；使用博查搜索时填写 |
| `TAVILY_API_KEY` | 选填；使用 Tavily 搜索时填写 |
| `SERPER_API_KEY` | 选填；使用 Serper Google 搜索时填写 |
| `MAQA_WEB_SEARCH_DISABLED` | 设为 `1` 时强制禁用全部外部联网请求 |

若在本机使用 SearXNG，需提前启动 Docker 容器并打开 JSON 输出格式；当 `MAQA_DISABLE_MODEL_CALLS=1` 时，外部联网调用同样会自动关闭。若不希望部署 Docker，可将 `MAQA_WEB_SEARCH_PROVIDER` 改为 `bocha` / `tavily` / `serper` 并填写对应 API Key，或设为 `disabled` 关闭联网搜索。

#### 本机 Docker SearXNG 启动步骤

1. 在仓库外新建配置目录并写入 `settings.yml`（关键是启用 `json` 输出并开启当前网络可访问的搜索引擎）：

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\tools\searxng" | Out-Null
@'
use_default_settings: true

server:
  secret_key: "change-this-to-a-random-local-key"
  limiter: false
  image_proxy: false

search:
  safe_search: 0
  autocomplete: ""
  default_lang: "zh-CN"
  formats:
    - html
    - json

engines:
  - name: bing
    engine: bing
    shortcut: bi
    disabled: false
  - name: baidu
    engine: baidu
    shortcut: bd
    disabled: false
  - name: sogou
    engine: sogou
    shortcut: sg
    disabled: false
  - name: wikipedia
    engine: wikipedia
    shortcut: wp
    disabled: true
  - name: google
    engine: google
    disabled: true
  - name: duckduckgo
    engine: duckduckgo
    disabled: true
'@ | Set-Content -Encoding UTF8 "$env:USERPROFILE\tools\searxng\settings.yml"
```

2. 首次创建并启动容器（端口仅绑定本机回环 `127.0.0.1:8080`）：

```powershell
docker run -d --name fashion-qa-searxng -p 127.0.0.1:8080:8080 -v "$env:USERPROFILE\tools\searxng:/etc/searxng" searxng/searxng
```

后续重启电脑后，只需重新启动已有容器：

```powershell
docker start fashion-qa-searxng
```

3. 验证 JSON 接口已就绪（返回结果列表即成功）：

```powershell
Invoke-RestMethod "http://127.0.0.1:8080/search?q=cotton&format=json" | Select-Object -ExpandProperty results | Select-Object -First 3 title, url
```

### 前端

```powershell
Set-Location frontend
npm install
```

## 启动与使用

### 方式一：本机源码开发启动（双终端）

使用两个 PowerShell 终端。

终端一，在项目根目录启动后端：

```powershell
.\venv\Scripts\Activate.ps1
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8100
```

终端二，启动前端：

```powershell
Set-Location frontend
npm run dev
```

浏览器打开 <http://127.0.0.1:5273> 或 <http://localhost:5273>。

### 方式二：Docker 单容器启动（完整平台）

无需在本机安装 Python / Node.js 依赖，镜像会自动多阶段编译前端并由后端托管静态资源与 SPA 回退，同时持久化挂载 `./data`。

1. 确保 `.env` 中已填写模型 Key，并在本机 `local-demo` 验证时加上容器访问开关（`enterprise` 模式会自动忽略该开关）：

```dotenv
MAQA_AUTH_MODE=local-demo
MAQA_LOCAL_ALLOW_CONTAINER_ACCESS=1
# 如需连宿主机已运行的 SearXNG：SEARXNG_BASE_URL=http://host.docker.internal:8080
# 如需用 Compose search profile 一并拉起内置 SearXNG：SEARXNG_BASE_URL=http://searxng:8080
```

2. 构建并启动容器：

```powershell
# 仅启动平台容器
docker compose up -d --build

# 或一并启动平台 + 内置 SearXNG（配置位于 docker/searxng/settings.yml；若 8080 已被旧容器占用请先停止旧容器）
docker compose --profile search up -d --build
```

3. 查看状态并在浏览器打开 <http://localhost:8100>（健康检查接口：<http://127.0.0.1:8100/api/v1/health>）：

```powershell
docker compose ps
docker compose logs -f app
```

4. 停止容器（数据保存在 `./data`，换电脑迁移时先停止容器再复制 `./data` 和 `.env`）：

```powershell
docker compose down
```

完整的跨电脑数据迁移与企业外层 HTTPS Nginx 反代配置模板见 [Docker 部署与迁移指南](docs/docker-deployment.md)。

### 账号与页面说明

本机模式首次启动会初始化管理员 `admin / admin123` 和企划成员 `user / user123`。旧版仍使用默认密码的 `demo` 账号在升级后会沿用原 ID 改为 `user`，需要重新登录。两个地址的登录 Cookie 分别保存，请在同一地址完成一次登录和操作。

如需另开一套本机开发服务，在两个启动终端中分别配置相同的 `MAQA_DEV_WEB_PORT` 和 `MAQA_DEV_API_PORT`，并把 Uvicorn 的 `--port` 改为后者。

管理员可在「实时运行」查看完整协作轨迹，并在「我的系统」发布供企划成员使用的版本。企划成员登录后可使用已发布的系统问答并只读查资料。密码和账号管理位于左下角账号菜单。新设密码为 8–128 位。

已有会话升级时归属预置管理员。升级前先停止后台运行并备份运行库，迁移时程序还会在原库旁建立 `.pre-auth-backup` SQLite 副本。企划成员删除会话后，关联运行仍由管理员在历史中查看。

企业环境应设置 `MAQA_AUTH_MODE=enterprise` 和 `MAQA_AUTH_ORIGIN=https://<实际域名>`，前端构建产物和 `/api` 由同一个 HTTPS 站点提供，后端绑定在内部回环地址。首次初始化时为 `MAQA_BOOTSTRAP_ADMIN_PASSWORD` 与 `MAQA_BOOTSTRAP_DEMO_PASSWORD` 提供不同密码。若复用本机运行库，先在本机账号菜单中替换两份默认密码。反向代理应保留 SSE 流式传输，且只向后端传递可信代理生成的转发头。

HTTP 客户端先向 `/api/v1/auth/login` 登录，保留响应 Cookie。POST、PUT、PATCH 和 DELETE 请求携带同源 `Origin` 及登录返回的 `X-CSRF-Token`，登录请求本身只需 `Origin`。直接调用 `src/` 的 CLI 仍使用本地命令行入口。

前端页面使用独立路由：`/chat`（多轮对话工作台）、`/run`（实时运行）、`/history`（运行历史）、`/knowledge`（知识源）、`/systems`（我的系统）和 `/protocols`（协作协议），并包含批量评测视图入口。访问根路径默认跳转到 `/chat`，支持直接打开页面和浏览器前进、后退。系统历史筛选保存在地址参数中，例如 `/history?systemId=sys_a`；清除系统筛选会移除此参数。

应用内切页会保留实时问答状态，以及系统、协议编辑器中尚未保存的内容。实时问答已与页面连接分离，整页刷新可按保存的运行 ID 继续查看轨迹和结果；系统/协议编辑器仍不提供未保存草稿恢复。

生产部署需将前端页面路径回退到 `index.html`，并单独处理 `/api/` 与静态资源。Vite 开发服务器和预览服务器默认支持 SPA 回退。单容器 Docker 部署、跨电脑数据迁移与企业外层 Nginx 反代模板见 [Docker 部署与迁移指南](docs/docker-deployment.md)。

使用自己的材料时，进入“知识源”页面，创建知识源并上传文件，再点击“用于问答”。在实时运行页选择流程、核对知识源版本并输入与材料相符的问题。HotpotQA 示例继续使用英文问题；用户材料支持中文、英文或混合查询。切换知识源会保留已输入的问题；用户文档不提供自动生成的示例题。运行期间流程、知识源和版本选择会锁定。

后端接口文档位于 <http://127.0.0.1:8100/docs>，使用同一主机名登录管理员后可打开。

第三方业务后端可以直接调用已发布的系统。管理员进入「我的系统 → 已发布版本 → API 服务」创建版本专属密钥、复制调用示例、查看调用记录。详见[已发布系统 API 接入说明](docs/published-api.md)。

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

在“知识源”页面填写名称，上传 TXT、MD、CSV、XLSX、DOCX、PDF、PNG、JPG、JPEG 或 WEBP。TXT/MD 使用 UTF-8，CSV 也支持 GB18030。旧版 DOC/XLS 请先另存为 DOCX/XLSX。
每个版本最多 50 个文件，单文件 20 MiB，总计 100 MiB，最多 20,000 个片段。XLSX 的公式列使用已保存的计算值。独立图片可以在资料库和引用中查看原图，Excel 引用显示工作表和行号，PDF 引用显示页码。
视觉识别默认关闭。目标百炼工作空间可以调用视觉模型且资料允许外发时，设置 `MAQA_VISION_DISABLED=0`。模型由 `MAQA_VISION_MODEL` 指定，默认 `qwen3.7-plus`，复用 `DEEPSEEK_API_KEY` 和 `DEEPSEEK_BASE_URL`。启用后，待识别的图片和 PDF 扫描页发送至百炼。可提取正文的 PDF 页在本地导入，扫描页未能识别时会显示解析提示。
图片最多 3,200 万像素，PDF 每份最多 500 页和 24 个识别页，每批最多调用视觉模型 60 次。Office 文档解包上限为 128 MiB，XLSX 和 CSV 支持最多 256 列。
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

HotpotQA 基线实验 CLI 的新配置使用 `"schema_version": 2`，可显式设置 `"retrieval_mode": "hybrid"`、`"embedding"` 或 `"bm25"`。已有 v1 配置继续使用 BM25。网页评测的逐题材料模式在任务启动后构建并复用逐题向量。

## 多轮对话、需求对齐、联网搜索与 ReAct 协议

- **知识库画像与需求翻译对齐（`profile-v1` / `chat-hybrid-v6`）**：导入文档版本时会自动构建结构与主题维度画像（[profile.py](src/knowledge/profile.py)），亦可通过 `POST /api/v1/knowledge/sources/{source_id}/versions/{version}/profile` 补建或生成语义摘要。`/chat` 在 `chat_context` 阶段结合所绑定的知识源画像，将“少女感”“上身平整、不透肉”“可正常机洗”等宏观设计需求翻译为库内属性维度与检索线索（`aligned_queries`、`alignment_note`）注入后续 Planner / Expert / Lead；若库内确实无覆盖则诚实维持 `insufficient` 边界。服装面料示例集与对齐对比脚本见 [eval_alignment_cases.json](data/fashion-demo/eval_alignment_cases.json) 和 [eval_fashion_alignment.py](scripts/eval_fashion_alignment.py)。
- **多轮工作台与按需联网（`POST /api/v1/conversations/{conversation_id}/messages`）**：会话工作台 `/chat` 采用固定视口内部滚动与多段流式输出（`knowledge` / `web` / `general`），支持在侧边栏对比面料卡并追溯原文位置。消息请求新增 `web_search: bool = False` 字段；开启时，传统固定/多智能体流程会在前置判定需要实时外网资料或本地 `insufficient` 时调用一次 `web_search` 并单独生成 `联网补充` 与 `联网参考来源（W1..Wn）`。外部网页证据严格保存于 `web_evidence`，不写入 `supporting_evidence`，也不改变本地 `verified` 核验结果。
- **受控 ReAct 协议模板（`react`）**：协作协议新增 `ReAct 推理检索` 模板（`reason_act` 绑定 1 个 Expert 槽位，完成后或超限转入 `review` 校验阶段）。智能体可按 `Thought -> Action -> Observation` 循环自主拆解多主题问题，依次调用 `local_search`、`web_search` 或 `finish` 并按结果动态改词重搜。执行全程受 `max_visits`（超限经 `on_limit='review'` 收口）、`ResourceGuard` 预算、同查询重复熔断以及联网开关隔离四重约束；批量评测对比实验（`MethodId='react'`，可配 `react_steps`）默认关闭外部联网，以保证与另外六种基线在同题材料下的公平对比。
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
| `POST /api/v1/knowledge/sources/{source_id}/versions/{version}/profile` | 查看或按需构建该知识源版本的 `profile-v1` 能力画像与可选语义摘要 |
| `GET /api/v1/knowledge/sources/{source_id}/versions/{version}/chunks` | 使用 `limit`、`offset` 分页预览片段 |
| `GET /api/v1/knowledge/sources/{source_id}/versions/{version}/files/{filename}` | 登录后查看该版本登记的原图。传入 `thumbnail=true` 可取缩略图 |

含图片或 PDF 的批次通过预检后返回 HTTP 202，响应包含 `source_id` 和 `import_version`。通过来源详情查询该版本的 `status`、`processed_files`、`total_files` 和失败原因。版本就绪后可以使用 BM25，Hybrid 需要为该版本单独构建向量索引。
同步导入和异步预检失败返回 HTTP 422。已分配版本时，`detail` 包含 `source_id`、`version`、`code` 和 `message`。访问不存在的知识源返回 HTTP 404。
问答请求可增加正整数 `source_version`；省略时使用最新成功导入的版本。预置 HotpotQA 记录没有文档版本，向其提交 `source_version` 会被拒绝；不存在或未就绪的用户文档版本也不能运行。
`/api/v1/system/options` 返回已绑定且可用的文档源和版本；普通文档的题型、标准支撑事实与示例题为 `null`。

## 验证

后端与现有核心测试（建议在离线环境变量 `MAQA_DISABLE_MODEL_CALLS=1` 下运行，确保不触发外部模型与外部网页请求）：

```powershell
$env:MAQA_DISABLE_MODEL_CALLS = '1'
.\venv\Scripts\python.exe -m pytest
```

针对本轮新增能力的专项测试与离线画像检查脚本：

```powershell
$env:MAQA_DISABLE_MODEL_CALLS = '1'
.\venv\Scripts\python.exe -m pytest tests/test_knowledge_profile.py tests/test_chat_alignment.py tests/test_web_search.py tests/test_react_protocol.py -q
.\venv\Scripts\python.exe scripts/eval_fashion_alignment.py --profile-only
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

当前支持 Planner、Retriever、Expert、Validator、Lead 五类注册角色，保留四种原有执行模板的兼容入口；协作协议页提供七种可保存和版本化的起始模板（含 `ReAct 推理检索`），新系统统一选择个人协议的明确发布版本或草稿修订；批量评测同时支持七组标准基线（含 `react`）。每套系统 1～5 个实例，支持 HotpotQA 单条记录和中文、英文或混合 TXT/MD/表格/文档/图片多文件知识源。前端提供 `/chat` 多轮对话（含按需联网搜索与面料对照侧栏）、实例/协议配置、实时问答、运行历史、批量评测和材料版本管理。
每个检索角色绑定一个材料版本。多专家可以分别绑定不同材料，由审核者汇总证据。
首版用户协议支持顺序、单层并行汇合、白名单条件路由和有限循环。独立智能体库、跨运行记忆、自进化学习、系统包导出、异机启动、任意嵌套图和稳定的非流式对外问答 API 属于后续阶段。
