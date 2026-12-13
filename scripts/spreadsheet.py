"""
spreadsheet.py
==============
Tables as an Excel workbook (.xlsx) with nothing to install: one sheet per table, its header bold and frozen,
filters on every column, columns sized to fit, numbers as numbers and dates as dates. Excel, Google Sheets (File > Import, or open it
from Drive), LibreOffice and Numbers all open it. Text is stored as text, never as a formula, so a gamertag like
"=HYPERLINK(...)" can't run anything when a teammate opens the file.

    workbook({"Players": rows, "Matches": other_rows}) -> bytes   # rows: dicts that share their keys

Also used by the browser edition, so it's standard library only.
"""

from __future__ import annotations

import io
import math
import numbers
import re
import zipfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_TEXT = 32767  # Excel's limit for one cell
_NOT_IN_NAMES = re.compile(r"[\[\]:*?/\\]")
# characters XML 1.0 can't hold at all (control characters but tab and the line breaks, lone surrogates, FFFE/FFFF)
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")
_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_REL_NS = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_EPOCH = datetime(1899, 12, 30)  # a spreadsheet's day 0: dates are days since then

_STYLES = (f'{_HEAD}<styleSheet {_NS}>'
           '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
           '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
           '<fills count="2"><fill><patternFill patternType="none"/></fill>'
           '<fill><patternFill patternType="gray125"/></fill></fills>'
           '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
           '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
           '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
           '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
           '<xf numFmtId="22" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'  # date and time
           '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>'  # date
           '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
           '</styleSheet>')


def _text(value: str) -> str:
    """Text as XML can hold it, within a cell's limit."""
    value = _NOT_XML.sub("", value)[:MAX_TEXT]
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def column(index: int) -> str:
    """0 -> "A", 25 -> "Z", 26 -> "AA"."""
    name = ""
    index += 1
    while index:
        index, left = divmod(index - 1, 26)
        name = chr(65 + left) + name
    return name


def sheet_names(names: Sequence[str]) -> list[str]:
    """Names Excel takes: at most 31 characters, none of []:*?/\\, not blank, not "History" (Excel keeps that one),
    and each different from the others whatever their case."""
    taken: set[str] = set()
    out = []
    for name in names:
        base = _NOT_IN_NAMES.sub(" ", str(name)).strip().strip("'")[:31] or "Sheet"
        if base.casefold() == "history":
            base = "Match history"
        candidate, n = base, 2
        while candidate.casefold() in taken:
            suffix = f" ({n})"
            candidate, n = base[:31 - len(suffix)] + suffix, n + 1
        taken.add(candidate.casefold())
        out.append(candidate)
    return out


def _cell(ref: str, value: Any, style: str = "") -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return f'<c r="{ref}"{style} t="b"><v>{int(value)}</v></c>'
    if isinstance(value, datetime):  # local time, as played: a time zone would only move it
        days = (value.replace(tzinfo=None) - _EPOCH).total_seconds() / 86400
        return f'<c r="{ref}" s="2"><v>{days!r}</v></c>'
    if isinstance(value, date):
        return f'<c r="{ref}" s="3"><v>{(value - _EPOCH.date()).days}</v></c>'
    if isinstance(value, numbers.Integral):  # numpy's too
        return f'<c r="{ref}"{style}><v>{int(value)}</v></c>'
    if isinstance(value, numbers.Real):
        return f'<c r="{ref}"{style}><v>{float(value)!r}</v></c>' if math.isfinite(value) else ""  # NaN: empty
    return f'<c r="{ref}"{style} t="inlineStr"><is><t xml:space="preserve">{_text(str(value))}</t></is></c>'


def _width(values: list[Any]) -> int:
    """A column wide enough for its longest value (within reason), in characters."""
    longest = max((16 if isinstance(v, datetime) else len(str(v)) for v in values if v is not None), default=0)
    return min(max(longest + 2, 8), 50)


def _sheet(rows: Sequence[Mapping[str, Any]]) -> str:
    fields = list(dict.fromkeys(k for r in rows for k in r))  # every column, in the order they first appear
    if not fields:
        return f'{_HEAD}<worksheet {_NS}><sheetData/></worksheet>'
    last = f"{column(len(fields) - 1)}{len(rows) + 1}"
    cols = "".join(f'<col min="{i}" max="{i}" width="{_width([f] + [r.get(f) for r in rows])}" customWidth="1"/>'
                   for i, f in enumerate(fields, 1))
    letters = [column(i) for i in range(len(fields))]
    lines = ['<row r="1">' + "".join(_cell(f"{c}1", f, ' s="1"') for c, f in zip(letters, fields)) + "</row>"]
    lines += [f'<row r="{n}">' + "".join(_cell(f"{c}{n}", r.get(f)) for c, f in zip(letters, fields)) + "</row>"
              for n, r in enumerate(rows, 2)]
    return (f'{_HEAD}<worksheet {_NS}><dimension ref="A1:{last}"/>'
            '<sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            f'<cols>{cols}</cols><sheetData>{"".join(lines)}</sheetData>'
            f'<autoFilter ref="A1:{last}"/></worksheet>')


def workbook(sheets: Mapping[str, Sequence[Mapping[str, Any]]]) -> bytes:
    """The tables as one .xlsx file, a sheet each, in order: {sheet name: rows}. Rows are dicts; a sheet's columns
    are their keys, in the order they first appear. A workbook needs a sheet, so none gives one blank one."""
    sheets = dict(sheets) or {"Sheet": []}
    names = sheet_names(list(sheets))
    count = len(names)
    types = "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/'
                    f'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, count + 1))
    parts = {
        "[Content_Types].xml": (
            f'{_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f'{types}</Types>'),
        "_rels/.rels": (
            f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/></Relationships>'),
        "xl/workbook.xml": (
            f'{_HEAD}<workbook {_NS} {_REL_NS}><sheets>'
            + "".join(f'<sheet name="{_text(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(names, 1))
            + '</sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                      f'relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, count + 1))
            + f'<Relationship Id="rId{count + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
              'relationships/styles" Target="styles.xml"/></Relationships>'),
        "xl/styles.xml": _STYLES,
        **{f"xl/worksheets/sheet{i}.xml": _sheet(rows) for i, rows in enumerate(sheets.values(), 1)},
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as book:
        for name, xml in parts.items():
            book.writestr(name, xml)
    return out.getvalue()
