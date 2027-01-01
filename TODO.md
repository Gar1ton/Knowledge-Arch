# TODO

> 历史记录：插件时代（v0.x–v1.2.0）见首个提交 `git show 64cef43:TODO.md`；独立桌面版 v2.0.0–v3.1.0（P0–P56）归档于 `docs/TODO_ARCHIVE.md`。

## 当前工作

- [x] P75 · 修 skill 模式的三处误报（用户 2027-01-01 要求；核对「不配任何模型能否使用」时发现）。
  - 联网检索：来源全部失败，却因为有一个来源跳过了这次查询，显示成「没有结果」。
  - `doctor`：没配 Embedding 也报告在用远程检索，助手因此逐个检索。
  - `setup-status`：识图开关读错设置名，永远显示关闭。

- [x] P74 · Zotero 本地 / 在线两种读法不再把同一篇当成两篇（用户 2027-01-01 要求从根源上做，不打补丁）。
  - 同步入口按附件 key 认出同一个库，沿用已有编号；以前多出的那份在同步时并掉，笔记先搬走。取代了原计划的「预览 + 确认」界面。
  - 未验证：真实 Zotero 账号（测试用构造的 zotero.sqlite 与模拟的在线接口）。

- [x] P73 · 清理冗余代码（用户 2027-01-01 批准）。
  - 删：没人用的常量、别名、动画与样式变量，5 个没有调用方的接口（测试 Embedding、同步状态、图谱统计、图表列表、脚注）；`/api/documents/reprocess-cleaning` 是手动维护入口，保留。
  - 合并：集合路径、来源与调用编号、重建索引的失败处理、两个确认弹窗；数据流详细栏去掉多余的点击拦截与 Portal。
  - 保留：`--text-xs`、`--text-base`、`--text-xl`（第三方样式会读）。

- [x] P72 · 外部来源读全文作证据（用户 2027-01-01 批准「可以做」，并要求下载的 PDF 不在本机累积）。
  - 起因：回答模型只看到模型抄下的一到三句；读 PDF 的工具没配 Rerank 就拒绝，于是外部证据几乎全是摘要。
  - 已做：按 DOI 找公开副本、确认同一篇、按词挑段带页码；先选后读；标明「全文 / 仅摘要」；skill 命令 `read-paper`；读完即删。
  - 实测（真实网络）：32 篇读到 11 篇；5 篇一组 0.8–2.4 秒；连续读 18 篇后临时目录为空、进程内存约 97 MB。
  - 放弃：PubMed Central 的副本（Europe PMC 拒绝程序下载 PDF）；机构库网页里找 PDF 链接（试的几个都没有）。
  - 未验证：真实研究模型会不会好好写 `look_for`、回答质量提高多少——KCL 对话模型恢复后与 P67 的对比一起跑。

- [x] P71 · 数据流页重做：节点只留名字与状态，设置进右侧详细栏，连线按真实状态流动（用户 2027-01-01 通过原型，要求详细栏左侧也是圆角；2027-01-01 检查通过）。
  - 在真实后端 + 临时样本库上核对过：明暗、中英文、1100 与 1440 宽、全部就绪与缺模型连接两种状态、12 个节点的详细栏、保存、草稿保留、首次引导。「全部就绪」的状态是模拟的接口返回。
  - 未验证：桌面壳；真实的同步 / 导入进行时河道加速（只按任务接口的字段写成）。

- [x] P70 · 偏好设置由 7 组并成 5 组（用户 2027-01-01 通过；2027-01-01 检查通过）。
  - 同一批提议里三栏拖动的改法未通过，没动；数据流页先未通过，改过原型后另见 P71。
  - 未处理的问题：拖宽两侧后再把窗口缩到 1000 宽，中间的文档栏会整个消失。
  - 未验证：「删除全部数据」卡片只在桌面壳显示，没有在壳里看过。

- [x] P69 · 重做配色与强调区域（用户 2027-01-01 选定「石墨钴蓝为默认，另两套可选，收掉旧 6 套」，并要求重划强调区域与调色盘分类；并入 3.2.6）。
  - 五类调色盘、强调色使用规则写在 `ds-tokens.css` 开头与 `CONVENTIONS.md`；工作台、阅读、数据流、偏好设置都截图核对过明暗两版。
  - 未改：欢迎页与启动页自带的深色样式；输入框聚焦时的流光。

