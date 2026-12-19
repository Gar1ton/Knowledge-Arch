# Research workflow

## 1. Establish scope cheaply

- Skip `doctor` when a preceding command already proved the API works.
- If the user names a paper, author, year, DOI, tag, or collection but the exact scope is uncertain, run:

```
KA catalog --query "terms"
```

- Use document and collection metadata to select the narrowest relevant collection. Do not load full
  documents merely to discover titles.

## 2. Select and call the evidence mode

Choose the least expensive mode that matches the question:

- `default`: one exact lookup or a narrow factual question; one query, one round.
- `enhanced`: explanation, comparison, or synthesis across a few dimensions; plan 2-4 focused
  subqueries and use at most one corrective round.
- `deep_thinking`: broad, contested, multi-hop, or counterevidence-sensitive research; work within the
  endpoint's returned query and round limits.

Preserve names, DOI fragments, and technical terms. Prefer English subqueries for English papers.

```
KA ask-evidence --question "original user question" --query "focused retrieval query" --mode default --all
```

For enhanced or deep work, repeat `--query` within the returned per-round limit. Prefer
`--collection NAME` over `--all` whenever scope is known; every mode also works globally.

When remote embedding or rerank providers are configured, run `enhanced` and `deep_thinking`
calls sequentially rather than firing several in parallel, so provider queues do not cascade into
timeouts. Pass `--timeout <seconds>` (or set `KNOWLEDGE_ARCH_TIMEOUT`) if a slow remote provider
needs more time than the mode default (60s / 180s / 240s).

The endpoint performs deterministic retrieval, fusion, reranking, cutoff, and metadata enrichment. It
returns evidence only with `plugin_llm_used=false` and `full_text_used=false`. Codex performs all
planning, assessment, correction, and synthesis.

### Keyword-only recall

Without an embedding model (and so without a vector index), retrieval falls back to structural anchors
plus SQLite keyword search (BM25). You are in this state when the response's `fallback_reasons` contains
`milvus_unavailable`, or `retrieval_engines` has no `milvus`; `KA doctor` also reports
`"vector_recall": false`. Keyword search matches words, not meaning, so write queries for it:

- Write keyword groups, not sentences: `transformer attention limitation`, not
  `what is the main limitation of the model in this paper`.
- Cover one concept several ways: synonyms, abbreviation and full form (`RAG`, `retrieval-augmented
  generation`), and other variants. Plural / singular is already handled (stemming).
- Use the documents' language: English terms for English papers, Chinese terms for Chinese documents.
  When unsure, send one query in each language.
- Keep names, DOI fragments and numbered labels (`Table 1`, `Section 2.1`) verbatim; they hit the anchor
  channel.
- After the first round, take the terms the source text itself uses from the evidence you got and use
  them as the next round's queries.
- Use the full per-round query allowance (`limits`); several narrow queries beat one broad one here.

## 3. Correct only material gaps

Check whether evidence covers the requested entities, relationships, comparison dimensions, time period,
and counterevidence. If a material gap remains and the returned `limits.max_rounds` permits it, issue a
targeted next call with `--round 2` (or the next allowed number) and new queries. Combine prior evidence
in Codex; the endpoint does not generate or remember an answer. Stop at the limit and report unresolved
gaps instead of expanding indefinitely.

Use the low-level `search` command only to troubleshoot retrieval or inspect deterministic raw fusion,
not as the default research path.

## 4. Gate document reading

Do not read a document merely because it is the top hit. Reading is allowed only when:

1. metadata/evidence has anchored one unique paper and a passage or broader argument from that paper is
   necessary; use `--intent anchored`; or
2. the user explicitly asked to read the full text; use `--intent full-text`.

```
KA read --doc-id DOCUMENT_ID --intent anchored --start 0 --max-chars 12000
```

The server returns only the requested page. Continue from `end` only when `has_more` is true and the
allowed reading intent still requires more text.

