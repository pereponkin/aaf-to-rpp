from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

from aaf_to_rpp_lib import (
    ALL_COMPOSITIONS,
    convert_aaf_to_rpp,
    list_compositions,
    load_channel_map,
)


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Convert a linked-audio AAF to a standalone REAPER RPP project.")
    parser.add_argument("--input", required=True, help="Input AAF path.")
    parser.add_argument("--output", help="Output RPP path. Defaults beside the input AAF.")
    parser.add_argument("--report", help="Report JSON path. Defaults beside the output RPP.")
    parser.add_argument(
        "--composition",
        default=ALL_COMPOSITIONS,
        help="Which top-level composition to convert: 'all' (default), a 1-based index, or a name.",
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
        help="Folder to search for the media by file name, repeatable. "
             "AAF locators hold the edit machine's paths; this repoints them.",
    )
    parser.add_argument(
        "--channel-map",
        metavar="JSON",
        help='JSON file forcing which channel a track reads, e.g. '
             '{"take.wav": {"Audio 2": 4}}.',
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv or sys.argv[1:])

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

    try:
        report = convert_aaf_to_rpp(
            Path(args.input),
            Path(args.output) if args.output else None,
            Path(args.report) if args.report else None,
            args.composition,
            args.media_roots,
            load_channel_map(args.channel_map),
        )
    except Exception as exc:
        print(f"error={exc}")
        traceback.print_exc()
        return 1

    media = report.get("media", {})
    print(f"output_rpp={report['output_rpp']}")
    print(f"report={report['report']}")
    print(f"compositions={', '.join(report['compositions'])}")
    print(f"tracks={report['tracks']}")
    print(f"items={report['items']}")
    print(f"transitions={report['transitions_as_fades']}/{report['transitions']}")
    print(f"media_online={media.get('online', 0)}")
    print(f"media_relinked={media.get('relinked', 0)}")
    print(f"media_ambiguous={media.get('ambiguous', 0)}")
    print(f"media_offline={media.get('offline', 0)}")
    print(f"dropped_without_source={media.get('dropped_without_source', 0)}")
    print(f"channel_overrides={media.get('channel_overrides', 0)}")
    print(f"warnings={len(report['warnings'])}")
    print(f"unsupported={len(report['unsupported'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
