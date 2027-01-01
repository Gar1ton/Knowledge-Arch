<div align="center">

<img src="./desktop/assets/logo.svg" width="96" alt="Knowledge Arch Logo" />

# Knowledge Arch

**Local-first academic knowledge base desktop app (macOS / Windows / Linux)**

*PDF Originals · Zotero Sync · 6-Mode Cited Q&A · Harvard Citations · LightRAG Graph · Notion / R2*

[![version](https://img.shields.io/badge/version-v3.2.1-blueviolet)](https://github.com/Gar1ton/Knowledge-Arch/releases)
[![license](https://img.shields.io/badge/license-AGPL--3.0-green)](LICENSE)
[![zh](https://img.shields.io/badge/中文-README__ZH.md-red)](README_ZH.md)

</div>

---

> **Origin**: Knowledge Arch is the standalone successor of the AstrBot plugin [**AstrBot KA v1.2.0**](https://github.com/Gar1ton/Astrbot_Knowledge_Repository/tree/8e6f1af). The whole implementation was carried over from that release and decoupled from the chat-bot host.

Knowledge Arch manages research papers and sources around original files (such as PDFs): document ingestion and cleaning, collection trees and tags, Zotero mirroring, multi-mode retrieval Q&A with deterministic code-generated Harvard citations, LightRAG knowledge graphs, and Notion / Cloudflare R2 sync and backup. Everything runs in a standalone desktop app—your documents, indexes, and encrypted API keys stay on your machine, and only the model providers, Notion, and R2 endpoints you configure receive requests.

## Installation

Download the installer for your platform from [Releases](https://github.com/Gar1ton/Knowledge-Arch/releases):

| Platform | Installer | Notes |
|----------|-----------|-------|
| macOS 11+ (Apple Silicon / Intel) | `.dmg` | Drag into **Applications** |
| Windows 10/11 (x64) | NSIS `setup.exe` | Installs to the current user directory (no administrator privileges required; English / Simplified Chinese installer UI); downloads WebView2 automatically if missing |
| Linux (x64) | `.deb` / `.AppImage` | `.deb` depends on `libwebkit2gtk-4.1-0` and `libayatana-appindicator3-1` |

The installer bundles a standalone Python 3.12 runtime and all core dependencies—**no external Python or Node.js installation is required**. On unsigned builds, macOS requires allowing the app in **System Settings › Privacy & Security** on first launch, and Windows SmartScreen prompts **More info › Run anyway**.

## First Launch & Quick Start

1. **Local backend startup**: Launching the app starts the local backend service (listening only on `127.0.0.1` on an OS-assigned port, with a fresh 256-bit access token per launch) and opens the **Welcome** screen on an empty library.
2. **Choose the interface language**: 中文 or English; change it later in **Preferences › General**.
3. **Set up with an AI assistant (recommended)**: the next welcome step shows a prompt to paste into Codex or Claude Code.
   The assistant asks which model services you use and whether to connect Zotero / Notion / R2, then configures the whole data flow; the page shows the connection and each node's progress live.
   - Copying the prompt turns on **Preferences › AI assistants › Allow AI assistants to connect**: the app writes its local address and a per-launch token to a connection file only your user can read, and deletes it when access is turned off or the app quits.
   - The assistant can only use configuration, retrieval and Q&A endpoints and **cannot write any API key or token**: when a key is needed, the app shows a field and you type it into the app yourself; the assistant never sees it.
   - You can also install the skill for Codex / Claude Code with one click in Preferences, then simply ask it to "set up Knowledge Arch".
4. **Or configure models manually & start asking** (on the **Data Flow** page; choosing *Skip, I'll set it up myself* on the welcome page starts a step-by-step tutorial, which you can replay from Preferences › General):
   - Open the **Model providers** node and add at least one **OpenAI-compatible** connection (or Anthropic for chat/research/graph).
   - Open **Model assignment** to select your **Chat model** (and optionally separate **Research** and **Graph** models).
   - Open **Embedding** (and optionally **Retrieval orchestration** for Rerank) to select an OpenAI-compatible connection and model—or install the local component in **Preferences › Runtime & components**.
   - Switch to **Workspace**, upload PDFs or sync Zotero, and ask questions in the **Ask** panel.

If the backend fails to start or exits unexpectedly, the window switches to the **Service stopped** screen showing the last log lines, with buttons to **Restart service** or **Open log folder**.

## Language & Output Behavior

| Scope | Behavior |
|-------|----------|
| **UI language** | Defaults to **English**. Switchable to **Simplified Chinese** (`中文`) in **Preferences › General**. |
| **Terminal logs & system messages** | All backend terminal/file logs, desktop shell menus/tray/notifications, and backend diagnostic/error messages are in **English**. |
| **Answer language** | Configurable in the **Ask** node on the **Data Flow** page (`auto` / `zh` / `en`; `auto` follows the question language). Chinese answers are fully supported. Fallback messages and the `参考文献` / `References` heading follow the answer language. Because the current prompt system was designed around Chinese, all notices surfaced by deep thinking are in Chinese for now. |

## Configuration: Data Flow Page

The top bar switches between **Workspace** and **Data Flow**. The Data Flow page visualizes the processing pipeline as interactive nodes—click any node to edit its settings in the side panel. Every setting indicates whether changes take effect immediately, require **Restart service**, or require **Index rebuild**.

| Node | Purpose & Key Behavior |
|------|------------------------|
| **Zotero library** | Mirror a local Zotero data directory or Zotero Web API (user ID + key); collection trees mirror into Knowledge Arch collections. Also where **push** is set up: pushing local papers back to Zotero needs the ZotMoov storage mode, the ZotMoov folder and a Web API key with write access; the **Zotero linked-attachment base folder** is worked out from existing attachments when left empty. |
| **Upload / Chunk** | PDF cleaning (PyMuPDF), default collection, and chunking. Figures and charts are detected locally on upload (no model, no OCR) and their axis labels / legends are kept out of the body text; the **Figure recognition** switch here enables describing them with a vision model (see below). Scans that already carry an OCR text layer (JSTOR, searchable PDFs from scanning tools) are imported as body text. Scanned pages without a text layer are recognized on this computer in the background (English, Tesseract; no model, no network); ordinary papers go first, and the **OCR** switch here turns it off. Citations use the page number printed on the page and say `PDF p. X` when there is none. |
| **Embedding** | **Defaults to Online API**: select an OpenAI-compatible connection added in **Model providers** and an embedding model (e.g., `text-embedding-3-small`). Until a connection is selected, Embedding stays disabled and retrieval falls back to SQLite keyword recall. Local `sentence-transformers` is available after installing the optional component. |
| **Vector store** | Uses **only the built-in Milvus Lite** (bundled with the app; not user-switchable). Before Embedding is configured, the node waits for Embedding and **retrieval automatically falls back to SQLite keyword recall**. Once Embedding is ready, Milvus Lite indexes automatically. |
| **Retrieval orchestration** | Fuses Milvus Lite dense recall and SQLite lexical recall via RRF. **Rerank defaults to Online API (`remote`)**: select an OpenAI-compatible connection and model; compatible with **Cohere, Jina, SiliconFlow, and Voyage `/rerank`** endpoints (`results` and `data` response formats). Until a connection is selected, results are not reranked. If an online rerank call fails, only that query falls back to initial retrieval order. |
| **LightRAG graph** | Builds per-collection LightRAG workspaces and runs graph retrieval (requires the **Knowledge graph** optional component and a ready Embedding configuration). |
| **Model providers** | Presets for OpenAI, Anthropic, DeepSeek, DashScope (Qwen), Moonshot (Kimi), Zhipu GLM, SiliconFlow, OpenRouter, Ollama, LM Studio, plus custom OpenAI-compatible endpoints. API keys are stored encrypted (only the last 4 characters are shown); supports connection testing and fetching model lists. |
| **Model assignment** | Assign models to four roles: **Chat**, **Research** (`enhanced` / `deep_thinking`), **Graph** (LightRAG), and **Vision** (figure recognition). When **Research** or **Graph** is left empty, it follows the **Chat** model; **Vision** never follows Chat and must be a model that accepts images (e.g. GPT-4o / 4.1 / 5, Claude, Qwen-VL, GLM-4V, or a local `qwen2.5-vl` in LM Studio / Ollama). |
| **Ask** | Answer language (`auto` / `zh` / `en`), custom system prompt, and timeouts. Click **Open Ask** to jump to Q&A. |
| **External sources** | Finds literature outside your library: one search asks OpenAlex, arXiv, Open Library and Semantic Scholar (needs a key) together and checks retractions with Crossref; another tool reads open-access PDFs. Click the node to switch each index or tool on or off, enter keys, try a call, and see recent calls (including rejected citations and why). They run only when **External sources** is switched on in the chat bar. The **file name template** for imported papers (default `{authors} ({year}) - {title}`) is set here too. |
| **Notion** | One-way push of article metadata and Q&A records via the Notion REST API (encrypted integration token; see [`docs/NOTION_SYNC.md`](./docs/NOTION_SYNC.md)). |
| **R2 backup** | Content-addressed full snapshots of the data directory to Cloudflare R2 for cross-device restore (requires the **R2 backup** optional component). |

> **Note on API key updates**: Changing only the API key of an existing connection does not hot-reload an already-initialized online Embedding or online Rerank client; click **Restart service** for the new key to take effect.

## Features & Retrieval Modes

- **Originals first**: Preserves original PDFs with HTTP Range streaming and viewport-virtualized rendering (opening 300+ page books stays light and instant), page-level extraction, and cleaned Markdown; footnotes are stored separately and read back on demand. Supports nested collections, tags, batch ingestion, and self-healing re-extraction.
- **Evidence-grounded Ask**: Answers cite retrieved passages and render deterministic **Harvard in-text citations** and reference lists in code (never hallucinated by the LLM); click any short citation to jump to the source: in the PDF view the passage (or figure) is highlighted in the original PDF, in the MD view the source chunk flashes.
- **Automatic index maintenance**: Adding documents or changing the embedding configuration schedules Milvus Lite index builds/rebuilds automatically.
- **Figures and charts (2.1)**: Every figure gets a searchable chunk (caption + text found inside the figure). With **Figure recognition** on and a **Vision** model assigned, choose **Describe figures** from a collection's ⋯ menu to have the vision model describe figures that have no description yet; the dialog shows the figure count and a token estimate first, progress appears at the bottom left, and runs can be cancelled and resumed (only missing figures are processed). Figures are rendered from the original PDF when needed, nothing is stored. Descriptions are marked as model-generated and are not added to the LightRAG graph.
- **Picking papers**: The left panel is one collection tree; each row shows its paper count including sub-collections, a dot shows the graph state, and collection actions (build graph, describe figures, new sub-collection, rename, delete) live in the row's ⋯ menu (or right-click). Selecting a collection lists exactly the papers that chat searches: all sub-collections included, grouped by sub-collection. Each paper takes two lines (title / authors · year; Zotero standalone attachments use the authors and year from the file name), the list can be searched and sorted, and papers with problems are flagged. While reading, the left panel has **Papers** and **Notes** tabs: switch papers from the list, or with ‹ n/m › above the reader.
- **Two pages and zoom (3.2.1)**: The PDF toolbar can show two pages side by side, with the cover on its own for books and facing scans; Ctrl/⌘ + wheel zooms around the pointer.
- **Find in PDF**: The PDF reader has keyword search (Ctrl/⌘+F, Enter / Shift+Enter) with highlights, and text in PDFs can now be selected. PDFs open in the PDF view by default; switch to MD for the chunk view (the choice is remembered on this machine).
- **External literature (3.0)**: Switch on **External sources** in the chat bar (per conversation, off by default) and, after searching your library, the **Research** model calls the external tools for what the library lacks. The model only names a few concepts and their synonyms; KA writes the query each index understands, asks them all at once, merges duplicates and adds the works those papers cite in common. Once the model has chosen which papers to cite, KA reads their open full text (no extra model call, no Rerank needed) and gives the answer model the whole abstract plus the two most relevant passages with their pages; a paper without an open copy is marked “abstract only”, and the answer does not infer methods or details from it. Downloaded PDFs are deleted as soon as they are read. A source is used only if its passage and bibliographic fields appear word for word in what a tool returned, so nothing is invented; external sources continue the citation numbers and are marked as external. Click **View ›** on the sources bar under the answer: each source shows which tool call and which block it came from, you can open that call's raw result, sort sources into your own collection tree (**Collections**), or **Export these sources** (CSV + JSON). If the Research model cannot call tools, the answer uses your library only and says why. With the switch off, answering is exactly as in 2.2. AI assistants can use the same tools through the skill (`search-literature`, `read-paper`, `tool-cite`) after you agree.
- **Adding external papers (3.0)**: In the sources panel, pick an external source and click **Add to library…** to put it in a local collection (or a Zotero collection, see below). The PDF is looked for only among the links recorded in that web search, with no extra model calls; the file is named from the template (one author: surname; two: "A and B"; three or more: "A et al."; colons become commas), the reference fields go into the document, and its provenance (question, source number, tool call, page) shows in the document info panel with a link back to the sources panel. When no downloadable PDF is found, the paper waits under **PDF needed** at the top of the documents panel with browser links (the DOI link, landing pages); download it yourself, then pick the file or drop it on the row.
- **Push to Zotero (3.0)**: In the document info panel, click **Push to Zotero…** and pick a Zotero collection. KA moves the PDF into the ZotMoov folder (the folder the collection's attachments already use, or the ZotMoov folder plus the collection path) and creates a standalone linked attachment through the Web API (no parent item, so Zotero does not rename the file). Pushing hands the file over: Zotero owns it and no copy is kept; KA keeps the chunks, vectors and notes, and after the next pull the document becomes a Zotero mirror without duplicates. If the write fails, the file is moved back. Choosing a Zotero collection in the add-to-library dialog pushes right after adding. Pushing is set up in the **Zotero library** node.
- **Backup & migration (3.0)**: In **Preferences › Data & backup**, export settings, keys (encrypted with a passphrase you choose) and collections with their builds to one `.kaarch` file, and import it on another computer. Before importing you see what the file holds and how it differs from this computer; if the local library is not empty, choose **Merge** (adds only the local collections and documents this computer lacks, re-chunked here; Zotero documents come with the next pull; settings and keys only fill gaps) or **Replace everything** (applied on restart, rolled back automatically if that fails).

### Six Retrieval Modes

| Mode | Best For | Cost | Scope Requirement |
|------|----------|------|-------------------|
| `default` | Fast fact lookup (keeps top 6 evidence chunks) | ★ | Global or scoped |
| `enhanced` | Analytical, comparative, or mechanism questions: query decomposition + wide recall + corrective self-check | ★★ | Global or scoped |
| `deep_thinking` | Literature review and synthesis: multi-round iterative reasoning + verification | ★★★★ | Global or scoped |
| `graph_mixed` | Semantic/lexical evidence combined with LightRAG knowledge graph context | ★★★ | Requires a bound collection |
| `graph_only` | Pure knowledge graph retrieval using entity-relationship context | ★★ | Requires a bound collection |
| `fulltext` | Single-paper close reading: sends the full cleaned document text to the LLM without truncation | Varies by length | Requires selecting 1 document |

## Benchmarks

> Evaluated on KA `12f5cf8` (3.0 dev build, including P36–P51) via black-box HTTP on identical questions and judge prompts, paired per question against the previous round (ResearchQA and MultiHop-RAG vs. v2.1.2 `655ae12`; FRAMES vs. `47c4d56`; bootstrap 95% CI, `✱` = statistically significant). Answering uses `arc:chat` and judging uses `arc:nexus`, both with thinking disabled. `closed_book` is the no-retrieval lower bound and `fulltext` is the single-paper upper bound. The two LightRAG modes (`graph_mixed` / `graph_only`) were not evaluated in this round.

<p align="center">
  <img src="./assets/benchmark-en.svg" width="840" alt="Knowledge Arch (12f5cf8) benchmark overview across ResearchQA, MultiHop-RAG, FRAMES, Hallucination Rate, and ScholarQABench" />
</p>

### 1. ResearchQA (Scientific Paper QA, Slice 1, 1,036 Questions)

Single-paper scope:

| Mode | Factual Accuracy 1–5 | Completeness 1–5 | Evidence Hit |
|------|----------------------|------------------|--------------|
| `closed_book` | 2.33 → 2.37 | 2.17 → 2.18 | — |
| `default` | 4.66 → 4.77✱ | 4.41 → 4.56✱ | 85.5% → 90.9%✱ |
| `enhanced` | 4.65 → 4.80✱ | 4.59 → 4.72✱ | 86.0% → 91.3%✱ |
| `deep_thinking` | 4.61 → 4.80✱ | 4.51 → 4.71✱ | 80.4% → 86.2%✱ |
| `fulltext` | 4.87 → 4.91✱ | 4.84 → 4.90✱ | — |

Full-library scope (494 papers / ~52k chunks):

| Mode | Factual Accuracy 1–5 | Completeness 1–5 | Evidence Hit | Paper Hit |
|------|----------------------|------------------|--------------|-----------|
| `default` | 4.21 → 4.62✱ | 3.90 → 4.40✱ | 68.4% → 84.5%✱ | 88.0% → 95.8%✱ |
| `enhanced` | 4.34 → 4.58✱ | 4.22 → 4.46✱ | 73.8% → 82.2%✱ | 91.1% → 94.8%✱ |
| `deep_thinking` | 4.25 → 4.54✱ | 4.12 → 4.41✱ | 67.2% → 78.4%✱ | 93.0% → 94.6% |

### 2. MultiHop-RAG (Cross-Document News, Slice 1, 852 Questions, 609 Articles)

| Mode | Factual Accuracy 1–5 | Completeness 1–5 | Evidence Hit | Official Hits@4 |
|------|----------------------|------------------|--------------|-----------------|
| `closed_book` | 2.68 → 2.69 | 2.70 → 2.72 | — | — |
| `default` | 3.53 → 3.80✱ | 3.38 → 3.61✱ | 29.8% → 47.1%✱ | 0.51 → 0.70 |
| `enhanced` | 3.69 → 4.06✱ | 3.63 → 3.97✱ | 42.2% → 57.6%✱ | 0.45 → 0.62 |
| `deep_thinking` | 3.57 → 4.10✱ | 3.54 → 4.02✱ | 39.0% → 60.5%✱ | 0.41 → 0.80 |

> Official Hits@4 follows the MultiHop-RAG official evaluation script (paper best retriever is `0.66`). Returned chunk counts differ across modes, so modes are not strictly apples-to-apples on Hits@4.

### 3. FRAMES (Knowledge-Intensive Multi-Hop, 824 Questions, 3,338 Wikipedia Articles)

| Mode | Accuracy | Gold Article Coverage |
|------|----------|-----------------------|
| `closed_book` | 39.7% → 38.0% | — |
| `default` | 34.5% → 34.7% | 0.65 → 0.65 |
| `enhanced` | 59.3% → 62.4% | 0.85 → 0.85 |
| `deep_thinking` | 61.8% → 74.5%✱ | 0.89 → 0.91✱ |

> Reference (scale only): FRAMES paper Gemini-Pro-1.5 scores `0.408` without retrieval, `0.729` with all gold articles in context (Oracle), and `0.66` with multi-step retrieval.

### 4. Hallucination Rate (New Metric: Wrong Substantive Answers; Abstentions Excluded)

| Dataset | `default` | `enhanced` | `deep_thinking` | `closed_book` |
|---------|-----------|------------|-----------------|---------------|
| FRAMES | 8.6% → 9.6% | 19.4% → 9.1%✱ | 12.5% → 8.6%✱ | 50.7% → 52.5% |
| MultiHop-RAG | 22.7% → 23.9% | 30.5% → 22.5%✱ | 32.8% → 22.3%✱ | 52.3% → 53.3% |
| ResearchQA Single-Paper | 5.2% → 4.0% | 4.9% → 3.0%✱ | 7.1% → 2.4%✱ | 56.4% → 56.0% |
| ResearchQA Full-Library | 9.8% → 6.3%✱ | 10.4% → 6.6%✱ | 8.9% → 5.8%✱ | — |

- MultiHop-RAG null questions (no answer in corpus): KA modes attempt an answer only `4–6%` of the time (vs. `66%` closed-book).
- Known watch item: on ResearchQA false-premise questions, `deep_thinking` hallucination moved `3.0% → 5.9%` (single-paper) and `4.5% → 8.4%` (full-library), not statistically significant.
- MultiHop-RAG "wrong" includes many yes/no comparison questions and is stricter than FRAMES accuracy, so the two datasets are not directly comparable.

### 5. ScholarQABench (Newly Added, No Prior Baseline)

| Mode | QASA Cite F1 | QASA Evidence Hit | QASA ROUGE-L | Multi Cite F1 | Multi Expert Paper Recall | Multi Prometheus |
|------|--------------|-------------------|--------------|---------------|---------------------------|------------------|
| `closed_book` | — | — | 5.7 | — | — | 4.44 |
| `default` | 77.6 | 70.8% | 18.1 | 75.0 | 43% | 3.99 |
| `enhanced` | 69.2 | 78.0% | 13.5 | 60.4 | 57% | 4.28 |
| `deep_thinking` | 70.4 | 79.3% | 10.8 | 59.8 | 64% | 4.69 |

- Cite F1 measures whether the cited passages support each sentence in the answer (official ScholarQABench AutoAIS rules).
- Trade-off: higher modes retrieve more evidence and write fuller answers with looser citations; `default` has the tightest citation precision.
- Prometheus does not verify grounding (`closed_book` still scores `4.44`), so citation metrics are primary.
- External reference is not directly comparable: OpenScholar retrieves openly across 45M papers (best QASA ROUGE-L `23.4` / Cite F1 `64.2`; best Multi Prometheus `4.51` / Cite F1 `54.7`).

### Methodology & Comparability Notes

- This is a head-to-head comparison across KA versions: slices, scopes, modes, judge prompts, and judge model match the previous round. Numbers from external papers differ in answering/judge models and corpus scale and serve only as order-of-magnitude references.
- ResearchQA and MultiHop-RAG evaluate slice 1 (stratified 1/6 and 1/3 samples); FRAMES, QASA (1,375 questions), and ScholarQA-Multi (108 questions) are full sets.
- One FRAMES question (`deep_thinking`) fell back three times due to an upstream hub outage and is recorded as an infrastructure error (excluded from scoring).
- Full methodology and comparability details: `docs/results/s04/README.md`, `docs/results/s03/README.md`, and `docs/comparability.md` in the `KA_Benchmark` repository.

## Preferences & Optional Components

Open **Preferences** via the application menu (**Preferences…**, macOS `⌘,`, Windows / Linux `Ctrl+,`) or the top-bar button:

- **General**: UI language (**English** default / **中文**), minimize to tray on close, launch at login, and **Software update**: the current version, plus a **Check for updates** button that compares it with the latest release on GitHub and, when a newer one exists, opens its download page (nothing is checked or downloaded in the background).
- **Appearance**: Theme mode (dark by default; system or light also available), color palette, and **UI scale** (**80%–150%** in steps of `80% / 90% / 100% / 110% / 125% / 150%`, with shortcuts `Ctrl`/`⌘` + `+` / `-` / `0` in the desktop app).
- **Storage**: Data directory location (takes effect on next app launch) and embedding cache size limit (`MB`).
- **Backup & migration**: Export / import a `.kaarch` file (see above).
- **Local models**: Compute device (`auto` / `cpu` / `cuda` / `mps`), idle unload timeout, load timeout, VRAM release, and downloaded model cache management.
- **Components**: On-demand installation of large optional packages (see below).
- **Diagnostics**: Log level (`info` / `debug`), log retention days, runtime info, **Restart service**, and **Open log folder**.

### Optional Components

To keep the installer compact, large optional dependencies are installed on demand in **Preferences › Runtime & components** into `<data_dir>/extras/` using the bundled `uv` (isolated from system Python; requires restarting the service after installation):

| Component | Package(s) | Purpose |
|-----------|------------|---------|
| **Local embedding & rerank** | `sentence-transformers` + `torch` | Offline local embedding and cross-encoder reranking (`uv` automatically selects the CPU or CUDA PyTorch build for your hardware) |
| **Knowledge graph** | `lightrag-hku` | LightRAG workspace construction and `graph_mixed` / `graph_only` retrieval |
| **R2 backup** | `boto3` | Cloudflare R2 snapshot upload and restore |

If an installation fails, Knowledge Arch classifies the error by cause (**insufficient disk space**, **permission denied**, **network/proxy error**, **no compatible wheel for this OS/Python**, **dependency conflict**, **source build failure**, or **unknown**) and displays an actionable explanation along with expandable raw error lines.

## Data & Log Locations

| Platform | Data Directory | Log Directory |
|----------|----------------|---------------|
| macOS | `~/Library/Application Support/Knowledge Arch` | `~/Library/Logs/Knowledge Arch` |
| Windows | `%LOCALAPPDATA%\Knowledge Arch` | `%LOCALAPPDATA%\Knowledge Arch\Logs` |
| Linux | `~/.local/share/Knowledge Arch` | `~/.local/state/Knowledge Arch/log` |

If you change the data directory in **Preferences › Data & backup**, logs are written to `<data_dir>/logs`. The data directory contains the SQLite database, original PDFs, Milvus Lite and LightRAG indexes, `settings.json`, encrypted secrets (master key stored in the OS keyring when available, with file fallback), and installed `extras/` components—copying the directory backs up or migrates your library. Desktop shell preferences (data directory override, tray, autostart, update check) are stored in `<OS config dir>/Knowledge Arch/shell.json`.

## Uninstalling & Your Data

Uninstalling never deletes your data unless you ask for it:

- **Windows**: the uninstaller has a **Delete the application data** checkbox (off by default). When ticked, it removes `%LOCALAPPDATA%\Knowledge Arch`, `%APPDATA%\Knowledge Arch` and your own data folder if you chose one (same rule as below). Updates never delete data.
- **macOS / Linux**: removing the app (dragging it to the Trash, `apt remove`, deleting the AppImage) keeps your data. To remove it, use **Preferences › Data & backup › Delete all data…** before uninstalling.

**Delete all data…** removes the data, log and cache folders, the shell preferences and the master key in the OS keyring, then quits. If you chose your own data folder, only Knowledge Arch's files are removed from it; anything else stays (a folder that was empty when you picked it is removed entirely). Neither path touches the HuggingFace model cache (`~/.cache/huggingface`), skills installed into Codex / Claude Code, or backups on R2.

## Development

```bash
# 1. Backend environment & tests
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/ruff check . && .venv/bin/mypy

# 2. Local backend server (token passed via KA_TOKEN env var; --port 0 = OS-assigned)
# --dev-origin http://localhost:3000 is required so browser dev write requests (POST / PATCH)
# from next dev are allowed by CORS instead of being rejected with 403.
KA_TOKEN=dev .venv/bin/python -m server serve --port 26618 --data-dir .dev_data \
  --dev-origin http://localhost:3000

# 3. Frontend dev server (next dev proxies /api/* to port 26618 using NEXT_PUBLIC_KA_TOKEN)
cd frontend && npm ci && NEXT_PUBLIC_KA_TOKEN=dev npm run dev

# 4. Desktop shell (requires Rust stable; see desktop/README.md)
cd desktop && npm ci && npx tauri dev
```

- Frontend & engine docs: [`frontend/README.md`](./frontend/README.md), [`engine/README.md`](./engine/README.md).
- Desktop packaging & release process: [`desktop/README.md`](./desktop/README.md), [`docs/RELEASE.md`](./docs/RELEASE.md).
- Release notes: [GitHub Releases](https://github.com/Gar1ton/Knowledge-Arch/releases).

## Contributing

`main` only carries tested releases. Development happens on the [`developer`](https://github.com/Gar1ton/Knowledge-Arch/tree/developer) branch: open issues and pull requests against `developer`, where you will also find the architecture guide ([`ARCHITECTURE.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/ARCHITECTURE.md)), code conventions ([`CONVENTIONS.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/CONVENTIONS.md)), the roadmap ([`TODO.md`](https://github.com/Gar1ton/Knowledge-Arch/blob/developer/TODO.md)) and the full changelog.

## License

Licensed under [AGPL-3.0](./LICENSE). If you distribute or provide a modified version of this project over a network service, you must make the complete corresponding source code available under AGPL-3.0.

## Acknowledgments

- [LightRAG](https://github.com/HKUDS/LightRAG): graph-enhanced retrieval.
- [Milvus Lite](https://github.com/milvus-io/milvus-lite): embedded local vector database.
- [Tauri](https://tauri.app/): desktop shell; [uv](https://github.com/astral-sh/uv) and [python-build-standalone](https://github.com/astral-sh/python-build-standalone): bundled Python runtime and on-demand component installer.
- Zotero, Notion, and Cloudflare R2 ecosystems.