- [x] P68 · PDF 双页与滚轮缩放、左侧文件栏层级（用户 2027-01-01 提出；先定 3.2.1，未发布，并入 3.2.6）。
  - 双页并排、封面单独一页、Ctrl/⌘ + 滚轮以光标为中心缩放；左栏的引导线、两行名字、数字对齐、分组折叠、键盘操作。
  - 在真实后端 + 临时样本库（虚构论文、多层集合）上用 Playwright 核对：连放 6 格后光标处偏移约 2 像素，全屏、查找、横向页都测过。
  - 未验证：桌面壳（Windows WebView2、macOS 触控板捏合）里的手感。

- [ ] 🚧 P67 · 联网检索按各库特性写查询，两种模式共用一个检索工具（用户 2027-01-01 批准「按方案全做」）。
  - 起因：两种模式都把同一串词原样发给每个库。arXiv 把空格当「或」（`all:a b c d` 命中 35 万篇）；Crossref 用的是查引文的字段；Open Library 7 次查询 6 次零结果；每次只留 6000 字，三到四成结果模型看不到。4 题 24 篇核心论文，模型一篇都看不到。
  - [x] P1 各库查询：模型只列 2–3 组概念（带同义词），由各来源的工具文件编译成自己的查询；结果太少时去掉最后一组重查。
  - [x] P2 合并：各库并行、去重、加权合并，再取这批论文共同引用的文献；Crossref 核对撤稿并补字段；约 20 条都让模型看到。
  - [x] P3 两种模式一起换：应用内只把 `search_literature` 与读 PDF 交给模型；skill 一条命令查完所有库，旧版 skill 的单库命令仍可用。
  - [ ] 🚧 P4 用没参与调参的新题在两种模式下各跑一遍真实模型，比较命中、轮数、耗时。
    - 已做：skill 客户端 + 真实后端走通检索、登记引用、旧版单库命令（一次约 3.7 秒）；调参集前 20 条命中 16/24（改前模型看到 0/24）。
    - 未做：应用内模式的真实模型对比。2027-01-01 KCL 的对话模型全部不返回（密钥与模型列表正常），用户同意先推送，恢复后补跑（题目与脚本在本机 `.dev_data/p67/`，不入库）。
  - 不采用：OpenAlex 语义检索（4 题没有多找到一篇）；默认用 Rerank 给外部结果排序（12-23 实测 KCL 的 rerank 分不出相关与否）。

- [x] P66 · 本地论文可以删除、长网址不再撑出气泡、Zotero 删除后不留残余文件（用户 12-27 提出）。
  - 删除：后端接口早已有，界面一直没有入口。论文行右侧加「删除」（只对本地论文），确认框写明删掉什么，焦点默认在「取消」。
  - 残余：严格镜像删文档时没删 `library/<编号>/`，用户库里积了 68 个（23.5 MB）；现在一并删除，每次同步顺带清掉以前留下的。
  - 用无断点的长网址、长标题在 1360 与 1024 宽度下截图核对；提示条也有同样的溢出，一并修了。

- [x] P65 · Zotero 里改名或移动附件后，文档跟着更新（用户 12-27 要统一 41 个文件名时发现，选择「先修同步再改名」）。
  - 原因：增量同步靠条目版本号判断「没变」，独立附件读不到版本号（用户库 179 篇 Zotero 文档全为 0），改名后文档一直指着旧文件。
  - 做法：比对附件文件名、路径，旧路径不存在时也检查；内容没变只换路径、标题、作者年份，不重抽、不动向量；内容变了照常重新处理；文件没到先不动。
  - 用户库的 41 个文件 12-27 已改用「Zotero 移除后以新名字重新导入」完成，没有等本项发布。

- [x] P64 · 修正印刷页码与作者识别的误认（用户 12-27 要求查错误率并「全部修好」；并入未发布的 `cleaning-v7`）。
  - 复查 P60–P62 时发现：给出的 13,651 个页码里至少 142 个错（25 篇）；作者识别在用户库里没有认错，但换名测试能骗过。
  - 修后全库重跑：上述错误清零；改动的 218 页逐页看截图，另抽查 144 页，无误。92.3% 的页码能按坐标在页边直接找到，其余为没印页码的章首页、空白页，或扫描版的识别差异。
  - 作者：拿别篇作者和文中被引用的人换名，约 2.5 万次测试 0 误认；PDF 作者栏采信 38/59（原 40），少的 2 篇是主编和姓名恰是普通词的。
  - 已知限制：单位名、栏目名若整行紧跟标题、又恰好写在文件名或 PDF 作者栏里，仍可能被认作作者（测试剩 6 例，如 Sage Publications）；少数封面样的附录页、章首页不给页码，写「PDF p. X」。

