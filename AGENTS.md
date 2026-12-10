# AGENTS.md — TravelPilot · 行程管家

旅游规划多智能体项目的工作规范。**本文件是本项目的执行权威**，不另写 spec。

## 0. 权威顺序

当前用户指示 > 本文件 > `D:\新建文件夹\TravelPilot-旅游规划Agent方案 v5.md` > 默认习惯。

v5（2026-12-09 定稿）是**设计基线**，其中的结论不再重新争论。但 v5 里有几处与本机实际情况不符，**以本文件第 2 节的核实结果为准**。

## 1. 定位与红线

一句话定位：**不是聊天式攻略生成器，而是"能算账、能排线、能校验、能改行程"的多智能体旅行管家。**

不可协商的红线：

- **价格 / 时间 / 地点只来自工具结果。** LLM 只做筛选和组织表达，不输出数字。拿不到就写"未获取"，绝不编。
- **代码算，不模型算。** 预算合计、路线排序、时间分配全部是纯代码；LLM 只给候选和目标。
- **verifier 是纯代码规则校验，不生成新内容。** 需要算替代方案时回调 `budget_service`，不自己算。
- **分段质检，只回炉不合格那一天。** 跨城交通与酒店冻结不动。
- **反问 ≤3 轮**，并给默认假设（如"默认高铁优先、住市中心"）。
- **坚决不碰支付、不自动下单。** 只给真实预订链接，人工确认后用户自己下单。
- **过敏 / 忌口只做本地规则过滤**（关键词黑名单排除菜品），不进 LLM prompt、不发给任何第三方。
- **预算合计永远闭合。** 未获取项按占位价计入合计并标"未核实"，不存在"不计入合计"的项。

## 2. 已核实 / 未核实（2026-12-09 对着代码核过）

v5 第四节要求"先对着三个项目的代码核实再写简历"，核实结果如下。**写简历时只能引用"已核实"那一列。**

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| WorkPilot：LangGraph 编排 | **已核实** | `backend/agent/{graph,nodes,planner,router,state}.py`，`requirements.txt` 锁 `langgraph>=1,<2` |
| WorkPilot：MCP 客户端/服务端 | **已核实** | `backend/mcp/{client,server,tools}.py`，锁 `mcp>=2,<3` |
| WorkPilot：SSE 流式 | **已核实** | `backend/routers/agent_router.py` 有 `media_type="text/event-stream"` 的 `StreamingResponse` |
| WorkPilot：人工审批 | **已核实** | `backend/models/approval_checkpoint.py` + `services/approval_recovery_service.py` |
| WorkPilot：证据聚合 | **已核实** | `backend/agent/analyzer.py` |
| WorkPilot：BM25 | **已核实** | `backend/retrieval/bm25.py` + `tests/test_bm25.py` |
| WorkPilot：RRF 双路召回 | **不成立** | `backend/retrieval/retriever.py` 只有 `BM25Retriever`，没有 RRF |
| WorkPilot：评估 A/B | **已核实** | `eval/{runner,metrics,phase22_ab,cases}.py` + `eval/results/phase22_ab/` |
| DocRAG：Dense + BM25 + RRF + Rerank | **已核实（据其 AGENTS.md）** | `E:\DocRAG\AGENTS.md` 第 0.1 / 31–35 节 |
| DocRAG：离线评估（Recall/MRR/nDCG） | **已核实（据其 AGENTS.md）** | `E:\DocRAG\eval` |
| Fly_Agent：全部能力 | **无法核实** | `E:\Fly_Agent` 是**空目录**（2026-12-02 建，无文件） |

**结论：** v5 里"BM25 + RRF 双路召回"应归给 **DocRAG**，不是 WorkPilot。**Fly_Agent 那条（super_agent 意图路由 / 双路召回 / 精确查询防幻觉）不能写进简历**，除非找到代码。

代码位置（都不在本项目目录内，读写用绝对路径）：
- WorkPilot：`E:\文档\ChatGPT\New project\review-workpilot`
- DocRAG：`E:\DocRAG`
- Fly_Agent：`E:\Fly_Agent`（空）

待核实的疑点：WorkPilot `requirements.txt` 写的是 `openai>=3,<4`，与官方 SDK 主版本对不上，接 LLM 前先确认这一行。

## 3. 阻塞项：API Key

已落 `.env` 的 key（2026-12-09，均已实测调用成功）：

