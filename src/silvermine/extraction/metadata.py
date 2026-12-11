"""Deterministic table metadata derived from verbatim cells."""

import re

_PERIOD_HEADER = re.compile(r"\b(?:year|period|date)\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_UNIT_ANNOTATION = re.compile(r"[([{]([^()[\]{}]+)[)\]}]\s*$")
_NUMBER_WITH_UNIT = re.compile(r"^[-+]?[\d,.]+\s+([^\d].+)$")


def derive_table_metadata(cells: list[list[str]], header_path: list[str] | None = None) -> tuple[str | None, list[str]]:
    """Return consistent table units and ordered, unique period values.

    Units come only from explicit annotations or numeric suffixes. Ambiguous
    or mixed units stay None rather than being guessed.
    """
    header_path = header_path or []
    return _units(cells, header_path), _periods(cells, header_path)


def _units(cells: list[list[str]], header_path: list[str]) -> str | None:
    found: list[str] = []
    for text in header_path:
        _collect_units(text, found)
    for row in cells:
        for cell in row:
            _collect_units(cell, found)
    return found[0] if len(set(found)) == 1 and found else None


def _collect_units(text: str, found: list[str]) -> None:
    annotation = _UNIT_ANNOTATION.search(text)
    if annotation:
        found.append(annotation.group(1).strip())
    suffix = _NUMBER_WITH_UNIT.match(text.strip())
    if suffix:
        found.append(suffix.group(1).strip())


def _periods(cells: list[list[str]], header_path: list[str]) -> list[str]:
    periods: list[str] = []
    for text in header_path:
        _collect_years(text, periods)
    if not cells:
        return periods
    header = cells[0]
    for cell in header:
        _collect_years(cell, periods)
    period_columns = {index for index, cell in enumerate(header) if _PERIOD_HEADER.search(cell)}
    for row in cells[1:]:
        for index, cell in enumerate(row):
            if index in period_columns:
                _collect_years(cell, periods)
    return periods


def _collect_years(text: str, periods: list[str]) -> None:
    for match in _YEAR.finditer(text):
        if match.group(0) not in periods:
            periods.append(match.group(0))
