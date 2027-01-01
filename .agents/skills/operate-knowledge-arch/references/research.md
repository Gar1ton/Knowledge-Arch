# Research workflow

## 1. Establish scope cheaply

- Run `KA doctor` once at the start of a research task (skip when a preceding command already proved the API works). Note two fields in the response:
  - `vector_recall: false` → follow **Keyword-only recall** below.
  - `remote_retrieval_providers: true` → run `enhanced` and `deep_thinking` calls sequentially instead of in parallel so remote embedding/rerank queues do not cascade into timeouts.
- If the user names a paper, author, year, DOI, tag, or collection, run `catalog` (optionally narrowed by `--collection`) first:

```
KA catalog --query "terms"
KA catalog --collection "COLLECTION" --query "terms"
```

- Use metadata (`doc_id`, `collection`, `size_bytes`, `ext`) to pick the narrowest scope (`--doc-id` for one paper/book, `--collection` for a topic area, `--all` only when the scope is genuinely cross-library). Do not load full documents merely to discover titles or chapter structure.

## 2. Choose the right evidence mode per sub-task

`ask-evidence` performs deterministic retrieval, fusion, reranking, cutoff, and metadata enrichment with `plugin_llm_used=false` and `full_text_used=false`. You perform all planning, adequacy judgment, corrective querying, and final synthesis.

Choose the mode flexibly for **each sub-task** — you may mix modes freely within one research session:

| Mode | Best suited for | Typical queries | Default timeout |
|------|-----------------|-----------------|-----------------|
| `default` | Single fact / definition check, verifying a quote or claim, targeted `--doc-id` lookup, or sweeping many narrow independent sub-questions cheaply | 1 focused query | 60s |
| `enhanced` | Comparing approaches, synthesizing one theme across multiple papers/chapters, or concepts with several synonyms/terminologies | 2–4 complementary subqueries | 180s |
| `deep_thinking` | Broad, contested, multi-hop, cross-collection, or counterevidence-sensitive questions requiring wider recall and higher final evidence cap | 2–4 diverse subqueries | 240s |

```
KA ask-evidence --question "focused question" --query "retrieval query" --mode default --collection "COLLECTION"
KA ask-evidence --question "chapter 4 argument" --query "distinctive concept" --mode enhanced --doc-id DOCUMENT_ID
```

- Scope flags are mutually exclusive: `--doc-id DOCUMENT_ID` (single document/book), `--collection NAME` (collection + descendants), or `--all` (entire library).
- Pass `--timeout <seconds>` (or `KNOWLEDGE_ARCH_TIMEOUT`) if a slow remote provider needs longer than the mode default.
- Pass `--max-chars-per-hit <N>` (e.g. `1200`) during large multi-call reviews when you want compact hits first and will expand selected chunks later via `chunk-context`.
- Preserve names, DOI fragments, equations/labels, and technical terms. Prefer English subqueries for English papers and Chinese subqueries for Chinese documents.

### Ultra-long literature reviews & multi-facet recall

Do **not** confuse the per-question corrective round limit (`limits.max_rounds`) with the total number of evidence calls allowed across a large review:

- **Within one sub-question (corrective refinement)**: use `--round 2` (up to `limits.max_rounds`) only to close material gaps for that *same* sub-question; stop at `limits.max_rounds` instead of looping endlessly.
- **Across distinct sub-topics of a long review, multi-chapter book analysis, or comparative survey**: decompose the task into independent **evidence facets** (e.g. theoretical foundations, methodology, empirical findings, debates/counterevidence, or individual chapters/themes). Run **separate `ask-evidence` calls — each starting fresh at `--round 1` with its own focused `--question`, `--mode`, and scope (`--collection` / `--doc-id` / `--all`)** — so each facet retrieves its own completely distinct evidence set.
- Deduplicate collected hits by `chunk_id` during synthesis, and check `remote_retrieval_providers` before deciding whether to run facet calls sequentially.

### Avoiding TOC / Index over-matching in long books

In long books (100+ pages), queries loaded with chapter titles and the book's author names frequently over-match Table of Contents, Introduction summaries, and back-of-book Index pages because those pages pack all titles and names densely:

- Replace chapter-title/author strings with **distinctive body-only concepts, empirical case names, methods, or secondary figures** discussed inside that chapter.
- Use `KA doc-outline --doc-id DOCUMENT_ID` first to see the book's section headings and 1-based PDF page ranges in one compact call.
- If a hit lands on a TOC or Index page, extract the distinctive terms from it and run a targeted body query with `--doc-id`, or read the target page range directly via `read-pages`.

