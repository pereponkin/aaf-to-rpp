from __future__ import annotations

import math
import os
import re
from fractions import Fraction
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import aaf2
from aaf2 import components, mobslots

from aaf_reader import (
    AUTO_COMPOSITION,
    composition_name,
    iter_top_level_compositions,
    sanitize_name,
    select_compositions,
)


Timeline = Dict[str, Any]
CacheKey = Tuple[str, str]
AUDIO_MEDIA_KINDS = {"audio", "sound", "legacysound"}


class AAFMetadataCache:
    """Keep immutable pyaaf2 lookups local to one open AAF conversion."""

    def __init__(self) -> None:
        self.audio_slots: Dict[CacheKey, List[Any]] = {}
        self.audio_channel_counts: Dict[CacheKey, Optional[int]] = {}
        self.linked_paths: Dict[CacheKey, Optional[str]] = {}
        self.source_metadata: Dict[Tuple[CacheKey, Any], Dict[str, Any]] = {}
        self.operation_details: Dict[CacheKey, Tuple[str, bool]] = {}
        self.parameter_details: Dict[Tuple[str, CacheKey], Dict[str, Any]] = {}
        self.interpolation_names: Dict[CacheKey, str] = {}


def aaf_cache_key(obj: Any) -> CacheKey:
    if obj is None:
        return "none", ""
    for attribute in ("mob_id", "instance_id", "auid", "uuid"):
        try:
            value = getattr(obj, attribute, None)
        except Exception:
            continue
        if value is not None:
            return attribute, str(value)
    return "object", str(id(obj))


def slot_cache_key(mob: Any, slot: Any) -> Tuple[CacheKey, Any]:
    slot_id = getattr(slot, "slot_id", None)
    return aaf_cache_key(mob), slot_id if slot_id is not None else id(slot)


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


def get_property_value(obj: Any, key: str, default: Any = None) -> Any:
    """Read an optional pyaaf2 property, tolerating malformed payloads."""
    try:
        return obj.getvalue(key, default)
    except Exception:
        return default


def locator_urls_from_descriptor(descriptor: Any) -> List[str]:
    urls: List[str] = []
    if descriptor is None:
        return urls

    try:
        locators = descriptor.locator
    except KeyError:
        locators = []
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

    decoded_path = unquote(parsed.path)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return str(PureWindowsPath(f"//{parsed.netloc}{decoded_path}"))

    if re.match(r"^/[A-Za-z]:/", decoded_path):
        return str(PureWindowsPath(decoded_path[1:]))
    return url2pathname(decoded_path)


def first_linked_path_for_mob(
    mob: Any, cache: Optional[AAFMetadataCache] = None
) -> Optional[str]:
    key = aaf_cache_key(mob)
    if cache is not None and key in cache.linked_paths:
        return cache.linked_paths[key]

    descriptor = getattr(mob, "descriptor", None)
    for url in locator_urls_from_descriptor(descriptor):
        path = file_url_to_path(url)
        if path:
            if cache is not None:
                cache.linked_paths[key] = path
            return path
    if cache is not None:
        cache.linked_paths[key] = None
    return None


def audio_descriptor_for_slot(descriptor: Any, slot: Any) -> Any:
    if descriptor is None:
        return None
    media_kind = str(getattr(slot, "media_kind", "")).lower()
    if media_kind not in AUDIO_MEDIA_KINDS:
        return descriptor

    children = get_property_value(descriptor, "FileDescriptors", []) or []
    audio_children = [
        child
        for child in children
        if (
            child.__class__.__name__.lower()
            in {
                "aifcdescriptor",
                "pcmdescriptor",
                "sounddescriptor",
                "wavedescriptor",
            }
            or get_property_value(child, "AudioSamplingRate") is not None
            or get_property_value(child, "Channels") is not None
        )
    ]
    return audio_children[0] if audio_children else descriptor


def source_media_metadata(
    mob: Any,
    slot: Any,
    cache: Optional[AAFMetadataCache] = None,
) -> Dict[str, Any]:
    key = slot_cache_key(mob, slot)
    if cache is not None and key in cache.source_metadata:
        return cache.source_metadata[key]

    parent_descriptor = getattr(mob, "descriptor", None)
    descriptor = audio_descriptor_for_slot(parent_descriptor, slot)
    sample_rate = rate_to_float(
        get_property_value(
            descriptor,
            "AudioSamplingRate",
            get_property_value(descriptor, "SampleRate"),
        )
    )
    descriptor_length = get_property_value(descriptor, "Length")
    channel_count = get_property_value(descriptor, "Channels")

    if sample_rate <= 0:
        sample_rate = rate_to_float(getattr(slot, "edit_rate", None))

    duration_candidates: List[Dict[str, Any]] = []

    def add_duration(units: Any, rate: Any, basis: str) -> None:
        seconds = units_to_seconds(units, rate)
        if seconds <= 0:
            return
        if any(
            abs(float(candidate["seconds"]) - seconds) < 1e-9
            for candidate in duration_candidates
        ):
            return
        duration_candidates.append({"seconds": seconds, "basis": basis})

    add_duration(
        descriptor_length,
        sample_rate,
        "descriptor_length/sample_rate",
    )
    slot_segment = getattr(slot, "segment", None)
    add_duration(
        getattr(slot_segment, "length", None),
        getattr(slot, "edit_rate", None),
        "source_slot_length/edit_rate",
    )

    try:
        descriptor_channels = int(channel_count) if channel_count is not None else None
    except (TypeError, ValueError):
        descriptor_channels = None

    metadata = {
        "source_sample_rate": sample_rate or None,
        "source_duration_seconds": (
            duration_candidates[0]["seconds"] if duration_candidates else None
        ),
        "source_duration_candidates": duration_candidates,
        "source_channel_count": descriptor_channels or audio_channel_count(mob, cache),
        "source_descriptor_class": (
            descriptor.__class__.__name__ if descriptor is not None else None
        ),
    }
    if cache is not None:
        cache.source_metadata[key] = metadata
    return metadata


