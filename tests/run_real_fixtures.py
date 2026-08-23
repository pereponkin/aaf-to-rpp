from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List

import aaf2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aaf_to_rpp_lib import convert_aaf_to_rpp, list_compositions


VENDOR_MARKERS = {
    "premiere": ("adobe", "premiere"),
    "nuendo": ("steinberg", "nuendo"),
    "resolve": ("blackmagic", "davinci resolve"),
}


def parse_named_values(values: Iterable[str]) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for value in values:
        name, separator, payload = value.partition("=")
        if not separator or not name.strip() or not payload.strip():
            raise ValueError(f"Expected VENDOR=VALUE, got {value!r}.")
        result[name.strip().lower()] = payload.strip()
    return result


def identification_text(path: Path) -> str:
    with aaf2.open(str(path), "r") as aaf_file:
        fields: List[str] = []
        for identification in aaf_file.header["IdentificationList"].value:
            for key in ("CompanyName", "ProductName", "ProductVersionString"):
                fields.append(str(identification.getvalue(key, "") or ""))
    return " ".join(fields).lower()


def assert_vendor(path: Path, vendor: str) -> None:
    markers = VENDOR_MARKERS.get(vendor, (vendor,))
    text = identification_text(path)
    if not any(marker in text for marker in markers):
        raise AssertionError(
            f"{path} does not identify itself as {vendor}; identification was {text!r}."
        )


def load_manifest(path: Path) -> List[Dict[str, str]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Fixture manifest must be a JSON array.")
    return raw


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert real vendor AAF fixtures and verify generated RPP geometry."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="JSON manifest; see fixtures/manifest.example.json.",
    )
    parser.add_argument(
        "--fixture",
        action="append",
        default=[],
        metavar="VENDOR=AAF",
        help="Real AAF fixture, repeatable.",
    )
    parser.add_argument(
        "--media-root",
        action="append",
        default=[],
        metavar="VENDOR=DIR",
        help="Optional media root for a vendor fixture.",
    )
    parser.add_argument(
        "--composition",
        action="append",
        default=[],
        metavar="VENDOR=SELECTOR",
        help="Optional composition selector for a vendor fixture.",
    )
    parser.add_argument(
        "--require",
        default="",
        help="Comma-separated vendors that must be present.",
    )
    args = parser.parse_args(argv)

    entries: List[Dict[str, str]] = []
    if args.manifest:
        entries.extend(load_manifest(args.manifest))
    fixtures = parse_named_values(args.fixture)
    media_roots = parse_named_values(args.media_root)
    compositions = parse_named_values(args.composition)
    for vendor, path in fixtures.items():
        entry = {"vendor": vendor, "path": path}
        if vendor in media_roots:
            entry["media_root"] = media_roots[vendor]
        if vendor in compositions:
            entry["composition"] = compositions[vendor]
        entries.append(entry)

    present = {str(entry.get("vendor", "")).lower() for entry in entries}
    required = {value.strip().lower() for value in args.require.split(",") if value.strip()}
    missing = sorted(required - present)
    if missing:
        raise RuntimeError("Missing required real fixtures: " + ", ".join(missing))
    if not entries:
        raise RuntimeError("No fixtures supplied.")

    results = []
    with tempfile.TemporaryDirectory(prefix="aaf_to_rpp_real_") as tmp:
        output_root = Path(tmp)
        for index, entry in enumerate(entries, 1):
            vendor = str(entry["vendor"]).lower()
            input_aaf = Path(entry["path"])
            if not input_aaf.is_file():
                raise FileNotFoundError(f"Fixture not found: {input_aaf}")
            assert_vendor(input_aaf, vendor)

            names = list_compositions(input_aaf)
            selector = entry.get("composition") or ("auto" if len(names) == 1 else "1")
            media_root = entry.get("media_root")
            output_rpp = output_root / f"{index:02d}_{vendor}.rpp"
            report_path = output_root / f"{index:02d}_{vendor}.report.json"
            report = convert_aaf_to_rpp(
                input_aaf,
                output_rpp,
                report_path,
                selector,
                [media_root] if media_root else None,
            )
            if report["tracks"] <= 0 or report["items"] <= 0:
                raise AssertionError(
                    f"{vendor} fixture produced no usable timeline: "
                    f"{report['tracks']} tracks, {report['items']} items."
                )

            rpp_text = output_rpp.read_text(encoding="utf-8")
            if not rpp_text.startswith("<REAPER_PROJECT") or not rpp_text.rstrip().endswith(">"):
                raise AssertionError(f"{vendor} fixture produced a malformed RPP envelope.")
            if "PROJECT_SRATE" in rpp_text:
                raise AssertionError(f"{vendor} fixture emitted unsupported PROJECT_SRATE.")

            results.append({
                "vendor": vendor,
                "input": str(input_aaf),
                "composition": report["composition"],
                "tracks": report["tracks"],
                "items": report["items"],
                "transitions": report["transitions"],
                "transitions_as_fades": report["transitions_as_fades"],
                "offline": report["media"].get("offline", 0),
                "unsupported": len(report["unsupported"]),
            })

    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
