# Real AAF fixtures

The repository does not publish production AAF files: even linked-media AAFs
contain project names, source file names, user paths, and other identifying
metadata. Real fixtures are supplied locally to `run_real_fixtures.py`.

Required vendor set:

- Adobe Premiere Pro
- Steinberg Nuendo
- Blackmagic DaVinci Resolve

Run with direct paths:

```powershell
py -3.8 -X utf8 "tests\run_real_fixtures.py" `
  --fixture "premiere=D:\fixtures\premiere.aaf" `
  --fixture "nuendo=D:\fixtures\nuendo.aaf" `
  --fixture "resolve=D:\fixtures\resolve.aaf" `
  --require premiere,nuendo,resolve
```

Or copy `manifest.example.json` to an untracked local manifest and pass
`--manifest`. The runner verifies the AAF identification metadata before
conversion, chooses the only composition automatically (or composition 1 when
the fixture contains several), generates an RPP in a temporary directory, and
checks track/item geometry and the conservative RPP envelope.

The main REAPER action performs the final application-level check after
`Main_openProject`: the opened project path, track count, and item count must
match the converter output.
