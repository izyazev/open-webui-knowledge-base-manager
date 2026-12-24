import asyncio
import json
import sys

from knowledge_base_manager import Tools
from tests.conftest import USER


def test_search_canvases_shape(fake_owui):
    data = json.loads(asyncio.run(Tools().search_canvases(query="Diagram", count=5, __user__=USER)))
    assert data[0]["id"] == "canvas-1" and data[0]["url"] == "/canvases/canvas-1"


def test_get_canvas_uses_view_key(fake_owui):
    data = json.loads(asyncio.run(Tools().get_canvas(canvas_id="canvas-1", __user__=USER, __metadata__={"chat_id": "chat-9"})))
    assert data["view_key"] == "chat-9"


def test_update_canvas_title_only(fake_owui):
    data = json.loads(asyncio.run(Tools().update_canvas(canvas_id="canvas-1", title="Renamed", __user__=USER)))
    assert data["title"] == "Renamed" and fake_owui["__calls__"]["update_title"] == [("canvas-1", "Renamed")]


def test_update_canvas_requires_something(fake_owui):
    assert asyncio.run(Tools().update_canvas(canvas_id="canvas-1", __user__=USER)).startswith("Error")


def test_update_canvas_unknown(fake_owui):
    assert "not found" in asyncio.run(Tools().update_canvas(canvas_id="nope", title="X", __user__=USER))


def test_update_canvas_folder_to_root(fake_owui):
    data = json.loads(asyncio.run(Tools().update_canvas_folder(canvas_id="canvas-1", folder_id="", __user__=USER)))
    assert data["folder_id"] is None and fake_owui["__calls__"]["folder"] == [("canvas-1", None)]


def test_delete_canvas_confirm_gate(fake_owui):
    assert asyncio.run(Tools().delete_canvas(canvas_id="canvas-1", confirm=False, __user__=USER)).startswith("Deletion cancelled")
    assert fake_owui["__calls__"]["delete"] == []


def test_delete_canvas_ok(fake_owui):
    data = json.loads(asyncio.run(Tools().delete_canvas(canvas_id="canvas-1", confirm=True, __user__=USER)))
    assert data == {"status": "success", "id": "canvas-1"}


def test_export_canvas_json(fake_owui):
    data = json.loads(asyncio.run(Tools().export_canvas_json(canvas_id="canvas-1", __user__=USER)))
    assert list(data["nodes"]) == ["n1"]


def test_canvas_deps_error_without_open_webui(monkeypatch):
    for name in list(sys.modules):
        if name == "open_webui" or name.startswith("open_webui."):
            monkeypatch.delitem(sys.modules, name, raising=False)
    result = asyncio.run(Tools().search_canvases(__user__=USER))
    assert "sandbox" in result.lower()
