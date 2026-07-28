from __future__ import annotations

import json
import os
import re
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import aaf2
from aaf2 import components, mobslots


Timeline = Dict[str, Any]


def rate_to_float(rate: Any) -> float:
    if rate is None:
        return 0.0
    if isinstance(rate, (int, float)):
        return float(rate)
    numerator = getattr(rate, "numerator", None)
    denominator = getattr(rate, "denominator", None)
    if numerator is not None and denominator is not None:
        if int(denominator) == 0:
            return 0.0
        return float(Fraction(int(numerator), int(denominator)))
    text = str(rate)
    try:
        return float(Fraction(text))
    except (ValueError, ZeroDivisionError):
        return 0.0


def units_to_seconds(units: Any, edit_rate: Any) -> float:
    rate = rate_to_float(edit_rate)
    try:
        value = float(units or 0)
    except (TypeError, ValueError):
        return 0.0
    if rate <= 0:
        return 0.0
    return value / rate


def format_rpp_number(value: Any) -> str:
    number = float(value or 0.0)
    text = f"{number:.9f}".rstrip("0").rstrip(".")
    return text if text else "0"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    for index in range(1, 1000):
        candidate = path.with_name(f"{stem}_{index:03d}{suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Could not create a unique output path for {path}")


def default_output_paths(input_aaf: Path) -> Tuple[Path, Path]:
    base = input_aaf.with_name(f"{input_aaf.stem}_from_aaf")
    output_rpp = unique_path(base.with_suffix(".rpp"))
    report_path = output_rpp.with_suffix(".report.json")
    return output_rpp, report_path


