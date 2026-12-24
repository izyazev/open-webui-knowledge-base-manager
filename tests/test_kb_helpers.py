import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from knowledge_base_manager import Tools


class FakeRequest:
    def __init__(self, scheme="http", netloc="127.0.0.1:60069", headers=None):
        self.url = SimpleNamespace(scheme=scheme, netloc=netloc)
        self.headers = headers or {}
        self.cookies = {}


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_resolve_base_url_uses_request_origin():
    assert Tools()._resolve_base_url(FakeRequest()) == "http://127.0.0.1:60069/api/v1"


def test_resolve_base_url_honours_forwarded_proto():
    req = FakeRequest(scheme="http", netloc="openwebui.example.com", headers={"x-forwarded-proto": "https"})
    assert Tools()._resolve_base_url(req) == "https://openwebui.example.com/api/v1"


def test_resolve_base_url_host_header_fallback():
    req = FakeRequest(netloc="")
    req.url.netloc = ""
    req.headers = {"host": "kb.local:9000"}
    assert Tools()._resolve_base_url(req) == "http://kb.local:9000/api/v1"


def test_resolve_base_url_valve_override_strips_api_v1():
    tool = Tools()
    tool.valves.base_url = "https://ow.example.com/api/v1/"
    assert tool._resolve_base_url(FakeRequest()) == "https://ow.example.com/api/v1"


def test_resolve_base_url_defaults_without_request():
    assert Tools()._resolve_base_url(None) == "http://127.0.0.1:8080/api/v1"


def test_path_parts():
    tool = Tools()
    assert tool._path_parts(" Servers/VPN/notes.md ") == (["Servers", "VPN", "notes.md"], None)
    parts, err = tool._path_parts("")
    assert parts is None and err.startswith("Error")
    parts, err = tool._path_parts("../escape")
    assert parts is None and "invalid path" in err


def test_file_item_unwraps_legacy_wrapper():
    assert Tools()._file_item({"file": {"id": "f1", "filename": "a.md"}}) == {"id": "f1", "filename": "a.md"}
    assert Tools()._file_item({"id": "f2"}) == {"id": "f2"}


def test_canvas_deps_error_mentions_sandbox():
    msg = Tools._canvas_deps_error(ImportError("No module named 'open_webui'"))
    assert "sandbox" in msg.lower() and "in-process" in msg


async def _run_move_remove():
    tool = Tools()
    calls = []

    async def fake_open_session(self, request):
        tool._active_base_url = "http://test/api/v1"
        return FakeSession()

    async def fake_request(self, session, method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"status": True}, None

    with mock.patch.object(Tools, "_open_session", new=fake_open_session), mock.patch.object(
        Tools, "_request", new=fake_request
    ):
        moved = await tool.move_knowledge_file("kb1", "file1", "", __request__=FakeRequest())
        moved_dir = await tool.move_knowledge_file("kb1", "file1", "dir9", __request__=FakeRequest())
        removed = await tool.remove_knowledge_file("kb1", "file1", __request__=FakeRequest())
        removed_deleted = await tool.remove_knowledge_file("kb1", "file1", delete_file=True, __request__=FakeRequest())
    return moved, moved_dir, removed, removed_deleted, calls


@pytest.mark.parametrize("fn", ["move_knowledge_file", "remove_knowledge_file"])
def test_move_remove_require_request_context(fn):
    assert "unavailable" in asyncio.run(getattr(Tools(), fn)("kb1", "file1", __request__=None) if fn == "remove_knowledge_file" else getattr(Tools(), fn)("kb1", "file1", "", __request__=None))


def test_auth_forwards_origin_headers():
    class Req:
        headers = {'authorization': 'Bearer x', 'origin': 'http://127.0.0.1:60069', 'sec-fetch-site': 'same-origin'}
        cookies = {'token': 'abc'}

    headers, cookies = Tools()._auth(Req())
    assert headers['Authorization'] == 'Bearer x'
    assert headers['origin'] == 'http://127.0.0.1:60069'
    assert headers['sec-fetch-site'] == 'same-origin'
    assert cookies == {'token': 'abc'}
    assert Tools()._auth(None) == ({}, {})


