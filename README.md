# 小店销售额经营助手

以实体奶茶店为样例，围绕门店销售额涨跌提供实时数据展示、主动提醒、打烊简报、对话归因和经验记录。商品、品类及交易维度可以扩展到其他零售门店。

## 启动

需要 Python 3.10+，使用标准库 HTTP 服务、SQLite 和原生前端，无需 npm 构建。

```bash
python run.py --open
```

Windows 可双击 `start.cmd`。默认地址为 `http://127.0.0.1:18765`；端口占用时使用 `python run.py --port 18766 --open`。

首次启动自动创建 `data/tea.sqlite3` 并生成模拟数据：63 个历史日、固定演示日 2026-12-02、当天 10 种经营情境，以及明日和后续 7 日的计划与外部信息快照。销售额归因使用模拟交易与外部快照。经营风向可展示另行标注的公开资料。SQLite 运行文件不纳入版本控制。

## 已实现能力

- 实时看板读取当前经营快照，展示净销售额、分时销售与历史同期、近一小时五分钟客流切片、未来一小时到店客流估计、投流、体验和履约。新品可对照过往同类新品的上市同龄日均值；优惠活动按目标进度和同范围销售表现复盘。手动刷新与页面自动刷新共用只读 `/api/dashboard`，刷新偏好保存在当前浏览器。
- 主动提醒在助手内单独设置，后台自动轮询默认关闭，开启后的默认间隔为 15 分钟。扫描准备带证据的候选，主 Agent 筛选、冷却和去重后写入助手对话。
- 打烊简报：整体销售额、核心贡献、明日事件、基线预测范围、建议和一个关键澄清问题。
- 简报调度：在对话输入区的“简报设置”配置启停、触发时间、回放/实际北京时间及模型启用。默认回放 22:10；服务关闭时不运行。
- 证据与版本：简报可打开固定快照的原数据看板，店主澄清后生成新版本。
- 深度归因与经验：支持快速定位、横纵交替下钻、公式对账、经营证据核验、澄清重判、行动前后比较与经验维护。
- 每日经营风向：每天 06:00 准备前一日公开信息；店主可主动搜索、关注来源、配置板块与条数、收藏，并在右侧助手中讨论新品、竞品、优惠和供应商决策。

主指标为已确认商品行实收减截至观察时点已知的成功退款；广告平台归因售券额独立展示。不同维度的贡献不能相加，金额分解不等同于因果效应。

### Agent 流程与取证

普通对话由主 Agent 判断是否续接任务，再分派到事实查询或归因。事实查询把问题转成限定指标、周期、维度和筛选项的查询计划，由现有参数化 SQL 工具执行。日期缺失时可以补充，任务 ID 保持一致。

对话发送“今天鲜果饮品的销售额为什么下降？”可打开「看证据与取证过程」。

```mermaid
flowchart TD
    Owner["店主 · 提问、澄清或点击功能卡"] --> Main["主 Agent · 持久上下文、Task 管理、意图路由与触达筛选"]
    StoreMemory["门店档案、现场事实、历史经验与偏好"] -->|按范围和有效期召回| Main

    PollClock["后台定时扫描 · 默认关闭，启用后默认 15 分钟"] --> Scanner["Proactive · 数据检查与结构化候选"]
    Scanner -->|候选事实、证据和建议| Main
    Main -->|重要性筛选、去重、冷却和改写| Inbox["经营助手 · 结论、建议、澄清与证据入口"]

    Main -->|事实查询| Fact["轻链路 · 提取范围与指标、参数化查询、无数据兜底"]
    Fact --> Inbox
    Main -->|深度归因：委派任务和门店记忆| Scope["归因子 Agent · 明确问题、日期、水位、范围与共享基线"]
    Scope --> Internal["内部经营取证 · 金额贡献、公式、渠道、商品、活动与现场"]
    Scope --> External["外部因素 Skill 与 Tool · 本地、周边、网络、竞品、天气、事件、节假日"]
    Scope --> Knowledge["行业与门店长文本知识库 · BM25 / BGE"]
    Internal --> Probes["三条候选分支轻量试探"]
    External --> Probes
    Knowledge --> Probes
    Probes --> Primary["选主分支"] --> React["ReAct · 横向维度与纵向公式、影响因素交替下钻"]
    React --> Verify["交叉验证 · 同窗、反证、证据等级与停止条件"] --> Inbox
    Verify --> Experience["按 Task 沉淀经验卡 · 去重、核验与复用"]

    DailyClock["打烊定时或店主请求"] --> Daily["打烊简报 Workflow · 取数、内外信息、预测、编辑校验与版本"] --> Inbox
    WindClock["每日 06:00"] --> WindFeed["每日经营风向 · 前一日公开信息、来源与板块配置"] --> WindPage["风向信息流 · 搜索、收藏与来源链接"]
    Owner -->|风向搜索或功能卡| WindTools["风向专用 Skill / Tool · 新品、竞品、优惠与供应商"] --> Inbox
    BoardRefresh["店主刷新或页面自动刷新"] --> Dashboard["实时看板 · 经营快照与客流预测"]
```