def audio_slots_of(
    mob: Any, cache: Optional[AAFMetadataCache] = None
) -> List[Any]:
    key = aaf_cache_key(mob)
    if cache is not None and key in cache.audio_slots:
        return cache.audio_slots[key]
    try:
        slots = [
            candidate
            for candidate in mob.slots
            if str(getattr(candidate, "media_kind", "")).lower() in AUDIO_MEDIA_KINDS
        ]
    except KeyError:
        slots = []
    if cache is not None:
        cache.audio_slots[key] = slots
    return slots


def physical_track_number(slot: Any) -> int:
    try:
        return int(get_property_value(slot, "PhysicalTrackNumber") or 0)
    except (TypeError, ValueError):
        return 0


def audio_slot_channel_index(
    mob: Any,
    slot: Any,
    cache: Optional[AAFMetadataCache] = None,
) -> Optional[int]:
    """Physical channel (1-based) that `slot` reads from its source file.

    AAF states this in PhysicalTrackNumber. Slot order is only a fallback for
    mobs that leave it at 0, which Premiere's Import* mobs do.
    """
    physical = physical_track_number(slot)
    if physical > 0:
        return physical

    slot_id = getattr(slot, "slot_id", None)
    for channel_index, candidate in enumerate(audio_slots_of(mob, cache), 1):
        if candidate is slot or getattr(candidate, "slot_id", None) == slot_id:
            return channel_index
    return None


def audio_channel_count(
    mob: Any, cache: Optional[AAFMetadataCache] = None
) -> Optional[int]:
    key = aaf_cache_key(mob)
    if cache is not None and key in cache.audio_channel_counts:
        return cache.audio_channel_counts[key]

    slots = audio_slots_of(mob, cache)
    if not slots:
        if cache is not None:
            cache.audio_channel_counts[key] = None
        return None
    highest = max([physical_track_number(candidate) for candidate in slots] + [len(slots)])
    result = highest or None
    if cache is not None:
        cache.audio_channel_counts[key] = result
    return result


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


def resolve_source_clip(
    clip: Any,
    containing_edit_rate: Any,
    warnings: List[Dict[str, Any]],
    cache: Optional[AAFMetadataCache] = None,
) -> Dict[str, Any]:
    offset_seconds = 0.0
    current = clip
    current_edit_rate = containing_edit_rate
    current_name = sanitize_name(getattr(clip, "name", ""), "AAF clip")
    source_channel = None
    source_channel_count = None
    source_reference = None
    visited = set()
    unresolved_reference = None

    while isinstance(current, components.SourceClip):
        mob = current.mob
        if current is clip and mob is not None:
            source_reference = {
                "mob_id": str(mob.mob_id),
                "mob_name": getattr(mob, "name", None),
                "slot_id": current.slot_id,
            }
        slot = source_clip_slot(current)
        if mob is not None and slot is None:
            warnings.append({
                "type": "source_slot_not_found",
                "mob": sanitize_name(getattr(mob, "name", ""), current_name),
                "slot_id": getattr(current, "slot_id", None),
            })
        if mob is None or slot is None:
            start_units = getattr(current, "start", 0)
            start_seconds = units_to_seconds(start_units, current_edit_rate)
            offset_seconds += start_seconds
            requested_slot = getattr(current, "slot_id", None)
            try:
                requested_slot = int(requested_slot)
            except (TypeError, ValueError):
                requested_slot = None
            if mob is None and requested_slot and requested_slot > 0:
                source_channel = requested_slot
            unresolved_reference = {
                "mob_id": str(getattr(current, "mob_id", "")),
                "slot_id": requested_slot,
                "start_units": start_units,
                "edit_rate": str(current_edit_rate),
                "start_seconds": start_seconds,
                "reason": (
                    "null_source_mob"
                    if mob is None
                    else "source_slot_not_found"
                ),
            }
            break

        current_start_seconds = units_to_seconds(
            getattr(current, "start", 0), current_edit_rate
        )
        offset_seconds += current_start_seconds
        current_name = sanitize_name(getattr(mob, "name", current_name), current_name)
        mob_key = str(getattr(mob, "mob_id", id(mob)))
        if mob_key in visited:
            warnings.append({"type": "cyclic_source_reference", "mob": current_name})
            break
        visited.add(mob_key)

        channel_index = audio_slot_channel_index(mob, slot, cache)
        if channel_index is not None:
            source_channel = channel_index
            source_channel_count = audio_channel_count(mob, cache)

        descriptor_path = first_linked_path_for_mob(mob, cache)
        if descriptor_path:
            metadata = source_media_metadata(mob, slot, cache)
            return {
                "source_path": descriptor_path,
                "source_offset_seconds": offset_seconds,
                "source_mob": current_name,
                "source_channel": source_channel,
                "source_channel_count": (
                    metadata["source_channel_count"] or source_channel_count
                ),
                "source_sample_rate": metadata["source_sample_rate"],
                "source_duration_seconds": metadata["source_duration_seconds"],
                "source_duration_candidates": metadata[
                    "source_duration_candidates"
                ],
                "source_descriptor_class": metadata["source_descriptor_class"],
                "source_reference": source_reference,
                "has_locator": True,
                "source_less": False,
            }

        segment = getattr(slot, "segment", None)
        if isinstance(segment, components.SourceClip):
            current = segment
            current_edit_rate = getattr(slot, "edit_rate", None)
            continue
        if isinstance(segment, components.Sequence):
            try:
                target_edit_rate = getattr(slot, "edit_rate", None)
                target_position = current_start_seconds * rate_to_float(target_edit_rate)
                component_position, current = sequence_component_at_time(
                    segment,
                    target_position,
                )
                offset_seconds -= units_to_seconds(component_position, target_edit_rate)
                current_edit_rate = target_edit_rate
                continue
            except (IndexError, TypeError, ValueError) as exc:
                warnings.append({
                    "type": "source_sequence_resolution_failed",
                    "mob": current_name,
                    "message": str(exc),
                })
                break
        break

    return {
        "source_path": "",
        "source_offset_seconds": offset_seconds,
        "source_mob": current_name,
        "source_channel": source_channel,
        "source_channel_count": source_channel_count,
        "source_sample_rate": None,
        "source_duration_seconds": None,
        "source_duration_candidates": [],
        "source_descriptor_class": None,
        "source_reference": source_reference,
        "has_locator": False,
        "source_less": True,
        "unresolved_reference": unresolved_reference,
    }


