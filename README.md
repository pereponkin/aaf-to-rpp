# AAF to RPP

Converts a linked-audio AAF into a standalone REAPER `.rpp` project.

- Platforms: Windows x64, macOS Intel, and macOS Apple Silicon.
- User interface: Russian.
- Author and maintainer: [pereponkin](https://github.com/pereponkin).
- License: [MIT](LICENSE).
- Downloads: [GitHub Releases](https://github.com/pereponkin/aaf-to-rpp/releases).

`pyaaf2` is the AAF engine: it opens the container and supplies the object
model for mobs, slots, sequences, source clips, transitions, operation groups,
descriptors, and locators. This project deliberately keeps only the adapter
that `pyaaf2` does not provide: timeline normalization, source-offset and
channel resolution, media relinking, conversion reports, RPP writing, and the
REAPER action. Local traversal helpers should use `pyaaf2`'s public APIs where
they cover the required behavior instead of duplicating them.

It supports a deliberate subset: top-level audio timeline slots, sequences,
fillers, source clips that resolve to linked media locators, known audio
dissolves, and transparent gain/pan/channel-combiner operation groups whose
inputs all point to the same source range. Unknown operations and timewarp are
left unsupported rather than flattened into plausible-looking wrong audio.

A slot's segment is not always a sequence. Premiere wraps a whole track in an
OperationGroup when the track carries a pan or a gain, and the timeline sits in
that group's single input - the shape it uses for the `_L`/`_R` halves of a
stereo track. Those wrappers are peeled off and logged as `track_operation`;
without that the track is lost entirely, not just its effect.

## Compositions

An AAF can hold several top-level compositions - Premiere writes one per
exported sequence. A single composition is selected automatically. When there
are several, conversion stops until `--composition` names one by 1-based index
or name. `--composition all` is still available explicitly; each composition
then gets its own REAPER track folder and starts at 0:00.

This prevents unrelated edits from playing simultaneously merely because the
caller omitted an option.

The report keeps the selected AAF's composition timecode segments. A single
non-drop segment at timeline zero with a matching integer edit rate sets the
REAPER project offset and frame rate. Other timecode layouts are retained in
the report with a warning.

## Media

AAF locators hold the paths of the machine the edit was cut on, which never
match the dub stage. By default the converter recursively indexes the folder
holding the AAF, so a normal delivery with an adjacent `AAF Media` folder needs
no extra choice. `--media-root DIR` (repeatable) overrides that search root;
an invalid explicit path is an error rather than a silent all-offline result.
Matching is case-insensitive and independent of subfolder. WAV/AIFF candidates
are also checked against AAF duration, sample rate, and channel count.
When a descriptor's duration disagrees with the source slot, both interpretations
are checked; accepting the slot-derived duration is recorded in
`media.duration_fallbacks` rather than hiding the malformed metadata.
Audio with the same stem may replace a picture locator such as
`Отбивка.mov -> Отбивка.wav`, but only after its PCM metadata validates. These
replacements are aggregated in `media.format_substitutions`, and the REAPER
action shows an explicit notification before opening the project.
Ambiguous or metadata-incompatible matches are not guessed: the clip stays
offline and the candidates are listed in `media.ambiguous_matches` or
`media.metadata_mismatches`. The searched folders are recorded in
`media.search_roots`.

An explicit media map resolves an ambiguity:

```json
{ "take.wav": "D:\\delivery\\day_2\\take.wav" }
```

Pass it with `--media-map`; relative targets are resolved beside the JSON. The
REAPER action automatically uses `<name>.media.json` beside the AAF.

Clips without a locator or a resolvable source chain become source-less REAPER
items. Their names contain the available AAF slot/start diagnostics, while
position, length, source offset, and channel mode remain in both the RPP item
and the report for later manual source replacement. No invented
`_AAF_OFFLINE_MEDIA` path is written. Named linked media that is merely absent
still keeps its original locator in the RPP for manual replacement or REAPER's
normal relink flow.

Items use the AAF source clip's 16-bit `_COLOR_R`, `_COLOR_G` and `_COLOR_B`
tags from `ComponentAttributeList`. If no complete RGB value is available or
combined channels specify conflicting colors, REAPER uses its default item color.

The report's `source_recordings` entries retain the AAF source mob names, IDs,
slot IDs, and locator paths used during conversion.

## Channels

A source slot's channel comes from its `PhysicalTrackNumber`; slot order is
only the fallback for mobs that leave it at 0. A single slot becomes a mono
channel selection, an adjacent two-input channel combiner the matching stereo
pair.

Premiere emits a stereo channel combiner even for mono sources, with the second
input naming a slot the mob does not have. Such inputs are dropped rather than
allowed to outvote the ones that resolved, and are logged as
`source_slot_not_found` in the report.

Premiere can also name the wrong channel of a multitrack field recording - only
the people who were in the room know which one is right. `--channel-map` takes a
JSON file forcing the channel a given track reads from a given source:

```json
{ "kom-1-01t02.wav": { "Audio 1": 1, "Audio 2": 4, "Audio 3": 5 } }
```

Channel-map values must be integers in `1..64`; when the source or relinked file
declares its channel count, selecting a channel beyond it is an error. Invalid
maps never fall through to `CHANMODE 0`.

The REAPER action picks up `<name>.channels.json` beside the AAF automatically.

## Track pan

A constant `Pan value` in a top-level `Mono Audio Pan`, `Audio Pan`, or
`Audio Track Pan` operation is converted from AAF's `0..1` range to REAPER's
`-1..1` track pan. This preserves split-mono stereo tracks without relying on
`_L` and `_R` suffixes. Applied values are listed in `track_pans` in the report.

Varying pan automation, an invalid value, or conflicting nested pan operations
are not approximated. They remain in `unsupported` with a reason.

### Inferred stereo pairs

Media Composer keeps the default track pan outside the sequence, so an export
that sounds panned in Avid can carry no pan data at all. When no explicit pan
operation applies, adjacent tracks are hard-panned as a split-mono pair only if
every one of these holds:

- both tracks carry no explicit pan;
- their `PhysicalTrackNumber` values are a consecutive odd/even pair, scoped to
  one composition - `SlotID` is deliberately not used, as Avid's slot numbering
  would reverse the sides;
- clip count, position, length, and source offset match clip by clip;
- source names match once the trailing `_<channel>_<token>.<ext>` is stripped,
  and the channel numbers are an odd number and its successor;
- every source is mono;
- no third track shares that geometry, which would mean a multichannel group
  rather than a pair.

The odd track is panned `-1`, the even one `+1`. Every candidate pair is listed
in `stereo_pairs` in the report with `applied` and, when rejected, a `reason`;
each entry in `track_pans` carries `pan_source`, which is `explicit_pan`,
`inferred_stereo_pair`, `centered_no_match`, or `ambiguous_multichannel`.

Each recovered pair gets its own REAPER track group. Both tracks lead and
follow **Volume**, **Mute**, **Solo** and **Media/Razor Edit**, so either
side can control the pair. Pan remains independent. The report lists the group
number as `track_group` and keeps `item_groups` empty.
After 128 pairs in one RPP, any further pairs keep their pan settings and
remain independent. The report marks them with `grouping_skipped`.

Pass `--no-infer-stereo-pairs` to disable both automatic panning and grouping.
Explicit AAF pan settings still apply.

## Transitions

Only `Audio Dissolve`, `Mono Audio Dissolve`, and `Stereo Audio Dissolve` are
applied as REAPER item fades. The AAF operation name, cutpoint, parameters,
control points, and interpolation are preserved in `transition_details` in the
report. Because the RPP uses symmetric item fades rather than reproducing the
AAF curve and asymmetric cutpoint, each applied transition is explicitly
marked as an approximation. Other transitions remain `unsupported` and are
not decorated with invented fades.

## CLI

The converter supports Python 3.8 through 3.12. Python 3.13 and newer removed
the standard-library `aifc` module used for AIFF metadata, so those versions are
rejected until that reader is replaced. `pyaaf2 1.7.1` itself declares Python
3.7+ and its upstream test matrix includes 3.11; the installer therefore uses
Python 3.11.9 when it needs to install a runtime. This project's complete test
suite also passes on Python 3.12.10.

```powershell
py -3.11 -X utf8 "aaf_to_rpp.py" --input "C:\Media\session.aaf"
```

List what the AAF contains before converting:

```powershell
py -3.11 -X utf8 "aaf_to_rpp.py" --input "C:\Media\session.aaf" --list-compositions
```

Convert one composition, with explicit output paths:

```powershell
py -3.11 -X utf8 "aaf_to_rpp.py" --input "C:\Media\session.aaf" --composition 2 --output "C:\Media\session.rpp" --report "C:\Media\session.report.json"
```

Relink the media that came with the AAF, resolve ambiguities, and fix channels:

```powershell
py -3.11 -X utf8 "aaf_to_rpp.py" --input "C:\Media\session.aaf" --media-root "C:\Media\Sound" --media-map "C:\Media\session.media.json" --channel-map "C:\Media\session.channels.json"
```

## Windows installer

The distributable installer is:

```text
dist\AAF-to-RPP-Setup-Windows-x64.exe
```

It is intended for a normal, non-portable REAPER installation. The installer
has a Russian interface and performs these steps:

1. checks that REAPER has been run and asks the user to close it;
2. accepts an existing Python 3.8-3.12 installation;
3. if no compatible Python exists, offers to download the official signed
   Python 3.11.9 installer from `python.org` after explicit consent;
4. after separate consent, creates an isolated `.venv` under the installed
   converter and downloads only `pyaaf2==1.7.1` from PyPI;
5. backs up `reaper-kb.ini` and registers the Lua action automatically.

Python and `pyaaf2` are not embedded in the setup executable. Declining either
download still installs the converter files and opens the relevant official
instructions, but the action cannot convert AAF files until the environment is
configured. Running the installer again repeats the diagnosis and repairs the
environment without creating duplicate REAPER actions.

To build the installer, install Inno Setup 6 or 7 and run:

```powershell
powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
```

## macOS installer

Download and unpack:

```text
AAF-to-RPP-Setup-macOS.zip
```

Then Control-click `Install AAF to RPP.command` in Finder and choose **Open**.
The installer is an unsigned shell script, so a normal double-click may be
blocked by Gatekeeper the first time. It never requests administrator access.

The Russian interactive installer:

1. checks the normal REAPER resource folder and asks the user to close REAPER;
2. accepts Python 3.8-3.12 from python.org, Homebrew, or another normal install;
3. if Python is absent, offers to open the official Python 3.11.9 universal2
   installer page for Intel and Apple Silicon;
4. asks separately before creating `.venv` and downloading
   `pyaaf2==1.7.1` from PyPI;
5. copies the converter under `~/Library/Application Support/REAPER/Scripts`,
   backs up `reaper-kb.ini`, and registers the action.

The archive also contains `Uninstall AAF to RPP.command`. It removes only the
registered action and the installed `AAF to RPP` directory after confirmation.

Build the macOS archive on any supported Python platform:

```powershell
python installer/build_macos_package.py
```

## REAPER action

Install or run:

```text
reaper\AAF to RPP - Convert AAF to standalone project.lua
```

The action has a Russian interface, asks for an `.aaf`, and searches for media beside it automatically.
If the AAF holds more than one composition, the names are printed to the
console and a prompt defaults to composition 1 (0 = explicit all). It then runs
the Python converter via the installer's isolated `.venv`, opens the generated `.rpp`, and
directly verifies in REAPER that the opened project path, track count, and item
count match the converter output.

When the action is run directly from a development checkout without an
installer-created `.venv`, it probes Python 3.12 down through 3.8 and requires
`pyaaf2` to be importable there. On Windows it uses `.venv/Scripts/python.exe`;
on macOS it uses `.venv/bin/python3`.

Conversion runs asynchronously, so REAPER stays responsive. The worker writes
an atomic status file and a UTF-8 log in the system temporary folder; the action
polls completion with `reaper.defer`. After five minutes it stops monitoring
and shows the log path, while making clear that the worker itself may still be
running.

## Modules

- `aaf_reader.py`: top-level composition discovery and safe selection.
- `timeline_normalizer.py`: pyaaf2 source traversal and normalized clips.
- `media_resolver.py`: metadata-aware relink and channel/media maps.
- `rpp_writer.py`: conservative RPP serialization and conversion report.
- `aaf_to_rpp_lib.py`: compatibility facade and end-to-end orchestration.

Real vendor integration checks live in `tests/run_real_fixtures.py`; see
`tests/fixtures/README.md`. The runner verifies AAF identification metadata so
a synthetic file cannot silently stand in for Premiere, Nuendo, or Resolve.

## Notes

- Missing named linked media is still written into the RPP so REAPER can prompt
  for relinking when the project opens. Unidentifiable null references are
  preserved as source-less diagnostic items instead.
- For a supported dissolve, `Sequence.positions()` subtracts the transition's
  length, so the clips overlap by exactly the crossfade duration.
- A single `Mono Audio Gain` operation with linear amplitude automation is
  imported as a take volume envelope.
- Embedded media extraction, other FX and automation, video, and
  import-into-current-project are intentionally out of scope.

## Contributors

- [pereponkin](https://github.com/pereponkin) — author and maintainer.
- OpenAI Codex (AI coding assistant) — helped implement AAF clip colors and
  split-mono track grouping, test conversions in REAPER, and prepare the installers.

## Credits and licenses

AAF parsing is provided by
[pyaaf2](https://github.com/markreidvfx/pyaaf2), created by Mark Reid and
maintained with its contributors under the MIT License. This project does not
vendor or modify pyaaf2; installers download the pinned `1.7.1` release from
PyPI after explicit consent.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the complete pyaaf2
copyright and license text. AAF to RPP itself is released under the
[MIT License](LICENSE), Copyright (c) 2026 pereponkin.