| Key | 用途 | 状态 |
| --- | --- | --- |
| LLM：魔搭 ModelScope OpenAI 兼容推理接口 | LLM（走 API，不走本地；16GB + MX450 跑不动本地大模型） | **已配置并实测**：`DEEPSEEK_BASE_URL=https://api-inference.modelscope.cn/v1/`，`DEEPSEEK_MODEL=deepseek-ai/DeepSeek-V4-Flash-Vision-Exp` |
| 高德开放平台 | POI / 路线 / 天气 | **已配置并实测**（IP 定位接口 `status=1, infocode=10000`）；Web 服务 Key |
| 飞常准 VariFlight AI（Aviation MCP） | 航班 + 铁路车次/票价快照，新账号送 ¥50 额度 | 待获取（P3）；注意 `ai.variflight.com` 的 Aviation MCP 送 ¥50 但主要是航班，铁路工具在 `cmcp.variflight.com`，是否同账号互通待测 |
| Tavily | 酒店 / 景点线索搜索（只做线索，不做价格） | 待获取（P3） |

**Key 只放 `.env`，`.env` 进 `.gitignore`，不得出现在代码 / Git / 截图 / 聊天里。**

**模型 ID 会变**：魔搭上 `DeepSeek-V3.2`、`DeepSeek-V4-Flash-0731`、`DeepSeek-V4.1-Flash`、`DeepSeek-V4-Pro` 在 2026-12-09 实测均报 `has no provider supported`，只有 `DeepSeek-V4-Flash-Vision-Exp` 可用。P2 接 LLM 时若报该错，重新探测可用模型 ID，不要写死以为永久有效。

## 4. 阶段拆解（按依赖顺序，不设工期）

### P0 · 数据地基与骨架（不需要任何 key）

- 建目录骨架（见第 6 节），`requirements.txt` **按阶段写**，不要一次写全量依赖。
- 新建 conda 环境 `travelpilot`（Python 3.11）。本机 Anaconda 在 `D:\anaconda3`，现有环境只有 `base`(3.12.4) / `docrag` / `geat_final`。**建环境前先问用户。**
- 手工整理 **20 个成都景点**结构化 JSON：名字、坐标、开放时间、门票、建议时长、适合人群、适合人群标签。**逐个官网核对**，每条带 `source_url` + `verified_at`。
- 成都经验区间表：住宿市中心连锁 200–350 元/晚（中位数 275）、餐饮 100–200 元/人/天（中位数 150）。来源标"经验区间，未核实"。

**验收：** JSON 通过 schema 校验；20 条里门票与开放时间 **100% 有来源或明确标"未获取"**；区间表单列成文件、被 `budget_service` 读取。

### P1 · 纯代码核心（不需要任何 key）

这一阶段全部是纯函数 + 单测，不碰 LLM、不碰网络。**先写失败测试再写实现。**

- `models/`：Pydantic 模型——需求、行程、预算。
- `budget_service.py`：五类分项（交通/住宿/门票/餐饮/其他）、三档占位（① 用户上限 → ② 城市经验区间中位数 → ③ 总预算比例兜底，**③ 只在该城市没有区间表时生效**）、预算可行性预检（需求收集后先跑）、三档替代方案（按分项算能省多少）。
- `verifier.py`：先做 3 条规则——时间不重叠、预算不超、景点开放时间。**每条规则一个可单测断言。**
- `route_optimizer.py`：地理聚类分区（一区一天）+ 贪心插入（开放时间 + 地理邻近）。**MVP 不用 OR-Tools**，完整时间窗留到后期。

**验收：** 全部单测绿；10 个注入错误用例（时间重叠、闭馆、超预算、折返等）能被 verifier 检出，检出率记为 x/10。

### P2 · 最小链路（需要 DeepSeek key）

- `super_agent`：需求收集状态机，反问 ≤3 轮，状态存 LangGraph state，**不做闲聊**。
- `poi_agent`：本地 JSON 优先，高德搜索只用于补缺。
- LangGraph graph 串起：super_agent → 预算预检 → poi_agent → 分区 → planner → 预算核算 → verifier。
- FastAPI SSE 接口 + 极简 HTML 页。
- **离线快照开关**：本地 JSON / 快照跑通全链路，不联网。

**验收：** 输入"重庆 → 成都 3 天 2 晚，预算 3000，2 人，喜欢美食"→ 输出带时间线和预算表的行程单；SSE 节点进度可见；断网也能跑通全链路。

### P3 · 接真实数据源（需要高德 + 飞常准 + Tavily key）

**先实测，再写死规则。** v5 里标了"待实测"的项全部在这一步落地：

