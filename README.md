# ablebuild

[![CI](https://github.com/ktamas77/ablebuild/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ktamas77/ablebuild/actions/workflows/ci.yml)

**Rebuilds a Live performance in Arrangement View.**

[abledump](https://github.com/ktamas77/abledump) writes down what happens in a Live Set while you
perform. ablebuild reads that log and the set you saved afterwards, and writes a new set with the
performance on the Arrangement timeline: every clip where it played, as it was when it played, and
every control you moved as automation.

```console
$ ablebuild ~/abledump/"20261218-202713 my set.jsonl"
log: 14928 events, 96 minutes
set: my set.als, written by Ableton Live 12.4.17
check: 288 of the 288 clips that the log ends with are in the set, note for note
clips: 692 placed on 15 tracks, 2285 bars long
automation: 47 parameters with 8184 breakpoints, and 19 breakpoints of the tempo
note: 4 clips not in the set any more: placed with the notes of the log, without MPE and envelopes
note: automation that was recorded into Session clips is left out, in 86 placed clips
wrote /Users/you/Music/my set Project/my set (rebuilt).als
```

Your set is only read. The result is a new file next to it.

## Install

With [Homebrew](https://brew.sh):

    brew install ktamas77/tap/ablebuild

or take the one file. It needs Python 3.9 or newer and nothing else:

    curl -LO https://raw.githubusercontent.com/ktamas77/ablebuild/main/ablebuild.py
    python3 ablebuild.py --version

With the one file, run `python3 ablebuild.py` wherever this README says `ablebuild`.

## Use

1. Perform with [abledump](https://github.com/ktamas77/abledump) running.
2. **Save the set when you are done**, before you change anything else. ablebuild takes the clips
   from the set, so it needs the set as it was at the end of the log.
3. Run it:

       ablebuild LOG [SET]

`LOG` is the log in `~/abledump`. `SET` is the saved `.als`. Leave it out if the log knows where
the set is: abledump 0.2 and later write the path of a set that was saved when the log began.

It writes `<set name> (rebuilt).als` next to the set. `-o FILE` writes somewhere else, and `-f`
writes over a file that is there already. Open the new set in Live and press Tab for Arrangement
View.

## What it rebuilds

- **Clips.** Each launch puts the clip on its track from the time it started to the time it
  stopped. A quantized launch starts on its grid line, not where the log line happens to be. A
  looped clip that is cut by a change starts again inside its loop, so it sounds on.
- **Clips as they were.** A clip you kept playing while you added notes is placed in the versions
  it had: the bars before the overdub do not have the new notes. The clip itself comes from the
  set, with what the log does not know: MPE, release velocities, MIDI controller envelopes.
- **Clips you deleted.** They are in the log but not in the set. If another clip of the set
  shares notes with one, that clip is the base. If none does, the clip is made from the logged
  notes alone.
- **Automation.** Track volume, pan and mute, rack macros, plug-in parameters, and devices
  switched on and off. A move becomes a ramp from the tick before it, and the value holds between
  moves. A parameter that only follows a macro gets none: the macro is automated.
- **Tempo** changes, as automation of the main track.
- **Stops.** When playback was stopped and started again further back, the new part goes behind
  the old one, on a bar line.

The Arrangement begins at the bar where the first clip started. What was in the Arrangement
before is replaced. Session View is left as it is, and no Session clip is set to play, so that
the Arrangement is heard.

## The report

ablebuild says what it did and what it left out. Nothing is left out without a line.

- `check` compares the clips at the end of the log with the clips of the set, note for note. If
  most differ, this is not the set that the log ends with, and a warning says so.
- `clips` and `automation` count what was placed.
- Each `note` is something that is not in the result, with the count and the reason: a clip the
  set does not have any more, parameters on a device that was removed, parameters that ablebuild
  cannot find in the set.
- A `warning` is a reason to doubt the result: track names that differ between the log and the
  set, or a set of a Live version that ablebuild was not made with.

## Limits

- **The set must be the one the log ends with.** Tracks are matched by their order, and ablebuild
  stops if the log and the set do not have the same number of tracks.
- **Live 12.** It was made with sets of Live 12.4. For another version it warns and tries.
- **Audio clips** are placed by the same rules as MIDI clips if they are warped, but that was not
  tried on a real set. Unwarped audio clips are left out.
- **Automation in Session clips.** Automation that was recorded into a Session clip is not put
  on the Arrangement. The clips are counted in the report.
- **Sends** are not automated: their fader law was not measured. The volume fader is exact from
  -18 dB up, and below that it follows a curve through three measured faders.
- **Live's own devices.** A parameter is automated if the set stores it under the name that Live
  shows. That holds for some (EQ Three) and not for most. The others are named in the report.
- **Solo, arm and the crossfader** are not rebuilt. Live cannot automate solo and arm.
- **Notes you played without recording** are not in any clip, so they are not in the result.
- **A clip that already played when the log began** is placed from its start: where in its loop
  it was is not in the log.
- **One time signature.** The bar length is the one the log begins with.
- **Memory.** The whole set is read into memory: 1.5 GB and 24 seconds for a set whose XML is
  91 MB.

## How it was checked

ablebuild was made with one real performance: 96 minutes, 15 tracks, 14,928 events.

- All 288 clips that the log ends with are found in the saved set, note for note.
- 117 logged parameters were found in the set. For every one, the last value in the log is the
  value in the saved set. That is the check on the fader law and on where macros and plug-in
  parameters are stored.
- What it writes was compared with 87,197 Arrangement clips in 399 sets that Live 12 wrote.
- Live 12.4.17 opened the rebuilt set of that performance without an error and played it from
  the Arrangement, with the automation moving the controls.
- The tests run it on small logs and sets that they make themselves.

Not checked by a machine: that a rebuilt set sounds as the performance did. If Live refuses a
rebuilt set or a part is in the wrong place, please
[open an issue](https://github.com/ktamas77/ablebuild/issues) with what Live says. Your set is
never changed, so nothing is lost.

## Related projects

- [abledump](https://github.com/ktamas77/abledump) is the flight recorder: the remote script
  that writes the log.
- [ablesim](https://github.com/ktamas77/ablesim) is a 3D Ableton Push in the browser that plays
  along with your set, live from abledump or replayed from its log.

## Development

    python3 -m unittest discover -s tests

runs the tests. They need nothing but Python. `ablebuild.py` is the whole program. Changes are
listed in [CHANGELOG.md](CHANGELOG.md).

CI runs the tests on macOS with Python 3.9 and on Linux and Windows with the newest Python, and
lints with `ruff check`, `ruff format --check` and `actionlint`.

A release is made by a pull request that raises `__version__` and adds the entry to
`CHANGELOG.md`. Once it is merged and the tests have passed on `main`, CI makes the tag and the
[GitHub release](https://github.com/ktamas77/ablebuild/releases), with the changelog entry as its
notes. The Homebrew formula follows the release within the hour.

Pull requests are welcome. The maintainer reviews and merges them by hand.

## License

[MIT](LICENSE)
