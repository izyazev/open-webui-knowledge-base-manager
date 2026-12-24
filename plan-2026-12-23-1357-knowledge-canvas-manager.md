# Plan — Knowledge Base + Canvas Manager, Open WebUI 0.14.3

Created: 2026-12-23 13:57. Last updated: 2026-12-23 18:42 (Tether UI full test also passed 37/37; see step 8).

## Goal

Make the model able to create/manage knowledge-base files AND native Open WebUI canvases (diagrams), reusing the existing upstream manager and re-verifying it against the local open-webui v0.14.3 checkout.

## Current state (18:23)

### Done
- [x] Audited KB/files endpoints against 0.14.3 routers: all existing endpoints compatible. Added `move_knowledge_file`, `remove_knowledge_file` (explicit `delete_file`).
- [x] Canvas integration via in-process `write_canvas` (same path as builtin `manage_canvas`): 9 functions, Mermaid flowchart/sequence → editable canvas.
- [x] `base_url` derived from the chat request; `Valves.base_url` override (currently unset/empty); `operations: Optional[list[dict]]` spec fix.
- [x] Unit tests: **33 passed** (`uv run pytest`, re-run 16:07; 31 pre-existing + 2 ground-truth parametrized cases). `pyproject.toml`, `uv.lock`, `conftest.py`, `tests/` in the working tree.
- [x] README rewritten for v2.0.0; `ASSESSMENT-0.14.3.md` written.
- [x] Installed in workspace as `knowledge_canvas_manager`: active, 35 specs, stored content **byte-identical** to local `knowledge_base_manager.py` (verified by `cmp`, 15:50). `knowledge_writer` left untouched.
- [x] **Recreated 16:15** at the user's request after the tool was not visible in the UI: the record was healthy before (`GET /api/v1/tools/` and `/list` both listed it, active, valves `{}`), so the old record was deleted (`DELETE /api/v1/tools/id/knowledge_canvas_manager/delete` -> 200, then GET -> 404) and re-created from the local file (`POST /api/v1/tools/create`). New `version_id` `d3a33c42-68b2-4fbe-aa18-73fd9588324c`; verified after: active, 35 specs, content byte-identical (81,576 bytes), `*`/read access grant restored, valves `{}`, present in `/list`. Only the in-Open-WebUI version history was lost; the local repo remains the source of truth.
- [x] **Tool recreated in the UI as `knowledge_base_canvas_manager`** (user, 16:35; the old `knowledge_canvas_manager` name was not visible in the UI). Verified via API: active, 35 specs, name field set to the id itself, description taken from the module docstring. Stored content is **not** byte-identical to the local file (82,514 vs 81,576 bytes): the UI create moved the module docstring into `meta.description` and whitespace-reformatted the code; no functional difference seen. It has **no access grants** (owner-only), unlike the old copy.
- [x] **Old `knowledge_canvas_manager` deleted** (user approved, 16:37): `POST /api/v1/tools/id/knowledge_base_canvas_manager/access/update` granted `*`/read (200), then `DELETE /api/v1/tools/id/knowledge_canvas_manager/delete` (200, subsequent GET -> 404). Verified: `knowledge_base_canvas_manager` active, 35 specs, grants `[('user', '*', 'read')]`.
- [ ] **Still not visible in the UI after recreation (user, 16:2x).** Both UI data endpoints include it for the API token: `GET /api/v1/tools/list` (used by Workspace > Tools) and `GET /api/v1/tools/` (used by the chat + picker), both active. Suspected browser-side causes: persisted `localStorage.workspaceViewOption = 'shared'` (hides own tools in Workspace > Tools), stale page state (init runs on mount only), or a different UI surface (model editor shows only attached tools). Do not recreate again until the user reports which surface they checked and the filter value; if Workspace > Tools with filter All is still empty after a hard refresh, ask which other tools ARE visible to discriminate local vs server filtering.
- [x] **Canvas LIVE TEST PASSED** (from a chat with the tool attached):
  - `create_canvas_from_mermaid` (flowchart) → success, 5 nodes created
  - `get_canvas` → 5 nodes, 4 edges, laid out correctly
  - `export_canvas_json` → raw nodes/edges maps
  - `search_canvases` → found by title
  - `update_canvas` rename → success
  - `add_mermaid_to_canvas` (sequenceDiagram) → success
  - `delete_canvas` confirm=true → success (canvas `22a2b535-73fd-40ed-8dc1-76bc72eb04cd` cleaned up)
