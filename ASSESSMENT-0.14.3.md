# Assessment — Open WebUI v0.14.3 re-verification and Canvas support

Date: 2026-12-23. Source checkout: `open-webui` at `v0.14.3-1-g8f8ff29b4` (one commit past the `v0.14.3` tag). Tool: `knowledge_base_manager.py`, v2.0.0 (installed in the workspace as `knowledge_base_canvas_manager`; an earlier `knowledge_canvas_manager` install was deleted after the UI create under the new name).

## Scope and decision

"Diagrams" means the **native Canvas feature** in Open WebUI (Library → Canvas), not Mermaid rendered inside Markdown. The tool therefore manages knowledge-base files over HTTP and canvases through Open WebUI's in-process models/utils — the same path as the built-in `manage_canvas` tool.

## What was verified (source audit)

### Knowledge-base / files endpoints

Every endpoint the existing manager used still exists in 0.14.3 with compatible payloads, in `backend/open_webui/routers/knowledge.py` and `routers/files.py`:

- `GET /knowledge/`, `GET /knowledge/{id}`, `POST /knowledge/create`, `POST /knowledge/{id}/update`, `DELETE /knowledge/{id}/delete` — `KnowledgeForm` still requires `name` and `description`; `access_grants` and `meta` remain optional.
- `GET /knowledge/{id}/files`, `POST /knowledge/{id}/file/add`, `POST /knowledge/{id}/file/remove`, `POST /knowledge/{id}/file/update`, `GET /knowledge/search/files`.
- `POST /knowledge/{id}/dirs/create`, `POST /knowledge/{id}/dirs/{dir_id}/update`, `DELETE /knowledge/{id}/dirs/{dir_id}/delete?move_files=...` — directory update still uses the `'__unset__'` sentinel for "leave parent alone" and `null` for root.
- `POST /files/`, `POST /files/{id}/rename`, `DELETE /files/{id}`, `GET /files/{id}/data/content`, `POST /files/{id}/data/content/update`.
- Upload metadata linking (`knowledge_id`, `directory_id`) is still honoured by the file-upload handler, with write-access checks.

0.14.3 behavioural notes:

- `POST /files/{id}/data/content/update` now re-indexes every knowledge base using the file itself, so the manager's update paths report success only when indexing succeeded.
- `POST /knowledge/{id}/file/remove` defaults `delete_file` from `ENABLE_KNOWLEDGE_FILE_RETENTION`. The new `remove_knowledge_file` therefore sends `delete_file` explicitly (default `false` = detach only).
- `POST /knowledge/{id}/file/move` (`{file_id, directory_id}`, `null` = root) had no manager function; added as `move_knowledge_file`.

### Canvas

- REST router mounted at `/api/v1/canvases`: `GET /search`, `GET /owners`, `POST /create`, `GET /{id}`, `GET /{id}/refs`, `POST /{id}/update`, `POST /{id}/folder`, `POST /{id}/access/update`, `DELETE /{id}/delete`.
- `POST /{id}/update` is **title-only**: it ignores `data` (source comment: elements change through the live document). `CanvasForm` accepts `data` on create, but element edits must not go through REST.
- Element edits go through `open_webui.utils.canvases.write_canvas()` (all-or-none `apply_operations`, merges with the open Yjs live document), plus `view_canvas`, `read_canvas_data`, `place_files`, and `parse_mermaid` (flowchart/`graph` and `sequenceDiagram` only).
- The built-in `manage_canvas`/`search_canvases` in `backend/open_webui/tools/builtin.py` uses the same internal models (`Canvases`, `Users`, `Groups`, `has_canvas_access`), confirming this is the sanctioned in-process pattern.
- `ENABLE_CANVAS` defaults to `True`; `ENABLE_TOOL_SANDBOX` defaults to `False`, so in-process imports work by default but must fail loudly if a sandbox is enabled.
- Canvases are standalone Library items (folders/private), **not** KB files.

## What changed in v2.0.0

### Canvas (9 functions)

`search_canvases`, `create_canvas`, `get_canvas`, `update_canvas`, `update_canvas_folder`, `delete_canvas` (confirm-gated, owner/admin only), `create_canvas_from_mermaid`, `add_mermaid_to_canvas`, `export_canvas_json`.

Design choices:

- **Lazy imports** inside each canvas function, so the module stays importable and unit-testable without `open_webui` installed; import failure returns an explicit sandbox error.
- **All-or-none** operations, delegated to `write_canvas`. `create_canvas` deletes the just-created empty shell if its first operations fail.
- `create_canvas` supports an explicit `folder_id` or `use_chat_folder` (replicating the built-in chat-folder resolution, including the temporary-chat exclusion).
- Canvas functions accept `__request__`, `__user__`, `__metadata__`, and `__event_emitter__` and open the canvas beside the chat on create/update, mirroring the built-in tool.

### Knowledge bases (2 functions)

- `move_knowledge_file` — `POST /knowledge/{id}/file/move`.
- `remove_knowledge_file` — `POST /knowledge/{id}/file/remove` with explicit `delete_file` (default `false`).

