from pathlib import Path
from typing import Any

import httpx

from app.errors import UserFacingError

READWISE_V3_LIST_URL = "https://readwise.io/api/v3/list/"


class ReadwiseClient:
    def __init__(self, token: str, books_dir: Path) -> None:
        self.token = token
        self.books_dir = books_dir
        self.books_dir.mkdir(parents=True, exist_ok=True)

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Token {self.token}"}

    async def list_epubs(self) -> list[dict[str, Any]]:
        if not self.token:
            raise UserFacingError("READWISE_TOKEN is not configured")

        results: list[dict[str, Any]] = []
        next_cursor: str | None = None
        async with httpx.AsyncClient(timeout=30.0) as client:
            for _ in range(10):
                params: dict[str, str] = {"category": "epub"}
                if next_cursor:
                    params["pageCursor"] = next_cursor
                resp = await client.get(
                    READWISE_V3_LIST_URL, headers=self._headers(), params=params
                )
                resp.raise_for_status()
                payload = resp.json()
                results.extend(payload.get("results", []))
                next_cursor = payload.get("nextPageCursor")
                if not next_cursor:
                    break
        return results

    def cache_path(self, doc_id: str) -> Path:
        safe_id = "".join(c for c in doc_id if c.isalnum() or c in "-_")
        return self.books_dir / f"{safe_id}.html"

    async def get_book_html(self, doc_id: str, force_refresh: bool = False) -> str:
        path = self.cache_path(doc_id)
        if not force_refresh and path.exists():
            return path.read_text(encoding="utf-8")

        if not self.token:
            raise UserFacingError("READWISE_TOKEN is not configured")

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.get(
                READWISE_V3_LIST_URL,
                headers=self._headers(),
                params={"id": doc_id, "withHtmlContent": "true"},
            )
            resp.raise_for_status()
            payload = resp.json()

        items = payload.get("results", [])
        if not items:
            raise UserFacingError(f"Readwise document not found: {doc_id}")

        html_content = items[0].get("html_content") or ""
        if not html_content:
            raise UserFacingError(f"Readwise returned empty html_content for {doc_id}")

        path.write_text(html_content, encoding="utf-8")
        return html_content