- [x] KB **GET** live test passed: `list_knowledge_bases` returned Homelab / Vehicles / Prohaska Pets.

### Diagnosis work done in this session (15:29–15:50) — no code change made
- [x] Re-checked tool availability in this chat after the user enabled the tool in the UI: `search_tools` still does not surface `knowledge_canvas_manager.*` or `debug_request_context.echo_request`, and a direct `call_tool` for `knowledge_canvas_manager.list_knowledge_bases` fails ("not available"). Conclusion: this chat's deferred-tool snapshot is frozen; the UI toggle does not refresh it mid-chat.
- [x] Local aiohttp reproduction (`/tmp/repro_origin.py`) against a server implementing the exact 0.14.3 `same_origin` / session-cookie check: with a dict-shaped fake request (Host + Authorization + `token` cookie, no Origin), `_request_origin`/`_auth` produced correct `origin` + `sec-fetch-site: same-origin`, and both POST and GET passed.
- [x] **Decisive test: real Starlette `Request`.** Built ASGI scopes with browser-like headers and ran `_request_origin`, `_auth`, `_resolve_base_url`, `_open_session` against genuine `starlette.requests.Request` objects (`/tmp/test_starlette_request.py`, `uv run --with starlette`, Starlette 1.11.2). All four cases passed — browser with Origin, browser without Origin, cookie-only, and foreign forwarded Origin — including `Origin`/`sec-fetch-site` and the `token` cookie arriving in the aiohttp session. Starlette `URL.netloc` exists and works. **A plain Starlette request is ruled out as the cause.**
- [x] API-driven chat attempts (`/tmp/drive_chat.py`, `/tmp/drive_stream.py`, `/tmp/dump_sse.py`) against `POST /api/chat/completions` with `tool_ids`: a cookie-only request reproduced the 403 at the driver level; adding `Origin` + `Sec-Fetch-Site` let the chat proceed, but native tools do **not** execute server-side on API-driven chats — the model emitted `tool_calls` and the response stopped there (passthrough). Confirmed in `utils/middleware.py`: non-streaming notes "Native tools only run on the streaming path", and the streaming tool loop runs only in the `if event_emitter:` branch (socket/browser chat session). So `echo_request` ground truth is only obtainable from a real browser chat.
- [x] Re-verified live state at 15:50: `debug_request_context` active with 1 spec; `knowledge_canvas_manager` active with 35 specs; instance KBs unchanged — Homelab, Vehicles, Prohaska Pets (no throwaway KB was ever created, so no cleanup is pending).