- [x] P63 · 前端字体改为随仓库自带，构建与启动不再请求 Google Fonts（起因：12-27 CI 偶发失败）。断网构建通过，64 处文字尺寸与改前一致。

- [x] P62 · 文件名认不出作者时改用 PDF 自带的作者信息（用户 12-26 选择「只用本地信息，不联网」）；同时修正出版社文件编号被拆成假作者。
  - 实测：59 篇带作者信息的 PDF 采信 40 篇、0 误认（文件名换成乱码后 35 篇、0 误认）；3 个电脑用户名和 1 组整书编者都被挡下。用户库实际新增 1 篇。
  - 未做：编号（DOI / arXiv / ISBN）联网查书目，用户库 184 篇中 117 篇带编号，用户暂不做。

- [x] P61 · 认出「作者 - 标题 (年份)」文件名的作者和年份（用户 12-26 批准；要求规则谨慎、不能纯靠正则）。文件名只出候选，`engine/documents/author_evidence.py` 用论文内容核对，四种证据至少一种才采信。
  - 用户库 185 篇实测：把标题词当作者的 592 个反例全部拒绝；「名 姓」全名 47 篇，加 PDF 作者信息全部认出，只看正文认出 32 篇；只写姓的 141 篇认出 56 篇。
  - 已知限制：没有任何证据的保持未识别；「被研究的人 - 标题」按设计不认。

- [x] P60 · 引用印刷页码 + 扫描页自动 OCR（用户 12-26 批准；并入未发布的 `cleaning-v7`，不另升版本号）。
  - [x] ① 印刷页码：`engine/documents/page_labels.py` 从逐页原文的页眉页脚推断，PDF 页码标签只作补充；写进 `pages.json` 与 chunk 的 `page_labels`；引用显示印刷页码，推不出时写「PDF p. X」；跳转仍用 PDF 页序。
  - [x] ② 扫描页 OCR：`engine/documents/ocr.py`（PyMuPDF 内置 Tesseract + 随包 `tessdata/eng.traineddata`）+ `ocr_service.py` 后台任务；普通论文先入库，识别结果存 `ocr.json`，中断后续跑、重抽时复用。
  - [x] ③ 开关 `flow.import.ocr.enabled`（导入节点，默认打开，用户 12-26 要求）：关掉不删已识别文字，重新打开自动补上之前跳过的扫描件。
  - [x] ④ 界面：进度栏与文档行显示识别进度、整篇由 OCR 得来的论文标「OCR」、来源卡片与分块显示印刷页码。
  - [x] ⑤ 验证：用户库 185 篇全量抽取，1.7 万页中 81% 得到印刷页码，与可信 PDF 标签 4,538 页一致（不一致的 423 页中 422 页集中在 4 篇，抽看均为标签错）；真实后端跑通一本扫描书（230 页、半数倒放 → 513 块，约 4.5 分钟）、中途关 / 开开关续跑、重启后待处理 0 篇；Windows 安装版自带 Python 可直接识别；后端 5 段 1,909 passed，ruff / mypy / 前端 lint+tsc+build 全绿。
  - 已知限制：只带英文数据；扫描页引用能跳到页，不能高亮到句；没有印刷页码的 PDF（多为 SAGE Handbook 分章下载）写「PDF p. X」。

- [x] P59 · 修复模型 API 端点无响应导致应用无法启动：新增 `engine/search/embedding/probe.py` 将启动期 Embedding 探针与本地 180s 加载超时解耦（外部端点 10s 短超时并取消挂起请求、本地启动阻塞上限 30s 且保留后台下载），在 `/api/capabilities` 与前端数据流页/顶栏透出降级原因与重试入口（120+155 项测试、4 组架构守卫、ruff/mypy、前端 lint/tsc/build 全绿）。

- [x] P58 · 移除 `legacy_import` 与 pre-2.0.0 兼容 + 全仓死代码清理 + 防退化架构守卫（用户 12-24 批准）。
  - [x] 批次 1：移除 `engine/legacy_import/`、`engine/settings/legacy_keys.py`、`runtime_config.json` / `portable_config.json` 兼容、简化欢迎页为 `language → assistant`、收紧 `test_no_legacy_host_references.py` 与文档（保留 `wipe.rs`/`hooks.nsh` 的 `.legacy_import` 清理条目）。
  - [x] 批次 2：全仓死代码清理（`engine/api.py` 50 个私有透传与 2 个零引用属性、`text_chunks.py` 聊天分页、`GraphService._is_milvus_build_running` 与 4 个死常量、`i18n.ts` 380 孤立键与 `i18nDesktop.ts` 孤立键、14 个全局死 CSS 类、前端死类型与 16 处多余 `export`）。
  - [x] 批次 3：落地防退化架构守卫（扩充 `test_architecture_dag.py` / `test_settings_i18n.py`，新增 `test_architecture_budgets.py` / `test_route_contracts.py` 与 `tools/dead_code_check.py`，更新 `ARCHITECTURE.md` / `CONVENTIONS.md` / `CLAUDE.md`；全量 1,856 passed，ruff/mypy/前端 lint+tsc+build 全绿）。

