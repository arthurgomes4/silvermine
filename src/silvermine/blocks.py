"""Canonical ordered content blocks."""

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Provenance:
    ground_truth: str
    page: int | None = None


@dataclass
class TextBlock:
    block_id: str
    text: str
    heading_level: int | None
    provenance: Provenance


@dataclass
class TableBlock:
    block_id: str
    cells: list[list[str]]
    provenance: Provenance
    header_path: list[str] = field(default_factory=list)
    units: str | None = None
    periods: list[str] = field(default_factory=list)
    footnotes: list[str] = field(default_factory=list)


@dataclass
class ImageBlock:
    block_id: str
    provenance: Provenance
    asset_path: str | None = None
    caption: str | None = None
    alt_text: str | None = None
    nearby_text: str | None = None
    error: str | None = None


Block = TextBlock | TableBlock | ImageBlock

_TYPE = {TextBlock: "text", TableBlock: "table", ImageBlock: "image"}


def to_record(block: Block) -> dict[str, Any]:
    """Serialize a block to a blocks.jsonl record, including `type`."""
    record = asdict(block)
    return {"block_id": record.pop("block_id"), "type": _TYPE[type(block)], **record}


def blocks_to_markdown(blocks: list[Block]) -> str:
    """Render content.md from the same blocks."""
    parts = [_to_markdown(block) for block in blocks]
    return "\n\n".join(parts) + "\n"


def _to_markdown(block: Block) -> str:
    if isinstance(block, TextBlock):
        text = block.text
        if block.heading_level is not None:
            return f"{'#' * block.heading_level} {text}"
        return text
    if isinstance(block, TableBlock):
        return _table_to_markdown(block)
    alt = block.caption or block.alt_text or ""
    src = block.asset_path or ""
    return f"![{alt}]({src})"


def _table_to_markdown(block: TableBlock) -> str:
    cells = [[_md_cell(cell) for cell in row] for row in block.cells]
    if not cells:
        return ""
    width = max(len(row) for row in cells)
    cells = [row + [""] * (width - len(row)) for row in cells]
    lines = ["| " + " | ".join(cells[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in cells[1:]]
    return "\n".join(lines)


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