### Ground truth + wire test (16:00-16:01) — no code change made
- [x] **Ground truth obtained** from a fresh browser chat (attached chat `e24bd642-7f0f-4c2e-840b-6353a8b8c87f`, "Debug Echo Request"). `debug_request_context.echo_request` returned a plain Starlette request: type `Request`, module `starlette.requests`, url `https://pandora.prohaska.dev/api/chat/completions` (netloc `pandora.prohaska.dev`, scheme `https`). Headers included `host: pandora.prohaska.dev`, `x-forwarded-proto: https` (plus `x-forwarded-host`/`x-forwarded-port`/`x-forwarded-for`/`x-real-ip`), `origin: https://pandora.prohaska.dev`, `sec-fetch-site: same-origin`, `sec-fetch-mode: cors`, `referer: https://pandora.prohaska.dev/`. `cookie_names` was `["token"]` only; there was **no `Authorization` header**. The JWT value is deliberately not recorded here.
- [x] **Harness-shim hypothesis ruled out.** The live `__request__` is a genuine Starlette `Request` with `url.netloc`/`scheme`, `headers`, and `cookies` in the expected shapes. For this shape the current code already derives `https://pandora.prohaska.dev` (Host + `x-forwarded-proto`, falling back to `url`), `_auth` sets `origin` + `sec-fetch-site: same-origin` and forwards the `token` cookie, and `_resolve_base_url` gives `https://pandora.prohaska.dev/api/v1`. That passes the first branch of `same_origin` (`sec-fetch-site == 'same-origin'` and `origin != 'null'`).
- [x] **Local wire test passed** (`/tmp/wire_test.py`, aiohttp echo server, `Tools._open_session` + `_request` with a fake request mirroring the ground-truth shape on local HTTP). The server saw `Origin`, `Sec-Fetch-Site: same-origin`, and `Cookie: token=...`, and the POST succeeded. This proves session-level headers and `ClientSession(cookies=...)` reach the wire; it does **not** exercise the live HTTPS/proxy path.
- [x] Stored tool re-verified at 16:01 via `GET /api/v1/tools/id/knowledge_canvas_manager`: active, 35 specs, `cmp` **BYTE_IDENTICAL** to local `knowledge_base_manager.py` (1,908 lines).
- [x] Regression unit test added and passing: `test_ground_truth_browser_request_shape` in `tests/test_kb_helpers.py`, parametrized with and without a forwarded `Origin` (https, Host + `x-forwarded-proto`, token-only cookie, no `Authorization`; dummy token, per-instance headers dict so the False case does not inherit the Origin). Both cases passed; full suite **33 passed** at 16:07. No code fix and no reinstall were needed, since ground truth and the wire test both pass with the current `_auth`/`_request_origin`.

### BLOCKED — KB write path returns 403 "Invalid request origin."

0.14.3 ASGI middleware (`utils/asgi_middleware.py`) rejects cookie-authenticated non-GET requests when `same_origin()` fails (`utils/sessions.py`: needs `sec-fetch-site: same-origin` + non-null Origin, or Origin exactly equal to `webui.url`). The tool forwards the chat request's cookies but originally sent no Origin. Four fix iterations attempted, all installed and verified present in the stored tool, all still 403:

1. Forward `origin` / `sec-fetch-site` verbatim from `__request__`.
2. Synthesize Origin from `request.url.netloc` / scheme when absent.
3. Case-insensitive `_header()` helper; `_request_origin()` handling Starlette URL objects, plain URL strings, Host header; `_resolve_base_url` unified on it.
4. Prefer Host/URL-derived origin over a forwarded Origin (proxy/API-chat hypothesis); `_auth` always sets Origin + `sec-fetch-site: same-origin`.

Verified facts that constrain the diagnosis:
- Stored tool content confirmed current via `GET /api/v1/tools/id/knowledge_canvas_manager` (contains `_request_origin`, synthesis); byte-identical to local at 15:50. Valves empty.
- Module cache invalidates on content change (`get_tools_cache` / `tool_contents_cache` compare stored content per request), so execution should use the latest code.
- Fallback port 8080 is dead, so successful GETs prove base-URL derivation works.
- Only the ASGI middleware applies the origin check to `/knowledge/` (routers call `require_same_origin` only for sessions/auths).
- **Superseded (16:01):** the 15:50 harness-shim hypothesis is ruled out by the ground truth above — the live request is a plain Starlette `Request`, and the current code handles it, with headers/cookies confirmed on the wire locally.
- Root cause still unknown pending a fresh browser **write** test with the current installed code: if it still returns 403, the headers/cookie must be lost between aiohttp and the ASGI middleware on the live HTTPS/proxy path, not in `_auth`/`_request_origin`.

## Remaining testing plan

