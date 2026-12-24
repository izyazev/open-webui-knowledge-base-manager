"""
Knowledge Base and Canvas Manager — Open WebUI tool for managing knowledge
bases, directories and files, and native canvases (diagrams), from chat.

Knowledge-base operations use the documented HTTP API, forwarding the
current chat request's authorization and cookies, so they act as the
 signed-in user. Canvas element edits use Open WebUI's in-process
models/utils (Canvases, write_canvas) — the same path as the builtin
manage_canvas tool — because the Canvas REST update endpoint renames
only and ignores element data; elements change through the live
(Yjs) document, which write_canvas handles, including canvases open
in a browser. Canvas functions therefore need tools to run in the
server process (the default); if an admin enables the tool sandbox
they fail with an explicit error instead of silently doing nothing.

Re-verified against Open WebUI v0.14.3 (local checkout, 2026-12-23):
all knowledge/files endpoints used below still exist with compatible
payloads. Notable 0.14.3 facts:
- POST /api/v1/files/{id}/data/content/update re-indexes every
  knowledge base using the file itself.
- POST /api/v1/knowledge/{id}/file/remove defaults delete_file from the
  ENABLE_KNOWLEDGE_FILE_RETENTION setting, so remove_knowledge_file
  sends delete_file explicitly (default false = detach only).
- Canvas REST: POST /api/v1/canvases/create accepts data on create;
  POST /api/v1/canvases/{id}/update is title-only.

Revision notes are marked with "0.14.3:" (API facts), "0.12.0:"
(earlier API facts) and "v1.1.0:" / "v2:" (bug fixes).
"""

import asyncio
import json
from typing import Any, Optional

import aiohttp
from pydantic import BaseModel, Field

# v1.1.0: Open WebUI runs tool calls inside its own server process. A directory
# path is resolved with "list the level, then create the missing part", so two
# calls that touch the same not-yet-existing path can both create it. At the
# root level the database cannot reject such a duplicate, because parent_id is
# NULL there and UNIQUE(knowledge_id, parent_id, name) treats every NULL as
# different. The result is two same-name folders, after which every path-based
# function fails with "Multiple matching directories found".
# One lazily created asyncio lock per running event loop, shared by all tool
# instances in the process, serializes directory creation and keeps paths
# unambiguous.
_PROCESS_LOCKS: dict = {}


