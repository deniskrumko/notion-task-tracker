from collections.abc import Iterator
from typing import Any

from notion.resources import ScanTarget


def is_trashed(data: dict[str, Any]) -> bool:
    """Check whether a Notion object is archived or in the trash."""
    return bool(data.get("archived") or data.get("in_trash") or data.get("is_archived"))


def scan_targets(objects: list[dict[str, Any]]) -> list[ScanTarget]:
    """Collect supported, active Notion objects from an API response."""
    return [
        ScanTarget(kind=obj["object"], id=obj["id"])
        for obj in objects
        if obj.get("object") in {"database", "data_source", "page"} and not is_trashed(obj)
    ]


def block_target(block: dict[str, Any]) -> ScanTarget | None:
    """Get a page or database reference from a Notion block."""
    match block["type"]:
        case "child_page":
            return ScanTarget(kind="page", id=block["id"])
        case "child_database":
            return ScanTarget(kind="database", id=block["id"])
    return None


def plain_text(parts: list[dict[str, Any]]) -> str:
    """Join rich text runs without separating text split by styling."""
    return "".join(part.get("plain_text", "") for part in parts)


def rich_text_lines(parts: list[dict[str, Any]]) -> Iterator[str]:
    """Yield visible rich text and links with hidden destinations."""
    text = plain_text(parts)
    if text:
        yield text
    yield from (link for part in parts if (link := part.get("href")) and link not in text)


def block_text(block: dict[str, Any]) -> Iterator[str]:
    """Yield text, links and table cells from a Notion block."""
    payload = block.get(block["type"], {})
    for key in ("rich_text", "caption"):
        yield from rich_text_lines(payload.get(key, []))
    for cell in payload.get("cells", []):
        yield from rich_text_lines(cell)
    for key in ("url", "expression", "title", "description", "name", "html"):
        if isinstance(value := payload.get(key), str) and value:
            yield value


def property_text(prop: dict[str, Any]) -> Iterator[str]:
    """Yield API-readable textual values from a Notion page property."""
    property_type = prop["type"]
    value = prop.get(property_type)
    match property_type:
        case "title" | "rich_text":
            if value:
                yield from rich_text_lines(value)
        case "url" | "email" | "phone_number":
            if value:
                yield value
        case "select" | "status":
            if value:
                yield value["name"]
        case "multi_select":
            yield from (option["name"] for option in value or [])
        case "formula" | "rollup":
            if value:
                yield from property_text(value)
        case "string":
            if value:
                yield value
        case "array":
            for item in value or []:
                yield from property_text(item)