### Base URL

The hardcoded `http://127.0.0.1:8080/api/v1` is now only a last-resort fallback. The origin is derived from the current chat request (scheme/host/port, honouring `x-forwarded-proto`), and a `Valves.base_url` override strips any trailing `/api/v1`.

### Preserved from v1.1.0

Process-wide asyncio lock serializing directory creation (fixes the NULL `parent_id` duplicate-root race), idempotent `_create_or_reuse_dir`, synchronous indexing via `POST /files/?process=true&process_in_background=false` with `metadata: {knowledge_id, directory_id}`, ambiguous-match refusal with conflicting IDs, recursive tree, and `__request__` auth forwarding (Authorization header + cookies).

## Tests

33 unit tests pass (`uv run pytest`), covering base-URL derivation, path handling, KB move/remove payloads, every Canvas function against fake `open_webui` internals injected via `sys.modules`, and a regression test mirroring the exact browser request shape observed live (https, Host + `x-forwarded-proto`, token-only cookie, no `Authorization`, with and without a forwarded `Origin`). Two failures found during the first run were real bugs and are fixed: the empty-shell cleanup used a `None` canvas after a failed write, and `remove_knowledge_file` used a `Field()` default that leaked a pydantic `FieldInfo` when called directly.

### 0.14.3 CSRF/origin finding

KB writes initially returned 403 "Invalid request origin." from the ASGI middleware (`utils/asgi_middleware.py`), which rejects cookie-authenticated non-GET requests when `same_origin()` (`utils/sessions.py`) fails: it needs `sec-fetch-site: same-origin` with a non-null Origin, or an Origin exactly equal to `webui.url`. Four iterations of `_auth`/`_request_origin` (forwarding headers verbatim; synthesizing Origin from `url.netloc`; case-insensitive/dict-tolerant header lookup; preferring Host/URL-derived origin and always setting Origin + `sec-fetch-site: same-origin`) all still 403ed, which pointed at the harness rather than the code. Ground truth from a fresh browser chat via a diagnostic `echo_request` tool showed a genuine Starlette `Request` to `https://pandora.prohaska.dev/api/chat/completions` (Host + `x-forwarded-proto: https`, `origin: https://pandora.prohaska.dev`, `sec-fetch-site: same-origin`, `cookie_names == ['token']`, no `Authorization` header). For that shape the current code already derives the correct origin, sets both headers, forwards the `token` cookie, and resolves `https://pandora.prohaska.dev/api/v1` — passing the first `same_origin` branch. A local wire test with a real `aiohttp` echo server confirmed the session headers and cookies reach the wire. Plain-Starlette-`Request` quirks and dict-shaped request shims were ruled out by direct tests. The current `_auth`/`_request_origin` needed no further fix; the regression test above locks the observed shape in.

### Live tests (2026-12-23)

- **Canvas** (chat with the tool attached): `create_canvas_from_mermaid` (flowchart, 5 nodes), `get_canvas` (5 nodes, 4 edges), `export_canvas_json`, `search_canvases`, `update_canvas` rename, `add_mermaid_to_canvas` (sequenceDiagram), `delete_canvas` `confirm=true` — all passed.
- **KB writes** (chat `a3b9093e-526e-47a1-a28b-9b4ee1e17cc8`, throwaway KB `f2b71930-…`): `create_knowledge_base` → `create_knowledge_markdown` → `create_knowledge_directory` → `move_knowledge_file` into the directory → back to root (empty `directory_id`) → `remove_knowledge_file` (`delete_file=false`, file still readable via `read_knowledge_file`) → `delete_knowledge_file` `confirm=true` → `delete_knowledge_base` `confirm=true` — all passed, **no 403s**. `update_canvas` with dict `operations` (`add_node`) also passed, confirmed via `get_canvas`; the test canvas was deleted. Cleanup verified: throwaway KB 404, `debug_request_context` deleted, Homelab / Vehicles / Prohaska Pets untouched.

## Disposition of `knowledge_writer`

The prototype workspace tool `knowledge_writer` v0.1.0 (httpx + API-key `Valves`, 8 methods, never tested live) was **not** touched by this work; at the final check (2026-12-23) `GET /api/v1/tools/id/knowledge_writer` returned 404, so it is no longer present. It is superseded by this tool except for its API-key mode, which was deliberately not adopted: in-process `__request__` auth acts as the signed-in user and needs no stored secret. It can be deleted by the user at any time; nothing in v2.0.0 depends on it.

## Risks / follow-ups

- Canvas internals are not a public API: an Open WebUI upgrade that renames `write_canvas` or changes `CanvasForm` would break the Canvas functions (the KB HTTP functions would keep working).
- If an admin enables the tool sandbox, Canvas functions fail loudly by design; KB functions keep working.
- UI-created installs are not byte-identical to the local file: the UI moves the module docstring into `meta.description` and reformats whitespace. Re-sync checks should compare behaviour/specs, not bytes.
