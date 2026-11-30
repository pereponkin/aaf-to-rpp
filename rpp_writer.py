from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from aaf_reader import sanitize_name
from timeline_normalizer import Timeline


SOURCE_PALETTE = (
    (84, 155, 223), (232, 149, 74), (84, 177, 128), (183, 122, 206),
    (219, 103, 114), (97, 182, 188), (200, 177, 76), (162, 149, 215),
)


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


def rpp_quote(value: Any) -> str:
    text = str(value or "")
    text = text.replace('"', '\\"')
    return f'"{text}"'


OGG_CODEC_SOURCE_TYPES = (
    (b"OpusHead", "OPUS"),
    (b"\x01vorbis", "VORBIS"),
    (b"\x7fFLAC", "FLAC"),
)

OGG_PAGE_HEADER_SIZE = 27
OGG_PAGE_SEGMENT_COUNT_OFFSET = 26


def ogg_source_type(path: str) -> Optional[str]:
    """Name the decoder behind an Ogg file, which is what REAPER's type means.

    Ogg carries Opus, Vorbis or FLAC under the same extensions, and REAPER
    refuses to load a stream whose declared source type names another decoder.
    The codec is read from the identification packet that opens the first page,
    not searched for in the bytes around it: a vendor string or a comment may
    name another codec, and a substring match would believe it.
    """
    try:
        with open(path, "rb") as stream:
            head = stream.read(512)
    except OSError:
        return None
    if head[:4] != b"OggS" or len(head) < OGG_PAGE_HEADER_SIZE:
        return None
    segment_count = head[OGG_PAGE_SEGMENT_COUNT_OFFSET]
    packet = head[OGG_PAGE_HEADER_SIZE + segment_count:]
    for signature, source_type in OGG_CODEC_SOURCE_TYPES:
        if packet.startswith(signature):
            return source_type
    return None


def source_type_for_path(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in (".wav", ".wave", ".bwf", ".aif", ".aiff", ".aifc"):
        return "WAVE"
    if ext == ".flac":
        return "FLAC"
    if ext == ".mp3":
        return "MP3"
    if ext in (".ogg", ".oga", ".opus"):
        return ogg_source_type(path) or ("OPUS" if ext == ".opus" else "VORBIS")
    if ext in (".mxf", ".mov", ".mp4", ".m4a", ".avi"):
        return "VIDEO"
    return "WAVE"


def new_rpp_guid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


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


def track_header_lines(name: Any, isbus: str, pan: Any = 0.0) -> List[str]:
    track_guid = new_rpp_guid()
    return [
        f"  <TRACK {track_guid}",
        f"    NAME {rpp_quote(name)}",
        "    PEAKCOL 16576",
        "    BEAT -1",
        "    AUTOMODE 0",
        f"    VOLPAN 1 {format_rpp_number(pan)} -1 -1 1",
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
    timecode = timeline.get("project_timecode")
    if timecode:
        offset = format_rpp_number(timecode["offset_seconds"])
        lines.extend([
            f"  PROJOFFS {offset} 0 0",
            f"  SMPTESYNC 0 {timecode['fps']} 100 40 1000 300 0 0 1 0 0",
        ])

    item_index = 1
    source_colors: Dict[str, int] = {}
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
                track_header_lines(
                    track.get("name", "AAF Track"),
                    "2 -1" if is_last_child else "0 0",
                    track.get("pan", 0.0),
                )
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
                ])
                if source_path and not clip.get("source_less"):
                    color_key = str(Path(source_path))
                    if color_key not in source_colors:
                        red, green, blue = SOURCE_PALETTE[len(source_colors) % len(SOURCE_PALETTE)]
                        # Match the win64 RPP header's native color order.
                        source_colors[color_key] = 0x1000000 | red | (green << 8) | (blue << 16)
                    lines.append(f"      COLOR {source_colors[color_key]}")
                if clip.get("item_group"):
                    lines.append(f"      GROUP {int(clip['item_group'])}")
                lines.extend([
                    f"      IGUID {new_rpp_guid()}",
                    f"      IID {item_index}",
                    f"      NAME {rpp_quote(item_name)}",
                    "      VOLPAN 1 0 1 -1",
                    f"      SOFFS {format_rpp_number(clip.get('source_offset_seconds'))}",
                    "      PLAYRATE 1 1 0 -1 0 0.0025",
                    f"      CHANMODE {int(clip.get('channel_mode', 0))}",
                    f"      GUID {new_rpp_guid()}",
                ])
                if not clip.get("source_less"):
                    lines.extend([
                        f"      <SOURCE {source_type}",
                        f"        FILE {rpp_quote(source_path)}",
                        "      >",
                    ])
                gain_envelope = clip.get("gain_envelope")
                if gain_envelope:
                    # With no VOLTYPE field, REAPER reads point values as linear amplitude.
                    lines.extend([
                        "      <VOLENV",
                        "        ACT 1 -1",
                        "        VIS 1 1 1",
                        "        LANEHEIGHT 0 0",
                        "        ARM 0",
                        "        DEFSHAPE 0 -1 -1",
                    ])
                    for time, gain in gain_envelope:
                        lines.append(f"        PT {format_rpp_number(time)} {format_rpp_number(gain)} 0")
                    lines.append("      >")
                lines.append("    >")
                item_index += 1

            lines.append("  >")

    lines.append(">")
    output_rpp.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_report(timeline: Timeline, output_rpp: Path) -> Dict[str, Any]:
    tracks = timeline.get("tracks", [])
    item_count = sum(len(track.get("clips", [])) for track in tracks)
    transitions = timeline.get("transitions", [])
    composition_count = len(timeline.get("compositions", []))
    folder_track_count = composition_count if composition_count > 1 else 0
    source_recordings = {}
    for track in tracks:
        for clip in track.get("clips", []):
            for source in clip.get("source_references", []):
                key = (source["mob_id"], source["slot_id"], source["aaf_locator"])
                source_recordings.setdefault(key, source)
    return {
        "input_aaf": timeline.get("input_aaf"),
        "output_rpp": str(output_rpp),
        "composition": timeline.get("composition"),
        "compositions": timeline.get("compositions", []),
        "available_compositions": timeline.get("available_compositions", []),
        "timecodes": timeline.get("timecodes", []),
        "project_timecode": timeline.get("project_timecode"),
        "source_recordings": list(source_recordings.values()),
        "tracks": len(tracks),
        "rpp_tracks": len(tracks) + folder_track_count,
        "items": item_count,
        "transitions": len(transitions),
        "transitions_as_fades": sum(1 for entry in transitions if entry.get("applied")),
        "transition_details": transitions,
        "track_pans": [
            {
                "composition": track.get("composition"),
                "track": track.get("name"),
                "physical_track_number": track.get("physical_track_number"),
                "aaf_pan": track.get("aaf_pan"),
                "reaper_pan": track.get("pan"),
                "pan_source": track.get("pan_source", "explicit_pan"),
            }
            for track in tracks
            if "pan" in track
        ],
        "stereo_pairs": timeline.get("stereo_pairs", []),
        "media": timeline.get("media", {}),
        "warnings": timeline.get("warnings", []),
        "unsupported": timeline.get("unsupported", []),
        "missing_media": timeline.get("missing_media", []),
    }