1. [x] **Fresh browser chat, enable BOTH tools** (`debug_request_context` and `knowledge_canvas_manager`) before sending anything. First message: "Call `debug_request_context.echo_request` exactly once, then reply with the full JSON it returned, verbatim. Do not call any other tool." — done 16:00; ground truth recorded above (chat `e24bd642-7f0f-4c2e-840b-6353a8b8c87f`).
2. [x] Add a unit test mirroring the observed ground-truth shape (https, Host + `x-forwarded-proto`, token-only cookie, no `Authorization`, with and without a forwarded `Origin`). Done 16:07: `test_ground_truth_browser_request_shape[True]` and `[False]` passed; full suite 33 passed. No `_auth`/`_request_origin` fix or reinstall was needed.
3. [x] **KB write live test PASSED** (chat `a3b9093e-526e-47a1-a28b-9b4ee1e17cc8`, throwaway KB `f2b71930-…`, no 403s): `create_knowledge_base` → `create_knowledge_markdown` → `create_knowledge_directory` → `move_knowledge_file` into the directory → `move_knowledge_file` back to root (empty `directory_id`) → `remove_knowledge_file` (default `delete_file=false`; verify the file itself still exists via `read_knowledge_file`) → `delete_knowledge_file` confirm=true → `delete_knowledge_base` confirm=true (empty).
4. [x] **`update_canvas` with dict `operations` PASSED** (same chat): `add_node` operation applied, `test-node` confirmed via `get_canvas`, test canvas deleted.
5. [x] **Cleanup done**: throwaway KB deleted in step 3 (verified 404), `debug_request_context` deleted (verified 404), Homelab / Vehicles / Prohaska Pets confirmed present and untouched.
6. [x] **Docs updated**: 0.14.3 CSRF/origin finding, Starlette-ruled-out diagnosis, and final live-test results recorded in README + `ASSESSMENT-0.14.3.md`; final `uv run pytest` — **33 passed**.
7. [x] **Commit** the working tree — `11f0871` (12 files), working tree clean.
8. [x] **Tether UI full test PASSED** (chat `615f389a-c61a-4e31-b773-de1167295bce`, 2026-12-23): 27 KB steps (nested paths, upsert, moves/renames, content search, `confirm=false` refusal, `delete_file` true/false, directory deletes, base delete) + 10 canvas steps (Mermaid flowchart + sequence, dict `add_node`, export, search, rename, delete) — **37/37 passed, no 403s**, throwaway KB `79740a10-…` and canvas `f0b1d7fd-…` cleaned up, original 3 KBs untouched.

## Verified facts (from earlier audit)
- open-webui: v0.14.3-1-g8f8ff29b4. Canvas REST: /api/v1/canvases/{search,owners,create,get,refs,update(title only),folder,access/update,delete}. CanvasForm accepts data on create; router update ignores data (elements change through live document).
- Canvas in-process: `open_webui.utils.canvases.write_canvas` / `view_canvas` / `read_canvas_data` / `place_files` / `parse_mermaid` (flowchart/graph + sequenceDiagram only); models `Canvases`, `CanvasForm`, `Users`, `Groups`, `has_canvas_access`.
- `POST /files/{id}/data/content/update` re-indexes every KB using the file. `POST /knowledge/{id}/file/remove` defaults `delete_file` from `ENABLE_KNOWLEDGE_FILE_RETENTION`. `POST /knowledge/{id}/file/move` takes `{file_id, directory_id}` (`null` = root). Directory update uses `parent_id: '__unset__'` sentinel vs `null` for root. `KnowledgeForm`: `name`, `description`, `access_grants`, `meta`.
- KB duplicate-root race: `UNIQUE(knowledge_id, parent_id, name)` with NULL parent_id cannot reject duplicates; process-wide asyncio lock + idempotent `_create_or_reuse_dir` preserved from v1.1.0.
- 0.14.3 CSRF hardening: ASGI middleware rejects cookie-authenticated writes without a matching Origin (`same_origin` in `utils/sessions.py`).
- Native tool execution requires a streaming chat with an `event_emitter` (socket/browser session); API-driven `/api/chat/completions` calls return `tool_calls` without server-side execution.
- `knowledge_base_manager.py` is 1,908 lines with 35 public `Tools` methods.

## Blockers / risks
- KB write 403 — **resolved**: ground-truth browser request proved the current `_auth`/`_request_origin` already passes `same_origin`; full KB write sequence passed live with no 403s (chat `a3b9093e-…`).
- Live testing requires a fresh browser chat with the tool enabled after each reinstall (deferred-tool snapshot is frozen per chat).
- Canvas internals are not a public API: an Open WebUI upgrade renaming `write_canvas` would break Canvas functions (KB HTTP functions would keep working).
