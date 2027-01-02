"""web 1.23.0：常用頁桌機／手機排版。只讀 CSS 與模板，不需網路。"""
from pathlib import Path

from display_intel import web

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "src" / "display_intel" / "web_static" / "app.css").read_text(encoding="utf-8")
TPL = ROOT / "src" / "display_intel" / "templates" / "web"


def test_web_version_1230():
    assert web.WEB_VERSION == "1.23.0"


def test_layout_desktop_and_mobile_css():
    assert "1.23.0" in CSS
    desk = CSS.split("@media (min-width:1024px){")[-1].split("@media (max-width:640px){")[0]
    assert "max-width:1400px" in CSS
    assert ".list.sigs{display:grid;grid-template-columns:1fr 1fr" in CSS
    assert ".list.inno{display:grid;grid-template-columns:1fr 1fr" in CSS
    assert "#previewform.filters{display:grid" in CSS
    assert "#batchform.filters{display:grid" in CSS
    assert ".settings{display:grid;grid-template-columns:1fr 1fr" in CSS
    mob = CSS.split("/* 1.23.0：")[1]
    assert "overflow-x:hidden" in mob
    assert "overflow-wrap:anywhere" in CSS
    assert "min-height:44px" in mob
    assert "scroll-padding-bottom" in mob
    assert "#ftable td:last-child button{white-space:nowrap" in CSS


def test_settings_keeps_section_ids():
    html = (TPL / "settings.html").read_text(encoding="utf-8")
    for i in ("display", "nav", "mute", "myprefs", "account"):
        assert f'id="{i}"' in html
    assert 'class="settings"' in html
    status = (TPL / "status.html").read_text(encoding="utf-8")
    assert 'class="status-wrap"' in status
