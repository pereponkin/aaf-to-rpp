from __future__ import annotations

import aifc
import json
import os
import wave
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, Iterable, List, Optional, Tuple

from timeline_normalizer import Timeline, reaper_channel_mode


AUDIO_SUFFIXES = (".wav", ".wave", ".bwf", ".aif", ".aiff", ".aifc", ".flac", ".mp3", ".m4a")


def aaf_path_parts(value: Any) -> Any:
    """Parse locator components using the path syntax stored in the AAF."""
    return PureWindowsPath(str(value or ""))


def index_media_roots(
    media_roots: Iterable[Any],
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Index by file name and, for audio only, by stem.

    AAF locators carry the paths of the machine the edit was cut on, which are
    meaningless on the dub stage. Names survive the handover; paths do not - and
    an edit that cut picture files often ships as audio of the same name, so
    Otbivka.mov is answered by Otbivka.wav.
    """
    by_name: Dict[str, List[str]] = {}
    by_stem: Dict[str, List[str]] = {}
    seen_by_name: Dict[str, set] = {}
    seen_by_stem: Dict[str, set] = {}

    def add_candidate(
        index: Dict[str, List[str]],
        seen_index: Dict[str, set],
        key: str,
        full_path: str,
    ) -> None:
        candidates = index.setdefault(key, [])
        seen = seen_index.setdefault(key, set())
        normalized = os.path.normcase(os.path.abspath(full_path))
        if normalized not in seen:
            candidates.append(full_path)
            seen.add(normalized)

    for root in media_roots or []:
        root_path = Path(root)
        if not root_path.exists():
            raise ValueError(f"Media root does not exist: {root_path}")
        if not root_path.is_dir():
            raise ValueError(f"Media root is not a directory: {root_path}")
        for dirpath, dirs, files in os.walk(str(root_path)):
            dirs.sort(key=str.lower)
            for name in sorted(files, key=str.lower):
                full = os.path.join(dirpath, name)
                add_candidate(by_name, seen_by_name, name.lower(), full)
                stem, suffix = os.path.splitext(name)
                if suffix.lower() in AUDIO_SUFFIXES:
                    add_candidate(by_stem, seen_by_stem, stem.lower(), full)
    return by_name, by_stem


def load_channel_map(path: Any) -> Dict[str, Dict[str, int]]:
    """{"take.wav": {"Audio 2": 4}} - force a track to read a given channel.

    Premiere can name the wrong channel of a multitrack field recording; only
    the people who were in the room know which one is right.
    """
    if not path:
        return {}
    with open(str(path), "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise ValueError("Channel map must be a JSON object keyed by source file.")

    result: Dict[str, Dict[str, int]] = {}
    for source, mapping in raw.items():
        if not isinstance(mapping, dict):
            raise ValueError(f"Channel map entry for {source!r} must be an object keyed by track.")
        source_key = str(source).lower()
        result[source_key] = {}
        for track, raw_channel in mapping.items():
            if isinstance(raw_channel, bool):
                raise ValueError(f"Channel for {source!r} / {track!r} must be an integer.")
            try:
                channel = int(raw_channel)
            except (TypeError, ValueError):
                raise ValueError(
                    f"Channel for {source!r} / {track!r} must be an integer."
                )
            if str(raw_channel).strip() != str(channel):
                raise ValueError(
                    f"Channel for {source!r} / {track!r} must be an integer."
                )
            if not 1 <= channel <= 64:
                raise ValueError(
                    f"Channel for {source!r} / {track!r} must be in the range 1..64."
                )
            result[source_key][str(track)] = channel
    return result


def load_media_map(path: Any) -> Dict[str, str]:
    """Load an explicit source-to-local-path mapping.

    Keys may be an original locator path, file name, or stem. Relative target
    paths are resolved beside the JSON file.
    """
    if not path:
        return {}
    map_path = Path(path)
    with map_path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise ValueError("Media map must be a JSON object keyed by source path or name.")

    result: Dict[str, str] = {}
    for source, target in raw.items():
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"Media map target for {source!r} must be a non-empty path string.")
        target_path = Path(target)
        if not target_path.is_absolute():
            target_path = map_path.parent / target_path
        result[str(source).lower()] = str(target_path)
    return result


def probe_audio_metadata(path: Any) -> Dict[str, Any]:
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    opener = None
    if suffix in (".wav", ".wave", ".bwf"):
        opener = wave.open
    elif suffix in (".aif", ".aiff", ".aifc"):
        opener = aifc.open
    if opener is None:
        return {}

    try:
        with opener(str(file_path), "rb") as audio:
            sample_rate = int(audio.getframerate())
            channels = int(audio.getnchannels())
            frames = int(audio.getnframes())
    except (OSError, EOFError, wave.Error, aifc.Error):
        return {}
    return {
        "sample_rate": sample_rate,
        "channels": channels,
        "duration_seconds": frames / sample_rate if sample_rate > 0 else None,
    }


def media_metadata_mismatches(
    clip: Dict[str, Any], candidate_metadata: Dict[str, Any]
) -> List[Dict[str, Any]]:
    mismatches, _ = evaluate_media_metadata(clip, candidate_metadata)
    return mismatches


def evaluate_media_metadata(
    clip: Dict[str, Any], candidate_metadata: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    mismatches: List[Dict[str, Any]] = []
    expected_rate = clip.get("source_sample_rate")
    actual_rate = candidate_metadata.get("sample_rate")
    if expected_rate and actual_rate and abs(float(expected_rate) - float(actual_rate)) > 0.5:
        mismatches.append({
            "field": "sample_rate",
            "expected": expected_rate,
            "actual": actual_rate,
        })

    expected_channels = clip.get("source_channel_count")
    actual_channels = candidate_metadata.get("channels")
    if (
        expected_channels is not None
        and actual_channels is not None
        and int(expected_channels) != int(actual_channels)
    ):
        mismatches.append({
            "field": "channels",
            "expected": expected_channels,
            "actual": actual_channels,
        })

    actual_duration = candidate_metadata.get("duration_seconds")
    duration_candidates = list(clip.get("source_duration_candidates") or [])
    if not duration_candidates and clip.get("source_duration_seconds") is not None:
        duration_candidates = [{
            "seconds": clip["source_duration_seconds"],
            "basis": "source_duration_seconds",
        }]
    accepted_duration = None
    if duration_candidates and actual_duration is not None:
        tolerance = max(0.1, 2.0 / float(actual_rate or expected_rate or 1))
        accepted_duration = next(
            (
                duration
                for duration in duration_candidates
                if abs(float(duration["seconds"]) - float(actual_duration)) <= tolerance
            ),
            None,
        )
        if accepted_duration is None:
            mismatches.append({
                "field": "duration_seconds",
                "expected": [
                    {
                        "seconds": duration["seconds"],
                        "basis": duration.get("basis"),
                    }
                    for duration in duration_candidates
                ],
                "actual": actual_duration,
                "tolerance": tolerance,
            })
    return mismatches, accepted_duration


def media_expectation_key(clip: Dict[str, Any]) -> Tuple[Any, ...]:
    durations = tuple(
        (
            repr(duration.get("seconds")),
            repr(duration.get("basis")),
        )
        for duration in (clip.get("source_duration_candidates") or [])
    )
    return (
        repr(clip.get("source_sample_rate")),
        repr(clip.get("source_channel_count")),
        repr(clip.get("source_duration_seconds")),
        durations,
    )


def mapped_media_path(
    media_map: Dict[str, str], source_path: str
) -> Optional[str]:
    source = aaf_path_parts(source_path)
    name = source.name
    keys = (
        source_path.lower(),
        name.lower(),
        source.stem.lower(),
    )
    for key in keys:
        if key in media_map:
            return media_map[key]
    return None


def duration_fallback_event(
    clip: Dict[str, Any],
    accepted_duration: Optional[Dict[str, Any]],
    track_name: str,
    wanted: str,
    used: str,
    actual_seconds: Any,
) -> Optional[Dict[str, Any]]:
    durations = list(clip.get("source_duration_candidates") or [])
    if (
        accepted_duration is None
        or not durations
        or accepted_duration.get("basis") == durations[0].get("basis")
    ):
        return None
    return {
        "track": track_name,
        "wanted": wanted,
        "used": used,
        "accepted_basis": accepted_duration.get("basis"),
        "accepted_seconds": accepted_duration.get("seconds"),
        "rejected_basis": durations[0].get("basis"),
        "rejected_seconds": durations[0].get("seconds"),
        "actual_seconds": actual_seconds,
    }


def aggregate_duration_fallbacks(
    events: Iterable[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    aggregates: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for event in events:
        key = (
            event["wanted"],
            event["used"],
            event["accepted_basis"],
            event["rejected_basis"],
        )
        aggregate = aggregates.setdefault(key, {
            "wanted": event["wanted"],
            "used": event["used"],
            "accepted_basis": event["accepted_basis"],
            "accepted_seconds": event["accepted_seconds"],
            "rejected_basis": event["rejected_basis"],
            "rejected_seconds": event["rejected_seconds"],
            "actual_seconds": event["actual_seconds"],
            "items": 0,
            "tracks": [],
        })
        aggregate["items"] += 1
        if event["track"] not in aggregate["tracks"]:
            aggregate["tracks"].append(event["track"])
    return list(aggregates.values())


def aggregate_format_substitutions(
    events: Iterable[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    aggregates: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for event in events:
        key = (event["wanted"].lower(), os.path.normcase(event["used"]))
        aggregate = aggregates.setdefault(key, {
            "wanted": event["wanted"],
            "used": event["used"],
            "from_extension": event["from_extension"],
            "to_extension": event["to_extension"],
            "items": 0,
            "tracks": [],
            "reason": "audio_stream_replacement",
        })
        aggregate["items"] += 1
        if event["track"] not in aggregate["tracks"]:
            aggregate["tracks"].append(event["track"])
    return list(aggregates.values())


def apply_channel_override(
    clip: Dict[str, Any],
    override: Optional[int],
    channel_count: Any,
    source_name: str,
    track_name: str,
) -> bool:
    if override is None:
        return False
    if channel_count is not None and override > int(channel_count):
        raise ValueError(
            "Channel map selects channel {} for {!r} / {!r}, but the "
            "AAF source has {} channel(s).".format(
                override, source_name, track_name, channel_count
            )
        )
    channel_mode = reaper_channel_mode([override])
    if channel_mode == 0:
        raise ValueError(
            f"Channel map value {override} for {source_name!r} cannot be "
            "represented in REAPER."
        )
    clip["source_channels"] = [override]
    clip["channel_mode"] = channel_mode
    return True


def missing_media_entry(
    track_name: str, clip: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    source_path = str(clip.get("source_path") or "")
    if source_path and Path(source_path).exists():
        return None
    return {
        "track": track_name,
        "clip": clip["name"],
        "source_path": source_path,
        "reason": (
            "missing_file" if clip.get("has_locator", True) else "no_locator"
        ),
        "position_seconds": clip.get("position_seconds"),
        "length_seconds": clip.get("length_seconds"),
        "source_channels": clip.get("source_channels", []),
        "unresolved_references": clip.get("unresolved_references", []),
    }


def resolve_media(
    timeline: Timeline,
    media_roots: Optional[Iterable[Any]] = None,
    channel_map: Optional[Dict[str, Dict[str, int]]] = None,
    media_map: Optional[Dict[str, str]] = None,
) -> Timeline:
    """Repoint compatible media, apply validated overrides, retain offline clips."""
    root_paths = [Path(root) for root in media_roots or []]
    by_name, by_stem = index_media_roots(root_paths)
    channel_map = channel_map or {}
    media_map = media_map or {}

    relinked = by_stem_count = kept = remapped = explicitly_mapped = 0
    missing_media: List[Dict[str, Any]] = []
    stem_matches: List[Dict[str, Any]] = []
    ambiguous_matches: List[Dict[str, Any]] = []
    metadata_mismatches: List[Dict[str, Any]] = []
    duration_fallback_events: List[Dict[str, Any]] = []
    format_substitution_events: List[Dict[str, Any]] = []
    probe_cache: Dict[str, Dict[str, Any]] = {}
    normalized_path_cache: Dict[str, str] = {}
    compatibility_cache: Dict[
        Tuple[str, Tuple[Any, ...]],
        Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]],
    ] = {}

    def normalized_path_key(path: str) -> str:
        if path not in normalized_path_cache:
            normalized_path_cache[path] = os.path.normcase(str(Path(path).resolve()))
        return normalized_path_cache[path]

    def probe(path: str) -> Dict[str, Any]:
        key = normalized_path_key(path)
        if key not in probe_cache:
            probe_cache[key] = probe_audio_metadata(path)
        return probe_cache[key]

    def candidate_compatibility(
        candidate: str,
        clip: Dict[str, Any],
    ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        key = (normalized_path_key(candidate), media_expectation_key(clip))
        if key not in compatibility_cache:
            compatibility_cache[key] = evaluate_media_metadata(
                clip, probe(candidate)
            )
        return compatibility_cache[key]

    def record_duration_fallback(
        clip: Dict[str, Any],
        accepted_duration: Optional[Dict[str, Any]],
        track_name: str,
        wanted: str,
        used: str,
        actual_seconds: Any,
    ) -> None:
        fallback = duration_fallback_event(
            clip,
            accepted_duration,
            track_name,
            wanted,
            used,
            actual_seconds,
        )
        if fallback is not None:
            duration_fallback_events.append(fallback)

    def compatible_candidates(
        candidates: Iterable[str],
        clip: Dict[str, Any],
        track_name: str,
        wanted: str,
    ) -> List[str]:
        compatible: List[str] = []
        for candidate in candidates:
            candidate_metadata = probe(candidate)
            mismatches, accepted_duration = candidate_compatibility(candidate, clip)
            if mismatches:
                metadata_mismatches.append({
                    "track": track_name,
                    "wanted": wanted,
                    "candidate": candidate,
                    "mismatches": mismatches,
                })
            else:
                compatible.append(candidate)
                record_duration_fallback(
                    clip,
                    accepted_duration,
                    track_name,
                    wanted,
                    candidate,
                    candidate_metadata.get("duration_seconds"),
                )
        return compatible

    for track in timeline.get("tracks", []):
        for clip in track.get("clips", []):
            original_path = str(clip.get("source_path") or "")
            original_source = aaf_path_parts(original_path)
            name = original_source.name
            local = None
            matched_by_stem = False
            ambiguous_candidates: List[str] = []
            match_kind = "file_name"
            explicit = (
                mapped_media_path(media_map, original_path)
                if not clip.get("source_less")
                else None
            )
            if explicit:
                if not Path(explicit).is_file():
                    raise ValueError(
                        f"Media map target for {name!r} does not exist: {explicit}"
                    )
                mismatches, accepted_duration = candidate_compatibility(explicit, clip)
                if mismatches:
                    raise ValueError(
                        "Media map target for {!r} does not match AAF metadata: {}".format(
                            name,
                            ", ".join(
                                "{} expected {!r}, got {!r}".format(
                                    mismatch["field"],
                                    mismatch["expected"],
                                    mismatch["actual"],
                                )
                                for mismatch in mismatches
                            ),
                        )
                    )
                local = explicit
                explicitly_mapped += 1
                record_duration_fallback(
                    clip,
                    accepted_duration,
                    track["name"],
                    name,
                    explicit,
                    probe(explicit).get("duration_seconds"),
                )
            elif clip.get("has_locator", True):
                name_candidates = compatible_candidates(
                    by_name.get(name.lower(), []), clip, track["name"], name
                )
                local = name_candidates[0] if len(name_candidates) == 1 else None
                ambiguous_candidates = name_candidates if len(name_candidates) > 1 else []
                if not name_candidates:
                    stem_candidates = compatible_candidates(
                        by_stem.get(original_source.stem.lower(), []),
                        clip,
                        track["name"],
                        name,
                    )
                    local = stem_candidates[0] if len(stem_candidates) == 1 else None
                    matched_by_stem = local is not None
                    ambiguous_candidates = (
                        stem_candidates if len(stem_candidates) > 1 else []
                    )
                    match_kind = "stem"

            if ambiguous_candidates:
                ambiguous_matches.append({
                    "track": track["name"],
                    "wanted": name,
                    "match_kind": match_kind,
                    "candidates": ambiguous_candidates,
                })

            if local and local != clip["source_path"]:
                clip["original_source_path"] = clip["source_path"]
                clip["source_path"] = local
                relinked += 1
                if matched_by_stem:
                    by_stem_count += 1
                    clip["matched_by_stem"] = True
                    stem_matches.append({
                        "track": track["name"],
                        "wanted": name,
                        "used": Path(local).name,
                    })
                    from_extension = original_source.suffix.lower()
                    to_extension = Path(local).suffix.lower()
                    if from_extension != to_extension:
                        format_substitution_events.append({
                            "track": track["name"],
                            "wanted": name,
                            "used": local,
                            "from_extension": from_extension,
                            "to_extension": to_extension,
                        })

            local_metadata = (
                probe(str(clip["source_path"]))
                if Path(str(clip["source_path"])).is_file()
                else {}
            )
            override = channel_map.get(name.lower(), {}).get(track.get("name"))
            channel_count = (
                local_metadata.get("channels")
                or clip.get("source_channel_count")
            )
            if apply_channel_override(
                clip, override, channel_count, name, track["name"]
            ):
                remapped += 1

            missing = missing_media_entry(track["name"], clip)
            if missing is not None:
                missing_media.append(missing)
            else:
                kept += 1

    timeline["tracks"] = [track for track in timeline["tracks"] if track["clips"]]
    timeline["missing_media"] = missing_media

    timeline["media"] = {
        "search_roots": [str(root) for root in root_paths],
        "indexed_files": sum(len(candidates) for candidates in by_name.values()),
        "relinked": relinked,
        "relinked_by_stem": by_stem_count,
        "explicitly_mapped": explicitly_mapped,
        "stem_matches": stem_matches,
        "ambiguous": len(ambiguous_matches),
        "ambiguous_matches": ambiguous_matches,
        "metadata_mismatches": metadata_mismatches,
        "duration_fallbacks": aggregate_duration_fallbacks(
            duration_fallback_events
        ),
        "format_substitutions": aggregate_format_substitutions(
            format_substitution_events
        ),
        "online": kept,
        "offline": len(missing_media),
        "dropped_without_source": 0,
        "channel_overrides": remapped,
    }
    return timeline
