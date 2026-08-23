from __future__ import annotations

import re
from pathlib import Path
from typing import Any, List, Tuple

import aaf2


ALL_COMPOSITIONS = "all"


AUTO_COMPOSITION = "auto"


def sanitize_name(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    if not text:
        return fallback
    return re.sub(r"[\r\n\t]+", " ", text)


def iter_top_level_compositions(aaf_file: Any) -> List[Any]:
    top_level = list(aaf_file.content.toplevel())
    if top_level:
        return top_level
    return list(aaf_file.content.compositionmobs())


def composition_name(composition: Any, index: int) -> str:
    return sanitize_name(getattr(composition, "name", ""), f"Composition {index}")


def composition_names(aaf_file: Any) -> List[str]:
    return [
        composition_name(composition, index)
        for index, composition in enumerate(iter_top_level_compositions(aaf_file), 1)
    ]


def list_compositions(input_aaf: Path) -> List[str]:
    """Top-level composition names, in the order --composition indexes them."""
    with aaf2.open(str(Path(input_aaf)), "r") as aaf_file:
        return composition_names(aaf_file)


def select_compositions(compositions: List[Any], selector: Any) -> List[Tuple[str, Any]]:
    """Resolve a selector to (name, composition) pairs.

    Accepts "auto", "all", a 1-based index, or a composition name. Auto is
    safe only when the AAF contains one top-level composition.
    """
    names = [composition_name(composition, index) for index, composition in enumerate(compositions, 1)]
    pairs = list(zip(names, compositions))

    text = str(selector if selector is not None else AUTO_COMPOSITION).strip()
    if not text or text.lower() == AUTO_COMPOSITION:
        if len(pairs) == 1:
            return pairs
        raise ValueError(
            "AAF contains {} top-level compositions. Choose one with "
            "--composition INDEX_OR_NAME, or pass --composition all explicitly. "
            "Available: {}".format(len(pairs), ", ".join(names))
        )
    if text.lower() == ALL_COMPOSITIONS:
        return pairs

    if text.isdigit():
        index = int(text)
        if not 1 <= index <= len(pairs):
            raise ValueError(
                f"Composition index {index} is out of range 1..{len(pairs)}."
            )
        return [pairs[index - 1]]

    exact = [pair for pair in pairs if pair[0] == text]
    if exact:
        return exact[:1]
    lowered = text.lower()
    insensitive = [pair for pair in pairs if pair[0].lower() == lowered]
    if insensitive:
        return insensitive[:1]

    raise ValueError(
        "No composition named {!r}. Available: {}".format(text, ", ".join(names))
    )
