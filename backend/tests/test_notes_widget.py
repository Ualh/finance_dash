from __future__ import annotations

from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
TAG = '<script src="/notes.js" data-app="Finance" data-endpoint="http://100.127.215.65:8096"></script>'


def test_index_embeds_notes_widget_before_body_end():
    html = (FRONTEND / "index.html").read_text()
    assert TAG in html
    assert html.index(TAG) < html.index("</body>")


def test_notes_widget_is_served_from_app_static_files():
    assert (FRONTEND / "public" / "notes.js").is_file()


def test_page_capture_library_comes_from_the_notes_service():
    # « Joindre une capture de la page » draws the page with html2canvas-pro. The app does not
    # serve it, so the widget copy must fetch it from the service named by data-endpoint.
    widget = (FRONTEND / "public" / "notes.js").read_text()
    assert 'new URL("/html2canvas-pro.min.js", me.getAttribute("data-endpoint") || me.src)' in widget
    assert not (FRONTEND / "public" / "html2canvas-pro.min.js").exists()


def test_widget_copy_offers_page_capture_voice_and_stack():
    widget = (FRONTEND / "public" / "notes.js").read_text()
    for call in ('"/note"', '"/voice"', '"/upload"', '"/attach"'):
        assert f'new URL({call}, me.getAttribute("data-endpoint") || me.src)' in widget
    assert "Attach a capture of the page" in widget


BUBBLE_TAG = '<script src="http://monitor.home/widget.js" defer></script>'


def test_index_embeds_the_llm_monitor_bubble_before_body_end():
    html = (FRONTEND / "index.html").read_text()
    assert html.count(BUBBLE_TAG) == 1
    assert html.index(BUBBLE_TAG) < html.index("</body>")
