# Changelog

Changes to ablebuild, newest first. Versions follow [semantic versioning](https://semver.org).

## [0.2.2] - 2027-01-01

### Fixed

- A clip that Push made or doubled while the song played was placed out of step, often off the
  beat, until the next launch on its track. Push starts such a clip at once, and Live plays it from
  where the track's clip was, or from where the song is if the track was silent: ablebuild started
  it from its beginning. The same goes for a clip that waited for its launch when Record was
  pressed. Recordings, and launches with the quantization off, are placed as before.

## [0.2.1] - 2027-01-01

### Fixed

- A track was silent after its playing clip was captured into a new scene, until something else
  was launched on it. Live plays the copy at once, and the log has it before it has the new scene:
  ablebuild did not know the clip yet and left it out. In six of eight real logs that was 1 to
  10 % of what played. If the new scene took the place of another one, the clip that had been there
  could be placed instead.
- A clip that was captured into a new scene, or moved up because a scene above it was deleted,
  started its loop again. It now plays on from where it was.

## [0.2.0] - 2026-12-19

### Added

- What was played without recording is in the result. With abledump 0.6 or later the log has
  what a Push sent, and with 0.7 the pitches of the pads of a Drum Rack. Notes that no clip
  recorded are put on a new track for each track they were played on, named `<track> played`. Its
  MIDI To is that track's instrument, so the notes sound as they did and the track keeps playing
  its own clips.
- The new tracks come after all others and are switched off. No track of the set moves, every
  other track is written exactly as before, and the rebuilt set sounds the same until one of them
  is turned on. A log in which nothing was played that way adds no track.
- `--no-played` leaves out what was played without recording.
- `--ports NAME` reads a MIDI port of the log as a keyboard: its notes are the pitches, played on
  the selected track. The report names a port that sent notes and was not read.
- The report has a `played` line, and a `note` for every played note that was left out, with the
  reason.
- A log of abledump 0.8 says which track was selected when it began, and which device of a track
  is its instrument. Both are read.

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

[0.2.2]: https://github.com/ktamas77/ablebuild/releases/tag/v0.2.2
[0.2.1]: https://github.com/ktamas77/ablebuild/releases/tag/v0.2.1
[0.2.0]: https://github.com/ktamas77/ablebuild/releases/tag/v0.2.0
[0.1.1]: https://github.com/ktamas77/ablebuild/releases/tag/v0.1.1
[0.1.0]: https://github.com/ktamas77/ablebuild/releases/tag/v0.1.0
