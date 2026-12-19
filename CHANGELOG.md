# Changelog

Changes to ablebuild, newest first. Versions follow [semantic versioning](https://semver.org).

## [0.1.1] - 2026-12-19

### Fixed

- A rebuilt set opened with every track stopped in Session View. That silences the Arrangement:
  its clips were greyed out until Back to Arrangement was pressed. The tracks are now saved as
  playing their Arrangement, which is how Live saves a track that has Arrangement clips.

### Changed

- A rebuilt set opens at the start of the Arrangement, not where the song stood when the set was
  saved.

## [0.1.0] - 2026-12-19

The first release: `ablebuild LOG [SET]` writes `<set name> (rebuilt).als` next to the set.

### Added

- Every clip that played is put on the Arrangement timeline where it played. A quantized launch
  starts on its grid line, a clip that was cut short starts again inside its loop, and playback
  that was started again further back goes behind what was played before.
- A clip is placed as it was when it played: with the notes it had then, and with what only the
  set knows of it, which is MPE, release velocities and MIDI controller envelopes. A clip that was
  deleted since is made from the notes of the log.
- What a hand moved becomes automation: track volume, pan and mute, rack macros, plug-in
  parameters, devices switched on and off, and the tempo.
- Logs of abledump 0.1 to 0.3 are read. Before 0.3 a track's id was its position: the tracks are
  followed by their names and clips.
- A report of what was placed and what was left out, and a check that the set is the one the log
  ends with.

[0.1.1]: https://github.com/ktamas77/ablebuild/releases/tag/v0.1.1
[0.1.0]: https://github.com/ktamas77/ablebuild/releases/tag/v0.1.0
