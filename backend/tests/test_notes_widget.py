from __future__ import annotations

from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
# The page is plain http, so it loads Ship's widget from the service's http address. Loaded from the
# service, it follows every change to the widget; the app keeps no copy of its own.
TAG = '<script src="http://100.127.215.65:8096/notes.js" data-app="Finance" data-above="#tab-bar"></script>'


def test_index_embeds_notes_widget_before_body_end():
    html = (FRONTEND / "index.html").read_text()
    assert TAG in html
    assert html.index(TAG) < html.index("</body>")


def test_app_serves_no_copy_of_the_widget():
    assert not (FRONTEND / "public" / "notes.js").exists()


def test_app_serves_no_copy_of_the_page_capture_library():
    # The widget fetches html2canvas-pro from the notes service itself.
    assert not (FRONTEND / "public" / "html2canvas-pro.min.js").exists()
    assert "html2canvas" not in (FRONTEND / "index.html").read_text()


def test_index_loads_the_widget_once_and_from_the_service():
    html = (FRONTEND / "index.html").read_text()
    assert html.count("notes.js") == 1
    assert 'src="/notes.js"' not in html
    assert "data-endpoint" not in html


BUBBLE_TAG = '<script src="http://monitor.home/widget.js" data-above="#tab-bar" defer></script>'


def test_index_embeds_the_llm_monitor_bubble_before_body_end():
    html = (FRONTEND / "index.html").read_text()
    assert html.count(BUBBLE_TAG) == 1
    assert html.index(BUBBLE_TAG) < html.index("</body>")
