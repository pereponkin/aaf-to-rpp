"""Expose the stable converter API used by the CLI and integration tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from aaf_reader import (
    ALL_COMPOSITIONS,
    AUTO_COMPOSITION,
    list_compositions,
    select_compositions,
)
from media_resolver import (
    load_channel_map,
    load_media_map,
    probe_audio_metadata,
    resolve_media,
)
from rpp_writer import (
    build_report,
    default_output_paths,
    write_rpp,
)
from timeline_normalizer import (
    Timeline,
    audio_slot_channel_index,
    file_url_to_path,
    normalize_aaf_timeline,
    rate_to_float,
    reaper_channel_mode,
    units_to_seconds,
)


__all__ = [
    "ALL_COMPOSITIONS",
    "AUTO_COMPOSITION",
    "Timeline",
    "aaf_to_timeline",
    "audio_slot_channel_index",
    "build_report",
    "convert_aaf_to_rpp",
    "default_output_paths",
    "file_url_to_path",
    "list_compositions",
    "load_channel_map",
    "load_media_map",
    "normalize_aaf_timeline",
    "probe_audio_metadata",
    "rate_to_float",
    "reaper_channel_mode",
    "resolve_media",
    "select_compositions",
    "units_to_seconds",
    "write_rpp",
]


def aaf_to_timeline(
    input_aaf: Path,
    composition: Any = AUTO_COMPOSITION,
    media_roots: Optional[Iterable[Any]] = None,
    channel_map: Optional[Dict[str, Dict[str, int]]] = None,
    media_map: Optional[Dict[str, str]] = None,
    infer_stereo_pairs: bool = True,
) -> Timeline:
    input_aaf = Path(input_aaf)
    timeline = normalize_aaf_timeline(input_aaf, composition, infer_stereo_pairs)
    effective_media_roots = (
        [input_aaf.parent] if media_roots is None else media_roots
    )
    return resolve_media(timeline, effective_media_roots, channel_map, media_map)


def convert_aaf_to_rpp(
    input_aaf: Path,
    output_rpp: Optional[Path] = None,
    report_path: Optional[Path] = None,
    composition: Any = AUTO_COMPOSITION,
    media_roots: Optional[Iterable[Any]] = None,
    channel_map: Optional[Dict[str, Dict[str, int]]] = None,
    media_map: Optional[Dict[str, str]] = None,
    infer_stereo_pairs: bool = True,
    *,
    write_empty_rpp: bool = True,
) -> Dict[str, Any]:
    input_aaf = Path(input_aaf)
    if not input_aaf.exists():
        raise FileNotFoundError(f"AAF not found: {input_aaf}")
    if output_rpp is None or report_path is None:
        default_rpp, default_report = default_output_paths(input_aaf)
        output_rpp = output_rpp or default_rpp
        report_path = report_path or default_report

    output_rpp = Path(output_rpp)
    report_path = Path(report_path)
    timeline = aaf_to_timeline(
        input_aaf, composition, media_roots, channel_map, media_map,
        infer_stereo_pairs,
    )
    report = build_report(timeline, output_rpp)
    if report["items"] or write_empty_rpp:
        write_rpp(timeline, output_rpp)
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    report["report"] = str(report_path)
    return report
