"""DI-100（12-29 交互攻擊、裁判確認）：週報信和 Excel 的「出處」連結只收 http、https。全部用虛構網址。"""
import pytest

from display_intel import collect
from display_intel.xlsx_safe import safe_href

BAD = ["file://evil.example/share/x.html", "\\\\evil.example\\share\\x", "javascript:alert(1)", "data:text/html,x", ""]


@pytest.mark.parametrize("u", BAD)
def test_canonical_url_drops_non_http(u):
    assert collect.canonical_url(u) == ""
    assert safe_href(u) == ""


def test_canonical_url_keeps_http_and_strips_tracking():
    assert collect.canonical_url("https://Example.com/a/?utm_source=x&id=1") == "https://example.com/a?id=1"
    assert safe_href("https://example.com/a") == "https://example.com/a"


def test_report_template_and_excel_links_filtered(tmp_path):
    from openpyxl import Workbook, load_workbook
    from display_intel import xlsx_views
    wb = Workbook()
    ws = wb.active
    xlsx_views._link(ws.cell(row=1, column=1), "\\\\evil.example\\share\\x", "出處")
    xlsx_views._link(ws.cell(row=2, column=1), "https://example.com/x", "出處")
    wb.save(tmp_path / "x.xlsx")
    ws2 = load_workbook(tmp_path / "x.xlsx").active
    assert ws2.cell(row=1, column=1).hyperlink is None
    assert ws2.cell(row=2, column=1).hyperlink.target == "https://example.com/x"
    from pathlib import Path
    t = (Path(collect.__file__).parent / "templates" / "report.html.j2").read_text(encoding="utf-8")
    import re
    raw = [m for m in re.findall(r'href="\{\{ ([^}]+) \}\}"', t) if "|href" not in m and m.strip() != "web_url"]
    assert raw == []
