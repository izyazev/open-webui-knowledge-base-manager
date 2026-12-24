# Knowledge Base and Canvas Manager

Open WebUI tool for managing knowledge bases, directories, and files — and native canvases (diagrams) — directly from chat. Built for keeping technical documentation up to date: home-server setups, service configs, VPN notes, install logs, architecture diagrams, anything you want the model to consult later and update as things change.

The model can list knowledge bases, browse the directory tree, read files, create and update Markdown documents at nested paths, create or reuse directory structures, rename, move, and delete files and directories, and search for files across every knowledge base the user can access. It can also create, view, edit, move, and delete native canvases, and turn Mermaid flowcharts and sequence diagrams into editable canvases.

Canvases are standalone Library items, not knowledge-base files: they live in a chat folder or are private, never inside a knowledge base.

## Features

- 35 functions covering full CRUD operations for knowledge bases and canvases
- Nested directory management with automatic path creation
- Race-safe directory creation (concurrent calls cannot create duplicate folders)
- Search with content preview
- Safety features (`confirm=true` for deletions, nonempty checks)
- Upsert operations with duplicate prevention
- Recursive tree navigation and duplicate-directory diagnostics
- Synchronous indexing for reliable content availability
- Native Canvas support: element edits through Open WebUI's live-document write path, so a canvas open in a browser stays in sync
- Mermaid-to-canvas: flowcharts (`flowchart`/`graph`) and `sequenceDiagram` become editable canvas diagrams, not rendered pictures
- Origin derived from the current chat request — no hardcoded host/port; an optional `base_url` valve overrides it

## Installation

### Manual method (current version, v2.0.0)

1. Download or copy the code from `knowledge_base_manager.py`
2. In Open WebUI, go to **Workspace → Tools → +**
3. Paste the code and save it as `knowledge_base_canvas_manager` (the UI create step moves the module docstring into the tool description and reformats the code; behaviour is unchanged)