def aaf_clip_color(component: Any) -> Optional[Tuple[int, int, int]]:
    """Read the 16-bit RGB tags on this edit, independent of its media path."""
    tags = get_property_value(component, "ComponentAttributeList")
    if not tags:
        return None
    names = ("_COLOR_R", "_COLOR_G", "_COLOR_B")
    channels = {}
    for tag in tags:
        name = get_property_value(tag, "Name")
        if name in names:
            value = get_property_value(tag, "Value")
            if type(value) is not int or not 0 <= value <= 65535:
                return None
            channels[name] = round(value / 257)
    if len(channels) != 3:
        return None
    return channels["_COLOR_R"], channels["_COLOR_G"], channels["_COLOR_B"]


def append_clip(
    track: Dict[str, Any],
    component: Any,
    position_units: Any,
    edit_rate: Any,
    warnings: List[Dict[str, Any]],
    missing_media: List[Dict[str, Any]],
    length_units: Any = None,
    source_components: Optional[List[Any]] = None,
    cache: Optional[AAFMetadataCache] = None,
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
        resolve_source_clip(source_component, edit_rate, warnings, cache)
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
    source_less = not any(
        resolved_input.get("has_locator") for resolved_input in usable_inputs
    )
    unresolved_references = [
        resolved_input["unresolved_reference"]
        for resolved_input in usable_inputs
        if resolved_input.get("unresolved_reference")
    ]
    clip_name = sanitize_name(
        Path(source_path).name if source_path else resolved["source_mob"],
        "AAF clip",
    )
    if source_less:
        slots = sorted({
            reference["slot_id"]
            for reference in unresolved_references
            if reference.get("slot_id") is not None
        })
        starts = {
            str(reference.get("start_units"))
            for reference in unresolved_references
            if reference.get("start_units") is not None
        }
        rates = {
            str(reference.get("edit_rate"))
            for reference in unresolved_references
            if reference.get("edit_rate")
        }
        details = []
        if slots:
            details.append("slots " + "+".join(str(slot) for slot in slots))
        if len(starts) == 1:
            start = next(iter(starts))
            rate = next(iter(rates)) if len(rates) == 1 else "unknown rate"
            details.append(f"start {start} @ {rate}")
        clip_name = "AAF source missing"
        if details:
            clip_name += " | " + " | ".join(details)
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
            "position_seconds": units_to_seconds(position_units, edit_rate),
            "length_seconds": length_seconds,
            "source_channels": source_channels,
            "unresolved_references": unresolved_references,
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
        "source_references": [
            {**entry["source_reference"], "aaf_locator": entry["source_path"]}
            for entry in resolved_inputs
            if entry.get("source_reference") is not None
        ],
        "source_channels": source_channels,
        "source_channel_count": resolved.get("source_channel_count"),
        "source_sample_rate": resolved.get("source_sample_rate"),
        "source_duration_seconds": resolved.get("source_duration_seconds"),
        "source_duration_candidates": resolved.get(
            "source_duration_candidates", []
        ),
        "source_descriptor_class": resolved.get("source_descriptor_class"),
        "source_less": source_less,
        "unresolved_references": unresolved_references,
        "channel_mode": channel_mode,
        "media_kind": sanitize_name(getattr(component, "media_kind", ""), "sound"),
        "fade_in_seconds": 0.0,
        "fade_out_seconds": 0.0,
    }
    colors = {aaf_clip_color(source) for source in components_to_resolve}
    colors.discard(None)
    if len(colors) == 1:
        clip["color_rgb"] = colors.pop()
    track["clips"].append(clip)
    return clip


MONO_AUDIO_GAIN_AUID = "9d2ea894-0968-11d3-8a38-0050040ef7d2"
AMPLITUDE_PARAMETER_AUID = "e4962321-2267-11d3-8a4c-0050040ef7d2"
LINEAR_INTERPOLATION_AUID = "5b6c85a4-0ede-11d3-80a9-006008143e6f"


