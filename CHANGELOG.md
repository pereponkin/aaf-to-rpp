# Changelog

## Unreleased

- Fixed AIFF items loading offline in REAPER: `.aif`, `.aiff`, and `.aifc`
  now use the `WAVE` source type, which is what REAPER itself writes.
- Fixed Ogg items by naming the decoder REAPER needs: `.ogg`, `.oga`, and
  `.opus` are probed for Opus, Vorbis or FLAC instead of always claiming
  `VORBIS`, which REAPER refuses to load for an Opus stream.
- Added inferred hard-left/right pan for Avid split-mono track pairs, since
  Media Composer does not export its default track pan. Disable with
  `--no-infer-stereo-pairs`.
- Grouped each recovered split-mono clip pair as one REAPER item group, so the
  two halves stay linked while editing.
- Fixed inferred pan overriding a track pan the AAF does carry: automation, an
  out-of-range value and conflicting nested pans all leave no single pan value,
  which is no longer read as "this track has no pan".
- Fixed `--composition all` changing what a single composition yields: pairs are
  now matched inside one composition only, and two compositions sharing a name
  no longer merge.
- Fixed Ogg codec detection reading a comment instead of the stream: the decoder
  is taken from the identification packet that opens the first page.
- Recognized `LegacySound` audio tracks and preserved single-clip linear
  `Mono Audio Gain` automation, including effects identified by AAF ID alone.
- Reported empty CLI conversions as errors while keeping the diagnostic JSON
  report and preserving any existing project file.
- Added source-based item colors and source recording names and IDs to the
  report. Preserved composition timecode and set the RPP frame rate and offset
  when the AAF supplies one compatible timecode segment.

## 0.6.0 - 2026-08-23

- Added an interactive Russian macOS installer and uninstaller.
- Added Intel and Apple Silicon support through Python universal2.
- Made the REAPER Lua action locate and invoke Python on Windows and macOS.
- Added conversion-scoped AAF metadata caches and media compatibility caches.
- Added MIT licensing and complete pyaaf2 attribution.
- Added GitHub Actions for tests and release artifacts.

## 0.5.0 - 2026-08-20

- Added the informed-consent Windows installer.
- Added robust media relinking, source channel mapping, track pan, transitions,
  offline items, composition selection, reporting, and REAPER result checks.