- [x] P57 · 整体架构重组（用户 12-24 批准）。顶层规范为 `desktop / frontend / server / engine / migrations`；`engine/` 按业务能力分目录并消除全部目录环；引入独立领域服务（3A）、按表拆分仓储并独立 Notion/Graph 仓储（3C-2）、移除 `SettingsStore → Config` 双层字典桥（3B）；前端定向拆 `ChatPanel.tsx` 与 `tokens.css`；精简文档并增加依赖方向守卫测试。
  - [x] 批次 0a：P50 流程去重（`evidence_session` / `agent_evidence` / `deep_thinking_*` / `enhanced_recall_orchestrator`）。
  - [x] 批次 0b：就地解环准备（纯符号抽取，不挪目录；1876 passed）。
  - [x] 批次 1：顶层包规范化（`engine` / `server` / `frontend`）+ 底层 5 包归位 + `server/routes/` 拆分（204 路由一致，后端 1876 passed，前端 lint/tsc/build 全绿）。
  - [x] 批次 2：KA 独有垂直模块归位（`notion` / `backup` / `graph` / `zotero` / `figures` / `legacy_import` / `capabilities`；456 项垂直与 API 测试全绿）。
  - [x] 批次 3：核心引擎归位（`documents` / `search` / `papers` / `answers`）+ 删除空旧目录 + 拆分 `llm/api_providers.py`（实现 `engine/` 全包 0 运行期环、0 `TYPE_CHECKING` 环；分段全量 pytest 通过）。
  - [x] 批次 4：独立服务类（3A：抽离 `DocumentService` / `IndexService` / `GraphService` / `ZoteroService` / `NotionService` / `BackupService` / `ChatService` + `domain/errors.py`，`api.py` 5303→1365 行）+ `app_initializer.initialize()` 644→55 行按阶段拆分（0 环 DAG，分段全量 1876 passed）。
  - [x] 批次 5：拆分 SQLite / Memory 仓储（`sqlite.py` 2029→810 行，`memory.py` 840→372 行，拆出 `graph_*` / `notion_*` / `chat_notes_*` / `zotero_*` + 独立 `engine/graph/store.py` 与 `engine/notion/store.py`；475 项仓储与服务测试全绿）。
  - [x] 批次 6：移除 `SettingsStore → bridge → Config` 双层字典桥（3B：新增 `engine/settings/view.py` 与 `Config.from_settings(store)` 实时视图，删除 `bridge.py` 与 `_refresh_config_from_settings()`；371 项配置/能力/API 测试全绿）。
  - [x] 批次 7：前端定向拆分（`ChatPanel.tsx` 1905→1103 行拆出 `chat/{types,SourceMini,ThinkingTrace,MessageBubble,GraphBuildDialog}`；`styles/tokens.css` 2083→8 行拆出 `tokens-{base,flow-canvas,flow-controls,panels}.css`；lint/tsc/build 全绿）。
  - [x] 批次 8：文档收口 + `TODO.md` 归档（`docs/TODO_ARCHIVE.md`）+ 架构 DAG 守卫测试（`tests/backend/test_architecture_dag.py`）+ 修复 `AppInitializer.reload()` 与 `tests/frontend/` 路径回归 + 全量验收（后端 4 分段 1866 passed + 前端 15 passed、ruff/mypy 全绿、真实后端 `KA_READY`/health/shutdown 冒烟与发布死链检查通过、前端 lint/tsc/build 全绿）。

## 历史遗留待跟进（详见 `docs/TODO_ARCHIVE.md`）

- [ ] P30 ⑤ · 换 HNSW 索引后的长跑内存探针连续提问验证（确认常驻内存是否稳定）。
- [ ] P31 ④ · 5 万分块规模下 LIKE vs FTS5 中位耗时与启动补索引耗时对比。
- [ ] P33 P5b · Zotero 真实写入测试（需有写权限的 API key，临时集合验证后清理）。
- [ ] P36 P4 · 向量库旧版本行合并决策（合并后磁盘 1,605→854 MB、常驻 1,948→1,098 MB，过滤 recall@10 0.985→0.976，待用户决定）。