def audio_operation_name(operation: Any) -> str:
    name = sanitize_name(getattr(operation, "name", ""), "")
    if not name and str(getattr(operation, "auid", "")).lower() == MONO_AUDIO_GAIN_AUID:
        return "Mono Audio Gain"
    return name or "Unknown operation"


def operation_group_details(segment: Any) -> Tuple[List[Any], List[str]]:
    if isinstance(segment, components.SourceClip):
        return [segment], []
    if not isinstance(segment, components.OperationGroup):
        return [], []

    source_clips: List[Any] = []
    operation = getattr(segment, "operation", None)
    names = [audio_operation_name(operation)]
    for child in segment.segments:
        child_clips, child_names = operation_group_details(child)
        source_clips.extend(child_clips)
        names.extend(child_names)
    return source_clips, names


TRANSPARENT_OPERATION_NAMES = {
    "audio channel combiner",
    "audio gain",
    "audio pan",
    "audio track gain",
    "audio track pan",
    "mono audio gain",
    "mono audio pan",
    "stereo audio gain",
    "stereo audio pan",
}


TRACK_PAN_OPERATION_NAMES = {
    "audio pan",
    "audio track pan",
    "mono audio pan",
}


PAN_PARAMETER_AUID = "e4962322-2267-11d3-8a4c-0050040ef7d2"


AUDIO_DISSOLVE_NAMES = {
    "audio dissolve",
    "mono audio dissolve",
    "stereo audio dissolve",
}


def normalized_operation_name(name: Any) -> str:
    return " ".join(str(name or "").strip().lower().split())


def operation_is_transparent(name: Any) -> bool:
    return normalized_operation_name(name) in TRANSPARENT_OPERATION_NAMES


def constant_track_pan(operation_group: Any) -> Tuple[Optional[Dict[str, float]], Optional[str]]:
    operation = getattr(operation_group, "operation", None)
    operation_name = normalized_operation_name(getattr(operation, "name", ""))
    if operation_name not in TRACK_PAN_OPERATION_NAMES:
        return None, None

    matching_parameters = []
    for parameter in getattr(operation_group, "parameters", []) or []:
        parameter_name = normalized_operation_name(getattr(parameter, "name", ""))
        parameter_def = getattr(parameter, "parameterdef", None)
        parameter_auid = str(getattr(parameter_def, "auid", "")).lower()
        if parameter_name == "pan value" or parameter_auid == PAN_PARAMETER_AUID:
            matching_parameters.append(parameter)

    if len(matching_parameters) != 1:
        return None, "missing_or_ambiguous_track_pan_parameter"

    parameter = matching_parameters[0]
    if getattr(parameter, "pointlist", None) is not None:
        return None, "varying_track_pan"
    try:
        aaf_pan = float(parameter.value)
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        return None, "invalid_track_pan_value"
    if not 0.0 <= aaf_pan <= 1.0:
        return None, "track_pan_out_of_range"

    reaper_pan = (aaf_pan * 2.0) - 1.0
    if abs(reaper_pan) < 1e-12:
        reaper_pan = 0.0
    return {
        "aaf_pan": aaf_pan,
        "reaper_pan": reaper_pan,
    }, None


def report_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [report_value(item) for item in value]
    return str(value)


def transition_parameter_report(
    parameter: Any,
    cache: Optional[AAFMetadataCache] = None,
) -> Dict[str, Any]:
    parameter_type = parameter.__class__.__name__
    definition = getattr(parameter, "parameterdef", None)
    detail_key = (
        parameter_type,
        aaf_cache_key(definition if definition is not None else parameter),
    )
    cached_details = (
        cache.parameter_details.get(detail_key) if cache is not None else None
    )
    if cached_details is None:
        cached_details = {
            "name": sanitize_name(
                getattr(parameter, "name", ""), "Unknown parameter"
            ),
            "type": parameter_type,
        }
        if cache is not None:
            cache.parameter_details[detail_key] = cached_details
    entry = dict(cached_details)

    interpolation = getattr(parameter, "interpolationdef", None)
    if interpolation is not None:
        interpolation_key = aaf_cache_key(interpolation)
        interpolation_name = (
            cache.interpolation_names.get(interpolation_key)
            if cache is not None
            else None
        )
        if interpolation_name is None:
            interpolation_name = sanitize_name(
                getattr(interpolation, "name", ""), str(interpolation)
            )
            if cache is not None:
                cache.interpolation_names[interpolation_key] = interpolation_name
        entry["interpolation"] = interpolation_name

    pointlist = getattr(parameter, "pointlist", None)
    if pointlist is not None:
        entry["control_points"] = [
            {
                "time": report_value(getattr(point, "time", None)),
                "value": report_value(getattr(point, "value", None)),
                "edit_hint": report_value(get_property_value(point, "EditHint")),
            }
            for point in pointlist
        ]
    else:
        try:
            entry["value"] = report_value(parameter.value)
        except Exception as exc:
            entry["value_error"] = str(exc)
    return entry


