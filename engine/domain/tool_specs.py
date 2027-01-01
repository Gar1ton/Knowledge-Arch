"""内置联网工具的静态声明清单（domain 层·纯数据，零 IO 依赖）。

设置表（`settings/schema.py`）与能力快照（`capabilities.py`）只需要每个工具的元数据
（名称、描述、参数 schema、声明的设置项），不需要加载 HTTP 客户端或 PDF 解析代码。
具体工具实现类在 `adapters/tools/`（后续 `papers/`）里直接引用这里的 `*_SPEC` 常量。
"""

from __future__ import annotations

from typing import Any

from engine.domain.tool_calls import SETTING_INT, SETTING_SECRET, ToolSetting, ToolSpec

SETTINGS_HOME = "flow.external.tools"

# 检索类工具每次最多返回几条（输入格式里的上限；各家 API 都支持到这个数）。
MAX_RESULTS = 25
DEFAULT_RESULTS = 8

# read_open_pdf 的段落数与 PDF 大小默认值（与工具实现共用唯一真相源）。
DEFAULT_PASSAGES = 3
MAX_PASSAGES = 6
DEFAULT_MAX_PDF_MB = 40
# 读一篇最多交回几个字：整段摘要 + 最多 6 段正文 + 说明。
READ_MAX_CHARS = 10_000


def search_schema(query_hint: str) -> dict[str, Any]:
    """检索类工具共用的输入格式：query + limit。"""
    return {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": query_hint},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_RESULTS,
                "description": f"Number of results (default {DEFAULT_RESULTS}).",
            },
        },
        "required": ["query"],
    }


def setting_key(tool: str, name: str) -> str:
    """设置项的键：`flow.external.tools.<工具>.<设置>`（开关的设置名是 enabled）。"""
    return f"{SETTINGS_HOME}.{tool}.{name}"


def secret_ref(tool: str, name: str) -> str:
    """机密设置在加密库里的条目名。"""
    return f"tools.{tool}.{name}"


SEARCH_LITERATURE_SPEC = ToolSpec(
    name="search_literature",
    description=(
        "Find scholarly literature. One call searches every literature index the user has "
        "switched on, with a query written for each index, merges duplicates, adds the works "
        "those papers cite in common, and flags retractions. Returns up to 20 works, best first, "
        "with title, authors, year, venue, DOI, open-access PDF link and abstract.\n"
        "Do not pass the question. Break it into 2 concepts (3 only if the topic needs it); "
        "each concept is a list of 2 to 4 terms authors actually print for it: synonyms, "
        "abbreviations, older names. Terms are 1 to 3 words, in English unless the literature is "
        "in another language. Concepts are combined with AND, terms within one with OR. Put the "
        "most specific concept first: when too few works match, the last one is dropped. Leave "
        "out words that only describe the question (effect, role, impact, relationship).\n"
        "For another angle (counter-evidence, a method, a period) make a second call with "
        "different concepts, in the same turn when you can. To find one known work, give `title` "
        "or `authors`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "concepts": {
                "type": "array",
                "items": {"type": "array", "items": {"type": "string"}},
                "description": (
                    "For \"Do people trust algorithmic advice less than human advice?\": "
                    "[[\"algorithm aversion\", \"algorithm appreciation\", \"algorithmic "
                    "advice\"], [\"human judgment\", \"advice taking\", \"trust\"]]"
                ),
            },
            "title": {"type": "string", "description": "Title of one known work."},
            "authors": {"type": "array", "items": {"type": "string"},
                        "description": "Family names; any of them may match."},
            "year_from": {"type": "integer"},
            "year_to": {"type": "integer"},
            "kind": {"type": "string", "enum": ["review", "book"],
                     "description": "Only reviews and surveys, or only books. Usually left out."},
        },
    },
    max_chars=20000,
)

CROSSREF_SPEC = ToolSpec(
    name="crossref_search",
    description=(
        "Search Crossref for journal articles, conference papers and books. Returns title, "
        "authors, year, venue, DOI, retraction notices and the abstract when the publisher "
        "deposited one."
    ),
    input_schema=search_schema("Bibliographic keywords: topic words, author names, title."),
    settings=(ToolSetting("contact_email"),),
    offered=False,
)

