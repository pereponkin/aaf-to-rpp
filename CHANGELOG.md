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
