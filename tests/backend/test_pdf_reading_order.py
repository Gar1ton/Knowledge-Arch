"""PDF 阅读顺序（`pdf_reading_order`）：两段并排的文字不能接成一句，页边文字不能插进句子。

每个用例都用合成 PDF 重现一种真实版式里出过错的情形，走完整的「抽取 → 清洗」路径。
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import fitz

from engine.documents.markdown_extractor import extract_pdf_markdown

LEFT = [
    "The archive opened its doors to visitors in the",
    "spring, and people came from every part of the",
    "country to read letters that nobody had touched",
    "for almost a century, while the librarians kept",
    "careful notes about each request and every hour",
    "that a reader spent with the fragile old papers",
    "until the reading room finally closed at night,",
    "when the lamps were put out and the doors shut.",
]
RIGHT = [
    "Engineers measured the bridge after the flood &",
    "found that two of the pillars had moved a little,",
    "so the council closed the road for seven weeks &",
    "sent every bus through the valley instead, which",
    "annoyed the farmers whose cattle blocked traffic",
    "each morning before the milk had been collected,",
    "but nobody complained once the new steel arrived",
    "and the pillars were set on much deeper ground.",
]


def _clean(tmp_path: Path, draw: Callable[[fitz.Document], None]) -> str:
    pdf = tmp_path / "page.pdf"
    doc = fitz.open()
    draw(doc)
    doc.save(pdf)
    doc.close()
    return extract_pdf_markdown(str(pdf)).clean_markdown


def _column(
    page: fitz.Page, x: float, y: float, lines: list[str], width: float,
    *, size: float = 10, leading: float = 13,
) -> None:
    """一栏两端对齐的正文：按字宽微调字号，让每行恰好写满 `width`。"""
    for idx, line in enumerate(lines):
        natural = fitz.get_text_length(line, fontsize=size)
        page.insert_text((x, y + idx * leading), line, fontsize=size * width / natural)


def _flat(lines: list[str]) -> str:
    return " ".join(lines)


def test_one_line_across_the_gutter_does_not_mix_columns(tmp_path: Path) -> None:
    """页脚横跨栏沟、栏沟又不在页面正中（左右页边不等宽）：两栏仍各自连贯。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=576, height=792)
        _column(page, 126, 110, LEFT, 183)
        _column(page, 321, 110, RIGHT, 183)
        page.insert_text((250, 740), "Journal of the Academy of Arts and Sciences", fontsize=9)

    md = _clean(tmp_path, draw)
    assert _flat(LEFT) in md
    assert _flat(RIGHT) in md
    assert md.index(LEFT[-1]) < md.index(RIGHT[0]) < md.index("Journal of the Academy")


def test_abstract_and_two_columns_on_one_page(tmp_path: Path) -> None:
    """多行摘要横跨栏沟、宽不到页宽 55%，下面是双栏：摘要在前，两栏各自连贯。"""
    abstract = [f"Abstract line {n} describes the whole paper in plain words" for n in range(6)]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=585, height=792)
        _column(page, 221, 190, abstract, 300, leading=11)
        _column(page, 141, 300, LEFT, 187)
        _column(page, 340, 300, RIGHT, 187)

    md = _clean(tmp_path, draw)
    assert _flat(LEFT) in md and _flat(RIGHT) in md
    assert md.index("Abstract line 5") < md.index(LEFT[0]) < md.index(RIGHT[0])


def test_sidebar_beside_a_column_wider_than_half_the_page(tmp_path: Path) -> None:
    """期刊首页：窄栏放出版信息，正文栏占页宽六成。正文栏不是「通栏块」，不能逐行穿插。"""
    body = [f"{line} and the committee agreed at once" for line in LEFT]
    side = ["Citation: Harper A, Lindqvist", "B, Osei C (2021) Reading",
            "rooms after the flood. City", "Archive 16(4): 250-261. The",
            "editor was Dana Whitfield of", "the National Archive, Leeds"]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((200, 90), "Reading rooms after the flood", fontsize=18)
        _column(page, 200, 160, body, 375)
        _column(page, 36, 170, side, 120, size=8, leading=11)

    md = _clean(tmp_path, draw)
    assert _flat(body) in md
    assert _flat(side) in md