图中打烊简报和每日风向各有独立调度；事实查询不进入 ReAct。主 Agent 负责对话路由与主动候选筛选，数据提取、归因下钻和简报取数由对应链路完成。看板刷新只读取后端经营快照，不触发后台 Proactive 扫描。

归因子 Agent 锁定日期、范围、数据水位和共享可比基线。内部快扫与现场事实读取、外部七类来源读取及行业知识检索并行。内部链路沿用诊断事务，能读取店主刚补充的事实；外部读取使用独立的只读连接。外部来源覆盖本地同行与消费、周边、网络、竞品、天气、活动和节假日。观察信号能作为候选，预报、排期和网络样本带来源限制进入背景记录。

ReAct 先对最多三条候选金额分支做轻量试探，选出一个主分支，再交替进行横向维度定位、纵向公式与影响因素分解、子切片复核。模型只可选择当轮已注册动作，运行器校验范围并保存观察。事件核验比较固定基线、前中后窗口和互斥参照。子 Agent 汇总内外证据，按反证调整判断并产出建议或一个关键追问。补充事实仍用同一交易快照，生成同一任务的新诊断版本。单次最多 20 轮，子 Agent 动作选择最多调用模型 2 次，模型预算 14 秒；主 Agent 路由另计。

- `GET /api/registry` 返回已注册的 Skill 和 Tool 清单。Skill 正文保存在 `skills/*/SKILL.md`，工具注册与参数以 `backend/tools.py` 和 `backend/analysis_tools.py` 为准。
- `GET /api/case?id=...` 返回版本、下钻路径、未展开分支、金额因素和可追溯工具记录。旧 Skill ID 保留兼容映射。
- `GET /api/task?id=...` 返回任务状态、关联消息和路由事件。提醒或日报启动的归因会记录来源任务。
- 行动标记“已完成”后可点“比较执行前后”，或调用 `POST /api/action/compare`（`id`、`request_id`、观察分钟 `minutes`）。前后窗口不足时显示待观察。

百炼模型负责路由、查询计划和归因动作选择。模型不可用或动作无效时，使用规则并记录来源。部分服务观察、匿名顾客关联、抖音券到店订单样本由种子生成。缺少未支付取消、实物库存、完整客服和竞品交易来源时保留证据缺口。

### 经营记忆与行业知识库

经营助手的「经营记忆」可以查看档案、现场事实和归因经验，可以新建经营目标、提醒偏好与待跟进事项。也可以在对话输入「记住提醒偏好 午高峰优先看缺料」，再确认适用范围。维护操作保留历史版本。跟进事项按回放营业日和时点计算，在打烊简报展示相关待办。

主 Agent 交接归因前按门店、情境、范围和有效期调取记忆。归因子 Agent 调用 `search_business_knowledge` 查行业、经营和门店长文。原文和目录存放在 `data/knowledge/`。知识库按章节与段落切分，在门店、分类、生效日期可用范围内分别执行 BM25 和 BGE 中文向量检索，再用 RRF 融合。任务记录及 Langfuse 保存命中段落、两路排名和文档版本。事实查询继续走独立链路。

首次启用向量检索执行 `python setup_knowledge.py`，公开模型权重、分词器和运行组件保存到忽略目录 `data/knowledge_runtime/`。向量和查询在本机计算，段落向量索引按模型和文档版本缓存。页面会显示向量运行状态。

## 百炼模型配置

日报使用阿里云百炼 `deepseek-v4.1-flash-1017`。复制 `.env.example` 为 `.env` 并填写对应地域的百炼 API Key，或设置同名进程环境变量：

```dotenv
DASHSCOPE_API_KEY=
DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
TEA_DAILY_MODEL=deepseek-v4.1-flash-1017
TEA_MODEL_TIMEOUT=120
TEA_AGENT_MODEL=qwen4-max
TEA_AGENT_MODEL_ENABLED=true
TEA_AGENT_TIMEOUT=16
```

环境变量优先于 `.env`。后端使用百炼 API Key 鉴权。日报模型筛选已核验的事实 ID，每份简报最多请求一次。Agent 使用独立的 `TEA_AGENT_MODEL` 配置。金额与预测统一由代码计算，模型遇到错误时记录状态并使用规则输出。

