# ablebuild

[![CI](https://github.com/ktamas77/ablebuild/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ktamas77/ablebuild/actions/workflows/ci.yml)

**Rebuilds a Live performance in Arrangement View.**

[abledump](https://github.com/ktamas77/abledump) writes down what happens in a Live Set while you
perform. ablebuild reads that log and the set you saved afterwards, and writes a new set with the
performance on the Arrangement timeline: every clip where it played, as it was when it played,
every control you moved as automation, and the pads you played without recording, on tracks of
their own.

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

It writes `<set name> (rebuilt).als` next to the set. Open the new set in Live and press Tab for
Arrangement View.

| Option | What it does |
|---|---|
| `-o FILE` | Write the new set somewhere else. |
| `-f` | Write over a file that is there already. |
| `--no-played` | Leave out [what you played without recording](#what-you-played-without-recording). |
| `--ports NAME` | Read a MIDI port of the log as a keyboard. A part of its name is enough, and the option can be given more than once. |

## What it rebuilds

- **Clips.** Each launch puts the clip on its track from the time it started to the time it
  stopped. A quantized launch starts on its grid line, not where the log line happens to be. A
  looped clip that is cut by a change starts again inside its loop, so it sounds on.
- **Scenes you captured or deleted while they played.** The clips play on where their loops were,
  as they do in Live.
- **Clips that Push made or doubled while the song played.** They start at once, in step with the
  clip they replaced, or with the song if the track was silent.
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

## What you played without recording

With abledump 0.6 or later the log has what a Push sent, so it has the pads you played while
nothing was recording: a fill over a playing clip, a part you tried and did not keep. No clip has
those notes. ablebuild puts them on new tracks:

- **One new track for each track that was played that way**, named `<track> played`. It has no
  devices. Its **MIDI To** is the track it was played on, with that track's instrument chosen
  below it, so its notes play the same instrument while the track keeps playing its own clips.
- **The new tracks come after all others.** No track of yours moves or gets another number, and
  every other track is written exactly as it is without them.
- **They are switched off.** The rebuilt set sounds as it does without them. Turn one on to hear
  what you played, and keep it, move it or delete it.
- **The notes are in clips named `played`**, which begin and end on bar lines. A note is where you
  pressed the pad and as long as you held it, with the velocity of the press.
- **What a clip recorded is not placed again.** The clip has it.

A log in which nothing was played that way adds no track, and `--no-played` leaves all of this
out.

A pad has a pitch in the log only on a Drum Rack: the sixteen pads that the rack shows, with
abledump 0.7 or later. Other pads are counted in the report and left out. `--ports NAME` reads
another MIDI port of the log as a keyboard: its notes are the pitches, played on the track that
was selected. The report names a port that sent notes and was not read.

## The report

ablebuild says what it did and what it left out. Nothing is left out without a line.

- `check` compares the clips at the end of the log with the clips of the set, note for note. If
  most differ, this is not the set that the log ends with, and a warning says so.
- `clips` and `automation` count what was placed, and `played` counts the notes that no clip
  recorded and the new tracks they are on.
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
- **Played without recording: pads of a Drum Rack.** A pad of another instrument has no pitch in
  the log: its layout follows the scale and the octave of the Push, which no log has.
- **Played without recording: what the pad sent.** The notes go straight to the instrument, so a
  MIDI effect in front of it does not get them, and a pad held with Note Repeat on is one long
  note. Pressure and slides are not carried over. Notes played while the song stood are left out:
  the log has no beat for them.
- **Played without recording: a keyboard.** `--ports` was made from what the log holds for a MIDI
  port, and was not tried with a keyboard. Its notes need abledump 0.8 or later, which says which
  device of a track is the instrument.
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
- What was played without recording was checked with a session of five minutes with a Push 3:
  pads of two Drum Racks, played over a running clip. Live 12.4.17 opened the rebuilt set without
  an error. The two new tracks came after the others and were switched off, with their clips
  where the pads were played. MIDI To of a new track showed the track and its Drum Rack, and with
  the track switched on, the pads sounded through that rack over the clip. Every other track was
  written as it is with `--no-played`.
- Where a clip is in its loop was compared with Live 12.4.17: a scene was captured, captured again
  and one above it deleted, and clips were made, doubled and recorded over while the song played.
  All 22 playing positions that Live gave are those that ablebuild reads from the log.
- How a track sends its notes to a device of another track was read from two sets in which that
  was set up by hand in Live 12.4.17: to a Drum Rack that is the first device of its track, and
  to an instrument behind a MIDI effect rack. The second showed that Live names the device by
  its id, not by its place on the track.
- The tests run it on small logs and sets that they make themselves, and on
  `samples/abledump-0.7.jsonl`: that session as abledump wrote it, with every name made up.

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