def test_layout_change_halfway_down_the_page(tmp_path: Path) -> None:
    """上半页三栏（正文 | 图注 | 正文）、下半页两栏：各段按自己的栏排。"""
    note = ["Dial me in: from top", "left, the host ran a", "board in New York for",
            "many years and served", "news to every caller,", "who paid by the hour."]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=567, height=756)
        _column(page, 42, 100, LEFT[:6], 184)
        _column(page, 248, 100, note, 70, size=7.5)
        _column(page, 343, 100, RIGHT[:6], 184)
        _column(page, 42, 220, [f"{x} again" for x in LEFT], 232)
        _column(page, 290, 220, [f"{x} again" for x in RIGHT], 237)

    md = _clean(tmp_path, draw)
    for block in (LEFT[:6], note, RIGHT[:6], [f"{x} again" for x in LEFT],
                  [f"{x} again" for x in RIGHT]):
        assert _flat(block) in md


def test_columns_that_almost_touch_stay_apart(tmp_path: Path) -> None:
    """栏距不到一个字宽（扫描件常见）：右栏行首是许多行共同的左边缘，不当成左栏行尾的下一个词。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=560, height=684)
        _column(page, 40, 110, LEFT, 236, size=11)
        _column(page, 282.4, 110, RIGHT, 236, size=11)

    md = _clean(tmp_path, draw)
    assert _flat(LEFT) in md and _flat(RIGHT) in md


def test_hanging_reference_numbers_stay_with_their_entries(tmp_path: Path) -> None:
    """双栏参考文献：右栏的编号离左栏比离自己的条目还近时，也不能落进左栏。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=595, height=780)
        for col, (x, first) in enumerate(((51, 275), (306, 290))):
            for entry in range(5):
                y = 100 + entry * 42
                page.insert_text((x, y), f"{first + entry}.", fontsize=8.5)
                lines = (LEFT if col == 0 else RIGHT)[:3]
                _column(page, x + 23, y, [f"{line} {first + entry}" for line in lines], 215,
                        size=8.5, leading=10)

    md = _clean(tmp_path, draw)
    for number in (275, 279):
        assert f"{number}. {LEFT[0]} {number}" in md
    for number in (290, 294):
        assert f"{number}. {RIGHT[0]} {number}" in md


def test_foot_of_one_column_does_not_split_the_sentence_across_columns(tmp_path: Path) -> None:
    """只占左栏的页脚（卷期号）排在页末，不插进「左栏末行 → 右栏首行」这句话。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=576, height=792)
        left, right = LEFT * 5, RIGHT * 5
        _column(page, 72, 100, left, 183)
        _column(page, 267, 100, right, 183)
        page.insert_text((72, 711), "145 (1) Winter 2016", fontsize=9)

    md = _clean(tmp_path, draw)
    assert md.rstrip().endswith("145 (1) Winter 2016")


def test_small_label_in_the_margin_is_not_part_of_the_sentence(tmp_path: Path) -> None:
    """正文栏外的小字栏外标题离正文只有 5pt：不接进句子；每页重复的随页眉页脚一起清掉。"""
    label = ["As the", "Pirates", "Become", "CEOs"]
    words = ["early", "later", "again", "twice"]

    def draw(doc: fitz.Document) -> None:
        for word_of_page in words:
            page = doc.new_page(width=576, height=792)
            for idx, word in enumerate(label):
                width = fitz.get_text_length(word, fontsize=6)
                page.insert_text((121 - width, 108 + idx * 9), word, fontsize=6)
            _column(page, 126, 110, [f"{line} {word_of_page}" for line in LEFT], 183)
            _column(page, 321, 110, [f"{line} {word_of_page}" for line in RIGHT], 183)

    md = _clean(tmp_path, draw)
    assert _flat([f"{line} again" for line in LEFT]) in md
    assert "Pirates" not in md


def test_margin_note_that_does_not_repeat_is_kept(tmp_path: Path) -> None:
    """只出现一次的边注是内容：整条保留，但不在正文句子中间。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=500, height=700)
        _column(page, 120, 110, LEFT, 300)
        page.insert_text((60, 136), "See the", fontsize=7)
        page.insert_text((60, 145), "appendix", fontsize=7)

    md = _clean(tmp_path, draw)
    assert _flat(LEFT) in md
    assert "See the appendix" in md