def sanitize_name(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    if not text:
        return fallback
    return re.sub(r"[\r\n\t]+", " ", text)


def safe_filename_stem(value: Any, fallback: str) -> str:
    text = sanitize_name(value, fallback)
    text = re.sub(r'[<>:"/\\|?*]+', "_", text)
    text = text.strip(" .")
    return text or fallback


def rpp_quote(value: Any) -> str:
    text = str(value or "")
    text = text.replace("\\", "\\")
    text = text.replace('"', '\\"')
    return f'"{text}"'


def source_type_for_path(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in (".wav", ".wave", ".bwf"):
        return "WAVE"
    if ext in (".aif", ".aiff", ".aifc"):
        return "AIFF"
    if ext == ".flac":
        return "FLAC"
    if ext == ".mp3":
        return "MP3"
    if ext in (".ogg", ".oga"):
        return "VORBIS"
    if ext == ".opus":
        return "OPUS"
    if ext in (".mxf", ".mov", ".mp4", ".m4a", ".avi"):
        return "VIDEO"
    return "WAVE"


def new_rpp_guid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


def get_property_value(obj: Any, key: str, default: Any = None) -> Any:
    try:
        return obj[key].value
    except Exception:
        return default


def locator_urls_from_descriptor(descriptor: Any) -> List[str]:
    urls: List[str] = []
    if descriptor is None:
        return urls

    locators = get_property_value(descriptor, "Locator", []) or []
    for locator in locators:
        url = get_property_value(locator, "URLString")
        if url:
            urls.append(str(url))

    child_descriptors = get_property_value(descriptor, "FileDescriptors", []) or []
    for child in child_descriptors:
        urls.extend(locator_urls_from_descriptor(child))

    return urls


def file_url_to_path(value: str) -> str:
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme.lower() != "file":
        return unquote(value)

    path = url2pathname(parsed.path).replace("/", os.sep)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        path = f"//{parsed.netloc}{path}"
    if re.match(r"^[\\/][A-Za-z]:[\\/]", path):
        path = path[1:]
    return path


def first_linked_path_for_mob(mob: Any) -> Optional[str]:
    descriptor = getattr(mob, "descriptor", None)
    for url in locator_urls_from_descriptor(descriptor):
        path = file_url_to_path(url)
        if path:
            return path
    return None


def placeholder_path_for_clip(aaf_path: Path, clip_name: str) -> str:
    filename = safe_filename_stem(clip_name, "offline_media") + ".wav"
    return str(aaf_path.parent / "_AAF_OFFLINE_MEDIA" / filename)


def audio_slots_of(mob: Any) -> List[Any]:
    try:
        return [
            candidate
            for candidate in mob.slots
            if str(getattr(candidate, "media_kind", "")).lower() in ("sound", "audio")
        ]
    except Exception:
        return []


def physical_track_number(slot: Any) -> int:
    try:
        return int(get_property_value(slot, "PhysicalTrackNumber") or 0)
    except (TypeError, ValueError):
        return 0


def audio_slot_channel_index(mob: Any, slot: Any) -> Optional[int]:
    """Physical channel (1-based) that `slot` reads from its source file.

    AAF states this in PhysicalTrackNumber. Slot order is only a fallback for
    mobs that leave it at 0, which Premiere's Import* mobs do.
    """
    physical = physical_track_number(slot)
    if physical > 0:
        return physical

    slot_id = getattr(slot, "slot_id", None)
    for channel_index, candidate in enumerate(audio_slots_of(mob), 1):
        if candidate is slot or getattr(candidate, "slot_id", None) == slot_id:
            return channel_index
    return None


def audio_channel_count(mob: Any) -> Optional[int]:
    slots = audio_slots_of(mob)
    if not slots:
        return None
    highest = max([physical_track_number(candidate) for candidate in slots] + [len(slots)])
    return highest or None


def reaper_channel_mode(source_channels: List[int]) -> int:
    if len(source_channels) == 1 and 1 <= source_channels[0] <= 64:
        return source_channels[0] + 2
    if (
        len(source_channels) == 2
        and 1 <= source_channels[0] <= 64
        and source_channels[1] == source_channels[0] + 1
    ):
        return source_channels[0] + 66
    return 0


def sequence_component_at_time(sequence: Any, edit_unit: Any) -> Tuple[Any, Any]:
    component_index = sequence.index_at_time(edit_unit)
    for index, position, component in sequence.positions():
        if index == component_index:
            return position, component
    raise IndexError(f"No sequence component at edit unit {edit_unit}")


def resolve_source_clip(clip: Any, aaf_path: Path, warnings: List[Dict[str, Any]]) -> Dict[str, Any]:
    offset_seconds = 0.0
    current = clip
    current_name = sanitize_name(getattr(clip, "name", ""), "AAF clip")
    source_channel = None
    source_channel_count = None
    visited = set()

    while isinstance(current, components.SourceClip):
        mob = current.mob
        slot = source_clip_slot(current)
        if mob is not None and slot is None:
            warnings.append({
                "type": "source_slot_not_found",
                "mob": sanitize_name(getattr(mob, "name", ""), current_name),
                "slot_id": get_property_value(current, "SourceMobSlotID"),
            })
        if mob is None or slot is None:
            break

        offset_seconds += units_to_seconds(getattr(current, "start", 0), getattr(slot, "edit_rate", None))
        current_name = sanitize_name(getattr(mob, "name", current_name), current_name)
        mob_key = str(getattr(mob, "mob_id", id(mob)))
        if mob_key in visited:
            warnings.append({"type": "cyclic_source_reference", "mob": current_name})
            break
        visited.add(mob_key)

        channel_index = audio_slot_channel_index(mob, slot)
        if channel_index is not None:
            source_channel = channel_index
            source_channel_count = audio_channel_count(mob)

        descriptor_path = first_linked_path_for_mob(mob)
        if descriptor_path:
            return {
                "source_path": descriptor_path,
                "source_offset_seconds": offset_seconds,
                "source_mob": current_name,
                "source_channel": source_channel,
                "source_channel_count": source_channel_count,
                "has_locator": True,
            }

        segment = getattr(slot, "segment", None)
        if isinstance(segment, components.SourceClip):
            current = segment
            continue
        if isinstance(segment, components.Sequence):
            try:
                component_position, current = sequence_component_at_time(
                    segment,
                    getattr(current, "start", 0),
                )
                offset_seconds -= units_to_seconds(component_position, getattr(slot, "edit_rate", None))
                continue
            except Exception as exc:
                warnings.append({
                    "type": "source_sequence_resolution_failed",
                    "mob": current_name,
                    "message": str(exc),
                })
                break
        break

    return {
        "source_path": placeholder_path_for_clip(aaf_path, current_name),
        "source_offset_seconds": offset_seconds,
        "source_mob": current_name,
        "source_channel": source_channel,
        "source_channel_count": source_channel_count,
        "has_locator": False,
    }


def append_clip(
    track: Dict[str, Any],
    component: Any,
    position_units: Any,
    edit_rate: Any,
    aaf_path: Path,
    warnings: List[Dict[str, Any]],
    missing_media: List[Dict[str, Any]],
    length_units: Any = None,
    source_components: Optional[List[Any]] = None,
) -> Optional[Dict[str, Any]]:
    if length_units is None:
        length_units = getattr(component, "length", 0)
    length_seconds = units_to_seconds(length_units, edit_rate)
    if length_seconds <= 0:
        warnings.append({
            "type": "invalid_clip_length",
            "track": track["name"],
            "length": length_units,
        })
        return None

    components_to_resolve = source_components or [component]
    resolved_inputs = [
        resolve_source_clip(source_component, aaf_path, warnings)
        for source_component in components_to_resolve
    ]
    # Premiere emits a stereo channel combiner even for mono sources, pointing
    # the second input at a slot the mob does not have. Those inputs resolve to
    # nothing; drop them instead of letting them outvote the ones that worked.
    usable_inputs = [
        resolved_input for resolved_input in resolved_inputs if resolved_input["has_locator"]
    ] or resolved_inputs
    if len(usable_inputs) != len(resolved_inputs):
        warnings.append({
            "type": "operation_inputs_partially_resolved",
            "track": track["name"],
            "source_inputs": len(resolved_inputs),
            "usable_inputs": len(usable_inputs),
        })

    resolved = usable_inputs[0]
    source_path = resolved["source_path"]
    clip_name = sanitize_name(Path(source_path).name if source_path else resolved["source_mob"], "AAF clip")
    source_channels = [
        resolved_input["source_channel"]
        for resolved_input in usable_inputs
        if resolved_input.get("source_channel") is not None
    ]
    channel_mode = 0
    if len(source_channels) == len(usable_inputs):
        channel_mode = reaper_channel_mode(source_channels)
    if source_channels and channel_mode == 0:
        warnings.append({
            "type": "unsupported_source_channel_mapping",
            "track": track["name"],
            "clip": clip_name,
            "source_channels": source_channels,
        })
    if len(set(source_channels)) != len(source_channels):
        warnings.append({
            "type": "duplicate_source_channel",
            "track": track["name"],
            "clip": clip_name,
            "source_channels": source_channels,
        })

    source_references = {
        (
            resolved_input["source_path"],
            round(float(resolved_input["source_offset_seconds"]), 9),
        )
        for resolved_input in usable_inputs
    }
    if len(source_references) != 1:
        warnings.append({
            "type": "operation_inputs_resolve_differently",
            "track": track["name"],
            "clip": clip_name,
            "source_inputs": len(usable_inputs),
        })

    if not resolved["has_locator"]:
        missing_media.append({
            "track": track["name"],
            "clip": clip_name,
            "source_path": source_path,
            "reason": "no_locator",
        })
    elif source_path and not os.path.exists(source_path):
        missing_media.append({
            "track": track["name"],
            "clip": clip_name,
            "source_path": source_path,
            "reason": "missing_file",
        })

    clip = {
        "name": clip_name,
        "has_locator": resolved["has_locator"],
        "source_path": source_path,
        "position_seconds": units_to_seconds(position_units, edit_rate),
        "length_seconds": length_seconds,
        "source_offset_seconds": resolved["source_offset_seconds"],
        "source_mob": resolved["source_mob"],
        "source_channels": source_channels,
        "source_channel_count": resolved.get("source_channel_count"),
        "channel_mode": channel_mode,
        "media_kind": sanitize_name(getattr(component, "media_kind", ""), "sound"),
        "fade_in_seconds": 0.0,
        "fade_out_seconds": 0.0,
    }
    track["clips"].append(clip)
    return clip


def operation_group_source_clips(segment: Any) -> List[Any]:
    if isinstance(segment, components.SourceClip):
        return [segment]
    if not isinstance(segment, components.OperationGroup):
        return []

    source_clips: List[Any] = []
    for child in segment.segments:
        source_clips.extend(operation_group_source_clips(child))
    return source_clips


def operation_group_names(segment: Any) -> List[str]:
    if not isinstance(segment, components.OperationGroup):
        return []

    operation = getattr(segment, "operation", None)
    names = [sanitize_name(getattr(operation, "name", ""), "Unknown operation")]
    for child in segment.segments:
        names.extend(operation_group_names(child))
    return names


def source_clip_range_identity(clip: Any) -> Tuple[str, Any, Any]:
    """The source range an input reads, deliberately excluding the channel."""
    mob = getattr(clip, "mob", None)
    mob_id = str(getattr(mob, "mob_id", ""))
    return mob_id, getattr(clip, "start", None), getattr(clip, "length", None)


def source_clip_slot(clip: Any) -> Any:
    """`clip.slot` raises when the AAF names a slot its target mob lacks."""
    try:
        return clip.slot
    except Exception:
        return None


def source_clip_slot_id(clip: Any) -> Any:
    """Which channel of that range the input points at."""
    return getattr(source_clip_slot(clip), "slot_id", None)


def source_clip_identity(clip: Any) -> Tuple[str, Any, Any, Any]:
    """Full identity of an input: range plus channel.

    A channel combiner feeds one range through several slots, so the range
    alone cannot tell "same input twice" apart from "two channels of one
    file" - the slot id has to be part of the identity.
    """
    mob_id, start, length = source_clip_range_identity(clip)
    return mob_id, source_clip_slot_id(clip), start, length


def unwrap_operation_group(
    track: Dict[str, Any],
    component: Any,
    position_units: Any,
    edit_rate: Any,
    unsupported: List[Dict[str, Any]],
) -> Optional[List[Any]]:
    source_clips = operation_group_source_clips(component)
    ranges = {source_clip_range_identity(clip) for clip in source_clips}
    slot_ids = [source_clip_slot_id(clip) for clip in source_clips]
    report_entry = {
        "track": track["name"],
        "component": "OperationGroup",
        "position_seconds": units_to_seconds(position_units, edit_rate),
        "length_seconds": units_to_seconds(getattr(component, "length", 0), edit_rate),
        "operations": operation_group_names(component),
        "source_inputs": len(source_clips),
        "source_slots": slot_ids,
    }

    if not source_clips:
        report_entry["reason"] = "no_source_clip"
        unsupported.append(report_entry)
        return None
    if len(ranges) != 1:
        report_entry["reason"] = "ambiguous_source_clips"
        unsupported.append(report_entry)
        return None
    if len(set(slot_ids)) != len(slot_ids):
        report_entry["duplicate_source_slots"] = True

    report_entry["reason"] = "effects_ignored"
    unsupported.append(report_entry)
    return source_clips


def unwrap_track_operation(segment: Any, max_depth: int = 8) -> Tuple[Optional[Any], List[str]]:
    """Peel a track-level effect off a slot's segment.

    Premiere wraps a whole track in an OperationGroup - a pan or a gain applied
    to the track rather than to a clip - and the timeline lives in its single
    input. A group with several inputs at this level is not a track effect, so
    it is left alone rather than guessed at.
    """
    operations: List[str] = []
    while isinstance(segment, components.OperationGroup) and max_depth > 0:
        operation = getattr(segment, "operation", None)
        operations.append(sanitize_name(getattr(operation, "name", ""), "Unknown operation"))
        inputs = list(segment.segments)
        if len(inputs) != 1:
            return None, operations
        segment = inputs[0]
        max_depth -= 1
    return segment, operations


def extract_sequence_components(
    track: Dict[str, Any],
    sequence: Any,
    edit_rate: Any,
    aaf_path: Path,
    warnings: List[Dict[str, Any]],
    unsupported: List[Dict[str, Any]],
    missing_media: List[Dict[str, Any]],
    transitions: List[Dict[str, Any]],
) -> None:
    # A Transition sits between the two clips it blends and makes them overlap
    # by its own length. Sequence.positions() already subtracts that overlap,
    # so the clip positions are right and only the crossfade has to be drawn:
    # a fade-out on the outgoing clip, a fade-in on the incoming one.
    previous_clip: Optional[Dict[str, Any]] = None
    pending_fade_in = 0.0

    for _index, position_units, component in sequence.positions():
        if isinstance(component, components.Transition):
            fade_seconds = units_to_seconds(getattr(component, "length", 0), edit_rate)
            transitions.append({
                "track": track["name"],
                "position_seconds": units_to_seconds(position_units, edit_rate),
                "length_seconds": fade_seconds,
                "applied": fade_seconds > 0,
            })
            if fade_seconds > 0:
                if previous_clip is not None:
                    previous_clip["fade_out_seconds"] = max(
                        previous_clip["fade_out_seconds"], fade_seconds
                    )
                pending_fade_in = max(pending_fade_in, fade_seconds)
            continue

        if isinstance(component, components.Filler):
            previous_clip = None
            pending_fade_in = 0.0
            continue

        clip = None
        if isinstance(component, components.SourceClip):
            clip = append_clip(
                track, component, position_units, edit_rate, aaf_path, warnings, missing_media
            )
        elif isinstance(component, components.OperationGroup):
            source_clips = unwrap_operation_group(
                track,
                component,
                position_units,
                edit_rate,
                unsupported,
            )
            if source_clips is not None:
                clip = append_clip(
                    track,
                    source_clips[0],
                    position_units,
                    edit_rate,
                    aaf_path,
                    warnings,
                    missing_media,
                    length_units=getattr(component, "length", 0),
                    source_components=source_clips,
                )
        else:
            unsupported.append({
                "track": track["name"],
                "component": component.__class__.__name__,
                "position_seconds": units_to_seconds(position_units, edit_rate),
                "length_seconds": units_to_seconds(getattr(component, "length", 0), edit_rate),
            })
            previous_clip = None
            pending_fade_in = 0.0
            continue

        if clip is not None:
            clip["fade_in_seconds"] = max(clip["fade_in_seconds"], pending_fade_in)
        pending_fade_in = 0.0
        previous_clip = clip


ALL_COMPOSITIONS = "all"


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

    Accepts "all", a 1-based index, or a composition name.
    """
    names = [composition_name(composition, index) for index, composition in enumerate(compositions, 1)]
    pairs = list(zip(names, compositions))

    text = str(selector if selector is not None else ALL_COMPOSITIONS).strip()
    if not text or text.lower() == ALL_COMPOSITIONS:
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


def extract_composition_tracks(
    composition: Any,
    name: str,
    input_aaf: Path,
    warnings: List[Dict[str, Any]],
    unsupported: List[Dict[str, Any]],
    missing_media: List[Dict[str, Any]],
    transitions: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []

    for slot_index, slot in enumerate(composition.slots, 1):
        media_kind = sanitize_name(getattr(slot, "media_kind", ""), "").lower()
        if media_kind and media_kind not in ("sound", "audio"):
            unsupported.append({
                "composition": name,
                "track": sanitize_name(getattr(slot, "name", ""), f"Slot {slot_index}"),
                "component": "non_audio_slot",
                "media_kind": media_kind,
            })
            continue
        if not isinstance(slot, mobslots.TimelineMobSlot):
            unsupported.append({
                "composition": name,
                "track": sanitize_name(getattr(slot, "name", ""), f"Slot {slot_index}"),
                "component": slot.__class__.__name__,
            })
            continue

        edit_rate = getattr(slot, "edit_rate", None)
        if rate_to_float(edit_rate) <= 0:
            warnings.append({
                "type": "invalid_edit_rate",
                "composition": name,
                "slot": slot_index,
                "edit_rate": str(edit_rate),
            })
            continue

        track = {
            "name": sanitize_name(getattr(slot, "name", ""), f"AAF Track {slot_index}"),
            "composition": name,
            "slot_id": getattr(slot, "slot_id", slot_index),
            "edit_rate": str(edit_rate),
            "clips": [],
        }
        segment = getattr(slot, "segment", None)
        if isinstance(segment, components.OperationGroup):
            inner, operations = unwrap_track_operation(segment)
            unsupported.append({
                "composition": name,
                "track": track["name"],
                "component": "track_operation",
                "operations": operations,
                "reason": "effects_ignored" if inner is not None else "ambiguous_track_operation",
            })
            segment = inner

        if isinstance(segment, components.Sequence):
            extract_sequence_components(
                track,
                segment,
                edit_rate,
                input_aaf,
                warnings,
                unsupported,
                missing_media,
                transitions,
            )
        elif isinstance(segment, components.SourceClip):
            append_clip(track, segment, 0, edit_rate, input_aaf, warnings, missing_media)
        elif isinstance(segment, components.Filler):
            pass
        else:
            unsupported.append({
                "composition": name,
                "track": track["name"],
                "component": segment.__class__.__name__ if segment else "None",
            })

        if track["clips"]:
            tracks.append(track)

    return tracks


def aaf_to_timeline(
    input_aaf: Path,
    composition: Any = ALL_COMPOSITIONS,
    media_roots: Optional[Iterable[Any]] = None,
    channel_map: Optional[Dict[str, Dict[str, int]]] = None,
) -> Timeline:
    input_aaf = Path(input_aaf)
    warnings: List[Dict[str, Any]] = []
    unsupported: List[Dict[str, Any]] = []
    missing_media: List[Dict[str, Any]] = []
    transitions: List[Dict[str, Any]] = []
    tracks: List[Dict[str, Any]] = []

    with aaf2.open(str(input_aaf), "r") as aaf_file:
        compositions = iter_top_level_compositions(aaf_file)
        if not compositions:
            raise RuntimeError("No composition mobs were found in the AAF.")

        available = composition_names(aaf_file)
        selected = select_compositions(compositions, composition)
        skipped = [name for name in available if name not in {n for n, _ in selected}]
        if skipped:
            warnings.append({
                "type": "compositions_skipped",
                "converted": [name for name, _ in selected],
                "skipped": skipped,
            })

        for name, mob in selected:
            tracks.extend(
                extract_composition_tracks(
                    mob, name, input_aaf, warnings, unsupported, missing_media, transitions
                )
            )

    timeline = {
        "version": 3,
        "input_aaf": str(input_aaf),
        "composition": ", ".join(name for name, _ in selected),
        "compositions": [name for name, _ in selected],
        "available_compositions": available,
        "tracks": tracks,
        "warnings": warnings,
        "unsupported": unsupported,
        "missing_media": missing_media,
        "transitions": transitions,
    }
    return resolve_media(timeline, media_roots, channel_map)


AUDIO_SUFFIXES = (".wav", ".wave", ".bwf", ".aif", ".aiff", ".aifc", ".flac", ".mp3", ".m4a")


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

    def add_candidate(index: Dict[str, List[str]], key: str, full_path: str) -> None:
        candidates = index.setdefault(key, [])
        normalized = os.path.normcase(os.path.abspath(full_path))
        if all(os.path.normcase(os.path.abspath(candidate)) != normalized for candidate in candidates):
            candidates.append(full_path)

    for root in media_roots or []:
        root_path = Path(root)
        if not root_path.is_dir():
            continue
        for dirpath, dirs, files in os.walk(str(root_path)):
            dirs.sort(key=str.lower)
            for name in sorted(files, key=str.lower):
                full = os.path.join(dirpath, name)
                add_candidate(by_name, name.lower(), full)
                stem, suffix = os.path.splitext(name)
                if suffix.lower() in AUDIO_SUFFIXES:
                    add_candidate(by_stem, stem.lower(), full)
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
    return {
        str(source).lower(): {str(track): int(channel) for track, channel in mapping.items()}
        for source, mapping in raw.items()
    }


def resolve_media(
    timeline: Timeline,
    media_roots: Optional[Iterable[Any]] = None,
    channel_map: Optional[Dict[str, Dict[str, int]]] = None,
) -> Timeline:
    """Repoint unambiguous media, apply channel overrides, retain offline clips."""
    by_name, by_stem = index_media_roots(media_roots)
    channel_map = channel_map or {}

    relinked = by_stem_count = kept = remapped = 0
    missing_media: List[Dict[str, Any]] = []
    stem_matches: List[Dict[str, Any]] = []
    ambiguous_matches: List[Dict[str, Any]] = []

    for track in timeline.get("tracks", []):
        surviving: List[Dict[str, Any]] = []
        for clip in track.get("clips", []):
            name = os.path.basename(str(clip.get("source_path") or ""))
            local = None
            matched_by_stem = False
            ambiguous_candidates: List[str] = []
            match_kind = "file_name"
            if clip.get("has_locator", True):
                name_candidates = by_name.get(name.lower(), [])
                local = name_candidates[0] if len(name_candidates) == 1 else None
                ambiguous_candidates = name_candidates if len(name_candidates) > 1 else []
                if not name_candidates:
                    stem_candidates = by_stem.get(os.path.splitext(name)[0].lower(), [])
                    local = stem_candidates[0] if len(stem_candidates) == 1 else None
                    matched_by_stem = local is not None
                    ambiguous_candidates = stem_candidates if len(stem_candidates) > 1 else []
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
                        "used": os.path.basename(local),
                    })

            override = channel_map.get(name.lower(), {}).get(track.get("name"))
            if override:
                clip["source_channels"] = [override]
                clip["channel_mode"] = reaper_channel_mode([override])
                remapped += 1

            if os.path.exists(clip["source_path"]):
                kept += 1
            else:
                missing_media.append({
                    "track": track["name"],
                    "clip": clip["name"],
                    "source_path": clip["source_path"],
                    "reason": (
                        "missing_file"
                        if clip.get("has_locator", True)
                        else "no_locator"
                    ),
                })
            surviving.append(clip)
        track["clips"] = surviving

    timeline["tracks"] = [track for track in timeline["tracks"] if track["clips"]]
    timeline["missing_media"] = missing_media
    indexed_files = {
        candidate
        for candidates in by_name.values()
        for candidate in candidates
    }
    timeline["media"] = {
        "indexed_files": len(indexed_files),
        "relinked": relinked,
        "relinked_by_stem": by_stem_count,
        "stem_matches": stem_matches,
        "ambiguous": len(ambiguous_matches),
        "ambiguous_matches": ambiguous_matches,
        "online": kept,
        "offline": len(missing_media),
        "dropped_without_source": 0,
        "channel_overrides": remapped,
    }
    return timeline


def sorted_tracks(timeline: Timeline) -> Iterable[Dict[str, Any]]:
    return timeline.get("tracks", [])


def group_tracks_by_composition(tracks: Iterable[Dict[str, Any]]) -> List[Tuple[Any, List[Dict[str, Any]]]]:
    groups: List[Tuple[Any, List[Dict[str, Any]]]] = []
    for track in tracks:
        name = track.get("composition")
        if not groups or groups[-1][0] != name:
            groups.append((name, []))
        groups[-1][1].append(track)
    return groups


def track_header_lines(name: Any, isbus: str) -> List[str]:
    track_guid = new_rpp_guid()
    return [
        f"  <TRACK {track_guid}",
        f"    NAME {rpp_quote(name)}",
        "    PEAKCOL 16576",
        "    BEAT -1",
        "    AUTOMODE 0",
        "    VOLPAN 1 0 -1 -1 1",
        "    MUTESOLO 0 0 0",
        "    IPHASE 0",
        "    PLAYOFFS 0 1",
        f"    ISBUS {isbus}",
        "    BUSCOMP 0 0 0 0 0",
        "    SHOWINMIX 1 0.6667 0.5 1 0.5 -1 -1 -1",
        "    FREEMODE 0",
        "    SEL 0",
        "    REC 0 0 1 0 0 0 0 0",
        "    VU 2",
        "    TRACKHEIGHT 0 0 0 0 0 0",
        "    INQ 0 0 0 0.5 100 0 0 100",
        "    NCHAN 2",
        "    FX 1",
        f"    TRACKID {track_guid}",
        "    PERF 0",
        "    MIDIOUT -1",
        "    MAINSEND 1 0",
    ]


def write_rpp(timeline: Timeline, output_rpp: Path) -> None:
    output_rpp = Path(output_rpp)
    lines: List[str] = [
        '<REAPER_PROJECT 0.1 "7.0/win64" 0',
        "  RIPPLE 0",
        "  GROUPOVERRIDE 0 0 0",
        "  AUTOXFADE 1",
        "  ENVATTACH 1",
        "  PANMODE 3",
        "  CURSOR 0",
        "  ZOOM 100 0 0",
        "  VZOOMEX 6 0",
        "  USE_REC_CFG 0",
        "  RECMODE 1",
        "  LOOP 0",
        "  LOOPGRAN 0 4",
        '  RECORD_PATH "" ""',
        "  <RECORD_CFG",
        "  >",
    ]

    item_index = 1
    groups = group_tracks_by_composition(sorted_tracks(timeline))
    # More than one composition means unrelated timelines in one project, so
    # each gets its own folder. Every composition starts at 0:00 - offsetting
    # them against each other would invent an arrangement the AAF never stated.
    use_folders = len(groups) > 1

    for group_name, group_tracks in groups:
        if use_folders:
            lines.extend(track_header_lines(group_name or "Composition", "1 1"))
            lines.append("  >")

        for track_position, track in enumerate(group_tracks, 1):
            is_last_child = use_folders and track_position == len(group_tracks)
            lines.extend(
                track_header_lines(track.get("name", "AAF Track"), "2 -1" if is_last_child else "0 0")
            )

            for clip in track.get("clips", []):
                source_path = str(clip.get("source_path") or "")
                source_type = source_type_for_path(source_path)
                item_name = sanitize_name(clip.get("name"), Path(source_path).name or "AAF clip")
                fade_in = format_rpp_number(clip.get("fade_in_seconds"))
                fade_out = format_rpp_number(clip.get("fade_out_seconds"))
                lines.extend([
                    "    <ITEM",
                    f"      POSITION {format_rpp_number(clip.get('position_seconds'))}",
                    "      SNAPOFFS 0",
                    f"      LENGTH {format_rpp_number(clip.get('length_seconds'))}",
                    "      LOOP 1",
                    "      ALLTAKES 0",
                    f"      FADEIN 1 {fade_in} 0 1 0 0 0",
                    f"      FADEOUT 1 {fade_out} 0 1 0 0 0",
                    "      MUTE 0 0",
                    "      SEL 0",
                    f"      IGUID {new_rpp_guid()}",
                    f"      IID {item_index}",
                    f"      NAME {rpp_quote(item_name)}",
                    "      VOLPAN 1 0 1 -1",
                    f"      SOFFS {format_rpp_number(clip.get('source_offset_seconds'))}",
                    "      PLAYRATE 1 1 0 -1 0 0.0025",
                    f"      CHANMODE {int(clip.get('channel_mode', 0))}",
                    f"      GUID {new_rpp_guid()}",
                    f"      <SOURCE {source_type}",
                    f"        FILE {rpp_quote(source_path)}",
                    "      >",
                    "    >",
                ])
                item_index += 1

            lines.append("  >")

    lines.append(">")
    output_rpp.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_report(timeline: Timeline, output_rpp: Path) -> Dict[str, Any]:
    tracks = timeline.get("tracks", [])
    item_count = sum(len(track.get("clips", [])) for track in tracks)
    transitions = timeline.get("transitions", [])
    return {
        "input_aaf": timeline.get("input_aaf"),
        "output_rpp": str(output_rpp),
        "composition": timeline.get("composition"),
        "compositions": timeline.get("compositions", []),
        "available_compositions": timeline.get("available_compositions", []),
        "tracks": len(tracks),
        "items": item_count,
        "transitions": len(transitions),
        "transitions_as_fades": sum(1 for entry in transitions if entry.get("applied")),
        "media": timeline.get("media", {}),
        "warnings": timeline.get("warnings", []),
        "unsupported": timeline.get("unsupported", []),
        "missing_media": timeline.get("missing_media", []),
    }


def convert_aaf_to_rpp(
    input_aaf: Path,
    output_rpp: Optional[Path] = None,
    report_path: Optional[Path] = None,
    composition: Any = ALL_COMPOSITIONS,
    media_roots: Optional[Iterable[Any]] = None,
    channel_map: Optional[Dict[str, Dict[str, int]]] = None,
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
    timeline = aaf_to_timeline(input_aaf, composition, media_roots, channel_map)
    write_rpp(timeline, output_rpp)
    report = build_report(timeline, output_rpp)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report["report"] = str(report_path)
    return report