def transition_report(
    component: Any,
    edit_rate: Any,
    track_name: str,
    cache: Optional[AAFMetadataCache] = None,
) -> Dict[str, Any]:
    group = get_property_value(component, "OperationGroup")
    operation = getattr(group, "operation", None)
    operation_key = aaf_cache_key(operation)
    operation_details = (
        cache.operation_details.get(operation_key) if cache is not None else None
    )
    if operation_details is None:
        operation_name = sanitize_name(
            getattr(operation, "name", ""), "Unknown operation"
        )
        operation_details = (
            operation_name,
            normalized_operation_name(operation_name) in AUDIO_DISSOLVE_NAMES,
        )
        if cache is not None:
            cache.operation_details[operation_key] = operation_details
    operation_name, supported = operation_details
    length_units = getattr(component, "length", 0)
    cutpoint_units = getattr(component, "cutpoint", 0)
    parameters = [
        transition_parameter_report(parameter, cache)
        for parameter in (getattr(group, "parameters", []) or [])
    ]
    length_seconds = units_to_seconds(length_units, edit_rate)
    applied = supported and length_seconds > 0
    entry = {
        "track": track_name,
        "operation": operation_name,
        "length_units": report_value(length_units),
        "length_seconds": length_seconds,
        "cutpoint_units": report_value(cutpoint_units),
        "cutpoint_seconds": units_to_seconds(cutpoint_units, edit_rate),
        "parameters": parameters,
        "supported": supported,
        "applied": applied,
    }
    if applied:
        entry["approximation"] = {
            "applied_as": "symmetric_reaper_item_fades",
            "preserved_in_report": ["cutpoint", "parameters", "interpolation"],
            "not_reproduced": ["asymmetric_cutpoint", "AAF_curve_shape"],
        }
    return entry


def source_clip_range_identity(clip: Any) -> Tuple[str, Any, Any]:
    """The source range an input reads, deliberately excluding the channel."""
    mob = getattr(clip, "mob", None)
    mob_id = str(getattr(mob, "mob_id", ""))
    return mob_id, getattr(clip, "start", None), getattr(clip, "length", None)


def source_clip_slot(clip: Any) -> Any:
    """`clip.slot` raises when the AAF names a slot its target mob lacks."""
    try:
        return clip.slot
    except IndexError:
        return None


def source_clip_slot_id(clip: Any) -> Any:
    """Which channel of that range the input points at."""
    return getattr(source_clip_slot(clip), "slot_id", None)


def linear_mono_gain_points(
    group: Any, length_seconds: float
) -> List[Tuple[float, float]]:
    """Convert normalized AAF times to take-relative seconds and keep linear gain."""
    operation = group.operation
    if str(getattr(operation, "auid", "")).lower() != MONO_AUDIO_GAIN_AUID or length_seconds <= 0:
        return []

    try:
        parameters = list(group.parameters)
        if len(parameters) != 1:
            return []
        parameter = parameters[0]
        if str(getattr(parameter.parameterdef, "auid", "")).lower() != AMPLITUDE_PARAMETER_AUID:
            return []
        interpolation = getattr(parameter, "interpolationdef", None)
        if str(getattr(interpolation, "auid", "")).lower() != LINEAR_INTERPOLATION_AUID:
            return []
        points = [(float(point.time), float(point.value)) for point in parameter.pointlist]
    except (AttributeError, TypeError, ValueError, OverflowError, ZeroDivisionError, KeyError):
        return []

    if any(not 0 <= time <= 1 or not math.isfinite(gain) or gain < 0 for time, gain in points):
        return []
    return [(time * length_seconds, gain) for time, gain in points]


def unwrap_operation_group(
    track: Dict[str, Any],
    component: Any,
    position_units: Any,
    edit_rate: Any,
    unsupported: List[Dict[str, Any]],
) -> Optional[Tuple[List[Any], List[Tuple[float, float]]]]:
    source_clips, operation_names = operation_group_details(component)
    ranges = {source_clip_range_identity(clip) for clip in source_clips}
    slot_ids = [source_clip_slot_id(clip) for clip in source_clips]
    report_entry = {
        "track": track["name"],
        "component": "OperationGroup",
        "position_seconds": units_to_seconds(position_units, edit_rate),
        "length_seconds": units_to_seconds(getattr(component, "length", 0), edit_rate),
        "operations": operation_names,
        "source_inputs": len(source_clips),
        "source_slots": slot_ids,
    }

    if not source_clips:
        report_entry["reason"] = "no_source_clip"
        unsupported.append(report_entry)
        return None
    unsupported_operations = [
        name for name in operation_names if not operation_is_transparent(name)
    ]
    if unsupported_operations:
        report_entry["reason"] = "unsupported_operation"
        report_entry["unsupported_operations"] = unsupported_operations
        unsupported.append(report_entry)
        return None
    if len(ranges) != 1:
        report_entry["reason"] = "ambiguous_source_clips"
        unsupported.append(report_entry)
        return None
    if len(set(slot_ids)) != len(slot_ids):
        report_entry["duplicate_source_slots"] = True

    gain_points = []
    if len(operation_names) == 1 and len(source_clips) == 1:
        gain_points = linear_mono_gain_points(component, report_entry["length_seconds"])
    if not gain_points:
        report_entry["reason"] = "effects_ignored"
        unsupported.append(report_entry)
    return source_clips, gain_points