### Keyword-only recall

Without an embedding model (and so without a vector index), retrieval falls back to structural anchors plus SQLite keyword search (BM25). You are in this state when `fallback_reasons` contains `milvus_unavailable`, `retrieval_engines` has no `milvus`, or `KA doctor` reports `"vector_recall": false`. Write queries for lexical matching:

- Write keyword groups, not sentences: `transformer attention limitation`, not `what is the main limitation of the model in this paper`.
- Cover one concept several ways: synonyms, abbreviation and full form (`RAG`, `retrieval-augmented generation`), and variants. Plural/singular is already stemmed.
- Use the documents' language (send one query per language when unsure).
- Keep names, DOI fragments, and numbered labels (`Table 1`, `Section 2.1`) verbatim to hit the anchor channel.
- After round 1, reuse the exact terminology found in the returned evidence for round 2.
- Use the full per-round query allowance (`limits`); several narrow queries beat one broad query.

## 3. Refine gaps with neutral queries & expand context cheaply

Check whether the retrieved evidence covers the requested entities, mechanisms, comparison dimensions, time period, and counterevidence:

- For a material gap within the same sub-question, run a targeted `--round 2` (within `limits.max_rounds`) using **neutral, non-leading terms** focused on the underlying concept, entity, or counter-mechanism rather than assuming the expected verdict.
- When a hit is cut off mid-argument or mid-table, expand its immediate neighbors in one cheap call instead of reading the whole file:

```
KA chunk-context --doc-id DOCUMENT_ID --chunk-id CHUNK_ID --window 2
```

- Use the low-level `search` command (which also supports `--doc-id`) only to troubleshoot retrieval or inspect raw RRF fusion, not as the default research path.

## 4. Gate document reading

Do not read a document merely because it is the top hit. Reading is allowed only when:

1. metadata/evidence has anchored one unique paper or book and a specific section or argument is necessary; use `--intent anchored`; or
2. the user explicitly asked to read the full text; use `--intent full-text`.

Prefer targeted structure/page tools over blindly stepping through character offsets:

```
KA doc-outline --doc-id DOCUMENT_ID
KA read-pages --doc-id DOCUMENT_ID --from-page 124 --to-page 128 --intent anchored
KA read --doc-id DOCUMENT_ID --intent anchored --start 0 --max-chars 12000
```

`read` returns only the requested character window; continue from `end` only when `has_more` is true and your reading intent still requires more text.

### Large reads require explicit consent

`read --whole` (and wide `read-pages` ranges) have no character cap, but any single read larger than the confirmation threshold comes back as a preview instead of text:

```json
{"status": "preview", "total_chars": 183421, "confirm_threshold_chars": 60000,
 "estimated_tokens": 172530, "requires_explicit_confirmation": true, "content_returned": false}
```

Do not retry blindly. Tell the user how large the requested read is, then rerun with `--confirm-large-read` only after they agree (or narrow `--from-page`/`--to-page`):

```
KA read --doc-id DOCUMENT_ID --intent full-text --whole --confirm-large-read
KA read-pages --doc-id DOCUMENT_ID --from-page 1 --to-page 80 --intent full-text --confirm-large-read
```

Read the threshold from `confirm_threshold_chars` in the response; never hardcode the number.

## 5. Answer from evidence

Cite in Harvard style. Every evidence item returned by `ask-evidence` carries two server-computed strings; use them verbatim and never hand-roll a citation format:

- `harvard_in_text` — e.g. `Vaswani et al., 2017, p. 3`. Wrap it in parentheses and place it directly after the claim it supports: `(Vaswani et al., 2017, p. 3)`. Merge adjacent citations into one pair of parentheses separated by `; `. Page numbers are the **printed** ones (`p. 141`). When a paper prints no usable number the citation says `PDF p. 12`; keep that wording, never rewrite it as `p. 12`. `read-pages` and `doc-outline` take and return 1-based PDF pages; `page_labels` / `first_page_label` beside them give the printed numbers.
- `harvard_reference` — e.g. `Vaswani, A. et al. (2017) 'Attention is all you need', NeurIPS. doi: …`. Collect the distinct values, sort them alphabetically, and list them under a final `References` heading.