def _process_lock():
    """Return one asyncio lock per running event loop, creating it on demand."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    key = id(loop)
    lock = _PROCESS_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _PROCESS_LOCKS[key] = lock
    return lock


class Tools:
    """Open WebUI knowledge base management tool.

    File indexing remains synchronous: the file creation operation waits
    until Open WebUI finishes processing and indexing.

    0.14.3: native canvases added (search/create/view/update/folder/
    delete, Mermaid-to-canvas). Canvases are standalone Library items,
    not knowledge-base files; they belong to a chat folder or are
    private, never to a knowledge base.

    0.12.0: the tool was re-checked against the 0.12.0 API.
    - /knowledge/{id}/files, /knowledge/{id}/dirs/*, /knowledge/search/files,
      /files/... and /files/{id}/data/content/update are all unchanged.
    - File upload still accepts ?process=true&process_in_background=false,
      so creation/update stays synchronous.
    - The knowledge base itself is now also a file browser in the UI, but the
      underlying API is the same.
    - Two documentation bugs were fixed (see the two "0.12.0:" notes further
      down): content search DOES exist, and edit failures now surface as real
      errors instead of silent success.

    v2: duplicate-directory race fixed.
    Open WebUI represents a directory as UNIQUE(knowledge_id, parent_id, name),
    but at the root level parent_id is NULL, and a NULL never equals another NULL
    in that unique index. Two concurrent calls that create the same missing path
    could therefore both create it, leaving two same-name folders, after which
    every path-based function failed with "Multiple matching directories found".
    Directory creation is now serialized and made idempotent, an ambiguous match
    reports the conflicting directory_ids, and find_duplicate_directories lists
    existing duplicates so they can be cleaned up.
    """

    class Valves(BaseModel):
        base_url: str = Field(
            "",
            description="Optional Open WebUI origin override, for example "
            "https://openwebui.example.com. Empty (default) derives the "
            "origin from the current chat request, so the tool works "
            "behind any host/port/proxy. A trailing /api/v1 is stripped.",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.base_url = "http://127.0.0.1:8080/api/v1"
        self._active_base_url = self.base_url
        self._short_timeout = aiohttp.ClientTimeout(total=30)
        self._long_timeout = aiohttp.ClientTimeout(total=120)

    @staticmethod
    def _header(request, name):
        """Case-insensitive header lookup, tolerant of dict-like shims."""
        try:
            headers = request.headers or {}
            value = headers.get(name)
            if value:
                return value
            for key, val in headers.items():
                if str(key).lower() == name.lower():
                    return val
        except Exception:
            pass
        return None

    def _request_origin(self, request):
        """Origin of the current chat request, or None if it cannot be told.

        Handles a Starlette URL object, a plain URL string, and a Host
        header, so tool invocations from API-driven chats work too.
        """
        # Prefer the address this tool actually talks to (Host, then URL).
        # The triggering request may carry an Origin from a different
        # origin (proxy / API-driven chat), which the 0.14.3 origin check
        # would reject; only use a forwarded Origin as a last resort.
        netloc = self._header(request, "host")
        scheme = self._header(request, "x-forwarded-proto")
        try:
            url = getattr(request, "url", None)
            if url is not None:
                url_netloc = getattr(url, "netloc", None)
                url_scheme = getattr(url, "scheme", None)
                if not url_netloc and isinstance(url, str):
                    from urllib.parse import urlsplit

                    parts = urlsplit(url)
                    url_netloc, url_scheme = parts.netloc, parts.scheme
                if url_netloc and not netloc:
                    netloc = url_netloc
                if url_scheme and not scheme:
                    scheme = url_scheme
        except Exception:
            pass
        if netloc:
            return f"{scheme or 'http'}://{netloc}"
        return self._header(request, "origin")

    def _auth(self, request):
        if request is None:
            return {}, {}
        headers = {}
        authorization = self._header(request, "authorization")
        if authorization:
            headers["Authorization"] = authorization
        # 0.14.3: the ASGI middleware rejects cookie-authenticated writes
        # whose Origin does not match the instance URL (CSRF hardening).
        # Our requests go directly to the instance, so always present the
        # instance's own origin (Host/URL, not a proxy's forwarded Origin)
        # and mark them same-origin.
        origin = self._request_origin(request)
        if origin:
            headers["origin"] = origin
            headers["sec-fetch-site"] = "same-origin"
        try:
            cookies = dict(request.cookies or {})
        except Exception:
            cookies = {}
        return headers, cookies

    async def _request(
        self, session, method, path, *, timeout=None, expected=(200,), **kwargs
    ):
        """Unified HTTP request sending and response handling."""
        try:
            async with session.request(
                method,
                f"{getattr(self, '_active_base_url', self.base_url)}{path}",
                timeout=timeout or self._short_timeout,
                **kwargs,
            ) as response:
                if response.status not in expected:
                    body = await response.text()
                    return (
                        None,
                        f"Open WebUI API error {response.status}: {body[:2000]}",
                    )
                if response.status == 204:
                    return {}, None
                try:
                    return await response.json(content_type=None), None
                except (ValueError, aiohttp.ContentTypeError):
                    text = await response.text()
                    return {"_text": text}, None
        except asyncio.TimeoutError:
            return None, "Error: Open WebUI API request timed out."
        except aiohttp.ClientError as exc:
            return None, f"Error: Open WebUI connection failed: {exc}"

    def _error(self, message):
        return message

    def _path_parts(self, path):
        path = (path or "").strip().replace("\\", "/").strip("/")
        if not path:
            return None, "Error: path is empty."
        parts = [p.strip() for p in path.split("/") if p.strip()]
        if not parts or any(p in (".", "..") for p in parts):
            return None, "Error: invalid path; '.' and '..' are not allowed."
        return parts, None

    def _file_item(self, item):
        # Older Open WebUI releases wrapped list entries as {"file": {...}}.
        # 0.11.x / 0.12.0 return a flat FileUserResponse, so this is a
        # harmless compatibility shim.
        return item.get("file", item) if isinstance(item, dict) else {}

    async def _directory_listing(self, session, knowledge_id, directory_id=""):
        """Fetches all pages of a single directory's contents."""
        page = 1
        all_items = []
        directories = []
        breadcrumbs = []
        while True:
            data, err = await self._request(
                session,
                "GET",
                f"/knowledge/{knowledge_id}/files",
                params={"directory_id": directory_id, "page": page},
            )
            if err:
                return None, err
            data = data or {}
            if page == 1:
                directories = data.get("directories", [])
                breadcrumbs = data.get("breadcrumbs", [])
            batch = data.get("items", [])
            all_items.extend(batch)
            total = data.get("total")
            if not batch or total is None or len(all_items) >= total:
                break
            page += 1
            if page > 1000:
                return (
                    None,
                    "Error: directory listing exceeded 1000 pages. Possible API issue.",
                )
        return {
            "directories": directories,
            "items": all_items,
            "breadcrumbs": breadcrumbs,
        }, None

    async def _resolve_directory(self, session, knowledge_id, parts):
        current = ""
        for part in parts:
            listing, err = await self._directory_listing(session, knowledge_id, current)
            if err:
                return None, err
            matches = [
                d
                for d in listing["directories"]
                if str(d.get("name", "")).casefold() == part.casefold()
            ]
            if not matches:
                return None, f"Directory not found: {part}"
            if len(matches) > 1:
                return None, self._duplicate_error(part, matches)
            current = matches[0].get("id")
        return current, None

    async def _find_file_in_directory(
        self, session, knowledge_id, directory_id, filename
    ):
        listing, err = await self._directory_listing(
            session, knowledge_id, directory_id
        )
        if err:
            return None, err
        matches = [
            self._file_item(x)
            for x in listing["items"]
            if self._file_item(x).get("filename", "").casefold() == filename.casefold()
        ]
        if not matches:
            return None, f"File not found: {filename}"
        if len(matches) > 1:
            ids = ", ".join(str(m.get("id")) for m in matches)
            return (
                None,
                f"Multiple matching files found: {filename} "
                f"(file_ids: {ids}). Rename or delete one of them first.",
            )
        return matches[0], None

    async def _knowledge_has_content(
        self, session, knowledge_id, directory_id="", visited=None
    ):
        """Checks whether any files exist at any nesting level of the knowledge base."""
        if visited is None:
            visited = set()
        key = directory_id or "ROOT"
        if key in visited:
            return False, None
        visited.add(key)

        listing, err = await self._directory_listing(
            session, knowledge_id, directory_id
        )
        if err:
            return None, err
        if listing["items"]:
            return True, None
        for directory in listing["directories"]:
            child_id = directory.get("id")
            if not child_id:
                continue
            has_content, err = await self._knowledge_has_content(
                session, knowledge_id, child_id, visited
            )
            if err or has_content:
                return has_content, err
        return False, None

    def _resolve_base_url(self, request):
        """Valve override, else the origin of the current chat request."""
        override = (getattr(self.valves, "base_url", "") or "").strip().rstrip("/")
        if override:
            if override.endswith("/api/v1"):
                override = override[: -len("/api/v1")]
            return f"{override}/api/v1"
        if request is not None:
            origin = self._request_origin(request)
            if origin:
                return f"{origin}/api/v1"
        return self.base_url

    async def _open_session(self, request):
        headers, cookies = self._auth(request)
        self._active_base_url = self._resolve_base_url(request)
        return aiohttp.ClientSession(headers=headers, cookies=cookies)

    async def list_knowledge_bases(self, __request__=None) -> str:
        """
        List knowledge bases available to the current Open WebUI user,
        including their IDs and write access.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as session:
            data, err = await self._request(session, "GET", "/knowledge/")
        if err:
            return err
        items = (data or {}).get("items", [])
        if not items:
            return "No knowledge bases found."
        return "\n".join(
            f"- {x.get('name', 'Unnamed')} (id={x.get('id')}, write_access={x.get('write_access')})"
            for x in items
        )

    async def list_knowledge_files(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        directory_id: str = "",
        __request__=None,
    ) -> str:
        """
        List files and directories inside an Open WebUI knowledge base.

        directory_id:
        - empty string = root directory
        - directory ID = show contents of that directory

        Returns directory IDs, file IDs and breadcrumbs so the model
        can navigate the knowledge base without creating duplicate folders.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as session:
            data, err = await self._directory_listing(
                session, knowledge_id, directory_id
            )
        if err:
            return err
        out = []
        if data["breadcrumbs"]:
            out.append("PATH:")
            out += [
                f"- {x.get('name', 'Unnamed')} (directory_id={x.get('id')})"
                for x in data["breadcrumbs"]
            ]
        out.append("\nDIRECTORIES:")
        out += [
            f"- {x.get('name', 'Unnamed')} (directory_id={x.get('id')}, parent_id={x.get('parent_id')})"
            for x in data["directories"]
        ] or ["- none"]
        out.append("\nFILES:")
        out += [
            f"- {self._file_item(x).get('filename', 'Unnamed')} (file_id={self._file_item(x).get('id')})"
            for x in data["items"]
        ] or ["- none"]
        return "\n".join(out)

    async def create_knowledge_base(
        self,
        name: str = Field(
            ..., description="Name of the new Open WebUI knowledge base."
        ),
        description: str = "",
        __request__=None,
    ) -> str:
        """
        Create a new Open WebUI knowledge base for the current user.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        name = name.strip()
        if not name:
            return "Error: knowledge base name is empty."
        async with await self._open_session(__request__) as session:
            data, err = await self._request(
                session,
                "POST",
                "/knowledge/create",
                expected=(200, 201),
                json={
                    "name": name,
                    "description": description.strip(),
                    "access_grants": None,
                },
                timeout=self._short_timeout,
            )
        if err:
            return err
        return f"Knowledge base created successfully.\nname={data.get('name', name)}\nknowledge_id={data.get('id')}\ndescription={data.get('description', description)}"

    async def update_knowledge_base(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        new_name: str = "",
        new_description: str = "",
        __request__=None,
    ) -> str:
        """
        Update the name and/or description of an Open WebUI knowledge base.

        Empty new_name keeps the existing name.
        Empty new_description keeps the existing description.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as session:
            current, err = await self._request(
                session, "GET", f"/knowledge/{knowledge_id}"
            )
            if err:
                return err
            payload = {
                "name": new_name.strip() or current.get("name", ""),
                "description": new_description.strip()
                or current.get("description", ""),
                "access_grants": current.get("access_grants"),
            }
            data, err = await self._request(
                session,
                "POST",
                f"/knowledge/{knowledge_id}/update",
                expected=(200, 201),
                json=payload,
                timeout=self._short_timeout,
            )
        if err:
            return err
        return f"Knowledge base updated successfully.\nknowledge_id={knowledge_id}\nname={data.get('name', payload['name'])}\ndescription={data.get('description', payload['description'])}"

    async def create_knowledge_directory(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        name: str = Field(..., description="Name of the directory to create."),
        parent_id: str = "",
        __request__=None,
    ) -> str:
        """
        Create a directory inside an Open WebUI knowledge base.
        Supports nested directories using parent_id.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        name = name.strip()
        if not name:
            return "Error: directory name is empty."
        async with await self._open_session(__request__) as session:
            data, err = await self._request(
                session,
                "POST",
                f"/knowledge/{knowledge_id}/dirs/create",
                expected=(200, 201),
                json={"name": name, "parent_id": parent_id or None},
            )
        if err:
            return err
        return f"Knowledge directory created successfully.\nname={data.get('name', name)}\ndirectory_id={data.get('id')}\nparent_id={data.get('parent_id')}"

    async def ensure_knowledge_directory_path(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        path: str = Field(
            ...,
            description="Directory path to create or reuse, for example Servers/VPN/Notes.",
        ),
        __request__=None,
    ) -> str:
        """
        Ensure that a nested directory path exists inside a knowledge base.

        Existing directories are reused.
        Missing directories are created.
        Example: Servers/VPN/Notes
        """
        parts, err = self._path_parts(path)
        if err:
            return err
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        created = []
        reused = []
        current = ""
        async with await self._open_session(__request__) as session:
            # v2: serialize the whole "list then create" chain so concurrent
            # calls cannot create the same folder twice.
            async with _process_lock():
                for part in parts:
                    listing, err = await self._directory_listing(
                        session, knowledge_id, current
                    )
                    if err:
                        return err
                    matches = [
                        d
                        for d in listing["directories"]
                        if d.get("name", "").casefold() == part.casefold()
                    ]
                    if len(matches) > 1:
                        return self._duplicate_error(part, matches)
                    if matches:
                        current = matches[0].get("id")
                        reused.append(part)
                        continue
                    # v2: reuse a sibling that appeared meanwhile instead of
                    # failing the whole path.
                    new_id, err = await self._create_or_reuse_dir(
                        session, knowledge_id, current, part
                    )
                    if err:
                        return err
                    current = new_id
                    created.append(part)
        return f"Knowledge directory path ready.\npath={'/'.join(parts)}\ndirectory_id={current}\ncreated={', '.join(created) or 'none'}\nreused={', '.join(reused) or 'none'}"

    async def find_duplicate_directories(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        __request__=None,
    ) -> str:
        """
        Find same-name directories that exist at the same level of a knowledge base.

        v2: Open WebUI cannot break the tie for such duplicates on its own, and
        every path-based function refuses to work with an ambiguous path. This
        read-only helper lists the duplicates with their directory_ids and the
        files inside them, so the user can decide which one to keep: move the
        files out with move_knowledge_directory-style manual steps (read the
        level, move the wanted directory) and delete the leftover empty one.

        Nothing is modified here.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        lines = []
        visited = set()
        async with await self._open_session(__request__) as session:
            meta, err = await self._request(
                session, "GET", f"/knowledge/{knowledge_id}"
            )
            if err:
                return err

            async def walk(directory_id, path_parts):
                key = directory_id or "ROOT"
                if key in visited:
                    return
                visited.add(key)
                listing, err = await self._directory_listing(
                    session, knowledge_id, directory_id
                )
                if err:
                    lines.append("  " * len(path_parts) + err)
                    return
                groups = {}
                for d in listing["directories"]:
                    groups.setdefault(str(d.get("name", "")).casefold(), []).append(d)
                for name_key, dirs in groups.items():
                    if len(dirs) > 1:
                        where = "/".join(path_parts) or "ROOT"
                        lines.append(
                            f"DUPLICATE in {where}: {dirs[0].get('name')} "
                            f"({len(dirs)} copies)"
                        )
                        for d in dirs:
                            child_list = await self._directory_listing(
                                session, knowledge_id, d.get("id")
                            )
                            files = child_list[0]["items"] if child_list[0] else []
                            lines.append(
                                f"  - directory_id={d.get('id')}, "
                                f"files={len(files)}"
                                + (
                                    " ["
                                    + ", ".join(
                                        self._file_item(f).get("filename", "?")
                                        for f in files
                                    )
                                    + "]"
                                    if files
                                    else ""
                                )
                            )
                for d in listing["directories"]:
                    await walk(d.get("id"), path_parts + [d.get("name", "?")])

            await walk("", [])

        if not lines:
            return (
                "No duplicate directories found.\n"
                f"knowledge_id={knowledge_id}\nname={meta.get('name','Unnamed')}"
            )
        return (
            "Duplicate directories found (path-based functions will refuse "
            "ambiguous paths until these are resolved):\n" + "\n".join(lines)
        )

    async def _upload(self, session, knowledge_id, directory_id, filename, content):
        form = aiohttp.FormData()
        form.add_field(
            "file",
            content.encode("utf-8"),
            filename=filename,
            content_type="text/markdown; charset=utf-8",
        )
        meta = {"knowledge_id": knowledge_id}
        if directory_id:
            meta["directory_id"] = directory_id
        form.add_field("metadata", json.dumps(meta), content_type="application/json")
        return await self._request(
            session,
            "POST",
            "/files/?process=true&process_in_background=false",
            expected=(200, 201),
            data=form,
            timeout=self._long_timeout,
        )

    async def create_knowledge_markdown(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the target Open WebUI knowledge base."
        ),
        filename: str = Field(
            ...,
            description="Filename for the new Markdown document, for example server-notes.md.",
        ),
        content: str = Field(
            ..., description="Complete Markdown content to write into the new document."
        ),
        directory_id: str = "",
        __request__=None,
    ) -> str:
        """
        Create a new Markdown file in an Open WebUI knowledge base
        and automatically index it for retrieval.

        directory_id:
        - empty string = create in knowledge base root
        - directory ID = create directly inside that directory
        """
        filename = filename.strip()
        if not filename:
            return "Error: filename is empty."
        if "/" in filename or "\\" in filename:
            return "Error: filename must not contain directory separators."
        if not filename.lower().endswith(".md"):
            filename += ".md"
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as session:
            data, err = await self._upload(
                session, knowledge_id, directory_id, filename, content
            )
        if err:
            return err
        return f"Created and indexed knowledge file successfully.\nfilename={data.get('filename',filename)}\nfile_id={data.get('id')}\nknowledge_id={knowledge_id}\ndirectory_id={directory_id or 'ROOT'}"

    async def create_knowledge_markdown_at_path(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the target Open WebUI knowledge base."
        ),
        path: str = Field(
            ...,
            description="Full path including filename, for example Projects/Servers/VPN/Notes/readme.md.",
        ),
        content: str = Field(
            ..., description="Complete Markdown content for the new file."
        ),
        __request__=None,
    ) -> str:
        """
        Create a Markdown file at a nested path inside a knowledge base.

        Existing directories are reused.
        Missing directories are created automatically.
        The file is created directly in the final directory.
        """
        parts, err = self._path_parts(path)
        if err:
            return err
        filename = parts[-1]
        if not filename.lower().endswith(".md"):
            filename += ".md"
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as session:
            # v2: create the file inside the same lock that guarantees a unique
            # directory chain, so the directory the file is written into cannot
            # be duplicated between the lookup and the upload.
            async with _process_lock():
                directory, err = await self._ensure_dirs_locked(
                    session, knowledge_id, parts[:-1]
                )
                if err:
                    return err
                data, err = await self._upload(
                    session, knowledge_id, directory, filename, content
                )
        if err:
            return err
        return f"Knowledge Markdown file created successfully.\npath={'/'.join(parts[:-1]+[filename])}\nfilename={data.get('filename',filename)}\nfile_id={data.get('id')}\ndirectory_id={directory or 'ROOT'}"

    @staticmethod
    def _duplicate_error(name, matches):
        ids = ", ".join(str(m.get("id")) for m in matches)
        return (
            f"Multiple matching directories found: {name}. "
            f"Resolve the duplicates first (directory_ids: {ids})."
        )

    async def _create_or_reuse_dir(self, session, knowledge_id, parent_id, name):
        """Return the id of the single directory called `name` under `parent_id`.

        v2: idempotent and race-tolerant. If the create call fails because the
        level appeared in the meantime (or because Open WebUI rejected a
        same-name sibling it cannot represent in its unique index), the level is
        re-read and an existing match is reused instead of returning an error.
        More than one same-name sibling is never resolved by guessing.
        """
        data, err = await self._request(
            session,
            "POST",
            f"/knowledge/{knowledge_id}/dirs/create",
            expected=(200, 201),
            json={"name": name, "parent_id": parent_id or None},
        )
        if not err:
            return data.get("id"), None

        listing, list_err = await self._directory_listing(
            session, knowledge_id, parent_id or ""
        )
        if list_err:
            return None, err
        matches = [
            d
            for d in listing["directories"]
            if str(d.get("name", "")).casefold() == name.casefold()
        ]
        if len(matches) == 1:
            return matches[0].get("id"), None
        if len(matches) > 1:
            return None, self._duplicate_error(name, matches)
        return None, err

    async def _ensure_dirs(self, session, knowledge_id, parts):
        """Resolve/create a chain of directories, serialized against races."""
        if not parts:
            return "", None
        async with _process_lock():
            return await self._ensure_dirs_locked(session, knowledge_id, parts)

    async def _ensure_dirs_locked(self, session, knowledge_id, parts):
        """Body of _ensure_dirs; the caller already holds the process lock."""
        current = ""
        for part in parts:
            listing, err = await self._directory_listing(session, knowledge_id, current)
            if err:
                return None, err
            matches = [
                d
                for d in listing["directories"]
                if d.get("name", "").casefold() == part.casefold()
            ]
            if len(matches) > 1:
                return None, self._duplicate_error(part, matches)
            if matches:
                current = matches[0].get("id")
                continue
            current, err = await self._create_or_reuse_dir(
                session, knowledge_id, current, part
            )
            if err:
                return None, err
        return current, None

    async def _read_or_update_path(self, knowledge_id, path, content, update, request):
        parts, err = self._path_parts(path)
        if err:
            return err
        if request is None:
            return "Error: Open WebUI request context is unavailable."
        filename = parts[-1]
        async with await self._open_session(request) as session:
            directory, err = await self._resolve_directory(
                session, knowledge_id, parts[:-1]
            )
            if err:
                return err
            item, err = await self._find_file_in_directory(
                session, knowledge_id, directory, filename
            )
            if err:
                return err
            if update:
                _, err = await self._request(
                    session,
                    "POST",
                    f"/files/{item.get('id')}/data/content/update",
                    expected=(200, 201),
                    json={"content": content},
                    timeout=self._long_timeout,
                )
                if err:
                    return err
                return f"Knowledge file updated successfully.\npath={path}\nfile_id={item.get('id')}\ndirectory_id={directory or 'ROOT'}"
            data, err = await self._request(
                session, "GET", f"/files/{item.get('id')}/data/content"
            )
        if err:
            return err
        return f"path={path}\nfilename={filename}\nfile_id={item.get('id')}\ndirectory_id={directory or 'ROOT'}\n\n{(data or {}).get('content','')}"

    async def update_knowledge_file(
        self,
        file_id: str = Field(
            ..., description="ID of the existing Open WebUI knowledge file."
        ),
        content: str = Field(
            ...,
            description="Complete new Markdown/text content that will replace the existing file content.",
        ),
        __request__=None,
    ) -> str:
        """
        Replace the content of an existing Open WebUI knowledge file
        and reindex it for retrieval.

        0.12.0: the API now returns HTTP 500 when the new text could not be
        indexed or when a knowledge base using the file could not be reindexed,
        instead of reporting success while searches kept the old text. That
        error is surfaced here verbatim, so a success message really means the
        new content is indexed.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            _, e = await self._request(
                s,
                "POST",
                f"/files/{file_id}/data/content/update",
                expected=(200, 201),
                json={"content": content},
                timeout=self._long_timeout,
            )
        return (
            e
            or f"Knowledge file updated and reindexed successfully.\nfile_id={file_id}"
        )

    async def read_knowledge_file(
        self,
        file_id: str = Field(
            ..., description="ID of the Open WebUI knowledge file to read."
        ),
        __request__=None,
    ) -> str:
        """
        Read the extracted/indexed text content of an Open WebUI knowledge file.
        Use this before editing an existing document.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            data, e = await self._request(s, "GET", f"/files/{file_id}/data/content")
        if e:
            return e
        c = (data or {}).get("content", "")
        return c if c else "File exists, but no extracted text content was found."

    async def update_knowledge_file_at_path(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        path: str = Field(
            ...,
            description="Full path to the existing file, for example Projects/Servers/VPN/Notes/readme.md.",
        ),
        content: str = Field(
            ...,
            description="Complete new content that will replace the existing file content.",
        ),
        __request__=None,
    ) -> str:
        """
        Find an existing knowledge file by its exact path
        and replace its complete text content.

        The file is reindexed automatically.
        Does not create missing directories or files.
        """
        return await self._read_or_update_path(
            knowledge_id, path, content, True, __request__
        )

    async def read_knowledge_file_at_path(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        path: str = Field(
            ...,
            description="Exact file path, for example Projects/Servers/VPN/Notes/readme.md.",
        ),
        __request__=None,
    ) -> str:
        """
        Read an existing knowledge file by its exact path.
        Does not create or modify anything.
        """
        return await self._read_or_update_path(
            knowledge_id, path, None, False, __request__
        )

    async def upsert_knowledge_markdown_at_path(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the target Open WebUI knowledge base."
        ),
        path: str = Field(
            ...,
            description="Full Markdown file path, for example Projects/Servers/VPN/Notes/readme.md.",
        ),
        content: str = Field(
            ..., description="Complete Markdown content to create or replace."
        ),
        __request__=None,
    ) -> str:
        """
        Create or update a Markdown file at an exact knowledge-base path.

        - Existing directories are reused.
        - Missing directories are created.
        - Existing file is updated and reindexed.
        - Missing file is created and indexed.
        - Ambiguous directory or file matches are never guessed.
        - v2: concurrent calls cannot create duplicate folders, because
          directory creation is serialized and idempotent.
        """
        parts, err = self._path_parts(path)
        if err:
            return err
        filename = parts[-1]
        if not filename.lower().endswith(".md"):
            filename += ".md"
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            # v2: hold the lock across the existence check and the create/update,
            # so a concurrent upsert of the same path cannot race with it.
            async with _process_lock():
                directory, err = await self._ensure_dirs_locked(
                    s, knowledge_id, parts[:-1]
                )
                if err:
                    return err
                item, finderr = await self._find_file_in_directory(
                    s, knowledge_id, directory, filename
                )
                if finderr and finderr != f"File not found: {filename}":
                    # API errors or ambiguous matches must not lead to creating
                    # a new file and a possible duplicate.
                    return finderr
                if not finderr:
                    _, err = await self._request(
                        s,
                        "POST",
                        f"/files/{item.get('id')}/data/content/update",
                        expected=(200, 201),
                        json={"content": content},
                        timeout=self._long_timeout,
                    )
                    if err:
                        return err
                    return f"Knowledge Markdown file updated successfully.\naction=updated\npath={'/'.join(parts[:-1]+[filename])}\nfile_id={item.get('id')}"
                data, err = await self._upload(
                    s, knowledge_id, directory, filename, content
                )
        if err:
            return err
        return f"Knowledge Markdown file created successfully.\naction=created\npath={'/'.join(parts[:-1]+[filename])}\nfile_id={data.get('id')}"

    async def rename_knowledge_file(
        self,
        file_id: str = Field(
            ..., description="ID of the Open WebUI knowledge file to rename."
        ),
        new_filename: str = Field(
            ...,
            description="New filename including extension, for example vpn-guide.md.",
        ),
        __request__=None,
    ) -> str:
        """
        Rename an existing Open WebUI knowledge file.

        0.12.0: citations from a knowledge file now show the file's current name
        right after the rename, so renamed files no longer keep showing the old
        name in answers.
        """
        new_filename = new_filename.strip()
        if not new_filename:
            return "Error: new filename is empty."
        if "/" in new_filename or "\\" in new_filename:
            return "Error: filename must not contain directory separators."
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            _, e = await self._request(
                s,
                "POST",
                f"/files/{file_id}/rename",
                expected=(200, 201),
                json={"filename": new_filename},
            )
        return (
            e
            or f"Knowledge file renamed successfully.\nfile_id={file_id}\nnew_filename={new_filename}"
        )

    async def rename_knowledge_directory(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        directory_id: str = Field(..., description="ID of the directory to rename."),
        new_name: str = Field(..., description="New directory name."),
        __request__=None,
    ) -> str:
        """
        Rename a directory inside an Open WebUI knowledge base.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            d, e = await self._request(
                s,
                "POST",
                f"/knowledge/{knowledge_id}/dirs/{directory_id}/update",
                expected=(200, 201),
                json={"name": new_name.strip()},
            )
        return (
            e
            or f"Knowledge directory renamed successfully.\ndirectory_id={directory_id}\nnew_name={(d or {}).get('name',new_name)}"
        )

    async def move_knowledge_directory(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        directory_id: str = Field(..., description="ID of the directory to move."),
        target_parent_id: str = Field(
            ...,
            description="ID of the target parent directory. Use an empty string to move the directory to the knowledge base root.",
        ),
        __request__=None,
    ) -> str:
        """
        Move a directory inside an Open WebUI knowledge base.

        Use an empty target_parent_id to move the directory to the root.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            d, e = await self._request(
                s,
                "POST",
                f"/knowledge/{knowledge_id}/dirs/{directory_id}/update",
                expected=(200, 201),
                json={"parent_id": target_parent_id or None},
            )
        return (
            e
            or f"Knowledge directory moved successfully.\ndirectory_id={directory_id}\nparent_id={(d or {}).get('parent_id')}"
        )

    async def delete_knowledge_file(
        self,
        file_id: str = Field(
            ..., description="ID of the Open WebUI file to permanently delete."
        ),
        confirm: bool = Field(
            ...,
            description="Must be true. Set true only when the user explicitly requested permanent deletion of the file.",
        ),
        __request__=None,
    ) -> str:
        """
        Permanently delete an Open WebUI knowledge file.

        This removes the file itself, its knowledge-base associations,
        and its indexed embeddings.

        Use only when the user explicitly asks to delete the file.
        """
        if confirm is not True:
            return "Deletion cancelled: confirm must be true."
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            _, e = await self._request(
                s, "DELETE", f"/files/{file_id}", expected=(200, 204)
            )
        return (
            e or f"Knowledge file permanently deleted successfully.\nfile_id={file_id}"
        )

    async def delete_knowledge_file_at_path(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        path: str = Field(
            ..., description="Exact path of the file to permanently delete."
        ),
        confirm: bool = Field(
            ...,
            description="Must be true. Use true only when the user explicitly requested permanent deletion of this file.",
        ),
        __request__=None,
    ) -> str:
        """
        Permanently delete an existing knowledge file by its exact path.

        Safety:
        - confirm must be true;
        - exact directory path and filename must resolve;
        - ambiguous matches are never deleted;
        - v2: when several same-name files sit in the directory, its file_ids are
          reported so one can be renamed/deleted explicitly.
        """
        if confirm is not True:
            return "Deletion cancelled: confirm must be true."
        parts, err = self._path_parts(path)
        if err:
            return err
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            directory, err = await self._resolve_directory(s, knowledge_id, parts[:-1])
            if err:
                return err
            item, err = await self._find_file_in_directory(
                s, knowledge_id, directory, parts[-1]
            )
            if err:
                return err
            _, err = await self._request(
                s, "DELETE", f"/files/{item.get('id')}", expected=(200, 204)
            )
        return (
            err
            or f"Knowledge file permanently deleted successfully.\npath={path}\nfile_id={item.get('id')}"
        )

    async def delete_knowledge_directory(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        directory_id: str = Field(..., description="ID of the directory to delete."),
        __request__=None,
    ) -> str:
        """
        Delete a directory from an Open WebUI knowledge base.

        Files inside the directory are moved to its parent directory
        instead of being deleted (move_files=true is sent explicitly).
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            _, e = await self._request(
                s,
                "DELETE",
                f"/knowledge/{knowledge_id}/dirs/{directory_id}/delete",
                expected=(200, 204),
                params={"move_files": "true"},
            )
        return (
            e
            or f"Knowledge directory deleted successfully.\ndirectory_id={directory_id}"
        )

    async def search_knowledge_files(
        self,
        query: str = Field(
            ...,
            description="Filename or text to search for across all accessible knowledge bases.",
        ),
        include_content: bool = False,
        page: int = 1,
        max_content_items: int = 10,
        __request__=None,
    ) -> str:
        """
        Search files across all Open WebUI knowledge bases available
        to the current user.

        By default the query is matched against filenames only (case-insensitive).
        Set include_content=true to ALSO match the query against the extracted
        text of the files and to return a content preview for each hit.

        0.12.0: the previous note "the search API searches by filename, not by
        file content" was WRONG. The endpoint GET /api/v1/knowledge/search/files
        performs a case-insensitive substring match over File.filename and, when
        include_content=true, over the stored extracted content as well.

        Caveats that still hold in 0.12.0:
        - the match is substring-based, not semantic/relevance-ranked;
        - content matching only covers the first RAG_FILE_CONTENT_SEARCH_MAX_CHARS
          characters of each file (64 MiB by default);
        - the search response never contains the text itself (File.data is
          deferred), so previews are fetched with one extra request per hit,
          capped by max_content_items (default 10);
        - a file placed in several knowledge bases is returned once per
          knowledge base;
        - for semantic retrieval over document text use Open WebUI's normal
          knowledge retrieval or read a known file directly.
        """
        query = query.strip()
        if not query:
            return "Error: search query is empty."
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        page = max(1, page)
        max_content_items = max(1, min(max_content_items, 50))

        async with await self._open_session(__request__) as s:
            data, error = await self._request(
                s,
                "GET",
                "/knowledge/search/files",
                params={
                    "query": query,
                    "include_content": str(include_content).lower(),
                    "page": page,
                },
            )
            if error:
                return error

            items = (data or {}).get("items", [])
            if not items:
                return f"No matching knowledge files found.\nquery={query}\npage={page}"

            result = [f"Search results for: {query}", f"page={page}", ""]
            for i, item in enumerate(items):
                file_data = self._file_item(item)
                filename = file_data.get("filename", file_data.get("name", "Unnamed"))
                file_id = file_data.get("id")

                # 0.12.0: hits also carry the owning knowledge base and the
                # file's exact location, which lets the model address the file
                # precisely instead of guessing a path.
                location = []
                if isinstance(item, dict):
                    collection = item.get("collection") or {}
                    if isinstance(collection, dict) and collection.get("name"):
                        location.append(f"knowledge={collection['name']}")
                    directory_path = item.get("directory_path")
                    if directory_path:
                        location.append(f"path={directory_path}/{filename}")
                suffix = (", " + ", ".join(location)) if location else ""
                result.append(f"- {filename} (file_id={file_id}{suffix})")

                if include_content and file_id and i < max_content_items:
                    # The search response never returns the text, so with
                    # include_content the preview is fetched per file.
                    content_data, content_error = await self._request(
                        s, "GET", f"/files/{file_id}/data/content"
                    )
                    if content_error:
                        result.append(f"  content_preview_error={content_error}")
                    else:
                        content = (content_data or {}).get("content", "")
                        result.append(
                            f"  content_preview={content[:1000]}"
                            if content
                            else "  content_preview=<empty>"
                        )

        return "\n".join(result)

    async def find_and_read_knowledge_file(
        self,
        query: str = Field(
            ..., description="Filename or search text used to find the knowledge file."
        ),
        exact_filename: str = "",
        __request__=None,
    ) -> str:
        """
        Find a file across all accessible Open WebUI knowledge bases
        and immediately return its full extracted/indexed text content.

        If exact_filename is provided, prefer an exact filename match.
        If several files still match, return their IDs instead of guessing.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            d, e = await self._request(
                s,
                "GET",
                "/knowledge/search/files",
                params={
                    "query": query.strip(),
                    "include_content": "false",
                    "page": 1,
                },
            )
            if e:
                return e
            items = (d or {}).get("items", [])
            if exact_filename:
                exact = [
                    x
                    for x in items
                    if self._file_item(x).get("filename", "").casefold()
                    == exact_filename.strip().casefold()
                ]
                if exact:
                    items = exact
            if not items:
                return "No matching knowledge file found."
            if len(items) > 1:
                return "Multiple matching files found:\n" + "\n".join(
                    f"- {self._file_item(x).get('filename','Unnamed')} (file_id={self._file_item(x).get('id')})"
                    for x in items
                )
            target = self._file_item(items[0])
            data, e = await self._request(
                s, "GET", f"/files/{target.get('id')}/data/content"
            )
        return (
            e
            or f"filename={target.get('filename','Unnamed')}\nfile_id={target.get('id')}\n\n{(data or {}).get('content','')}"
        )

    async def get_knowledge_tree(
        self,
        knowledge_id: str = Field(
            ..., description="ID of the Open WebUI knowledge base."
        ),
        max_depth: int = 20,
        max_nodes: int = 1000,
        __request__=None,
    ) -> str:
        """
        Return the complete directory/file tree of an Open WebUI knowledge base.

        Includes directory IDs and file IDs.
        Traverses nested directories recursively.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        max_depth = max(1, min(max_depth, 50))
        max_nodes = max(1, min(max_nodes, 5000))
        lines = []
        count = 0
        visited = set()
        async with await self._open_session(__request__) as s:
            meta, e = await self._request(s, "GET", f"/knowledge/{knowledge_id}")
            if e:
                return e
            lines.append(
                f"{meta.get('name','Knowledge Base')} (knowledge_id={knowledge_id})"
            )

            async def walk(directory, depth):
                nonlocal count
                if count >= max_nodes or depth > max_depth:
                    return
                key = directory or "ROOT"
                if key in visited:
                    return
                visited.add(key)
                listing, e = await self._directory_listing(s, knowledge_id, directory)
                if e:
                    lines.append("  " * depth + e)
                    return
                for x in listing["items"]:
                    if count >= max_nodes:
                        return
                    count += 1
                    f = self._file_item(x)
                    lines.append(
                        "  " * depth
                        + f"📄 {f.get('filename','Unnamed')} (file_id={f.get('id')})"
                    )
                for x in listing["directories"]:
                    if count >= max_nodes:
                        return
                    count += 1
                    lines.append(
                        "  " * depth
                        + f"📁 {x.get('name','Unnamed')} (directory_id={x.get('id')})"
                    )
                    await walk(x.get("id"), depth + 1)

            await walk("", 1)
        if count >= max_nodes:
            lines.append(f"\nTree truncated after {max_nodes} nodes.")
        return "\n".join(lines)

    async def delete_knowledge_base(
        self,
        knowledge_id: str = Field(
            ...,
            description="ID of the Open WebUI knowledge base to permanently delete.",
        ),
        confirm: bool = Field(
            ...,
            description="Must be true. Use true only when the user explicitly requested deletion of the knowledge base.",
        ),
        allow_nonempty: bool = False,
        __request__=None,
    ) -> str:
        """
        Permanently delete an Open WebUI knowledge base.

        Safety rules:
        - confirm must be true;
        - by default refuses to delete a knowledge base containing files;
        - set allow_nonempty=true only when the user explicitly wants
          a non-empty knowledge base deleted.
        """
        if confirm is not True:
            return "Deletion cancelled: confirm must be true."
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            meta, e = await self._request(s, "GET", f"/knowledge/{knowledge_id}")
            if e:
                return e
            has_content, e = await self._knowledge_has_content(s, knowledge_id)
            if e:
                return e
            if has_content and not allow_nonempty:
                return "Deletion refused: knowledge base contains files. Use allow_nonempty=true only when explicitly intended."
            _, e = await self._request(
                s,
                "DELETE",
                f"/knowledge/{knowledge_id}/delete",
                expected=(200, 204),
            )
        return (
            e
            or f"Knowledge base permanently deleted successfully.\nknowledge_id={knowledge_id}\nname={meta.get('name','Unnamed')}"
        )
    # ------------------------------------------------------------------
    # Native canvases (0.14.3)
    #
    # Canvases are standalone Library items (Library > Canvas), not
    # knowledge-base files. Element edits go through the in-process
    # write_canvas() helper, exactly as the builtin manage_canvas tool
    # does: the Canvas REST update endpoint renames only and ignores
    # element data, and write_canvas merges with the live Yjs document
    # when the canvas is open in a browser. All imports are lazy so this
    # module stays importable (and testable) without open_webui installed;
    # a failed import returns an explicit error rather than a silent no-op.
    # ------------------------------------------------------------------

    @staticmethod
    def _canvas_deps_error(exc):
        return (
            "Error: canvas functions need Open WebUI's in-process models "
            f"(import failed: {exc}). Tools must run in the server process "
            "for canvas editing; disable the tool sandbox "
            "(ENABLE_TOOL_SANDBOX / tools.sandbox.enable) if it is on."
        )

    @staticmethod
    def _canvas_deps():
        """Import the canvas internals, raising ImportError if unavailable."""
        from open_webui.models.canvases import CanvasForm, Canvases
        from open_webui.models.groups import Groups
        from open_webui.models.users import Users
        from open_webui.utils.access_control.canvases import has_canvas_access
        from open_webui.utils.canvases import (
            CanvasOperationError,
            place_files,
            read_canvas_data,
            view_canvas,
            write_canvas,
        )
        return {
            "Canvases": Canvases,
            "CanvasForm": CanvasForm,
            "Groups": Groups,
            "Users": Users,
            "has_canvas_access": has_canvas_access,
            "CanvasOperationError": CanvasOperationError,
            "place_files": place_files,
            "read_canvas_data": read_canvas_data,
            "view_canvas": view_canvas,
            "write_canvas": write_canvas,
        }

    async def _canvas_user(self, deps, __user__):
        user_id = (__user__ or {}).get("id")
        if not user_id:
            return None, "Error: user context is unavailable (no __user__)."
        user = await deps["Users"].get_user_by_id(user_id)
        if not user:
            return None, "Error: user not found."
        return user, None

    async def _canvas_checked(self, deps, user, canvas_id, permission):
        canvas = await deps["Canvases"].get_canvas_by_id(canvas_id)
        if not canvas:
            return None, f"Error: canvas not found: {canvas_id}"
        if user.role != "admin" and not await deps["has_canvas_access"](user.id, canvas, permission):
            return None, "Error: access denied for this canvas."
        return canvas, None
    async def _write_canvas_operations(self, deps, user, canvas_id, operations, request, metadata):
        try:
            if request is not None:
                placed = await deps["place_files"](operations, canvas_id, request, user, metadata or {})
            else:
                placed = operations
            canvas, applied = await deps["write_canvas"](canvas_id, placed, user.id)
        except deps["CanvasOperationError"] as exc:
            return None, None, f"Error: invalid canvas operation: {exc}"
        return canvas, applied, None

    @staticmethod
    async def _open_beside_chat(event_emitter, canvas_id):
        if event_emitter:
            try:
                await event_emitter({"type": "chat:tab:open", "data": {"href": f"/canvases/{canvas_id}"}})
            except Exception:
                pass

    async def _canvas_folder_id(self, user, folder_id, use_chat_folder, metadata):
        folder_id = (folder_id or "").strip()
        if folder_id:
            try:
                from open_webui.utils.access_control.folders import has_folder_write_access
                if not await has_folder_write_access(user.id, folder_id):
                    return None, "Error: no write access to that folder."
            except ImportError:
                pass
            return folder_id, None
        if not use_chat_folder:
            return None, None
        try:
            from open_webui.models.chats import Chats
            from open_webui.utils.access_control.folders import has_folder_write_access
            from open_webui.utils.chat_id import is_saved_chat_id, is_temporary_chat_id
        except ImportError:
            return None, None
        metadata = metadata or {}
        chat_id = metadata.get("chat_id")
        if is_temporary_chat_id(chat_id):
            return None, None
        chat = await Chats.get_chat_metadata_by_id(chat_id) if is_saved_chat_id(chat_id) else None
        candidate = (chat and chat.folder_id) or metadata.get("folder_id")
        if candidate and await has_folder_write_access(user.id, candidate):
            return candidate, None
        return None, None

    async def search_canvases(self, query: str = "", count: int = 10, __user__=None) -> str:
        """
        Search native canvases by title or by the text on them.

        Returns JSON: a list of {id, title, url, folder_id, updated_at},
        most recently changed first when query is empty.

        :param query: Words to match in a canvas's title or text. Empty lists recent canvases.
        :param count: Maximum number to return (default 10, max 50).
        """
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        try:
            group_ids = [g.id for g in await deps["Groups"].get_groups_by_member_id(user.id, include_inherited=True)]
            result = await deps["Canvases"].search_canvases(
                user.id,
                {"query": query, "user_id": user.id, "group_ids": group_ids, "permission": "read"},
                limit=max(1, min(count, 50)),
            )
        except Exception as exc:
            return f"Error searching canvases: {exc}"
        return json.dumps(
            [{"id": c.id, "title": c.title, "url": f"/canvases/{c.id}", "folder_id": c.folder_id, "updated_at": c.updated_at} for c in result.items],
            indent=2,
            ensure_ascii=False,
        )
    async def create_canvas(self, title: str = Field(..., description="Title of the new canvas."), folder_id: str = "", use_chat_folder: bool = False, operations: Optional[list[dict]] = None, open: bool = True, __request__=None, __user__=None, __metadata__=None, __event_emitter__=None) -> str:
        """
        Create a native canvas (diagram whiteboard), optionally with elements.

        Canvases are standalone Library items, not knowledge-base files:
        they live in a chat folder or are private. Operations use the
        builtin manage_canvas vocabulary and apply all-or-none, in order:
        mermaid, add_node, add_edge, update, remove, clear, draw, layout.
        For a diagram from text, prefer create_canvas_from_mermaid.

        :param title: Title of the new canvas.
        :param folder_id: Folder to place it in. Empty = no folder.
        :param use_chat_folder: When true and folder_id is empty, place it in the current chat's folder if writable.
        :param operations: Element operations to apply before reporting success.
        :param open: Open the canvas beside the chat.
        """
        title = (title or "").strip()
        if not title:
            return "Error: title is required."
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        resolved, err = await self._canvas_folder_id(user, folder_id, use_chat_folder, __metadata__)
        if err:
            return err
        try:
            canvas = await deps["Canvases"].insert_new_canvas(user.id, deps["CanvasForm"](title=title, folder_id=resolved))
            if not canvas:
                return "Error: canvas creation failed."
        except Exception as exc:
            return f"Error creating canvas: {exc}"
        created_id = canvas.id
        applied = []
        if operations:
            canvas, applied, err = await self._write_canvas_operations(deps, user, created_id, operations, __request__, __metadata__)
            if err:
                # Do not leave an empty shell behind a failed first edit.
                # _write_canvas_operations returns canvas=None on error, so
                # delete via the id captured above.
                try:
                    await deps["Canvases"].delete_canvas_by_id(created_id)
                except Exception:
                    pass
                return err
        if open:
            await self._open_beside_chat(__event_emitter__, canvas.id)
        return json.dumps({"status": "success", "id": canvas.id, "title": canvas.title, "folder_id": canvas.folder_id, "applied": applied}, indent=2, ensure_ascii=False)

    async def get_canvas(self, canvas_id: str = Field(..., description="Canvas id."), __user__=None, __metadata__=None) -> str:
        """
        View a canvas: every node and edge in model-friendly form, the
        selection, comments, and what changed since you last viewed it.
        Drawings are described by what they touch. Use before editing.

        :param canvas_id: The canvas id.
        """
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        canvas, err = await self._canvas_checked(deps, user, canvas_id, "read")
        if err:
            return err
        try:
            view_key = (__metadata__ or {}).get("chat_id") or f"user:{user.id}"
            return json.dumps(await deps["view_canvas"](canvas, user, view_key), indent=2, ensure_ascii=False)
        except Exception as exc:
            return f"Error reading canvas: {exc}"
    async def update_canvas(self, canvas_id: str = Field(..., description="Canvas id."), title: str = "", operations: Optional[list[dict]] = None, open: bool = True, __request__=None, __user__=None, __metadata__=None, __event_emitter__=None) -> str:
        """
        Update a canvas: apply element operations and/or rename it.

        Operations apply all-or-none, in order: mermaid, add_node,
        add_edge, update, remove, clear, draw, layout. Give a node its
        own id (for example "auth") to refer to it later in the same
        request. Leave out x/y/width/height and the canvas lays nodes
        out for you; use the layout action to tidy instead of moving.

        :param canvas_id: The canvas id.
        :param title: New title. Empty keeps the current title.
        :param operations: Element operations.
        :param open: Open the canvas beside the chat.
        """
        if not operations and not (title or "").strip():
            return "Error: give operations or a new title."
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        canvas, err = await self._canvas_checked(deps, user, canvas_id, "write")
        if err:
            return err
        applied = []
        if operations:
            canvas, applied, err = await self._write_canvas_operations(deps, user, canvas.id, operations, __request__, __metadata__)
            if err:
                return err
        if (title or "").strip():
            canvas = await deps["Canvases"].update_canvas_by_id(canvas.id, title=title.strip())
        if open:
            await self._open_beside_chat(__event_emitter__, canvas.id)
        return json.dumps({"status": "success", "id": canvas.id, "title": canvas.title, "applied": applied}, indent=2, ensure_ascii=False)

    async def update_canvas_folder(self, canvas_id: str = Field(..., description="Canvas id."), folder_id: str = Field(..., description="Folder id, or empty string to move the canvas out of any folder."), __user__=None) -> str:
        """Move a canvas into a folder, or out of its folder with an empty folder_id."""
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        canvas, err = await self._canvas_checked(deps, user, canvas_id, "read")
        if err:
            return err
        target = (folder_id or "").strip() or None
        if target:
            try:
                from open_webui.utils.access_control.folders import has_folder_write_access
                if not await has_folder_write_access(user.id, target):
                    return "Error: no write access to that folder."
            except ImportError:
                pass
        canvas = await deps["Canvases"].update_canvas_folder_id_by_id(canvas.id, target)
        if not canvas:
            return "Error: moving the canvas failed."
        try:
            from open_webui.socket.main import refresh_access
            await refresh_access(f"canvas:{canvas.id}")
        except Exception:
            pass
        return json.dumps({"status": "success", "id": canvas.id, "folder_id": canvas.folder_id}, indent=2)

    async def delete_canvas(self, canvas_id: str = Field(..., description="Canvas id to permanently delete."), confirm: bool = Field(..., description="Must be true. Set true only when the user explicitly requested deletion."), __user__=None) -> str:
        """Permanently delete a canvas. Only its owner (or an admin) can delete it."""
        if confirm is not True:
            return "Deletion cancelled: confirm must be true."
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        canvas, err = await self._canvas_checked(deps, user, canvas_id, "write")
        if err:
            return err
        if user.role != "admin" and canvas.user_id != user.id:
            return "Error: only the owner can delete a canvas."
        await deps["Canvases"].delete_canvas_by_id(canvas.id)
        try:
            from open_webui.socket.main import close_canvas
            await close_canvas(canvas.id)
        except Exception:
            pass
        return json.dumps({"status": "success", "id": canvas.id}, indent=2)
    async def create_canvas_from_mermaid(self, title: str = Field(..., description="Title of the new canvas."), source: str = Field(..., description="Mermaid flowchart (flowchart/graph) or sequenceDiagram source."), folder_id: str = "", use_chat_folder: bool = False, open: bool = True, __request__=None, __user__=None, __metadata__=None, __event_emitter__=None) -> str:
        """
        Create a canvas diagram from Mermaid source.

        Preferred way to draw a diagram: only Mermaid flowchart/graph
        and sequenceDiagram are supported (the canvas lays nodes out).
        The canvas is created editable, not a rendered picture.

        :param title: Title of the new canvas.
        :param source: Mermaid source, for example 'flowchart TD\n A[Client] --> B{Auth?}'.
        :param folder_id: Folder to place it in. Empty = no folder.
        :param use_chat_folder: Place it in the current chat's folder when writable.
        :param open: Open the canvas beside the chat.
        """
        if not (source or "").strip():
            return "Error: Mermaid source is empty."
        return await self.create_canvas(title=title, folder_id=folder_id, use_chat_folder=use_chat_folder, operations=[{"action": "mermaid", "source": source}], open=open, __request__=__request__, __user__=__user__, __metadata__=__metadata__, __event_emitter__=__event_emitter__)

    async def add_mermaid_to_canvas(self, canvas_id: str = Field(..., description="Canvas id to add the diagram to."), source: str = Field(..., description="Mermaid flowchart (flowchart/graph) or sequenceDiagram source."), open: bool = True, __request__=None, __user__=None, __metadata__=None, __event_emitter__=None) -> str:
        """Add a Mermaid flowchart or sequence diagram to an existing canvas."""
        if not (source or "").strip():
            return "Error: Mermaid source is empty."
        return await self.update_canvas(canvas_id=canvas_id, operations=[{"action": "mermaid", "source": source}], open=open, __request__=__request__, __user__=__user__, __metadata__=__metadata__, __event_emitter__=__event_emitter__)

    async def export_canvas_json(self, canvas_id: str = Field(..., description="Canvas id."), __user__=None) -> str:
        """
        Export a canvas as raw JSON Canvas data (nodes and edges maps),
        as stored and as seen by people who have it open.

        :param canvas_id: The canvas id.
        """
        try:
            deps = self._canvas_deps()
        except ImportError as exc:
            return self._canvas_deps_error(exc)
        user, err = await self._canvas_user(deps, __user__)
        if err:
            return err
        canvas, err = await self._canvas_checked(deps, user, canvas_id, "read")
        if err:
            return err
        try:
            data = await deps["read_canvas_data"](canvas)
        except Exception as exc:
            return f"Error exporting canvas: {exc}"
        return json.dumps(data, indent=2, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Knowledge-base file move / remove (0.14.3 additions)
    # ------------------------------------------------------------------

    async def move_knowledge_file(self, knowledge_id: str = Field(..., description="ID of the Open WebUI knowledge base."), file_id: str = Field(..., description="ID of the file to move."), directory_id: str = Field(..., description="Target directory ID. Use an empty string to move the file to the knowledge base root."), __request__=None) -> str:
        """Move a file to another directory inside a knowledge base (empty directory_id = root)."""
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            _, e = await self._request(s, "POST", f"/knowledge/{knowledge_id}/file/move", expected=(200, 201), json={"file_id": file_id, "directory_id": directory_id or None})
        return e or f"Knowledge file moved successfully.\nfile_id={file_id}\ndirectory_id={directory_id or 'ROOT'}"

    async def remove_knowledge_file(self, knowledge_id: str = Field(..., description="ID of the Open WebUI knowledge base."), file_id: str = Field(..., description="ID of the file to remove from this knowledge base."), delete_file: bool = False, __request__=None) -> str:
        """
        Remove a file from a knowledge base.

        By default the file itself is kept (delete_file=false); the
        association and its embeddings are removed. Set delete_file=true
        only when the user wants the file deleted outright.

        :param delete_file: false (default) detaches only; true also deletes the file.
        """
        if __request__ is None:
            return "Error: Open WebUI request context is unavailable."
        async with await self._open_session(__request__) as s:
            _, e = await self._request(s, "POST", f"/knowledge/{knowledge_id}/file/remove", expected=(200, 201), params={"delete_file": str(delete_file).lower()}, json={"file_id": file_id})
        return e or f"Knowledge file removed successfully.\nfile_id={file_id}\nknowledge_id={knowledge_id}\ndelete_file={str(delete_file).lower()}"
