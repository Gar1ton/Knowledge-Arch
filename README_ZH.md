<div align="center">

<img src="./desktop/assets/logo.svg" width="96" alt="Knowledge Arch Logo" />

# Knowledge Arch

**本地优先的学术知识库桌面应用（macOS / Windows / Linux）**

*PDF 原件库 · Zotero 同步 · 六档检索问答 · Harvard 引用 · LightRAG 图谱 · Notion / R2*

[![version](https://img.shields.io/badge/版本-v3.1.0-blueviolet)](https://github.com/Gar1ton/Knowledge-Arch/releases)
[![license](https://img.shields.io/badge/license-AGPL--3.0-green)](LICENSE)
[![en](https://img.shields.io/badge/English-README.md-blue)](README.md)

</div>

---

> **项目来源**：Knowledge Arch 是 AstrBot 插件 [**AstrBot KA v1.2.0**](https://github.com/Gar1ton/Astrbot_Knowledge_Repository/tree/8e6f1af) 的独立桌面版。整体实现承接自该版本，并与聊天机器人宿主解耦；首次启动可直接导入旧版插件数据。

Knowledge Arch 以 PDF 等原件为中心管理学术资料：上传与清洗、集合树与标签、Zotero 镜像、多档检索问答（答案附带由代码确定性生成的 Harvard 引用）、LightRAG 知识图谱，以及 Notion / Cloudflare R2 同步备份。安装一个独立桌面应用即可使用；文献原件、索引与加密保存的密钥均留在本机，只有你主动配置的模型供应商、Notion 与 R2 端点会收到对应请求。

## 安装

从 [Releases](https://github.com/Gar1ton/Knowledge-Arch/releases) 下载对应平台的安装包：

| 平台 | 安装包 | 说明 |
|------|--------|------|
| macOS 11+（Apple Silicon / Intel） | `.dmg` | 拖入「应用程序」 |
| Windows 10/11（x64） | NSIS `setup.exe` | 装在当前用户目录，**不需要管理员权限**（支持中英文安装界面）；缺少 WebView2 时自动下载 |
| Linux（x64） | `.deb` / `.AppImage` | `.deb` 依赖 `libwebkit2gtk-4.1-0`、`libayatana-appindicator3-1` |

安装包内置独立 Python 3.12 运行时与全部核心依赖，**无需另行安装 Python 或 Node.js**。未签名构建在 macOS 上首次打开需到「系统设置 › 隐私与安全性」放行，Windows 上 SmartScreen 会提示「更多信息 › 仍要运行」。

## 首次启动与快速开始

1. **启动本机服务**：应用启动本机后端（只监听 `127.0.0.1`、端口由系统分配、每次启动生成新的 256 位访问令牌），空库首次启动进入欢迎页。
2. **选择界面语言**：中文或 English，之后可在「偏好设置 › 通用」更改。
3. **欢迎页二选一**：
   - **从空库开始**：新建空白知识库。
   - **导入旧版插件数据**：选择旧版插件安装根目录（含 `data/plugin_data/`）。应用会**复制**（不修改、不删除旧目录）SQLite 数据库、原件库、向量索引、图谱 workspace 与密钥，自动改写文档路径并迁移设置：
     - **保持本地 Embedding**：从旧版插件迁移时，Embedding 来源默认保持为**本地模型**（`local`，除非旧配置显式使用 `external` 外部接口）。导入后请到「偏好设置 › 组件」安装「本地 Embedding 与 Rerank」，或改选线上 Embedding API（改选后会重建向量索引）。
     - **向量库统一为内置 Milvus Lite**：若旧配置为「仅 SQLite 词法召回」，导入时会自动改回内置 Milvus Lite，并在导入完成后的「需要你确认」列表中提示。
4. **用 AI 助手完成配置（推荐）**：欢迎页最后一步给出一段 prompt，复制后粘贴到 Codex 或 Claude Code。
   助手会逐项询问你用哪些模型服务、要不要接 Zotero / Notion / R2，然后替你配置整条数据流；页面上实时显示连接状态与各节点进度。
   - 复制 prompt 即打开「偏好设置 › 通用 › 允许 AI 助手连接」：应用把本机地址与每次启动生成的 token 写进只有当前用户可读的连接文件，关闭开关或退出应用即删除。
   - AI 助手只能使用配置、检索与问答相关的接口，**不能写入任何 API Key 或 token**：需要密钥时应用弹出输入框，由你直接填进应用，助手看不到。
   - 也可以在偏好设置里一键把 skill 安装到 Codex / Claude Code，之后直接说「帮我配置 Knowledge Arch」即可。
5. **或手动配置模型并开始使用**（在「数据流」页；在欢迎页选「跳过，自己配置」时会出现分步引导，偏好设置 › 通用可重新查看）：
   - 点开「模型供应商」节点，添加至少一个 **OpenAI 兼容**连接（对话/研究/图谱也可添加 Anthropic）。
   - 点开「模型分配」节点，选择**对话模型**（研究与图谱模型留空则自动跟随对话模型）。
   - 点开「向量化」节点（及「检索编排」节点的 Rerank），选择刚添加的 OpenAI 兼容连接与模型；若使用本地模型，先到「偏好设置 › 组件」安装。
   - 切回「工作台」上传 PDF 或同步 Zotero，即可在右侧 **Ask** 面板提问。

若后端启动失败或意外退出，界面会切换到服务停止页：展示最后几行日志，可点击「重启服务」或「打开日志目录」。

## 语言与输出说明

| 范围 | 行为 |
|------|------|
| **界面语言** | 默认**英文（English）**，可在「偏好设置 › 通用」切换为**中文**。 |
| **Terminal 日志与系统提示** | 后端 Terminal 与文件日志、桌面壳菜单/托盘/通知，以及后端返回的诊断与报错提示均为**英文**。 |
| **回答语言** | 在「数据流 › 问答 Ask」节点可选 `auto`（随提问语言）/ `zh`（中文）/ `en`（英文）。中文回答完整支持；兜底说明与答案末尾的「参考文献 / References」标题随回答语言切换。由于目前的提示词系统是按中文设计的，深度思考过程中暴露的提示暂时都是中文。 |

## 配置：数据流页

主窗口顶栏可在「工作台」与「数据流」之间切换。数据流页将整条处理链路展示为节点图，点击节点即可在侧边面板修改配置；每项设置都会标明修改后果（立即生效 / 需重启服务 / 需重建索引）。

| 节点 | 作用与默认行为 |
|------|----------------|
| **Zotero 文献库** | 镜像本地 Zotero 数据目录或 Web API（user ID + key），collection 树同步为集合树。也是**推送**的出口：把本地论文推送回 Zotero 需要 ZotMoov 存储模式、ZotMoov 目录和一个有写权限的 Web API key；**Zotero 链接附件根目录**留空时从已有附件推出。 |
| **上传 / 分块** | PDF 清洗（PyMuPDF）、默认集合与分块。上传时在本地找出图表（不调模型、不做 OCR），坐标刻度、图例等图内文字不再混进正文；这里的**识图**开关用于让识图模型给图表写描述（见下）。已做过 OCR 的扫描件（带文字层，如 JSTOR、各类 PDF 工具导出的可搜索 PDF）按正文导入；没有文字层的扫描页只检测并提示，KA 本身不做 OCR。 |
| **向量化（Embedding）** | **默认使用线上 API**：需先在「模型供应商」添加 OpenAI 兼容连接，再在此选择连接与 Embedding 模型（如 `text-embedding-3-small`）。未选连接时 Embedding 不启用，检索退回 SQLite 关键词召回。本地模型为可选组件。 |
| **向量库** | **只使用内置的 Milvus Lite**（随包内置，无需另装，界面不再切换其它后端）。**没配好 Embedding 前**，向量库节点显示等待 Embedding，**检索自动退回 SQLite 关键词召回**；配好 Embedding 后自动建库并维护索引。 |
| **检索编排** | 自动将 Milvus Lite 向量召回与 SQLite 关键词召回做 RRF 融合。**Rerank 默认使用线上 API（`remote`）**：选择 OpenAI 兼容连接与模型，**兼容 Cohere / Jina / SiliconFlow / Voyage 的 `/rerank` 接口**（支持 `results` 与 `data` 两种响应格式）；未选连接时不重排；单次请求失败只对当次查询按序回退。 |
| **LightRAG 图谱** | 按集合构建图谱 workspace 并执行图谱检索（需安装「知识图谱」可选组件且 Embedding 已就绪）。 |
| **模型供应商** | 内置 OpenAI、Anthropic、DeepSeek、DashScope（通义）、Moonshot（Kimi）、智谱 GLM、SiliconFlow、OpenRouter、Ollama、LM Studio 预设及自定义 OpenAI 兼容端点；API Key 加密保存（仅显示后 4 位），支持测试连接与拉取模型列表。 |
| **模型分配** | 为**对话（chat）**、**研究（research）**、**图谱（graph）**、**识图（vision）**四个角色分配模型；研究与图谱留空时跟随对话模型；识图不跟随，须选一个能看图的模型（如 GPT-4o / 4.1 / 5、Claude、Qwen-VL、GLM-4V，或 LM Studio / Ollama 里的本地 `qwen2.5-vl`）。 |
| **问答 Ask** | 设置回答语言（`auto` / `zh` / `en`）、自定义系统提示词与超时时间；点击「打开 Ask」进入对话。 |
| **联网补充** | 在库外找文献的工具：Crossref、OpenAlex、arXiv、Semantic Scholar（需要 key）、Open Library，以及读取开放获取 PDF。点节点可以逐个开关工具、填 key、试调用一次、查看最近的调用（包括被拒的引用和原因）。只有在对话栏打开**联网补充**时才会运行。**入库文件名模板**（默认 `{authors} ({year}) - {title}`）决定外部论文入库时的文件名。 |
| **Notion** | 经 Notion REST API 单向同步文章元数据与问答记录（集成 token 加密保存，详见 [`docs/NOTION_SYNC.md`](./docs/NOTION_SYNC.md)）。 |
| **R2 备份** | 将整个数据目录生成内容寻址快照并上传至 Cloudflare R2，可跨设备恢复（需安装「R2 备份」可选组件）。 |

> **API Key 修改提示**：仅修改已有连接的 API Key 不会热切换已初始化的线上 Embedding 或线上 Rerank，修改后请点击「重启服务」使其生效。

## 功能与六档检索模式

- **原件优先**：保留 PDF 原件并支持 HTTP Range 分片流式加载与视口虚拟化渲染（打开数百页长书依然轻量顺滑），支持逐页抽取与清洗后的 clean markdown，脚注单独保存并可按需回读；支持集合树、标签、批量入库、手动重抽与断链恢复后自动自愈。
- **按证据作答与 Harvard 引用**：问答基于检索片段生成，正文短引与文末参考文献表由代码确定性渲染（杜绝模型编造作者与年份），点击短引即可跳回原文：PDF 视图里在原 PDF 上高亮该段（图块画出图框），MD 视图里定位并闪烁对应分块。
- **索引自动维护**：新文档入库或更换 Embedding 后，Milvus Lite 向量索引自动按需重建。
- **图表检索（2.1）**：每张图都有一个可检索的图块（标题 + 图内文字）。打开**识图**并分配**识图模型**后，在集合行的 ⋯ 菜单里点**补全图表描述**，由识图模型给还没有描述的图写描述；确认框先显示图数与估算 token，进度在左下角，可取消、可续跑（只处理缺描述的图）。图片按需从原 PDF 现渲染，不落盘。描述标明为模型生成，不进 LightRAG 图谱。
- **选论文**：左栏一棵集合树，每行是含子集合的篇数，图谱状态是行上的小点，集合操作（构建图谱、补全图表描述、新建子集合、改名、删除）在行尾 ⋯ 菜单（右键也可）。点一个集合，中栏列出的就是对话会搜索的那批论文：含全部子集合、按子集合分组；每篇两行（标题 / 作者 · 年份，Zotero 独立附件用文件名里的作者与年份），可查找、排序，有问题的论文单独提示。打开论文后左栏有「论文」「笔记」两个页签，在「论文」里直接换下一篇，阅读器顶上的 ‹ n/m › 也能换。
- **PDF 内查找**：PDF 阅读器支持关键词查找（Ctrl/⌘+F，Enter / Shift+Enter 跳转）并高亮，PDF 里的文字也可以选中复制了。PDF 默认用 PDF 视图打开，切到 MD 是分块视图（选择记在本机）。
- **外部文献（3.0）**：在对话栏打开**联网补充**（按对话分开记，默认关），本地检索之后，由**研究**模型调用联网工具去找库里没有的内容。只有段落和书目字段能逐字对上工具返回原文的来源才会被采用，不会编造；外部来源接着本地来源编号，并标明是外部的。点回答下方来源条上的**查看 ›**：每条来源都能看到来自哪个工具的第几次调用、第几块，可以打开那次调用的原文，在**体系**里按你自己的集合树归类，也可以**导出本次来源**（CSV + JSON）。研究模型不支持工具调用时，回答只用库内证据，并说明原因。关掉开关时，问答和 2.2 完全一样。AI 助手经 skill（`tools`、`tool-call`、`tool-cite`）在你同意后也能用这些工具。
- **外部论文入库（3.0）**：在来源栏选一条外部来源点**入库…**，放进本地集合（或 Zotero 集合，见下）。PDF 只从这次联网补充记下的链接里找，不另调模型；文件名按模板起（1 位作者写姓、2 位写「A and B」、3 位及以上写「A et al.」，冒号写成逗号），书目写进文档，出处（问题、来源编号、工具与调用、页码）显示在文档信息栏，可点回当时的来源栏。找不到可下载的 PDF 时，论文进文档栏顶部的**待补 PDF**，列出 DOI 链接、原文页等可在浏览器打开的链接；自己下载后选文件或拖到那一行即可补上。
- **推送到 Zotero（3.0）**：在文档信息栏点**推送到 Zotero…**，选一个 Zotero 集合。KA 把 PDF 移进 ZotMoov 的目录（集合里已有附件所在的文件夹；没有时用 ZotMoov 目录加集合路径），再经 Web API 建一条独立的链接附件（不建父条目，文件名不会被 Zotero 改）。推送是移交：文件归 Zotero 管，不留副本；KA 的切块、向量和笔记保留，下次拉取时这篇自动变成 Zotero 镜像，不会重复。写入失败时文件移回原处。入库框里选 Zotero 集合等于入库后立刻推送。
- **备份与迁移（3.0）**：在**偏好设置 › 备份与迁移**把设置、密钥（用你设的口令另行加密）、集合与构筑导出成一个 `.kaarch` 文件，在另一台电脑上导入。导入前先显示文件里有什么、与本机哪里不同；本机库不空时选**合并**（只加本机没有的本地集合与文档，在本机重新切块；Zotero 文档交给拉取；设置与密钥只补缺的）或**完全覆盖**（替换后重启，失败自动换回）。

### 六档检索模式

| 模式 | 适用场景 | 成本 | 范围要求 |
|------|----------|------|----------|
| `default` | 查证单点事实，最快（保留 6 条证据） | ★ | 可全局 |
| `enhanced` | 分析、对比、机制类问题：一次拆解 + 宽召回 + 自检纠偏 | ★★ | 可全局 |
| `deep_thinking` | 综述、系统梳理级任务：多轮迭代推演 + 校验 | ★★★★ | 可全局 |
| `graph_mixed` | 语义/词法证据 + LightRAG 图谱上下文混合 | ★★★ | 需绑定集合 |
| `graph_only` | 纯图谱检索，只用实体关系上下文 | ★★ | 需绑定集合 |
| `fulltext` | 单篇精读：整篇正文直接送入 LLM，不截断 | 随篇幅 | 需选定一篇文档 |

## 评测结果

> 被测版本为 KA `d91a642`（3.0 开发版，含 P36–P51）。以黑盒 HTTP 方式评测，同一套题、同一评审，和上一轮（ResearchQA / MultiHop-RAG 对照 v2.1.2 `38446f4`，FRAMES 对照 `b37ba0c`）逐题配对比较（bootstrap 95% 区间，`✱` = 显著）。回答模型为 `arc:chat`、评审为 `arc:nexus`，均关闭思考。`closed_book` 是不检索的下限，`fulltext` 是单篇上限。LightRAG 两档（`graph_mixed` / `graph_only`）本轮仍不评。

<p align="center">
  <img src="./assets/benchmark-zh.svg" width="840" alt="Knowledge Arch (d91a642) 在 ResearchQA、MultiHop-RAG、FRAMES、幻觉率与 ScholarQABench 上的评测结果总览" />
</p>

### 1. ResearchQA（论文问答，切片 1，1,036 题）

单篇范围：

| 档位 | 事实正确性 1–5 | 完整度 1–5 | 证据命中 |
|------|----------------|-----------|----------|
| `closed_book` | 2.33 → 2.37 | 2.17 → 2.18 | — |
| `default` | 4.66 → 4.77✱ | 4.41 → 4.56✱ | 85.5% → 90.9%✱ |
| `enhanced` | 4.65 → 4.80✱ | 4.59 → 4.72✱ | 86.0% → 91.3%✱ |
| `deep_thinking` | 4.61 → 4.80✱ | 4.51 → 4.71✱ | 80.4% → 86.2%✱ |
| `fulltext` | 4.87 → 4.91✱ | 4.84 → 4.90✱ | — |

全库范围（494 篇论文 / 约 5.2 万片段）：

| 档位 | 事实正确性 1–5 | 完整度 1–5 | 证据命中 | 找对论文 |
|------|----------------|-----------|----------|----------|
| `default` | 4.21 → 4.62✱ | 3.90 → 4.40✱ | 68.4% → 84.5%✱ | 88.0% → 95.8%✱ |
| `enhanced` | 4.34 → 4.58✱ | 4.22 → 4.46✱ | 73.8% → 82.2%✱ | 91.1% → 94.8%✱ |
| `deep_thinking` | 4.25 → 4.54✱ | 4.12 → 4.41✱ | 67.2% → 78.4%✱ | 93.0% → 94.6% |

### 2. MultiHop-RAG（跨文档新闻，切片 1，852 题，609 篇）

| 档位 | 事实正确性 1–5 | 完整度 1–5 | 证据命中 | 官方 Hits@4 |
|------|----------------|-----------|----------|-------------|
| `closed_book` | 2.68 → 2.69 | 2.70 → 2.72 | — | — |
| `default` | 3.53 → 3.80✱ | 3.38 → 3.61✱ | 29.8% → 47.1%✱ | 0.51 → 0.70 |
| `enhanced` | 3.69 → 4.06✱ | 3.63 → 3.97✱ | 42.2% → 57.6%✱ | 0.45 → 0.62 |
| `deep_thinking` | 3.57 → 4.10✱ | 3.54 → 4.02✱ | 39.0% → 60.5%✱ | 0.41 → 0.80 |

> 官方 Hits@4 用 MultiHop-RAG 官方脚本口径（论文最好的检索为 `0.66`）；各档返回块数不同，档位间不完全同口径。

### 3. FRAMES（知识类多跳，824 题，3,338 篇维基）

| 档位 | 准确率 | 金标文章覆盖 |
|------|--------|--------------|
| `closed_book` | 39.7% → 38.0% | — |
| `default` | 34.5% → 34.7% | 0.65 → 0.65 |
| `enhanced` | 59.3% → 62.4% | 0.85 → 0.85 |
| `deep_thinking` | 61.8% → 74.5%✱ | 0.89 → 0.91✱ |

> 参照（只看量级）：FRAMES 论文 Gemini-Pro-1.5 不给资料 `0.408`、把全部金标文章放进上下文 `0.729`、多步检索 `0.66`。

### 4. 幻觉率（新指标：给了实质答案但答错；拒答不算）

| 数据集 | `default` | `enhanced` | `deep_thinking` | `closed_book` |
|--------|-----------|------------|-----------------|---------------|
| FRAMES | 8.6% → 9.6% | 19.4% → 9.1%✱ | 12.5% → 8.6%✱ | 50.7% → 52.5% |
| MultiHop-RAG | 22.7% → 23.9% | 30.5% → 22.5%✱ | 32.8% → 22.3%✱ | 52.3% → 53.3% |
| ResearchQA 单篇 | 5.2% → 4.0% | 4.9% → 3.0%✱ | 7.1% → 2.4%✱ | 56.4% → 56.0% |
| ResearchQA 全库 | 9.8% → 6.3%✱ | 10.4% → 6.6%✱ | 8.9% → 5.8%✱ | — |

- 资料里本来没有答案的 MultiHop-RAG null 题：KA 各档硬答 `4–6%`（不给资料 `66%`）。
- 已知待观察：ResearchQA 前提错误题上 `deep_thinking` 幻觉率 `3.0% → 5.9%`（单篇）、`4.5% → 8.4%`（全库），未达显著。
- MultiHop-RAG 的「答错」含大量是非比较题，比 FRAMES 的对错更严，两个数据集之间不直接比。

### 5. ScholarQABench（新接入，无旧版对照）

| 档位 | QASA 引用 F1 | QASA 证据命中 | QASA ROUGE-L | Multi 引用 F1 | Multi 找到专家引用论文 | Multi Prometheus |
|------|-------------|--------------|--------------|--------------|----------------------|------------------|
| `closed_book` | — | — | 5.7 | — | — | 4.44 |
| `default` | 77.6 | 70.8% | 18.1 | 75.0 | 43% | 3.99 |
| `enhanced` | 69.2 | 78.0% | 13.5 | 60.4 | 57% | 4.28 |
| `deep_thinking` | 70.4 | 79.3% | 10.8 | 59.8 | 64% | 4.69 |

- 引用 F1 = 答案里每句话所引证据能否撑住这句话（ScholarQABench 官方 AutoAIS 规则）。
- 取舍：高档位找到更多证据、写得更全，引用更松；`default` 引用最准。
- Prometheus 不检查依据（`closed_book` 也能拿 `4.44`），以引用指标为主。
- 外部参照不可直接比：OpenScholar 在 4,500 万篇里开放检索（QASA 最好 ROUGE-L `23.4` / 引用 F1 `64.2`；Multi 最好 Prometheus `4.51`、引用 F1 `54.7`）。

### 口径与可比性说明

- 这是 KA 版本之间的横评：切片、范围、档位、评审提示与评审模型都与上一轮相同；和论文数字只能比量级（回答 / 评审模型、语料规模都不同）。
- ResearchQA / MultiHop-RAG 只评切片 1（分层抽样 1/6、1/3）；FRAMES、QASA（1,375 题）、ScholarQA-Multi（108 题）全量。
- FRAMES 有 1 题（`deep_thinking`）因 hub 上游故障三次降级，记为基础设施错误、不计入。
- 详细方法与可比性见 KA_Benchmark 仓库 `docs/results/s04/README.md`、`docs/results/s03/README.md`、`docs/comparability.md`。

## 偏好设置与可选组件

通过菜单 **Preferences…**（macOS `⌘,`，Windows / Linux `Ctrl+,`）或顶栏按钮打开偏好设置：

- **通用（General）**：界面语言（默认英文 `English`，可切换 `中文`）、关闭窗口时最小化到托盘、登录时启动，以及**软件更新**：显示当前版本；点**检查更新**会与 GitHub 上最新的正式版比较，有新版本时可打开下载页（不在后台检查，也不自动下载）。
- **外观（Appearance）**：明暗模式（默认深色，可选跟随系统 / 浅色）、主题配色、**界面缩放**（**80%–150%**，档位 `80% / 90% / 100% / 110% / 125% / 150%`，桌面端支持快捷键 `Ctrl`/`⌘` + `+` / `-` / `0`）。
- **存储（Storage）**：数据目录位置（更改后下次启动应用生效）、向量缓存上限（MB）。
- **备份与迁移（Backup & migration）**：导出 / 导入 `.kaarch` 文件（见上）。
- **本地模型（Local models）**：运行设备（`auto` / `cpu` / `cuda` / `mps`）、空闲卸载与加载超时、释放显存、管理已下载的模型缓存。
- **组件（Components）**：按需安装的可选组件（见下表）。
- **诊断（Diagnostics）**：日志级别与保留天数、运行环境信息、重启服务、打开日志目录。

### 可选组件

为控制安装包体积，以下依赖不随安装包分发，可在「偏好设置 › 组件」中经内置 `uv` 一键安装到数据目录的 `extras/`（不影响系统 Python，安装完成后重启服务生效）：

| 组件 | 依赖包 | 用途 |
|------|--------|------|
| **本地 Embedding 与 Rerank** | `sentence-transformers` + `torch` | 本地离线向量化与重排（`uv` 会按本机显卡自动选择 CPU 或 CUDA 版 `torch`） |
| **知识图谱（LightRAG）** | `lightrag-hku` | 图谱 workspace 构建与 `graph_mixed` / `graph_only` 检索模式 |
| **R2 备份** | `boto3` | Cloudflare R2 快照上传与恢复 |

若组件安装失败，界面会按原因归类说明（**磁盘空间不足**、**无写入权限**、**网络/代理错误**、**当前系统或 Python 版本无适用安装包**、**依赖版本冲突**、**源码编译失败**或**未知错误**），并附带可展开查看的原始报错摘录。

## 数据位置

| 平台 | 数据目录 | 日志目录 |
|------|----------|----------|
| macOS | `~/Library/Application Support/Knowledge Arch` | `~/Library/Logs/Knowledge Arch` |
| Windows | `%LOCALAPPDATA%\Knowledge Arch` | `%LOCALAPPDATA%\Knowledge Arch\Logs` |
| Linux | `~/.local/share/Knowledge Arch` | `~/.local/state/Knowledge Arch/log` |

在「偏好设置 › 存储」修改数据目录后，日志写入 `<数据目录>/logs`。数据目录包含 SQLite 数据库、原件库、向量与图谱索引、`settings.json`、加密保存的密钥（主密钥优先存入系统钥匙串 keyring，不可用时回退文件）以及已安装的 `extras/` 组件；复制整个目录即可迁移或备份。桌面壳偏好（数据目录覆盖、托盘、开机启动、检查更新）保存在 `<系统配置目录>/Knowledge Arch/shell.json`。

## 卸载与数据

卸载时不会删除数据，除非你主动选择：

- **Windows**：卸载器有「删除应用程序数据」勾选框（默认不勾）。勾选后删除 `%LOCALAPPDATA%\Knowledge Arch`、`%APPDATA%\Knowledge Arch`，以及你自选的数据目录（规则同下）。自动更新永远不会删除数据。
- **macOS / Linux**：删除应用（拖进废纸篓、`apt remove`、删掉 AppImage）会保留数据。需要清除时，卸载前使用「偏好设置 › 存储 › 删除全部数据…」。

「删除全部数据…」会删除数据、日志与缓存目录、桌面壳偏好以及系统钥匙串里的主密钥，然后退出应用。自选的数据目录里只删除 Knowledge Arch 自己的文件，其他文件保留（选定时为空的目录会整个删除）。两种方式都不会删除 HuggingFace 模型缓存（`~/.cache/huggingface`）、已安装到 Codex / Claude Code 的 skill，以及 R2 上的备份。

## 开发

```bash
# 1. 后端环境与测试
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/ruff check . && .venv/bin/mypy

# 2. 本地后端：token 只经环境变量传入；--port 0 = 系统分配
# 必须加 --dev-origin http://localhost:3000 放行浏览器开发页的写请求（POST / PATCH），否则会被 CORS 拒绝为 403
KA_TOKEN=dev .venv/bin/python -m ka_server serve --port 26618 --data-dir .dev_data \
  --dev-origin http://localhost:3000

# 3. 前端开发（next dev 把 /api/* 代理到 26618，token 取 NEXT_PUBLIC_KA_TOKEN）
cd web/frontend && npm ci && NEXT_PUBLIC_KA_TOKEN=dev npm run dev

# 4. 桌面壳（需 Rust stable；见 desktop/README.md）
cd desktop && npm ci && npx tauri dev
```

- 前端与后端 HTTP 说明：[`web/frontend/README.md`](./web/frontend/README.md)、[`web/README.md`](./web/README.md)。
- 桌面端打包与发布流程：[`desktop/README.md`](./desktop/README.md)、[`docs/RELEASE.md`](./docs/RELEASE.md)。
- 版本记录：[GitHub Releases](https://github.com/Gar1ton/Knowledge-Arch/releases)。

## 参与贡献

`main` 只放调试好的发布版本，开发在 [`developer`](https://github.com/Gar1ton/Knowledge-Arch/tree/developer) 分支进行：issue 与 PR 请提到 `developer`。架构说明（[`ARCHITECTURE.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/ARCHITECTURE.md)）、代码规范（[`CONVENTIONS.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/CONVENTIONS.md)）、路线图（[`TODO.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/TODO.md)）与完整变更记录也都在 `developer` 上。

## 许可证

本项目以 [AGPL-3.0](./LICENSE) 授权。若你在网络服务中分发或提供本项目的修改版本，须同样以 AGPL-3.0 公开对应的完整源码。

## 致谢

- [LightRAG](https://github.com/HKUDS/LightRAG)：图谱增强检索能力。
- [Milvus Lite](https://github.com/milvus-io/milvus-lite)：内置本地向量库。
- [Tauri](https://tauri.app/)：桌面壳；[uv](https://github.com/astral-sh/uv) 与 [python-build-standalone](https://github.com/astral-sh/python-build-standalone)：内置 Python 运行时与组件安装器。
- Zotero、Notion、Cloudflare R2：资料管理与同步备份生态。