def test_line_numbers_in_the_outer_margin_are_dropped(tmp_path: Path) -> None:
    """审稿 / 校样的行号不进正文；行距不等（段间距）但一路加一的也认得出。"""
    lines = [f"{a} {b}" for a, b in zip(LEFT + RIGHT, RIGHT + LEFT)][:15]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=595, height=842)
        y = 90.0
        for idx, line in enumerate(lines):
            y += 22 if idx % 4 == 0 else 13
            page.insert_text((37, y), str(541 + idx), fontsize=10)
            page.insert_text((72, y), line, fontsize=10)

    md = _clean(tmp_path, draw)
    assert not any(str(541 + idx) in md for idx in range(len(lines)))
    assert f"{lines[1]} {lines[2]}" in md


def test_numbered_rows_inside_the_text_block_keep_their_numbers(tmp_path: Path) -> None:
    """版心里的序号 / 年份列是内容，不当行号；同字号同基线的说话人标签也留在原行。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=595, height=842)
        for idx in range(12):
            page.insert_text((72, 100 + idx * 14), str(1901 + idx), fontsize=10)
            page.insert_text((130, 100 + idx * 14), f"The council met {idx} times this year",
                             fontsize=10)
        for idx, line in enumerate(LEFT):
            page.insert_text((72, 400 + idx * 14), "ANNA:" if idx % 2 else "OTTO:", fontsize=10)
            page.insert_text((130, 400 + idx * 14), line, fontsize=10)

    md = _clean(tmp_path, draw)
    assert "1905 The council met 4 times this year" in md
    assert f"ANNA: {LEFT[1]}" in md


def test_slides_keep_their_order(tmp_path: Path) -> None:
    """横向页（幻灯片）上几行长的并排文本框仍按原来的规则逐行读，不当成分栏。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=794, height=446)
        page.insert_text((250, 40), "The Network Stack", fontsize=28)
        for idx, (name, text) in enumerate((
            ("Application", "Web (HTTP), Email (SMTP), File Transfer (FTP)"),
            ("Transport", "Transmission Control Protocol, User Datagram"),
            ("Network", "Internet Protocol, routing between networks"),
            ("Data Link", "Ethernet, wireless, frames on a single link"),
            ("Physical", "Copper, fibre, radio: the signal on the wire"),
        )):
            page.insert_text((60, 120 + idx * 50), name, fontsize=20)
            page.insert_text((300, 120 + idx * 50), text, fontsize=14)

    md = _clean(tmp_path, draw)
    assert md.index("Application") < md.index("Web (HTTP)") < md.index("Transport")