The previous v1.1.0 release is also available via the [Knowledge Base Manager tool page](https://openwebui.com/posts/knowledge_base_manager_e1b2a255) on Open WebUI Community.

## Requirements

- No API key needed. Knowledge-base calls reuse the Authorization header and cookies of the current chat request, so they act as the signed-in user with that user's permissions.
- The Open WebUI origin is derived from the current chat request (scheme, host, and port, honouring `x-forwarded-proto`), so the tool works behind any host, port, or proxy. Set the optional `base_url` valve only to override this.
- The target knowledge base needs write access for the current user.
- Open WebUI 0.14.3 rejects cookie-authenticated writes whose `Origin` does not match the instance (`same_origin` CSRF check in the ASGI middleware). The tool therefore always sends `Origin` derived from the chat request's Host/URL (honouring `x-forwarded-proto`) plus `sec-fetch-site: same-origin`, and forwards the `token` cookie — see `ASSESSMENT-0.14.3.md` for the diagnosis.
- Canvas functions need tools to run in the server process (the default). If an admin enables the tool sandbox (`ENABLE_TOOL_SANDBOX` / `tools.sandbox.enable`), canvas functions fail with an explicit error instead of silently doing nothing. Canvas must be enabled (`canvas.enable`, on by default) and the user needs the `features.canvas` permission.

## How it works

File creation and updates run synchronously: the tool uploads with `process_in_background=false` and waits until Open WebUI finishes extraction and indexing before reporting success. Large documents take longer, but a success message means the file is ready. In 0.14.3, `POST /api/v1/files/{id}/data/content/update` re-indexes every knowledge base using the file itself.

Directory listings read all pages, so nested and paginated content is not missed. Path-based functions resolve directories level by level from the root, and an ambiguous match stops the operation instead of picking a file at random.

Directory creation is serialized with a process-wide lock and is idempotent: when a create call fails because the level appeared in the meantime, the tool re-reads the level and reuses the existing directory. Two concurrent calls that share a not-yet-existing path therefore cannot leave two same-name folders behind.

### Canvases

Canvas element edits use Open WebUI's in-process models and `write_canvas()` — the same path as the built-in `manage_canvas` tool. This matters because the Canvas REST update endpoint renames only and ignores element data; elements change through the live (Yjs) document, and `write_canvas` merges with it when the canvas is open in a browser. Operations apply all-or-none, in order: `mermaid`, `add_node`, `add_edge`, `update`, `remove`, `clear`, `draw`, `layout`.

`create_canvas_from_mermaid` and `add_mermaid_to_canvas` accept Mermaid `flowchart`/`graph` and `sequenceDiagram` only — that is what the canvas parser supports. The result is an editable diagram, not a rendered image. A failed first edit deletes the just-created empty canvas, so no shell is left behind.

`remove_knowledge_file` sends `delete_file` explicitly: by default it detaches the file from the knowledge base only (`delete_file=false`); the server default depends on the `ENABLE_KNOWLEDGE_FILE_RETENTION` setting, so the tool never relies on it.

## Search

`search_knowledge_files` matches the query against filenames. With `include_content=true` it also matches each file's stored extracted text and returns a preview, fetching one extra request per hit, capped by `max_content_items` (default 10, max 50).

Notes:

- the match is a case-insensitive substring match, not semantic or relevance-ranked;
- content matching only covers the first `RAG_FILE_CONTENT_SEARCH_MAX_CHARS` characters of each file (64 MiB by default);
- a file placed in several knowledge bases is returned once per knowledge base;
- for semantic retrieval over document text use Open WebUI's normal knowledge retrieval, or read a known file directly.

## Safety

- Deletions require `confirm=true` (files, path-based file deletion, knowledge bases, and canvases). Canvas deletion is additionally owner-or-admin only.
- Deleting a knowledge base is refused when it still contains files anywhere in the tree (checked recursively across all nested directories), unless `allow_nonempty=true` is passed.
- Upsert never falls back to creating a file when the existence check fails due to an API error, timeout, or ambiguous match, which avoids duplicates.
- Ambiguous matches are never guessed: same-name directories report their `directory_id`s, same-name files report their `file_id`s.
- Removing a file from a knowledge base detaches only unless `delete_file=true` is passed explicitly.

## Duplicate directories

Open WebUI describes a directory as `UNIQUE(knowledge_id, parent_id, name)`, but at the root level `parent_id` is `NULL`, and `NULL` never equals another `NULL` in that unique index, so the database cannot reject a duplicate root folder. Older versions of this tool could produce such duplicates under concurrent calls; the current version serializes directory creation to prevent that.

`find_duplicate_directories` is a read-only helper that reports same-name directories at the same level, their `directory_id`s and how many files each copy holds. Duplicates are not merged automatically — move the files you want to keep to one directory and delete the leftover empty one. Until then, any path-based function will refuse the ambiguous path instead of guessing.

## Tools

| Function | Purpose |
| --- | --- |
| `list_knowledge_bases` | List accessible knowledge bases with IDs and write access |
| `list_knowledge_files` | List files and subdirectories of one directory |
| `get_knowledge_tree` | Recursive file/directory tree of a knowledge base |
| `create_knowledge_base` | Create a knowledge base |
| `update_knowledge_base` | Rename / re-describe a knowledge base |
| `delete_knowledge_base` | Delete a knowledge base (`confirm`, nonempty check) |
| `search_knowledge_files` | Search across all accessible knowledge bases |
| `find_and_read_knowledge_file` | Find a file and return its full text |
| `read_knowledge_file` / `read_knowledge_file_at_path` | Read a file by ID or path |
| `create_knowledge_markdown` / `create_knowledge_markdown_at_path` | Create a Markdown file |
| `update_knowledge_file` / `update_knowledge_file_at_path` | Replace a file's text and reindex |
| `upsert_knowledge_markdown_at_path` | Create or update a Markdown file at a path |
| `move_knowledge_file` | Move a file to another directory (empty = root) |
| `remove_knowledge_file` | Detach a file from a knowledge base (`delete_file` opt-in) |
| `create_knowledge_directory` | Create a directory |
| `ensure_knowledge_directory_path` | Create or reuse a nested directory path |
| `rename_knowledge_directory` | Rename a directory |
| `move_knowledge_directory` | Move a directory (empty target = root) |
| `delete_knowledge_directory` | Delete a directory (files move to parent) |
| `find_duplicate_directories` | Report same-name directories at the same level |
| `rename_knowledge_file` | Rename a file |
| `delete_knowledge_file` / `delete_knowledge_file_at_path` | Delete a file |
| `search_canvases` | Search canvases by title or on-canvas text |
| `create_canvas` | Create a canvas, optionally with element operations |
| `get_canvas` | View a canvas's nodes, edges, selection, and changes |
| `update_canvas` | Apply element operations and/or rename a canvas |
| `update_canvas_folder` | Move a canvas into/out of a folder |
| `delete_canvas` | Permanently delete a canvas (`confirm`, owner/admin only) |
| `create_canvas_from_mermaid` | Create a canvas from Mermaid flowchart/sequence source |
| `add_mermaid_to_canvas` | Add a Mermaid diagram to an existing canvas |
| `export_canvas_json` | Export raw JSON Canvas data (nodes/edges) |

## Testing

Unit tests (33) cover base-URL derivation, path handling, the new KB move/remove payloads, the Canvas functions against fake `open_webui` internals injected via `sys.modules`, and a regression test mirroring the exact browser request shape observed live (https, Host + `x-forwarded-proto`, token-only cookie, no `Authorization`, with and without a forwarded `Origin`) — no live instance needed. Run them with:

```
uv sync --group dev
uv run pytest
```

Endpoint compatibility was re-verified against the Open WebUI v0.14.3 source (knowledge/files/canvas routers, models, and `utils/canvases.py`) on 2026-12-23; see `ASSESSMENT-0.14.3.md`. Live tests against a 0.14.3 instance (2026-12-23, chat `a3b9093e-526e-47a1-a28b-9b4ee1e17cc8`) all passed: the full KB write sequence (create base → Markdown → directory → move in/out → detach with `delete_file=false` and re-read → delete file → delete base) with no 403s, plus `update_canvas` with dict `operations` (`add_node`), confirmed via `get_canvas`. The v1.1.0 line was additionally tested against a live Open WebUI 0.12.0 instance across multiple rounds, including nested paths, ambiguous matches, `confirm=false` refusals, nonempty knowledge-base deletion, upsert duplicate avoidance, content search, `max_content_items` limits, concurrent shared-path creation, and full cleanup after each run.

## Links

- Community post (v1.1.0): https://openwebui.com/posts/knowledge_base_manager_e1b2a255

## License

MIT License