def unwrap_track_operation(
    segment: Any, max_depth: int = 8
) -> Tuple[
    Optional[Any],
    List[str],
    Optional[Dict[str, float]],
    List[Dict[str, str]],
    Optional[str],
]:
    """Peel a track-level effect off a slot's segment.

    Premiere wraps a whole track in an OperationGroup - a pan or a gain applied
    to the track rather than to a clip - and the timeline lives in its single
    input. A group with several inputs at this level is not a track effect, so
    it is left alone rather than guessed at.
    """
    operations: List[str] = []
    pan_settings: List[Dict[str, float]] = []
    ignored_operations: List[Dict[str, str]] = []
    while isinstance(segment, components.OperationGroup) and max_depth > 0:
        operation = getattr(segment, "operation", None)
        operation_name = audio_operation_name(operation)
        operations.append(operation_name)
        if not operation_is_transparent(operation_name):
            return None, operations, None, ignored_operations, "unsupported_operation"
        pan, pan_reason = constant_track_pan(segment)
        if pan is not None:
            pan_settings.append(pan)
        else:
            ignored_operations.append({
                "operation": operation_name,
                "reason": pan_reason or "effect_not_applied",
            })
        inputs = list(segment.segments)
        if len(inputs) != 1:
            return None, operations, None, ignored_operations, "ambiguous_track_operation"
        segment = inputs[0]
        max_depth -= 1
    if isinstance(segment, components.OperationGroup):
        return None, operations, None, ignored_operations, "operation_nesting_too_deep"

    distinct_pans = {
        round(setting["reaper_pan"], 12)
        for setting in pan_settings
    }
    if len(distinct_pans) > 1:
        ignored_operations.extend({
            "operation": operation,
            "reason": "conflicting_nested_track_pan",
        } for operation in operations)
        return segment, operations, None, ignored_operations, "conflicting_track_pan"

    return (
        segment,
        operations,
        pan_settings[0] if pan_settings else None,
        ignored_operations,
        None,
    )


def extract_sequence_components(
    track: Dict[str, Any],
    sequence: Any,
    edit_rate: Any,
    warnings: List[Dict[str, Any]],
    unsupported: List[Dict[str, Any]],
    missing_media: List[Dict[str, Any]],
    transitions: List[Dict[str, Any]],
    cache: AAFMetadataCache,
) -> None:
    # A Transition sits between the two clips it blends and makes them overlap
    # by its own length. Sequence.positions() already subtracts that overlap,
    # so the clip positions are right and only the crossfade has to be drawn:
    # a fade-out on the outgoing clip, a fade-in on the incoming one.
    previous_clip: Optional[Dict[str, Any]] = None
    pending_fade_in = 0.0

    for _index, position_units, component in sequence.positions():
        if isinstance(component, components.Transition):
            transition = transition_report(component, edit_rate, track["name"], cache)
            transition["position_seconds"] = units_to_seconds(position_units, edit_rate)
            transitions.append(transition)
            fade_seconds = transition["length_seconds"]
            if transition["applied"]:
                if previous_clip is not None:
                    previous_clip["fade_out_seconds"] = max(
                        previous_clip["fade_out_seconds"], fade_seconds
                    )
                pending_fade_in = max(pending_fade_in, fade_seconds)
            else:
                unsupported.append({
                    "track": track["name"],
                    "component": "Transition",
                    "position_seconds": transition["position_seconds"],
                    "length_seconds": fade_seconds,
                    "operation": transition["operation"],
                    "reason": "unsupported_transition",
                })
                pending_fade_in = 0.0
            continue

        if isinstance(component, components.Filler):
            previous_clip = None
            pending_fade_in = 0.0
            continue

        clip = None
        if isinstance(component, components.SourceClip):
            clip = append_clip(
                track,
                component,
                position_units,
                edit_rate,
                warnings,
                missing_media,
                cache=cache,
            )
        elif isinstance(component, components.OperationGroup):
            operation = unwrap_operation_group(
                track,
                component,
                position_units,
                edit_rate,
                unsupported,
            )
            if operation is not None:
                source_clips, gain_points = operation
                clip = append_clip(
                    track,
                    source_clips[0],
                    position_units,
                    edit_rate,
                    warnings,
                    missing_media,
                    length_units=getattr(component, "length", 0),
                    source_components=source_clips,
                    cache=cache,
                )
                if clip is not None and gain_points:
                    clip["gain_envelope"] = gain_points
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


REAPER_TRACK_GROUP_LIMIT = 128
STEREO_PAIR_NAME = re.compile(
    r"^(?P<base>.+)_(?P<channel>\d+)_(?P<token>[0-9A-Za-z]*)\.(?P<ext>[^.]+)$"
)


def stereo_pair_name_parts(name: Any) -> Optional[Tuple[str, int, str]]:
    """Split an Avid split-mono export name into base, channel number and suffix."""
    match = STEREO_PAIR_NAME.match(str(name or ""))
    if match is None:
        return None
    return match.group("base"), int(match.group("channel")), match.group("ext").lower()


def composition_identity(track: Dict[str, Any]) -> Any:
    """Identify the composition a track came from, never by name alone.

    Two compositions in one AAF may carry the same name, so the index assigned
    while reading them is what keeps their tracks apart.
    """
    index = track.get("composition_index")
    if index is not None:
        return ("index", index)
    return ("name", track.get("composition"))