- 高德配额：关键字/周边/ID 搜索是否真的只有 100 次/日；路径规划是否 5000 次/日；MCP Key 与 Web 服务 Key 口径是否不同。
- 距离测量是否支持一次传多个目的地（支持的话通勤矩阵能从 132 次降到十几次/次规划）。
- 飞常准：票价字段、席别是否可区分、去回票价是否不同。
- 缓存分级：门票/开放时间缓存数月；通勤矩阵缓存 7 天；**票价/余票不缓存**。
- 降量：候选池限制 8–10 个、只算同一分区内矩阵、通勤矩阵缓存。

**验收：** 实测结论写回文档；配额数字与降量方案一一对应；开发期默认走本地快照，不消耗 POI 配额。

### P4 · RAG + 多城市 + 评估

- 本机检索链路：bge-small-zh + **独立 Milvus 实例**（`travelpilot-infra/compose.milvus.yaml`，端口 19531，不用 DocRAG 的容器/卷）+ Python BM25 + RRF，**Rerank 先关**。
- 语料：成都 + 重庆。**公开仓库只放官方来源**（文旅局、景区官网、维基）；马蜂窝/小红书内容只在本地私有目录。
- 固定评估集：20 个 RAG 检索题 + 10 个注入错误用例，每次改检索链路都跑回归。
- 景点库从 20 扩到 100。

**验收：** 20 题回归有 Recall / MRR 数字；检索链路改动前后有 before/after 对比。

### P5 · 增量修改 + 记忆 + 导出

- 增量修改分三类，重算范围写死：**换景点 = 局部**（冻结跨城交通与酒店）；**改天数 = 分区与住宿区域重算**（跨城交通按新日期重查）；**改预算 / 换目的地 = 全量**。
- 短期记忆放 LangGraph state；长期偏好放**单一数据库**（不搞 PostgreSQL + MongoDB 两个库）。
- 导出 Markdown / PDF 行程单，带高德地图链接。

**验收：** 三类修改各自的重算范围有测试覆盖；偏好解释写进行程单（"因为你说过不喜欢早起，所以第一天 10:00 出发"）。

### 砍 scope 顺序（时间不够时从下往上砍）

导出 PDF → 长期偏好记忆 → 多城市（重庆）→ RAG 检索链路 → 增量修改。

**核心不可砍：** 一句话 → 结构化行程单 + 闭合预算表 + 来源标注 + verifier 校验。

## 5. 不要做的事

- 不要让 LLM 输出价格、开放时间、坐标、时长。
- 不要用直线距离估算通勤；先拿真实通勤矩阵再排线。
- 不要把实时价格当真实价格展示；所有价格标查询时间，写明"以预订页为准"。
- 不要接 12306 社区 MCP（爬查询端点，有反爬与封 IP 风险）。**分工写死：飞常准出车次/票价快照，12306 官网链接作为下单入口。**
- 不要用 Streamlit 做节点级 SSE（它的重跑模型和自定义 SSE 事件不匹配）。
- **不要复用 DocRAG 的 Milvus 容器/卷/端口**。TravelPilot 用的是自己独立的 `travelpilot-infra/compose.milvus.yaml`（容器名 `travelpilot-milvus-*`，端口 19531，独立卷与网络）。这条是硬隔离红线：DocRAG 的容器可以停着不动，两边互不可见。
- 不要上 BGE-M3 / 本地 LLM。嵌入用本地 bge-small-zh（512 维），可离线加载。MVP 业务逻辑用 venv/conda 直接跑。
- 模型从 `hf-mirror.com` 下载一次后，运行时设 `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`，不再联网探活。
- 不要一次问用户 10 个问题。
- 不要做多城市、长期记忆、前端精修，直到 P2 最小链路跑通。
- 不要把平台攻略语料放进公开仓库。
- 不要重测 v5 已经定稿的结论。
- **不要报工期/天数估计。** 给路线、数据、验收标准、依赖顺序、砍 scope 取舍。

## 6. 目录结构

