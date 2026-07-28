# AAF to RPP

Converts a linked-audio AAF into a standalone REAPER `.rpp` project.

It supports a deliberate subset: top-level audio timeline slots, sequences,
fillers, transitions, source clips that resolve to linked media locators, and
effect operation groups whose inputs all point to the same source range. The
audio clip is retained from those operation groups while ignored gain
operations are written to the report JSON.

A slot's segment is not always a sequence. Premiere wraps a whole track in an
OperationGroup when the track carries a pan or a gain, and the timeline sits in
that group's single input - the shape it uses for the `_L`/`_R` halves of a
stereo track. Those wrappers are peeled off and logged as `track_operation`;
without that the track is lost entirely, not just its effect.

## Compositions

An AAF can hold several top-level compositions - Premiere writes one per
exported sequence. All of them are converted by default, each into its own
REAPER track folder, every composition starting at 0:00. Offsetting them
against each other would invent an arrangement the AAF never stated.

Use `--composition` to take just one, by 1-based index or by name.

## Media

AAF locators hold the paths of the machine the edit was cut on, which never
match the dub stage. `--media-root DIR` (repeatable) indexes a folder by file
name and repoints every clip with one unique match, case-insensitively and
regardless of subfolder. Ambiguous basename or stem matches are not guessed:
the clip stays offline and every candidate is listed in
`media.ambiguous_matches` in the report.

Clips without a locator or a resolvable source chain keep a placeholder path
and their original timeline geometry. They are listed as `no_locator` in the
report so REAPER can display them as offline items and offer relinking.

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

The REAPER action picks up `<name>.channels.json` beside the AAF automatically.

## CLI

```powershell
py -3.8 -X utf8 "AAF to RPP\aaf_to_rpp.py" --input "D:\path\session.aaf"
```

List what the AAF contains before converting:

```powershell
py -3.8 -X utf8 "AAF to RPP\aaf_to_rpp.py" --input "D:\path\session.aaf" --list-compositions
```

Convert one composition, with explicit output paths:

```powershell
py -3.8 -X utf8 "AAF to RPP\aaf_to_rpp.py" --input "D:\path\session.aaf" --composition 2 --output "D:\path\session.rpp" --report "D:\path\session.report.json"
```

Relink the media that came with the AAF, and fix the take channels:

```powershell
py -3.8 -X utf8 "AAF to RPP\aaf_to_rpp.py" --input "D:\path\session.aaf" --media-root "D:\path\Sound" --channel-map "D:\path\session.channels.json"
```

## REAPER action

Install or run:

```text
AAF to RPP\reaper\AAF to RPP - Convert AAF to standalone project.lua
```

The action asks for an `.aaf`. If it holds more than one composition, the names
are printed to the console and a prompt asks which to take (0 = all). It then
runs the Python converter via `py -3.8 -X utf8` and opens the generated `.rpp`.

## Notes

- Missing linked media is still written into the RPP so REAPER can prompt for
  relinking when the project opens.
- A Transition becomes a fade-out on the outgoing clip and a fade-in on the
  incoming one. `Sequence.positions()` already subtracts the transition's
  length, so the clips overlap by exactly the crossfade.
- Embedded media extraction, FX, automation, video, and
  import-into-current-project are intentionally out of scope.
