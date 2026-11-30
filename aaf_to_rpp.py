from __future__ import annotations

import argparse
import contextlib
import sys
import traceback
from pathlib import Path

from aaf_to_rpp_lib import (
    AUTO_COMPOSITION,
    convert_aaf_to_rpp,
    list_compositions,
    load_channel_map,
    load_media_map,
)


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Convert a linked-audio AAF to a standalone REAPER RPP project.")
    parser.add_argument("--input", required=True, help="Input AAF path.")
    parser.add_argument("--output", help="Output RPP path. Defaults beside the input AAF.")
    parser.add_argument("--report", help="Report JSON path. Defaults beside the output RPP.")
    parser.add_argument(
        "--composition",
        default=AUTO_COMPOSITION,
        help="Which top-level composition to convert: a 1-based index, a name, "
             "or 'all'. The default 'auto' accepts only a single-composition AAF.",
    )
    parser.add_argument(
        "--list-compositions",
        action="store_true",
        help="Print the AAF's top-level composition names and exit.",
    )
    parser.add_argument(
        "--media-root",
        action="append",
        dest="media_roots",
        metavar="DIR",
        help="Override folder to search for media by file name, repeatable. "
             "By default the input AAF's folder is searched recursively.",
    )
    parser.add_argument(
        "--channel-map",
        metavar="JSON",
        help='JSON file forcing which channel a track reads, e.g. '
             '{"take.wav": {"Audio 2": 4}}.',
    )
    parser.add_argument(
        "--media-map",
        metavar="JSON",
        help='JSON file resolving ambiguous media explicitly, e.g. '
             '{"take.wav": "D:\\\\delivery\\\\take.wav"}.',
    )
    parser.add_argument(
        "--no-infer-stereo-pairs",
        action="store_false",
        dest="infer_stereo_pairs",
        help="Leave track pan centred instead of hard-panning split-mono Avid "
             "pairs whose clips, source names and channel numbers all match.",
    )
    parser.add_argument(
        "--status",
        metavar="PATH",
        help="Write machine-readable completion status for the REAPER action.",
    )
    parser.add_argument(
        "--log",
        metavar="PATH",
        help="Redirect converter stdout and stderr to a UTF-8 log file.",
    )
    return parser.parse_args(argv)


def report_output_lines(report):
    media = report.get("media", {})
    lines = [
        f"output_rpp={report['output_rpp']}",
        f"report={report['report']}",
        f"compositions={', '.join(report['compositions'])}",
        f"tracks={report['tracks']}",
        f"rpp_tracks={report['rpp_tracks']}",
        f"items={report['items']}",
        f"transitions={report['transitions_as_fades']}/{report['transitions']}",
        f"track_pans={len(report.get('track_pans', []))}",
        "inferred_stereo_pairs={}".format(
            sum(1 for pair in report.get("stereo_pairs", []) if pair.get("applied"))
        ),
        f"media_online={media.get('online', 0)}",
        f"media_relinked={media.get('relinked', 0)}",
        f"media_explicitly_mapped={media.get('explicitly_mapped', 0)}",
        f"media_ambiguous={media.get('ambiguous', 0)}",
        f"media_metadata_mismatches={len(media.get('metadata_mismatches', []))}",
        f"media_duration_fallbacks={len(media.get('duration_fallbacks', []))}",
        f"media_format_substitutions={len(media.get('format_substitutions', []))}",
        f"media_offline={media.get('offline', 0)}",
        f"dropped_without_source={media.get('dropped_without_source', 0)}",
        f"channel_overrides={media.get('channel_overrides', 0)}",
        f"warnings={len(report['warnings'])}",
        f"unsupported={len(report['unsupported'])}",
    ]
    for substitution in media.get("format_substitutions", []):
        lines.append(
            "media_format_substitution={} -> {} | items={}".format(
                substitution["wanted"],
                substitution["used"],
                substitution["items"],
            )
        )
    return lines


def write_status(path, state, lines):
    if not path:
        return
    status_path = Path(path)
    status_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = status_path.with_name(status_path.name + ".tmp")
    content = [f"state={state}"] + list(lines)
    temporary.write_text("\n".join(content) + "\n", encoding="utf-8")
    temporary.replace(status_path)


def one_line_error(exc):
    return " ".join(str(exc).replace("\t", " ").splitlines())


def run(args):
    try:
        report = convert_aaf_to_rpp(
            Path(args.input),
            Path(args.output) if args.output else None,
            Path(args.report) if args.report else None,
            args.composition,
            args.media_roots,
            load_channel_map(args.channel_map),
            load_media_map(args.media_map),
            args.infer_stereo_pairs,
            write_empty_rpp=False,
        )
    except Exception as exc:
        error_line = f"error={one_line_error(exc)}"
        print(error_line)
        traceback.print_exc()
        write_status(args.status, "error", [error_line])
        return 1

    if not report["items"]:
        error_line = f"error=No audio items were converted. See report: {report['report']}"
        print(error_line)
        write_status(args.status, "error", [error_line])
        return 1

    lines = report_output_lines(report)
    for line in lines:
        print(line)
    write_status(args.status, "success", lines)
    return 0


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)

    if args.list_compositions:
        try:
            names = list_compositions(Path(args.input))
        except Exception as exc:
            print(f"error={exc}")
            traceback.print_exc()
            return 1
        print(f"composition_count={len(names)}")
        for index, name in enumerate(names, 1):
            print(f"composition={index}\t{name}")
        return 0

    if args.log:
        log_path = Path(args.log)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("w", encoding="utf-8") as log_handle:
            with contextlib.redirect_stdout(log_handle), contextlib.redirect_stderr(
                log_handle
            ):
                return run(args)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
