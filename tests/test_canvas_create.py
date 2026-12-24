import asyncio
import json

from knowledge_base_manager import Tools
from tests.conftest import USER


def test_create_canvas_from_mermaid(fake_owui):
    result = asyncio.run(Tools().create_canvas_from_mermaid(title="Flow", source="flowchart TD\n A --> B", __request__=object(), __user__=USER))
    data = json.loads(result)
    assert data["status"] == "success" and data["id"] == "new-1"
    assert fake_owui["__calls__"]["write"][0][1] == [{"action": "mermaid", "source": "flowchart TD\n A --> B"}]
    assert len(fake_owui["__calls__"]["place"]) == 1


def test_create_canvas_without_request_skips_place_files(fake_owui):
    asyncio.run(Tools().create_canvas(title="T", operations=[{"action": "clear"}], __user__=USER))
    assert fake_owui["__calls__"]["place"] == [] and len(fake_owui["__calls__"]["write"]) == 1


def test_create_canvas_deletes_shell_on_bad_operations(fake_owui):
    fake_owui["__state__"]["fail_write"] = True
    result = asyncio.run(Tools().create_canvas(title="T", operations=[{"action": "mermaid", "source": "nope"}], __user__=USER))
    assert result.startswith("Error: invalid canvas operation")
    assert fake_owui["__calls__"]["delete"] == ["new-1"]


def test_create_canvas_empty_title(fake_owui):
    assert asyncio.run(Tools().create_canvas(title=" ", __user__=USER)).startswith("Error")


def test_create_canvas_missing_user(fake_owui):
    assert asyncio.run(Tools().create_canvas(title="T")).startswith("Error: user context")


def test_create_canvas_from_mermaid_empty_source(fake_owui):
    assert asyncio.run(Tools().create_canvas_from_mermaid(title="T", source="  ", __user__=USER)).startswith("Error")


def test_add_mermaid_delegates_to_update(fake_owui):
    data = json.loads(asyncio.run(Tools().add_mermaid_to_canvas(canvas_id="canvas-1", source="sequenceDiagram\n A->>B: hi", __user__=USER)))
    assert data["status"] == "success"
    assert fake_owui["__calls__"]["write"][0][1] == [{"action": "mermaid", "source": "sequenceDiagram\n A->>B: hi"}]