OPENALEX_SPEC = ToolSpec(
    name="openalex_search",
    description=(
        "Search OpenAlex, a cross-disciplinary index of scholarly works. Returns title, "
        "authors, year, venue, DOI, retraction flag, abstract and an open-access PDF link "
        "when one exists."
    ),
    input_schema=search_schema("Keywords: topic words, author names, title."),
    settings=(ToolSetting("api_key", SETTING_SECRET),),
    offered=False,
)

ARXIV_SPEC = ToolSpec(
    name="arxiv_search",
    description=(
        "Search arXiv preprints. Returns title, authors, year, abstract, the arXiv id, the "
        "open-access PDF link and the DOI of the published version when the authors added one."
    ),
    input_schema=search_schema("Keywords in English; arXiv matches title and abstract."),
    offered=False,
)

SEMANTIC_SCHOLAR_SPEC = ToolSpec(
    name="semantic_scholar_search",
    description=(
        "Search Semantic Scholar across disciplines. Returns title, authors, year, venue, "
        "DOI / arXiv / PubMed ids, abstract and an open-access PDF link when one exists."
    ),
    input_schema=search_schema("Keywords: topic words, author names, title."),
    settings=(ToolSetting("api_key", SETTING_SECRET, required=True),),
    default_enabled=False,
    offered=False,
)

OPENLIBRARY_SPEC = ToolSpec(
    name="openlibrary_search",
    description=(
        "Search Open Library for books. Returns title, authors, first publication year, "
        "publishers and ISBNs. Books rarely have abstracts here."
    ),
    input_schema=search_schema("Book title, author name or subject words."),
    offered=False,
)

READ_OPEN_PDF_SPEC = ToolSpec(
    name="read_open_pdf",
    description=(
        "Read one work's open full text and return its abstract and the passages most relevant "
        "to `query`, each marked with its page. Give its `identifier` (DOI or arXiv id): every "
        "open copy is tried, so a publisher's refusal is not the end. A `url` alone reads just "
        "that PDF. When no copy can be read, the complete abstract is returned and says so."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "identifier": {"type": "string", "description": "DOI or arXiv id."},
            "title": {"type": "string",
                      "description": "Title of the work, to check that the PDF is the right one."},
            "url": {"type": "string", "description": "Open-access PDF link."},
            "query": {"type": "string",
                      "description": "What the passages should be about, in the words the "
                                     "authors would print and the language of the paper."},
            "passages": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_PASSAGES,
                "description": f"How many passages (default {DEFAULT_PASSAGES}).",
            },
        },
        "required": ["query"],
    },
    settings=(ToolSetting("max_pdf_mb", SETTING_INT, DEFAULT_MAX_PDF_MB),),
    max_chars=READ_MAX_CHARS,
)

BUILTIN_TOOL_SPECS: tuple[ToolSpec, ...] = (
    SEARCH_LITERATURE_SPEC,
    CROSSREF_SPEC,
    OPENALEX_SPEC,
    ARXIV_SPEC,
    SEMANTIC_SCHOLAR_SPEC,
    OPENLIBRARY_SPEC,
    READ_OPEN_PDF_SPEC,
)


def builtin_specs() -> list[ToolSpec]:
    return list(BUILTIN_TOOL_SPECS)


__all__ = [
    "ARXIV_SPEC",
    "BUILTIN_TOOL_SPECS",
    "CROSSREF_SPEC",
    "DEFAULT_MAX_PDF_MB",
    "DEFAULT_PASSAGES",
    "DEFAULT_RESULTS",
    "MAX_PASSAGES",
    "MAX_RESULTS",
    "OPENALEX_SPEC",
    "OPENLIBRARY_SPEC",
    "READ_OPEN_PDF_SPEC",
    "SEARCH_LITERATURE_SPEC",
    "SEMANTIC_SCHOLAR_SPEC",
    "SETTINGS_HOME",
    "builtin_specs",
    "search_schema",
    "secret_ref",
    "setting_key",
]