Documents with no bibliographic metadata degrade to `Anon.` and `n.d.` — that is correct output, not an error. Do not substitute the `doc_id`, chunk id, or a bare `[n]` for a citation, and do not repair a degraded citation by guessing the author or year.

When troubleshooting via the low-level `search` command, hits carry raw `title` / `authors` / `year` / `doi` / `page` instead of the two rendered strings; assemble the same Harvard forms from those fields.

- Distinguish the source's claim from your inference. Label cross-source synthesis as synthesis.
- Note conflicting evidence and uncertainty.
- Do not invent page numbers, bibliographic fields, or findings.
- Keep quotations short; prefer paraphrase and synthesis.
- If local evidence is insufficient, say what was searched and what evidence is missing. Ask before using external web sources unless the user already requested them.

## External literature

Use this only after the user agreed to external sources for the current question (see SKILL.md). Each external function of Knowledge Arch is a tool with a name, a description and an input schema, like an MCP tool. You choose the tools and the search terms; Knowledge Arch only runs them, records every call and checks citations. It calls no model.

```
KA search-literature --concept "algorithm aversion | algorithm appreciation | algorithmic advice" --concept "human judgment | advice taking | trust" --question "original user question" --user-approved
KA search-literature --title "Algorithm aversion" --author Dietvorst --capture c_... --user-approved
KA read-paper --identifier 10.1037/xge0000033 --title "Algorithm aversion" --look-for "participants confidence after seeing the model err" --capture c_... --user-approved
KA tool-cite --capture c_... --call c1 --title "..." --creator "Family, Given" --year 2025 --passage "..."
```

`search-literature` asks every index the user switched on at the same time, each in its own query syntax, merges duplicates, adds the works those papers cite in common, and flags retractions. One call returns up to 20 works, best first, with abstracts. Do not call the indexes one by one.

- **Never pass the question itself.** Break the gap you named into 2 concepts (3 only if the topic needs it). One `--concept` is one concept, written as the 2–4 terms authors actually print for it, separated by `|`: synonyms, abbreviations, older names. Terms are 1–3 words, in English unless the literature is in another language.
- Concepts are combined with AND, terms within one with OR. Put the most specific concept first: when too few works match, the last one is dropped. Leave out words that only describe the question (effect, role, impact).
- Plan the angles first, then make one call per angle: the topic itself; counter-evidence or a competing term; `--kind review` for reviews; `--year-from` for recent work; `--kind book` for monographs. Two or three calls cover most questions.
- Read the titles and abstracts before searching again. Reuse the terms the returned papers use, and search again only for a gap you can name.
- **Read before you rely on a paper.** An abstract gives the conclusion only. For every work your answer leans on (usually the best 3–6), run `read-paper` with its DOI or arXiv id; calls may run in parallel. `--look-for` is matched word for word against the paper, so write the terms its authors would print, in the language of the paper: the method, sample, measure or claim you need. It returns the complete abstract and the best passages with their pages, and tries every open copy when a publisher refuses.
- If the notes say `abstract only`, no open copy could be read. You may report what the abstract states; do not infer methods, sample or other details from it, and tell the reader it rests on the abstract. Never look for the paper on pirate sites or try to get past a refusal.
- Page numbers: `page 143 (PDF page 5)` gives the printed number first and the citation uses it. When only `page 5` is given, the copy is a preprint or manuscript whose numbers differ from the published version, and the citation says `PDF p. 5`; keep that wording.
- The last block, `Search notes`, says how many records each index gave and which one did not answer. If an index failed, say so instead of claiming full coverage.
- The first call returns a `capture_id`; pass it as `--capture` to later calls for the same question so that `tool-cite` can see all of them. Each result starts with its call id (`c1`, `c2`…).
- `tools` lists every tool with `ready` and `missing` settings. Tools with `offered: false` are the single indexes behind `search-literature`; call one directly only to look into a problem with it. `tool-call` and `search-literature` default to a 120s timeout and accept `--timeout`. On Windows PowerShell 5.1, prefer `--arguments-file <utf8-json-path>` for `tool-call`.
- `tool-cite` checks word for word that the passage is in the named call and that every field you give is in some call of the capture. Copy them exactly; leave out what you cannot copy. A rejected citation must not be used. An accepted one returns `harvard_in_text` and `harvard_reference`; cite with those and mark the source as external in your answer.
- Every call and citation is recorded in the app's ledger; the user sees it in the app.