```
travelpilot/                     # 实际根目录：E:\Qoderwork\trip_Agent
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI 入口，SSE 接口 + 极简 HTML 页
│   │   ├── agents/
│   │   │   ├── super_agent.py   # 意图识别 + 需求收集（状态机，不做闲聊）
│   │   │   ├── poi_agent.py
│   │   │   ├── transport_agent.py  # 只查跨城交通
│   │   │   ├── hotel_agent.py
│   │   │   ├── planner_agent.py    # 地理聚类分区 + 排线 + 市内交通
│   │   │   └── verifier.py         # 纯代码规则校验（不是 Agent）
│   │   ├── services/
│   │   │   ├── budget_service.py   # 纯代码预算 + 三档替代方案
│   │   │   ├── route_optimizer.py  # 地理聚类 + 贪心插入 / TSPTW
│   │   │   └── itinerary.py        # 行程单生成 / 导出
│   │   ├── tools/
│   │   │   ├── amap_mcp.py         # 高德 MCP：POI / 路线 / 天气
│   │   │   ├── variflight_mcp.py   # 飞常准 Aviation MCP：航班 + 铁路票价
│   │   │   ├── hotel_search.py     # Tavily 线索 + 携程/飞猪搜索页链接
│   │   │   ├── rag_search.py       # bge-small-zh + BM25 + RRF
│   │   │   ├── milvus_store.py     # 独立 Milvus（19531），collection: travelpilot_poi_v1
│   │   │   └── rag_eval.py         # 20 题 Recall@5 / MRR 回归
│   ├── scripts/
│   │   ├── build_snapshot.py
│   │   └── eval_rag.py             # 固化评估：BM25 before vs RRF after
│   ├── data/
│   │   ├── rag_eval_report.json    # 最后一次评估输出
│   └── travelpilot-infra/          # 项目根：compose.milvus.yaml（独立 Milvus 服务）
│   │   └── models/                 # Pydantic：需求 / 行程 / 预算
│   ├── data/
│   │   ├── chengdu_poi.json        # 20 个手工景点
│   │   ├── city_ranges.json        # 城市经验区间表（住宿 / 餐饮）
│   │   └── snapshot/               # 本地快照，离线演示兜底
│   └── tests/
│       ├── test_verifier.py        # 每条校验规则一个断言
│       ├── test_budget_service.py
│       ├── test_cases_20.json      # 固定 20 题 RAG 评估集
│       └── test_injected_errors_10.json
├── frontend/                       # P2 先用 FastAPI 自带极简 HTML，后期 React
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

## 7. 第三方外发字段（搭建前须知）

高德、飞常准都是远程 MCP，会把部分字段外发给第三方。

| 第三方 | 外发字段 | 不外发 |
| --- | --- | --- |
| 高德地图 MCP | 出发地、目的地、景点名、坐标、日期、人数 | 预算、偏好、过敏/忌口、长期偏好、手机号 |
| 飞常准 Aviation MCP | 出发地、目的地、日期、人数、舱位偏好 | 预算、偏好、过敏/忌口、长期偏好、身份证 |
| Tavily 搜索 | 景点/酒店关键词、城市 | 预算、偏好、个人信息 |
| DeepSeek API（LLM） | 需求文本、偏好、行程草稿 | 过敏/忌口、手机号、身份证、支付信息 |

**口径：** 偏好**会**发给 LLM（行程单里的偏好解释必然进入草稿），但不发 给高德/飞常准/Tavily。过敏/忌口更严格——只做本地规则过滤，不发给任何一方。

## 8. 工程纪律

- 纯函数（budget / verifier / route_optimizer / 聚类）**必须单测**。
- 先写失败测试并亲眼看到它按预期失败，再写实现。
- 不写解释性注释，除非 WHY 不显然。
- 不做超出当前任务的重构、不加假想需求的抽象。
- 新增依赖必须说明：为什么需要、用在哪、是否有更轻的替代、属于哪个阶段。
- 前端页面新增控件必须有**可见的文字标签**，不能只有图标；新增页面在同一次改动里要有可见导航入口。
- UI 改动要在浏览器里实际渲染验证过再声称完成。

## 9. 当前状态

- [x] v5 方案定稿（2026-12-09）
- [x] 对着 WorkPilot / DocRAG / Fly_Agent 代码核实可复用能力（见第 2 节）
- [x] P0 数据地基与骨架（2026-12-09）
- [x] P1 纯代码核心（2026-12-09）
- [x] P2 最小链路（2026-12-09）
- [ ] P3 接真实数据源（**部分完成**；高德 key 已实测、快照与缓存完成；2026-12-10 通勤矩阵已改为高德 `transit/integrated` 真实地铁公交换乘，实测驾车偏乐观、纯公交 type=3 远郊给出 16 小时荒谬值。缺口：飞常准与 Tavily key 仍为空占位；`snapshot/transport.json` 实际来自携程 OTA 页面而非飞常准）
- [ ] P4 RAG 检索链路（**部分完成**；检索链路 + 评估框架 + 独立 Milvus 完成。2026-12-10 评估集改为 6 题按名 + 14 题语义，`improved` 严格 delta 判定修好，评估可离线跑；当前 BM25 MRR=0.950 vs RRF MRR=1.000。缺口：景点库仍 20 条、重庆语料未建，语料规模限制 Recall 仍饱和；`graph.py` 未调用 RAG——20 景点下标签匹配已覆盖候选池，语义召回无增量价值，扩到 100 景点后再接）
- [x] P5 增量修改 + 记忆 + 导出（2026-12-10；换景点局部重排、三类改动重算范围写死、长期偏好单一 JSON 存储 + 解释写进行程单、Markdown 导出带高德链接。407 条测试全绿。**红线修复**：换景点与导出接口一律丢弃请求里的 budget，门票按新行程从景点库重算、交通项由后端数据源派生，改后重跑 verifier；重排保留非景点节点与坐标；找不到要换的旧景点直接报错而非静默追加；无出行日期时复用"各开放日窗口交集"而非 `date.today()`。缺口：PDF 导出属砍 scope 首项未实现；全量类改动只返回重跑要求、不自动重跑；重排后的景点时间可能与保留的用餐节点重叠，`plan_day` 不知道 meal 占位，verifier 会报出来不静默出错，留待后续）

### P5 第二轮修复（2026-12-10）

| 问题 | 修复 |
| --- | --- |
| 导出少算跨城交通（页面 1930 / 导出 1590，交通 ¥0） | 根因是三处各写一遍预算拼装：主链路是门票 + `extra_items`（交通项在里面），导出只传了门票。抽出 `services/budget_rebuild.rebuild_budget`，**主链路 / change / export 三处共用**；跨城交通也收成 `graph.plan_transport_for` 一个入口。回归测试：同一份行程，导出合计 == 主链路合计 |
| 门票没乘人数 | `ticket_budget.build_ticket_items(days, pois, *, people)`，金额一律 `price × people`（餐饮住宿在 `budget_service._scale` 早已乘人数，只有门票漏了） |
| 未获取票价按 0 "未计入"，违反红线 | 占位规则定为**景点库已核实成人正价的中位数**（只用正价，免费样本会把占位价压低）；全库无正价样本时退到显式经验常量 `FALLBACK_PLACEHOLDER_PRICE = 60` 元/人。拆成两个分项：`门票（景点库已核实票价）` source=`actual` verified=true、`门票（未获取，按占位价计入）` source=`ticket_placeholder` verified=false，note 写明占位规则与逐个景点原因。导出表格改为按分项逐行展示来源与核实状态 |
| change 的"冻结交通"其实是重新查询 | 新增 `services/itinerary_store.py`：后端按 `itinerary_id` 存一份自己算出来的交通项，`/api/trip/stream` 在 done 事件里返回 id，change / export 凭 id 取原行程那份，**不再重查**（实时票价不缓存，重查就可能变价）。找不到存档（服务重启 / 旧页面）才回落到重新查询，并在响应 notes 里写明这次交通不是原行程那份。换景点后返回新 id，沿用同一份冻结项 |
| UI 改动未实际渲染验证 | 用无头 Chrome（CDP）实跑「生成 → 换景点 → 导出」：预算表两行门票分项、来源列、合计行均正常渲染，导出合计与页面合计一致（2510 = 2510），`itinerary_id` 确实随请求发出 |


### P0 实际交付（2026-12-09）

- conda 环境 `travelpilot`（Python 3.11.18），已装 `pydantic` / `pytest`
- 目录骨架、`requirements.txt`、`.gitignore`、`.env.example`、`pytest.ini`
- `backend/data/chengdu_poi.json`：**20 条**，其中 8 条有官网一手来源（熊猫基地、杜甫草堂、武侯祠、金沙遗址、成都博物馆、四川博物院、都江堰、锦里），6 条只有坐标（官网打不开或已停运），6 条为占位记录（核实任务中止）
- `backend/data/city_ranges.json`：成都住宿 200–350 元/晚、餐饮 100–200 元/人/天
- `backend/app/models/poi.py` + `backend/tests/test_poi_schema.py`：**10 条测试全绿**

**P0 遗留：**

- 金沙遗址博物馆 2025-12-05 至 2027-04-30 闭馆，库里标 `status: closed`，行程校验剔除
- 2026-12-09 补录后仍未获取开放时间/门票：宽窄巷子、望江楼公园、浣花溪公园、春熙路、IFS、太古里、东郊记忆、九眼桥、玉林西路（官网不可达或非一手来源不采信）；青羊宫、人民公园已由官网补上，文殊院门票已由官网补上
- 仍无坐标：玉林西路（只找到坐标系不明的地图 POI，未写入 WGS84 字段）；其余 5 条占位已由 Wikidata / 维基百科补上 WGS84 坐标
- 四川博物院票价官网仍未列；科普中国与同程称免费预约，已记入 notes 但未当作已核实时价
- ~~`city_ranges.json` 尚未被 `budget_service` 读取~~ → 已在 P1 接入

### 命令

conda 的 `conda run -n travelpilot python` 在本目录会报错并弹交互提示，直接用解释器绝对路径：

```bash
"D:/anaconda3/envs/travelpilot/python.exe" -m pytest -q
```

### P1 实际交付（2026-12-09）

- `backend/app/models/{requirement,itinerary,budget}.py`：`TripRequirement` / `Itinerary` / `BudgetSummary`。`BudgetSummary` 的 `total` / `unverified_total` / `remaining` / `within_budget` 是 `computed_field`，配合 `extra="forbid"` 让手写合计直接报错。
- `backend/app/services/budget_service.py`：三档占位（① 用户上限 → ② 城市区间中位数 → ③ 比例兜底，③ 仅在该城市无区间表时生效）、`check_feasibility` 预检、`alternatives` 三档替代方案，已读取 `city_ranges.json`。
- `backend/app/agents/verifier.py`：三条规则（时间不重叠 / 预算不超 / 开放时间）+ 开放时间解析器。解析不出唯一窗口时降级为 warning，不猜时间。
- `backend/app/services/route_optimizer.py`：地理聚类分区（最远点播种 + 固定排序，结果确定）+ 基于通勤矩阵的贪心插入。缺矩阵、开放时间未获取、建议时长未获取的景点一律跳过并写原因。
- 测试：`test_budget_service.py`(17) / `test_verifier.py`(23) / `test_route_optimizer.py`(19) / `test_injected_errors.py`(2) / `test_poi_schema.py`(10)，**共 71 条全绿**。
- 注入错误用例 `test_injected_errors_10.json`：**检出率 10/10**（时间重叠、时间倒置、闭馆景点、闭馆日、早于开放、晚于停止入馆、超出闭馆、预算超支、开放时间未获取、多时段开放时间）。

**P1 遗留：**

- 真实数据下 20 个景点有 4 个能解析出唯一开放窗口（武侯祠、成都博物馆、四川博物院、青羊宫），5 个多时段/季节性（熊猫基地、杜甫草堂、都江堰、锦里、人民公园）降级为 warning，11 个未获取。P2 演示前需靠 P3 高德数据补齐，否则排线只能排进 4 个点。
- 2026-12-09 补录：20 条坐标已补到 19 条（仅玉林西路缺），适合人群标签 20/20 填满，门票已核实 9/20。补录只采用官网一手或维基来源；只有第三方来源的值写进 notes 留线索，仍标未获取。
- `cluster_pois` 对离群点敏感：14 个可排景点分 3 天得到 11/1/1（都江堰距市区 60 公里、熊猫基地在北郊，各自独占一天）。是否加每区容量上限待定。
- 跨城交通、门票分项在无区间表的城市走 `unpriced`（金额 0 + 显式标记），需 P3 工具结果回填。

### 离线信息补全 agent（2026-12-09，P0 数据维护工具，非 P2 运行时链路）

- `backend/app/agents/enrichment_agent.py`：证据快照 → 补全 POI 空缺字段。默认 dry-run，不写回。
- 红线：匹配器只接收 `CandidateIdentity`（key / 名称 / 地址 / 别名），**看不到任何数值**；价格 / 时间 / 坐标一律从 `CandidateEvidence.value` 原样拷贝。默认 `SimilarityResolver` 用 difflib，不调用 LLM。
- 来源分级 `official > wiki > third_party`：第三方只进 `notes`；同级多值冲突不写；无来源 URL / 空值 / `未获取` 拒绝；坐标必须 `lat` + `lng` + `coord_source` 成套且同优先级层。
- `EvidenceProvider` 是可注入接口。当前 `StaticEvidenceProvider` 只读本地 JSON 快照；**P3 接高德 / Tavily 时实现新的 provider，决策逻辑不改**。
- 用法：`"D:/anaconda3/envs/travelpilot/python.exe" -m app.agents.enrichment_agent --input backend/data/chengdu_poi.json --candidates <快照.json> [--report <报告.json>] [--write <输出.json>]`（工作目录 `backend` 或从项目根用绝对路径）。
- 测试：`test_enrichment_agent.py` 19 条；全量回归 **90 passed**。

### P2 实际交付（2026-12-09）

- `backend/app/agents/super_agent.py`：需求收集状态机。**规则解析**用户原话（正则 + 中文数字），不让 LLM 产出数字；反问 ≤3 轮、每轮 ≤3 问；阻塞字段（出发地 / 目的地 / 预算）缺失且满 3 轮时**停下来问，不编默认值**；非阻塞字段（晚数 / 人数）用显式标注的默认假设补齐。不做闲聊。
- `backend/app/agents/poi_agent.py`：本地 JSON 优先。高德结果只补未获取字段、必须带来源 URL、坐标必须成对且带坐标系说明；候选池按偏好标签排序，排序确定可复现；闭馆景点不进候选。
- `backend/app/agent/graph.py`：LangGraph 链路 `collect_requirement → budget_precheck → fetch_pois → cluster → plan → budget_calc → verify`。`TripDeps` 可注入 `poi_source` / `matrix_source`，测试用假数据，生产走快照。
- `backend/app/tools/amap.py` + `backend/scripts/build_snapshot.py`：高德 Web 服务封装与离线快照生成（POI 开放时间补缺 + 真实通勤矩阵）。
- `backend/app/tools/snapshot.py` + `backend/data/snapshot/`：离线快照，`USE_SNAPSHOT=false` 时回落到纯本地景点库。
- `backend/app/main.py` + `backend/app/static/index.html`：FastAPI SSE 接口（节点进度逐个推送）+ 极简页面，`?auto` 参数可自动触发生成。
- 测试：`test_super_agent.py`(18) / `test_poi_agent.py`(15) / `test_graph.py`(14)，`test_verifier.py` 增 4 条；**全量 141 passed**。
- 新增依赖：`langgraph>=1,<2`、`fastapi>=0.115,<1`、`uvicorn>=0.30,<1`、`openai>=3,<4`（均属 P2，用途见 `requirements.txt` 注释）。

**P2 实测结论（写回 v5 的"待实测"项）：**

- **高德距离测量接口的 `destination` 只接受一个坐标**，传多个直接 `INVALID_PARAMS`。可用形态是「全部起点 → 单个终点」一次返回 N 条结果，所以 N 个景点的完整矩阵是 **N 次调用**，不是 N² 次。20 个景点实测 18 次调用拿到 306 条边。
- 高德坐标是 GCJ-02，景点库存的是 WGS84。直接传 WGS84 会定位到几百米外，必须先调 `/v3/assistant/coordinate/convert` 转换。
- **高德 URI 链接的坐标系（2026-12-10 核实，与直觉不同）**：`uri.amap.com/marker` 支持 `coordinate=wgs84`，声明后可直接传 WGS84；`uri.amap.com/navigation` **没有** coordinate 参数，加了不生效，必须传 GCJ-02。navigation 的 `via` **最多只支持一个途经点**（多个用分号分隔无效）。因此导出用 `app/tools/coords.py` 做离线转换（不调接口，导出要能断网跑）：对成都 19 个景点与高德官方转换接口比对，最大偏差 0.7 米；不转换直接用则偏 358–364 米。
- 高德 POI 详情的 `biz_ext.opentime2` / `open_time` 可补开放时间，属于工具结果，可采信为事实（带来源 URL）。实测补到 9 个景点。
- 魔搭模型 ID 会下线：`DeepSeek-V3.2`、`V4-Flash-0731`、`V4.1-Flash`、`V4-Pro` 均报 `has no provider supported`，只有 `deepseek-ai/DeepSeek-V4-Flash-Vision-Exp` 可用。
- `openai>=3,<4` 的疑点已澄清：官方 SDK 当前主版本就是 3，WorkPilot 那行写法正确。

**P2 修掉的 P1 bug：**

- `budget_service` 用 `ranges.get(destination_city)` 直接查，中文"成都"命中不了拼音键 `chengdu`，于是**静默走了比例兜底**，违反"③ 只在该城市没有区间表时生效"。已加 `resolve_city_key`（精确匹配键名或 `display_name`，不模糊猜测）。
- `verifier` 拒绝 `24:00`，导致"00:00-24:00"整类景点解析失败。已支持，按 `23:59` 近似。
- 没有日期时 `weekday=None`，只写在"周一至周日"里的窗口取不到，全部误判为"当日开放时间未获取"。现在取各开放日窗口的**交集**（必然开放的时段，不是猜测）；无交集时仍返回 None。

**P2 遗留：**

- 真实数据下仍只有 6 个景点能排进 3 天行程：都江堰、杜甫草堂、锦里因季节性 / 多时段开放时间被判 ambiguous 后不参与分区；九眼桥、玉林西路高德未返回开放时间。
- 建议时长全部未获取，排线时套用**显式标注的规划假设**（2 小时），只影响本次排线，不写回景点库。
- 跨城交通、other 分项仍是 `unpriced`（金额 0 + 显式标记），`feasible=None` 无法判定可行性，需 P3 飞常准接入。
- 通勤矩阵是**驾车**时长（高德 distance type=1），不是公交 / 地铁；市内公共交通时长待 P3 补。
- `cluster_pois` 容量上限仍待定：现在按"每天至少 2 个"的有效天数分区，18 个可排景点分 3 天仍可能不均衡。
- `affordable_days` 与 `alternatives` 只覆盖**已知分项**（`unpriced` 按 0 计），因此偏乐观；P3 补齐交通/门票价格后才会准。

### 输出质量修复（2026-12-09，针对"9 天 10 晚预算 3000"暴露的 6 个缺陷）

用户实测输入「重庆 → 成都 9天10晚，预算 3000，2 人」时，系统硬排完 9 天再让 verifier 报"超支"，一天一个景点、3 天空着、同一句说明重复 9 遍。已修：

| 缺陷 | 修复 |
| --- | --- |
| 明知超支仍硬排行程 | `budget_precheck` 后加条件边，`feasible is False` 直接 **END**，不生成行程单；同时产出 `alternatives`（三档降档能省多少）与 `affordable_days`（当前预算最多撑几天）。`budget_service.alternatives` 此前写好但从未接入 graph |
| 一天一个景点 | `cluster_pois` 在景点数 ≤ 天数时退化成"每簇 1 个 + 空簇补齐"。改为按**每天至少 2 个**的有效天数分区，景点不够时少排几天而不是摊薄 |
| "9 天 10 晚"自相矛盾被静默接受 | 解析器拒绝 `nights > days`，并在 `RequirementDraft.conflicts` 记录矛盾原文；反问时**先说清矛盾**（"晚数不能多于天数：你说的是 9 天 10 晚"）再问，不只问"住几晚？" |
| 同一句说明重复 9 遍 | `dedupe_notes` 保序去重 |
| 空天只说"当天没有可排入的景点" | 新增说明"可排景点只有 N 个，按每天至少 2 个排，只够排满 M 天；其余 X 天没有内容" |
| 超支给不出"能撑几天" | `budget_service.affordable_days` |

页面新增「预算不可行，未排行程」区块（超支金额 / 能撑几天 / 降档方案表），`budgetNotes` 前端去重。**全量 164 passed**。



曾出现一套平行模型 `backend/app/models/trip.py`（与 `requirement.py` / `budget.py` / `itinerary.py` 同名不同字段），已**合并进现有三件套并删除**，`trip.py` 与 `test_trip_models.py` 不再存在。合并规则：

- 采纳的改进：`TripRequirement` 增加 `traveler_type` / `transport_pref` / `lodging_pref` / `lodging_cap_per_night` / `dining_cap_per_person_per_day`；`BudgetSummary` 合计改 `computed_field` + `extra="forbid"`（比"手写 total + validator 拒绝"更硬）并新增 `remaining` / `by_category`；`Stop` 增加 `kind`（poi / meal / hotel / transit）。
- 补回的红线：预算分类统一为 **`ticket`（单数）**——`trip.py` 用的 `"tickets"` 与 `budget_service` / `verifier` / `graph` 不一致；`BudgetItem.source` 保留 `PlaceholderSource` 受控枚举（`trip.py` 改成自由 `str` 会让占位来源不可追溯）；保留 `note` 与 `Stop.lat/lng`；`Itinerary` 仍带 `requirement` + `budget`。
- 连带行为：`Stop` 的 `poi_id` 改为可选，但 **poi 类节点强制带 `poi_id`**（价格与开放时间只能从景点库 join）；`verifier.check_opening_hours` 只校验 poi 类节点，meal / hotel / transit 跳过；`total_budget` 由 `ge=0` 收紧为 `gt=0`，`super_agent` 解析到「预算 0」按**未提供**处理、回到反问，不生成 0 元行程。
- 测试：8 条断言移植进 `test_budget_service.py` / `test_super_agent.py` / `test_verifier.py`，另加 4 条覆盖新约束；**全量 153 passed**。

