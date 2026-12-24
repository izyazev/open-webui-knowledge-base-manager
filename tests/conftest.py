import sys
import types
from types import SimpleNamespace

import pytest


class CanvasOperationError(Exception):
    pass


class FakeUser:
    def __init__(self, id="user-1", role="user"):
        self.id, self.role, self.email = id, role, "u@example.com"


class FakeCanvas:
    def __init__(self, id="canvas-1", title="Diagram", folder_id=None, user_id="user-1"):
        self.id, self.title, self.folder_id, self.user_id = id, title, folder_id, user_id
        self.updated_at = 123
        self.meta = {}


class FakeCanvasForm:
    def __init__(self, title, folder_id=None, **kwargs):
        self.title, self.folder_id = title, folder_id


@pytest.fixture
def fake_owui(monkeypatch):
    calls = {"insert": [], "write": [], "place": [], "delete": [], "update_title": [], "folder": []}
    canvases = {"canvas-1": FakeCanvas()}
    state = {"fail_write": False}

    class Users:
        @staticmethod
        async def get_user_by_id(user_id):
            return FakeUser(id=user_id) if user_id == "user-1" else None

    class Groups:
        @staticmethod
        async def get_groups_by_member_id(user_id, include_inherited=False):
            return [SimpleNamespace(id="group-1")]

    class Canvases:
        @staticmethod
        async def insert_new_canvas(user_id, form):
            canvas = FakeCanvas(id=f"new-{len(calls['insert']) + 1}", title=form.title, folder_id=form.folder_id, user_id=user_id)
            calls["insert"].append((user_id, form.title, form.folder_id))
            return canvas

        @staticmethod
        async def get_canvas_by_id(canvas_id):
            return canvases.get(canvas_id)

        @staticmethod
        async def update_canvas_by_id(canvas_id, title=None, **kwargs):
            calls["update_title"].append((canvas_id, title))
            canvases[canvas_id].title = title
            return canvases[canvas_id]

        @staticmethod
        async def update_canvas_folder_id_by_id(canvas_id, folder_id):
            calls["folder"].append((canvas_id, folder_id))
            canvases[canvas_id].folder_id = folder_id
            return canvases[canvas_id]

        @staticmethod
        async def delete_canvas_by_id(canvas_id):
            calls["delete"].append(canvas_id)
            canvases.pop(canvas_id, None)
            return True

        @staticmethod
        async def search_canvases(user_id, filter, limit=60, **kwargs):
            assert filter["permission"] == "read" and filter["group_ids"] == ["group-1"]
            return SimpleNamespace(items=list(canvases.values())[:limit])

    async def has_canvas_access(user_id, canvas, permission="read"):
        return canvas.user_id == user_id

    async def place_files(operations, canvas_id, request, user, metadata):
        calls["place"].append((canvas_id, operations))
        return operations

    async def write_canvas(canvas_id, operations, user_id):
        calls["write"].append((canvas_id, operations, user_id))
        if state["fail_write"]:
            raise CanvasOperationError("bad mermaid")
        return FakeCanvas(id=canvas_id), operations

    async def view_canvas(canvas, user, view_key=None):
        return {"elements": {}, "view_key": view_key}

    async def read_canvas_data(canvas):
        return {"nodes": {"n1": {"id": "n1", "type": "text"}}, "edges": {}}

    def module(name, **attrs):
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        return mod

    tree = {
        "open_webui": module("open_webui"),
        "open_webui.models": module("open_webui.models"),
        "open_webui.models.canvases": module("open_webui.models.canvases", Canvases=Canvases, CanvasForm=FakeCanvasForm),
        "open_webui.models.groups": module("open_webui.models.groups", Groups=Groups),
        "open_webui.models.users": module("open_webui.models.users", Users=Users),
        "open_webui.utils": module("open_webui.utils"),
        "open_webui.utils.access_control": module("open_webui.utils.access_control"),
        "open_webui.utils.access_control.canvases": module("open_webui.utils.access_control.canvases", has_canvas_access=has_canvas_access),
        "open_webui.utils.canvases": module("open_webui.utils.canvases", CanvasOperationError=CanvasOperationError, place_files=place_files, read_canvas_data=read_canvas_data, view_canvas=view_canvas, write_canvas=write_canvas),
    }
    for name, mod in tree.items():
        monkeypatch.setitem(sys.modules, name, mod)
    tree["__state__"] = state
    tree["__calls__"] = calls
    return tree


USER = {"id": "user-1"}