def test_word_space_after_a_font_change_is_kept(tmp_path: Path) -> None:
    """斜体词后面的空格只有 0.13 字宽时也要留着：「not want」不能变成「notwant」。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=500, height=700)
        page.insert_text((72, 100), "a road down which they did", fontsize=11)
        x = 72 + fitz.get_text_length("a road down which they did ", fontsize=11)
        page.insert_text((x, 100), "not", fontsize=11, fontname="heit")
        x += fitz.get_text_length("not", fontsize=11, fontname="heit") + 1.45
        page.insert_text((x, 100), "want to go", fontsize=11)

    assert "did not want to go" in _clean(tmp_path, draw)


def test_space_that_takes_no_room_inside_a_word_is_dropped(tmp_path: Path) -> None:
    """可断词处不占宽度的空格（下一个字母从空格的起笔处画起）不算空格；很窄的真空格仍保留。"""
    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=500, height=700)
        x = 72 + fitz.get_text_length("would change the coun", fontsize=11)
        page.insert_text((72, 100), "would change the coun ", fontsize=11)
        page.insert_text((x, 100), "try and the region", fontsize=11)
        x = 72 + fitz.get_text_length("maps of the north", fontsize=11)
        page.insert_text((72, 130), "maps of the north ", fontsize=11)
        page.insert_text((x + 0.4, 130), "coast were rare", fontsize=11)

    md = _clean(tmp_path, draw)
    assert "would change the country and the region" in md
    assert "maps of the north coast were rare" in md


def test_borderless_table_rows_are_not_read_as_columns(tmp_path: Path) -> None:
    """没有框线的两列表（下面的表注横跨两列）：每行一条，不能先读完左列再读右列。"""
    rows = [("Action delay in time steps", "0, 3, 6, 9, 12, 15, 18, 20"),
            ("Observation delay in steps", "0, 3, 6, 9, 12, 15, 18, 20"),
            ("Rewards delay in the steps", "10, 20, 40, 50, 75, 100, 120"),
            ("Gaussian noise on actions", "0.0, 0.1, 0.3, 1.0, 1.3, 2.0"),
            ("Gaussian noise on the state", "0.0, 0.1, 0.3, 1.0, 1.3, 2.3"),
            ("Repeated actions per step", "1, 2, 3, 5, 7, 10, 13, 16, 20"),
            ("Stuck sensor probability", "0.0, 0.01, 0.05, 0.1, 0.3, 0.5")]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=440, height=666)
        page.insert_text((51, 90), "Table 11 Hyperparameter sweeps", fontsize=9)
        for idx, (name, values) in enumerate(rows):
            page.insert_text((51, 110 + idx * 12), name, fontsize=9)
            page.insert_text((220, 110 + idx * 12), values, fontsize=9)
        page.insert_text((51, 240), "Every sweep was run with five random seeds here.", fontsize=9)

    md = _clean(tmp_path, draw)
    for name, values in rows:
        assert f"{name} {values}" in md


def test_abbreviation_list_beside_a_full_column_of_text(tmp_path: Path) -> None:
    """左栏上部是缩略语表、右栏是写满的正文：右栏从头到尾连贯，不被缩略语逐行打断。"""
    units = [("Gt", "Gigatonne"), ("GW", "Gigawatt"), ("PWh", "Petawatt hour"),
             ("kg", "Kilogram"), ("ppm", "Parts per million"), ("Pg", "Petagram")]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=595, height=780)
        for idx, (short, long) in enumerate(units):
            page.insert_text((51, 90 + idx * 13), short, fontsize=10)
            page.insert_text((102, 90 + idx * 13), long, fontsize=10)
        _column(page, 51, 190, LEFT, 240)
        _column(page, 306, 90, RIGHT + [f"{line} again" for line in RIGHT], 240)

    md = _clean(tmp_path, draw)
    assert _flat(LEFT) in md
    assert f"{_flat(RIGHT)} {RIGHT[0]} again" in md


def test_two_small_tables_side_by_side_are_read_one_after_the_other(tmp_path: Path) -> None:
    """左右两栏各有一张没有框线的小表：各读各的，不能把两张表的行接在一起。"""
    left = [("Bacteria", "0.716", "0.110"), ("Fungi", "0.696", "0.111"),
            ("Plants", "0.592", "0.123"), ("Mixed", "0.723", "0.109"), ("Total", "0.911", "0.068")]
    right = [("Richness", "54.72"), ("Uniqueness", "1.15"), ("Complexity", "2.40"),
             ("Treatment", "3.53"), ("Turnover", "2.10")]

    def draw(doc: fitz.Document) -> None:
        page = doc.new_page(width=595, height=780)
        page.insert_text((48, 80), "Table 1 Effects of soil networks", fontsize=9)
        page.insert_text((308, 80), "Table 2 Explained variation", fontsize=9)
        for idx, (name, first, second) in enumerate(left):
            for x, text in ((48, name), (120, first), (206, second)):
                page.insert_text((x, 100 + idx * 11), text, fontsize=8)
        for idx, (name, value) in enumerate(right):
            for x, text in ((308, name), (420, value)):
                page.insert_text((x, 100 + idx * 11), text, fontsize=8)
        _column(page, 48, 190, LEFT, 242)
        _column(page, 308, 190, RIGHT, 242)

    md = _clean(tmp_path, draw)
    assert "Bacteria 0.716 0.110" in md and "Richness 54.72" in md
    assert "0.110 Richness" not in md
    assert _flat(LEFT) in md and _flat(RIGHT) in md