def test_auth_synthesizes_origin_from_request_url():
    class Url:
        netloc = '127.0.0.1:60069'
        scheme = 'http'

    class NoOriginReq:
        headers = {}
        cookies = {}
        url = Url()

    headers, _ = Tools()._auth(NoOriginReq())
    assert headers['origin'] == 'http://127.0.0.1:60069'
    assert headers['sec-fetch-site'] == 'same-origin'


def test_request_origin_variants():
    tool = Tools()
    # plain string URL, capitalized header keys
    class StringUrlReq:
        headers = {'Host': 'example.test:8080'}
        url = 'https://example.test:8080/api/chat/completions'

    assert tool._request_origin(StringUrlReq()) == 'https://example.test:8080'
    assert tool._resolve_base_url(StringUrlReq()) == 'https://example.test:8080/api/v1'

    # host header only
    class HostOnlyReq:
        headers = {'Host': '127.0.0.1:60069'}

    assert tool._request_origin(HostOnlyReq()) == 'http://127.0.0.1:60069'
    headers, _ = tool._auth(HostOnlyReq())
    assert headers['origin'] == 'http://127.0.0.1:60069'
    assert headers['sec-fetch-site'] == 'same-origin'

    # forwarded origin only as a last resort
    class ForwardedReq:
        headers = {'Origin': 'https://forwarded.example'}

    assert tool._request_origin(ForwardedReq()) == 'https://forwarded.example'

    # Host beats a forwarded Origin from a different origin
    class ProxyReq:
        headers = {'Host': '127.0.0.1:60069', 'Origin': 'https://proxy.example'}

    assert tool._request_origin(ProxyReq()) == 'http://127.0.0.1:60069'
    headers, _ = tool._auth(ProxyReq())
    assert headers['origin'] == 'http://127.0.0.1:60069'
    assert headers['sec-fetch-site'] == 'same-origin'


def test_move_and_remove_payloads():
    moved, moved_dir, removed, removed_deleted, calls = asyncio.run(_run_move_remove())
    assert moved.startswith("Knowledge file moved successfully") and "directory_id=ROOT" in moved
    assert "directory_id=dir9" in moved_dir
    assert "delete_file=false" in removed
    assert "delete_file=true" in removed_deleted
    assert calls[0] == ("POST", "/knowledge/kb1/file/move", {"expected": (200, 201), "json": {"file_id": "file1", "directory_id": None}})
    assert calls[1][2]["json"]["directory_id"] == "dir9"
    assert calls[2][1] == "/knowledge/kb1/file/remove"
    assert calls[2][2]["params"] == {"delete_file": "false"} and calls[2][2]["json"] == {"file_id": "file1"}
    assert calls[3][2]["params"] == {"delete_file": "true"}


@pytest.mark.parametrize("with_forwarded_origin", [True, False])
def test_ground_truth_browser_request_shape(with_forwarded_origin):
    # Mirrors the live echo_request ground truth (2026-12-23, browser chat
    # e24bd642): a Starlette Request to https://pandora.prohaska.dev/
    # /api/chat/completions behind a proxy, token-cookie auth only (no
    # Authorization header). The JWT value is not recorded; a dummy is used.
    class BrowserReq:
        url = SimpleNamespace(scheme='https', netloc='pandora.prohaska.dev')
        cookies = {'token': 'test-token'}

        def __init__(self, forwarded_origin):
            # Fresh dict per instance: a class attribute would leak the
            # Origin set by the parametrized True case into the False case.
            self.headers = {
                'host': 'pandora.prohaska.dev',
                'x-forwarded-proto': 'https',
                'x-forwarded-host': 'pandora.prohaska.dev',
                'x-forwarded-port': '443',
                'sec-fetch-site': 'same-origin',
                'sec-fetch-mode': 'cors',
                'referer': 'https://pandora.prohaska.dev/',
            }
            if forwarded_origin:
                self.headers['origin'] = 'https://pandora.prohaska.dev'

    req = BrowserReq(with_forwarded_origin)
    tool = Tools()
    assert tool._request_origin(req) == 'https://pandora.prohaska.dev'
    assert tool._resolve_base_url(req) == 'https://pandora.prohaska.dev/api/v1'
    headers, cookies = tool._auth(req)
    assert headers['origin'] == 'https://pandora.prohaska.dev'
    assert headers['sec-fetch-site'] == 'same-origin'
    assert 'Authorization' not in headers
    assert cookies == {'token': 'test-token'}
