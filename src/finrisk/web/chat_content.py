"""Safe presentation of conversation answers; no financial interpretation."""
from __future__ import annotations

from html import escape
import re


_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$")
_ITEM = re.compile(r"^([-+*]|[0-9]+\.)\s+(.+)$")
_DIVIDER = re.compile(r"^:?-{3,}:?$")


def _cells(line):
    if "|" not in line:
        return []
    return [cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]


def answer_blocks(text):
    lines = text.splitlines()
    blocks, paragraph = [], []

    def flush():
        if paragraph:
            blocks.append({"kind": "paragraph", "text": "\n".join(paragraph)})
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip():
            flush()
        elif heading := _HEADING.fullmatch(line):
            flush()
            blocks.append({"kind": "heading", "text": heading[1]})
        elif (index < len(lines) and (header := _cells(line)) and len(header) > 1
              and len(divider := _cells(lines[index])) == len(header)
              and all(_DIVIDER.fullmatch(cell) for cell in divider)):
            flush()
            index += 1
            rows = []
            while index < len(lines) and len(row := _cells(lines[index])) == len(header):
                rows.append(row)
                index += 1
            blocks.append({"kind": "table", "header": header, "rows": rows})
        elif item := _ITEM.fullmatch(line):
            flush()
            ordered = item[1].endswith(".")
            start = item[1][:-1] if ordered else None
            previous = blocks[-1] if blocks else {}
            if previous.get("kind") != "list" or previous["ordered"] != ordered:
                previous = {"kind": "list", "ordered": ordered, "items": []}
                blocks.append(previous)
            previous["items"].append({"text": item[2], "number": start})
        else:
            paragraph.append(line)
    flush()
    for block in blocks:
        if block["kind"] in ("paragraph", "heading"):
            block["text"] = _inline(block["text"])
        elif block["kind"] == "list":
            for item in block["items"]:
                item["text"] = _inline(item["text"])
        else:
            block["header"] = [_inline(cell) for cell in block["header"]]
            block["rows"] = [[_inline(cell) for cell in row] for row in block["rows"]]
    return blocks


def _inline(text):
    return [{"text": part, "strong": bool(index % 2)}
            for index, part in enumerate(_BOLD.split(text)) if part]


def render_html(blocks):
    def inline(parts):
        return "".join(f"<strong>{escape(part['text'])}</strong>" if part["strong"]
                       else escape(part["text"]) for part in parts)

    def table_row(cells, tag):
        return "<tr>" + "".join(f"<{tag}>{inline(cell)}</{tag}>" for cell in cells) + "</tr>"

    fragments = []
    for block in blocks:
        kind = block["kind"]
        if kind == "heading":
            fragments.append(f"<h2>{inline(block['text'])}</h2>")
        elif kind == "paragraph":
            fragments.append(f"<p>{inline(block['text'])}</p>")
        elif kind == "list":
            tag = "ol" if block["ordered"] else "ul"
            items = []
            for item in block["items"]:
                value = f' value="{escape(item["number"])}"' if block["ordered"] else ""
                items.append(f"<li{value}>{inline(item['text'])}</li>")
            fragments.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
        elif kind == "table":
            fragments.append('<div class="table-scroll"><table><thead>' + table_row(block["header"], "th")
                             + "</thead><tbody>" + "".join(table_row(row, "td") for row in block["rows"])
                             + "</tbody></table></div>")
    return "".join(fragments)