实际调用的提示词集中在 `backend/model_gateway.py`。`intent` 判断任务延续和路由，`fact_parser` 提取事实查询参数，`attribution_router` 筛选金额分支，`attribution_step` 根据工具观察选择下一步，`proactive_editor` 筛选和整理主动提醒。打烊简报有独立的编辑提示词。归因候选、证据等级和建议由结构化规则整合。`narrator` 与 `memory` 为预留契约。

预测采用同星期历史基线与经验波动范围；合成数据只能验证流程，不能证明真实预测准确性。天气与活动目前只作为条件提示，不直接调整预测金额。

## 项目结构

| 路径 | 内容 |
| --- | --- |
| `backend/server.py` | HTTP API、调度、事务与本地服务 |
| `backend/db.py` | 基础交易、经营数据与可复现种子 |
| `backend/chat.py`、`agent.py` | 对话、主动触达、归因与工作流入口 |
| `backend/tasking.py`、`fact_query.py` | 任务管理、意图路由与事实查询 |
| `backend/attribution.py`、`attribution_harness.py` | 问题范围、并行取证、交叉核验与结论 |
| `backend/attribution_sources.py`、`analysis_tools.py` | 外部七类来源、冻结账本、金额拆解与事件对照 |
| `backend/react_agent.py`、`model_gateway.py` | 归因决策循环与百炼模型接入 |
| `backend/proactive.py` | 候选事件扫描 |
| `backend/footfall.py` | 未来一小时到店客流、历史同期参考、滚动回测及事件提示 |
| `backend/merchandising.py` | 新品上市和活动核销记录、实时销售趋势、长期新品和优惠复盘 |
| `backend/external_feed.py`、`wind_daily.py`、`wind_web_search.py` | 外部资讯样本、每日风向编排与百炼网页搜索 |
| `backend/wind_advice.py`、`wind_planning.py` | 新品、竞品、优惠和供应商等经营讨论的技能与核查工具 |
| `data/tsinghua_public.json` | 清华校内茶饮的公开来源快照，含核对日期、原文来源、图文、官方视频和供应链资料 |
| `backend/daily_data.py` | 日报扩展表及模拟信息 |
| `backend/daily_tools.py` | 日报只读工具与证据快照 |
| `backend/daily_workflow.py` | 报告节点、结构化输出、澄清和版本 |
| `backend/bailian.py` | 百炼单次请求及配置加载 |
| `backend/observability.py` | Langfuse OTLP trace、SQLite 投递队列与自动重试 |
| `public/` | 实时看板、每日经营风向、共用助手对话与简报原数据看板；原生 HTML/CSS/JS，无需前端构建 |
| `skills/` | 归因方法包，含触发描述、数据声明、分析步骤及反证 |
| `tests/` | 已有业务回归代码 |
| `results/` | 已保存的一次日报测试结果与数据清单 |

## 验证记录

2026-12-03 已按“只测试一次”的要求完成一次真实百炼日报端到端验证：模型请求 1 次，9 项检查通过，输入 1,509 tokens、输出 120 tokens。结果见 [单次简报](results/打烊简报-单次结果.txt) 和 [结构化结果](results/daily-once-result.json)。此记录是当时的固定样本，后续代码改动不会改写该结果。

`run_daily_once.py` 是会真实调用模型的单次验证入口，并带本地 guard 防重复执行。需主动运行才会执行。常规回归可运行 `python -m unittest discover -s tests`；它使用隔离数据库，不替代真实门店长期评测。

## Langfuse trace

在被 Git 忽略的 `.env` 中填写同一项目的 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`、`LANGFUSE_BASE_URL`；地址必须选对项目地区。`LANGFUSE_PROJECT_ID` 可选，留空时通过项目 API 读取。对话任务、后台扫描和打烊简报分别生成分层 trace；同一多轮任务用 task ID 关联 Langfuse session。Trace 展示主 Agent 与子 Agent、模型提示词与返回、工具参数与实际结果、工作流节点及证据；大对象按节点限额裁剪，密钥会脱敏。打开助手的“任务记录”或“本轮扫描记录”可查看投递状态和直达链接。`GET /api/langfuse/status` 查看配置及待投递数量，`GET /api/langfuse/traces?task_id=...` 或 `?run_id=...` 查询链接。网络暂断时任务照常完成，trace 保存在 SQLite 队列，后台自动重试；关闭服务期间不投递，重启后继续。使用 Langfuse 的 OTLP/HTTP 接口；在线链接需对应项目权限。

本项目是单店本地 Demo，服务只绑定 `127.0.0.1`。未接入真实 POS、抖店、外卖、天气或库存账户。

技术细节见 [技术说明](技术说明.txt) 与 [日报 workflow 说明](日报workflow说明.txt)。