def group_tracks_by_composition(tracks: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Keep nonempty compositions in their original order, including duplicate names."""
    groups: Dict[Any, List[Dict[str, Any]]] = {}
    for track in tracks:
        groups.setdefault(composition_identity(track), []).append(track)
    return list(groups.values())


def track_clip_geometry(track: Dict[str, Any]) -> Tuple[Tuple[float, float, float], ...]:
    return tuple(
        (
            round(float(clip.get("position_seconds") or 0.0), 6),
            round(float(clip.get("length_seconds") or 0.0), 6),
            round(float(clip.get("source_offset_seconds") or 0.0), 6),
        )
        for clip in track.get("clips", [])
    )


def track_sources_are_mono(track: Dict[str, Any]) -> bool:
    for clip in track.get("clips", []):
        if clip.get("source_less"):
            return False
        if clip.get("source_channel_count") != 1:
            return False
        if len(clip.get("source_channels") or []) != 1:
            return False
    return True


def stereo_pair_rejection(
    left: Dict[str, Any],
    right: Dict[str, Any],
    geometries: List[Tuple[Tuple[float, float, float], ...]],
    left_index: int,
    right_index: int,
) -> Optional[str]:
    """Return why the two tracks are not a split-mono stereo pair, or None."""
    if "pan" in left or "pan" in right:
        return "explicit_pan_present"
    if left.get("pan_operation_unapplied") or right.get("pan_operation_unapplied"):
        return "unapplied_track_pan_present"
    geometry = geometries[left_index]
    if not geometry:
        return "no_clips"
    if geometry != geometries[right_index]:
        return "clip_geometry_mismatch"
    partners = [
        index
        for index, other in enumerate(geometries)
        if other == geometry and index not in (left_index, right_index)
    ]
    if partners:
        return "ambiguous_multichannel"
    if not (track_sources_are_mono(left) and track_sources_are_mono(right)):
        return "sources_not_mono"
    for left_clip, right_clip in zip(left["clips"], right["clips"]):
        left_parts = stereo_pair_name_parts(left_clip.get("name"))
        right_parts = stereo_pair_name_parts(right_clip.get("name"))
        if left_parts is None or right_parts is None:
            return "source_names_not_split_mono"
        if left_parts[0] != right_parts[0] or left_parts[2] != right_parts[2]:
            return "source_names_do_not_match"
        if left_parts[1] % 2 != 1 or right_parts[1] != left_parts[1] + 1:
            return "source_channels_not_consecutive"
    return None


def infer_stereo_pair_pans(tracks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pan and group split-mono Avid pairs when the AAF carries no pan.

    Avid keeps the default track pan outside the sequence, so an export that
    sounds panned in Media Composer arrives with no pan data at all. Adjacent
    A1/A2-style tracks built from the same stereo source are recovered here.

    Each composition is matched on its own. Converting several at once must not
    change what any one of them yields, so a track never pairs with, or blocks,
    a track from another composition - not even when two compositions share a
    name.
    """
    for track in tracks:
        if "pan" in track:
            track["pan_source"] = "explicit_pan"
        elif track.get("pan_operation_unapplied"):
            track["pan_source"] = "unapplied_track_pan"
        else:
            track["pan_source"] = "centered_no_match"

    report: List[Dict[str, Any]] = []
    next_track_group = 1
    for composition_tracks in group_tracks_by_composition(tracks):
        geometries = [track_clip_geometry(track) for track in composition_tracks]
        by_slot: Dict[int, List[int]] = {}
        for index, track in enumerate(composition_tracks):
            number = track.get("physical_track_number")
            if isinstance(number, int) and number > 0:
                by_slot.setdefault(number, []).append(index)

        for number in sorted(by_slot):
            if number % 2 != 1:
                continue
            left_indexes = by_slot.get(number, [])
            right_indexes = by_slot.get(number + 1, [])
            if len(left_indexes) != 1 or len(right_indexes) != 1:
                continue
            left_index, right_index = left_indexes[0], right_indexes[0]
            left, right = composition_tracks[left_index], composition_tracks[right_index]
            entry = {
                "composition": left.get("composition"),
                "left_track": left.get("name"),
                "right_track": right.get("name"),
                "physical_track_numbers": [number, number + 1],
            }
            rejection = stereo_pair_rejection(
                left, right, geometries, left_index, right_index
            )
            if rejection is not None:
                entry["applied"] = False
                entry["reason"] = rejection
                if rejection == "ambiguous_multichannel":
                    for track in (left, right):
                        track["pan_source"] = "ambiguous_multichannel"
                report.append(entry)
                continue
            left["pan"] = -1.0
            right["pan"] = 1.0
            for track in (left, right):
                track["pan_source"] = "inferred_stereo_pair"
            entry["applied"] = True
            entry["clips"] = len(left["clips"])
            entry["reaper_pans"] = [-1.0, 1.0]
            entry["item_groups"] = []
            if next_track_group <= REAPER_TRACK_GROUP_LIMIT:
                left["track_group"] = right["track_group"] = next_track_group
                entry["track_group"] = next_track_group
                next_track_group += 1
            else:
                entry["grouping_skipped"] = "track_group_limit"
            report.append(entry)
    return report


TRACK_PAN_UNAPPLIED_REASONS = frozenset({
    "missing_or_ambiguous_track_pan_parameter",
    "varying_track_pan",
    "invalid_track_pan_value",
    "track_pan_out_of_range",
    "conflicting_nested_track_pan",
})


def track_pan_operation_was_dropped(ignored_operations: List[Dict[str, str]]) -> bool:
    """Say whether a track pan existed in the AAF but produced no pan value.

    Automation, an out-of-range value or conflicting nested pans all leave the
    track without a pan, which must not be read as "this track has no pan".
    """
    return any(
        entry.get("reason") in TRACK_PAN_UNAPPLIED_REASONS
        for entry in ignored_operations
    )


def timecode_segments(slot: Any, composition: str, composition_index: int) -> List[Dict[str, Any]]:
    segment = slot.segment
    positioned = segment.positions() if isinstance(segment, components.Sequence) else [(0, 0, segment)]
    return [
        {
            "composition": composition,
            "composition_index": composition_index,
            "slot_id": slot.slot_id,
            "slot_name": slot.name,
            "edit_rate": str(slot.edit_rate),
            "origin_units": slot.origin,
            "position_units": position,
            "length_units": part.length,
            "start_frame": part.start,
            "fps": part.fps,
            "drop_frame": part.drop,
        }
        for _, position, part in positioned
        if isinstance(part, components.Timecode)
    ]


def project_timecode(
    timecodes: List[Dict[str, Any]], composition_count: int
) -> Optional[Dict[str, Any]]:
    if composition_count != 1 or len(timecodes) != 1:
        return None
    timecode = timecodes[0]
    fps = timecode["fps"]
    if (
        fps <= 0 or timecode["drop_frame"] or timecode["origin_units"] != 0
        or timecode["position_units"] != 0 or rate_to_float(timecode["edit_rate"]) != fps
    ):
        return None
    return {"fps": fps, "offset_seconds": timecode["start_frame"] / fps}


def extract_composition_tracks(
    composition: Any,
    name: str,
    warnings: List[Dict[str, Any]],
    unsupported: List[Dict[str, Any]],
    missing_media: List[Dict[str, Any]],
    transitions: List[Dict[str, Any]],
    cache: AAFMetadataCache,
    composition_index: int,
    timecodes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    tracks: List[Dict[str, Any]] = []

    for slot_index, slot in enumerate(composition.slots, 1):
        media_kind = sanitize_name(getattr(slot, "media_kind", ""), "").lower()
        if media_kind == "timecode" and isinstance(slot, mobslots.TimelineMobSlot):
            spans = timecode_segments(slot, name, composition_index)
            if spans:
                timecodes.extend(spans)
                continue
        if media_kind and media_kind not in AUDIO_MEDIA_KINDS:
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
            "composition_index": composition_index,
            "slot_id": getattr(slot, "slot_id", slot_index),
            "physical_track_number": physical_track_number(slot) or None,
            "edit_rate": str(edit_rate),
            "clips": [],
        }
        segment = getattr(slot, "segment", None)
        if isinstance(segment, components.OperationGroup):
            inner, operations, pan, ignored_operations, reason = unwrap_track_operation(
                segment
            )
            report_entry = {
                "composition": name,
                "track": track["name"],
                "component": "track_operation",
                "operations": operations,
            }
            if pan is not None:
                track["aaf_pan"] = pan["aaf_pan"]
                track["pan"] = pan["reaper_pan"]
                report_entry["applied"] = {
                    "aaf_pan": pan["aaf_pan"],
                    "reaper_pan": pan["reaper_pan"],
                }
            if track_pan_operation_was_dropped(ignored_operations):
                track["pan_operation_unapplied"] = True
            if inner is None:
                report_entry["reason"] = reason
                report_entry["ignored_operations"] = ignored_operations
                unsupported.append(report_entry)
            elif ignored_operations:
                report_entry["reason"] = (
                    "effects_partially_applied" if pan is not None else "effects_ignored"
                )
                report_entry["ignored_operations"] = ignored_operations
                unsupported.append(report_entry)
            segment = inner

        if isinstance(segment, components.Sequence):
            extract_sequence_components(
                track,
                segment,
                edit_rate,
                warnings,
                unsupported,
                missing_media,
                transitions,
                cache,
            )
        elif isinstance(segment, components.SourceClip):
            append_clip(
                track,
                segment,
                0,
                edit_rate,
                warnings,
                missing_media,
                cache=cache,
            )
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


def normalize_aaf_timeline(
    input_aaf: Path,
    composition: Any = AUTO_COMPOSITION,
    infer_stereo_pairs: bool = True,
) -> Timeline:
    input_aaf = Path(input_aaf)
    warnings: List[Dict[str, Any]] = []
    unsupported: List[Dict[str, Any]] = []
    missing_media: List[Dict[str, Any]] = []
    transitions: List[Dict[str, Any]] = []
    timecodes: List[Dict[str, Any]] = []
    tracks: List[Dict[str, Any]] = []
    cache = AAFMetadataCache()

    with aaf2.open(str(input_aaf), "r") as aaf_file:
        compositions = iter_top_level_compositions(aaf_file)
        if not compositions:
            raise RuntimeError("No composition mobs were found in the AAF.")

        available = [
            composition_name(composition_mob, index)
            for index, composition_mob in enumerate(compositions, 1)
        ]
        selected = select_compositions(compositions, composition)
        skipped = [name for name in available if name not in {n for n, _ in selected}]
        if skipped:
            warnings.append({
                "type": "compositions_skipped",
                "converted": [name for name, _ in selected],
                "skipped": skipped,
            })

        for composition_index, (name, mob) in enumerate(selected):
            tracks.extend(
                extract_composition_tracks(
                    mob,
                    name,
                    warnings,
                    unsupported,
                    missing_media,
                    transitions,
                    cache,
                    composition_index=composition_index,
                    timecodes=timecodes,
                )
            )

    stereo_pairs = infer_stereo_pair_pans(tracks) if infer_stereo_pairs else []
    rpp_timecode = project_timecode(timecodes, len(selected))
    if timecodes and rpp_timecode is None:
        warnings.append({"type": "project_timecode_report_only"})

    return {
        "version": 5,
        "input_aaf": str(input_aaf),
        "composition": ", ".join(name for name, _ in selected),
        "compositions": [name for name, _ in selected],
        "available_compositions": available,
        "tracks": tracks,
        "timecodes": timecodes,
        "project_timecode": rpp_timecode,
        "stereo_pairs": stereo_pairs,
        "warnings": warnings,
        "unsupported": unsupported,
        "missing_media": missing_media,
        "transitions": transitions,
    }