### Large reads require explicit consent

`--whole` reads from `--start` to the end of the document. There is no character cap, but any single
read larger than the server's confirmation threshold comes back as a preview instead of text:

```json
{"status": "preview", "total_chars": 183421, "confirm_threshold_chars": 60000,
 "estimated_tokens": 172530, "requires_explicit_confirmation": true, "content_returned": false}
```

Do not retry blindly. Tell the user how large the document is, then rerun with the confirmation flag
only after they agree:

```
KA read --doc-id DOCUMENT_ID --intent full-text --whole --confirm-large-read
```

Read the threshold from `confirm_threshold_chars` in the response; never hardcode the number — it is
defined once on the server and may change.

The gate is evaluated per call, on the number of characters that call would return. Paging through a
long document in 12 000-character requests therefore never trips it, which is exactly why the reading
discipline above still binds: page only while the anchored reading intent genuinely requires more text.

## 5. Answer from evidence

Cite in Harvard style. Every evidence item returned by `ask-evidence` carries two server-computed
strings; use them verbatim and never hand-roll a citation format:

- `harvard_in_text` — e.g. `Vaswani et al., 2017, p. 3`. Wrap it in parentheses and place it directly
  after the claim it supports: `(Vaswani et al., 2017, p. 3)`. Merge adjacent citations into one pair
  of parentheses separated by `; `. Note that page numbers reflect the 1-based PDF page index, which
  may differ from printed book pagination when a PDF includes front matter.
- `harvard_reference` — e.g. `Vaswani, A. et al. (2017) 'Attention is all you need', NeurIPS. doi: …`.
  Collect the distinct values, sort them alphabetically, and list them under a final `References`
  heading.

Documents with no bibliographic metadata degrade to `Anon.` and `n.d.` — that is correct output, not an
error. Do not substitute the `doc_id`, chunk id, or a bare `[n]` for a citation, and do not repair a
degraded citation by guessing the author or year.

When troubleshooting via the low-level `search` command, hits carry raw `title` / `authors` / `year` /
`doi` / `page` instead of the two rendered strings; assemble the same Harvard forms from those fields.

- Distinguish the source's claim from your inference. Label cross-source synthesis as synthesis.
- Note conflicting evidence and uncertainty.
- Do not invent page numbers, bibliographic fields, or findings.
- Keep quotations short; prefer paraphrase and synthesis.
- If local evidence is insufficient, say what was searched and what evidence is missing. Ask before using
  external web sources unless the user already requested them.

## External literature

Use this only after the user agreed to external sources for the current question (see SKILL.md).
Each external function of Knowledge Arch is a tool with a name, a description and an input schema,
like an MCP tool. You choose the tools and the arguments; Knowledge Arch only runs them, records every
call and checks citations. It calls no model.

```
KA tools
KA tool-call crossref_search --arguments '{"query": "keyword phrase"}' --question "original user question" --user-approved
KA tool-call read_open_pdf --arguments '{"url": "...", "query": "..."}' --capture c_... --user-approved
KA tool-cite --capture c_... --call c1 --title "..." --creator "Family, Given" --year 2025 --passage "..."
```

- `tools` lists every tool with `ready` and `missing` settings; call only ready tools.
- The first `tool-call` returns a `capture_id`; pass it as `--capture` to later calls for the same
  question so that `tool-cite` can see all of them. Each result starts with its call id (`c1`, `c2`…).
- Query with English keyword phrases of 3-8 words that target the gap you named. Keep names and
  technical terms verbatim.
- `tool-cite` checks word for word that the passage is in the named call and that every field you
  give is in some call of the capture. Copy them exactly; leave out what you cannot copy. A rejected
  citation must not be used. An accepted one returns `harvard_in_text` and `harvard_reference`; cite
  with those and mark the source as external in your answer.
- Every call and citation is recorded in the app's ledger; the user sees it in the app.
