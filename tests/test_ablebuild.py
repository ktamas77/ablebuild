"""ablebuild on logs and sets that are made here: small, and shaped as abledump and Live write them."""

import contextlib
import gzip
import io
import json
import os
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import ablebuild  # noqa: E402

# --- a log, as abledump writes it ------------------------------------------


def info(name, length=4.0, **more):
    """What the log says of a clip."""
    clip = {"name": name, "is_recording": False, "looping": True, "loop_start": 0.0, "loop_end": length}
    clip.update(start_marker=0.0, end_marker=length, muted=False, color=1, is_midi_clip=True, length=length)
    return {**clip, **more}


def track(tid, name, clips=None, devices=(), **more):
    mixer = [["Track Volume", 0.85, 0.0, 1.0], ["Track Panning", 0.0, -1.0, 1.0], ["A-Reverb", 0.0, 0.0, 1.0]]
    clips = {str(slot): clip for slot, clip in (clips or {}).items()}
    return {"id": tid, "name": name, "mute": False, "playing_slot_index": -1, "mixer": mixer, **more} | {
        "devices": list(devices),
        "clips": clips,
    }


RACK = {
    "device": "0",
    "name": "Rack",
    "class": "InstrumentGroupDevice",
    "params": [["Device On", 1.0, 0.0, 1.0], ["Macro 1", 0.0, 0.0, 127.0]],
    "chains": [
        {
            "devices": [
                {
                    "device": "0/0/0",
                    "name": "Synth",
                    "class": "PluginDevice",
                    "params": [["Device On", 1.0, 0.0, 1.0], ["Cutoff", 0.5, 0.0, 1.0], ["Drive", 0.0, 0.0, 1.0]],
                }
            ]
        }
    ],
}


class Log:
    """Events at 120 BPM: a beat is half a second."""

    def __init__(self, version="0.3.0", **session):
        self.events = []
        self.add("session", 0, **({"version": version} if version else {}), **session)

    def add(self, e, beat, **fields):
        self.events.append({"seq": len(self.events) + 1, "t": 1000 + beat / 2, "beat": beat, "e": e, **fields})
        return self

    def snapshot(self, tracks, beat=0, **song):
        song = {"clip_trigger_quantization": 4, "signature_numerator": 4, "signature_denominator": 4, **song}
        return self.add("snapshot", beat, tempo=120.0, song={"is_playing": True, **song}, tracks=tracks)

    def launch(self, tid, slot, beat, pressed=True):
        if pressed:
            self.add("track", beat - 1.5, track=tid, prop="fired_slot_index", value=slot)
        return self.add("track", beat, track=tid, prop="playing_slot_index", value=slot)

    def replay(self):
        return ablebuild.Replay(self.events)

    def write(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(event) + "\n" for event in self.events)


def segments(replay):
    return [(tid, clip.info["name"], start, end) for tid, clip, start, end, _ in replay.segments]


# --- a set, as Live writes it ----------------------------------------------


def clip_xml(name, notes, length=4, envelopes=()):
    """A Session MIDI clip. Every note has a release velocity of 33 and an MPE curve."""
    keys = {}
    for number, (pitch, start, duration) in enumerate(notes, 1):
        note = '<MidiNoteEvent Time="%s" Duration="%s" Velocity="100" OffVelocity="33" NoteId="%d" />'
        keys.setdefault(pitch, []).append(note % (start, duration, number))
    key_tracks = "".join(
        '<KeyTrack Id="%d"><Notes>%s</Notes><MidiKey Value="%d" /></KeyTrack>' % (i, "".join(events), pitch)
        for i, (pitch, events) in enumerate(keys.items())
    )
    curves = "".join('<PerNoteEventList Id="%d" NoteId="%d" CC="-2" />' % (i, i + 1) for i in range(len(notes)))
    envelopes = "".join(
        '<ClipEnvelope Id="%d"><EnvelopeTarget><PointeeId Value="%s" /></EnvelopeTarget></ClipEnvelope>' % pair
        for pair in enumerate(envelopes)
    )
    return (
        f'<MidiClip Id="0" Time="0"><CurrentStart Value="0" /><CurrentEnd Value="{length}" /><Loop>'
        f'<LoopStart Value="0" /><LoopEnd Value="{length}" /><StartRelative Value="0" /><LoopOn Value="true" />'
        f'<OutMarker Value="{length}" /><HiddenLoopStart Value="0" /><HiddenLoopEnd Value="{length}" /></Loop>'
        f'<Name Value="{name}" /><Disabled Value="false" /><Envelopes><Envelopes>{envelopes}</Envelopes></Envelopes>'
        f"<Notes><KeyTracks>{key_tracks}</KeyTracks><PerNoteEventStore><EventLists>{curves}</EventLists>"
        f'</PerNoteEventStore><NoteIdGenerator><NextId Value="{len(notes) + 1}" /></NoteIdGenerator></Notes></MidiClip>'
    )


def control(tag, target, low=0, high=1, manual=0):
    return (
        f'<{tag}><Manual Value="{manual}" /><MidiControllerRange><Min Value="{low}" /><Max Value="{high}" />'
        f'</MidiControllerRange><AutomationTarget Id="{target}" /></{tag}>'
    )


def switch(tag, target):
    return '<%s><Manual Value="true" /><AutomationTarget Id="%d" /></%s>' % (tag, target, tag)


def rack_xml(base):
    """What RACK is in a set: a rack with one macro, and a plug-in in its chain."""
    cutoff = control("ParameterValue", base + 23, manual=0.5)
    drive = control("ParameterValue", base + 24)
    plugin = (
        '<PluginDevice Id="0">%s<ParameterList>'
        '<PluginFloatParameter Id="0"><ParameterName Value="Cutoff" />%s</PluginFloatParameter>'
        '<PluginFloatParameter Id="1"><ParameterName Value="Drive" />%s</PluginFloatParameter>'
        "</ParameterList></PluginDevice>"
    ) % (switch("On", base + 22), cutoff, drive)
    return (
        '<InstrumentGroupDevice Id="0">%s%s<Branches><InstrumentBranch Id="0"><DeviceChain>'
        "<MidiToAudioDeviceChain><Devices>%s</Devices></MidiToAudioDeviceChain></DeviceChain></InstrumentBranch>"
        "</Branches></InstrumentGroupDevice>"
    ) % (switch("On", base + 20), control("MacroControls.0", base + 21, high=127), plugin)


def track_xml(number, name, clips, devices=False, arrangement=""):
    """A MIDI track. Its targets are numbered from 100 * (number + 1): volume +0, pan +1, mute +2."""
    base = 100 * (number + 1)
    slots = "".join(
        '<ClipSlot Id="%d"><ClipSlot><Value>%s</Value></ClipSlot></ClipSlot>' % (slot, clip or "")
        for slot, clip in enumerate(clips)
    )
    return (
        '<MidiTrack Id="{number}"><Name><EffectiveName Value="{name}" /><UserName Value="" /></Name>'
        '<TrackGroupId Value="7" /><SavedPlayingSlot Value="0" /><SavedPlayingOffset Value="2" />'
        "<AutomationEnvelopes><Envelopes /></AutomationEnvelopes><DeviceChain>"
        '<MidiOutputRouting><Target Value="MidiOut/None" /><UpperDisplayString Value="None" />'
        '<LowerDisplayString Value="" /></MidiOutputRouting><Mixer>{volume}{pan}{speaker}</Mixer>'
        '<MainSequencer><Recorder><IsArmed Value="true" /></Recorder><MonitoringEnum Value="0" />'
        "<ClipSlotList>{slots}</ClipSlotList><ClipTimeable><ArrangerAutomation>"
        "<Events>{arrangement}</Events></ArrangerAutomation></ClipTimeable></MainSequencer>"
        "<DeviceChain><Devices>{devices}</Devices></DeviceChain></DeviceChain></MidiTrack>"
    ).format(
        number=number,
        name=name,
        volume=control("Volume", base, low=0.0003162277571, high=1.99526238, manual=1),
        pan=control("Pan", base + 1, low=-1),
        speaker=switch("Speaker", base + 2),
        slots=slots,
        arrangement=arrangement,
        devices=rack_xml(base) if devices else "",
    )


def write_set(path, tracks, head='<?xml version="1.0" encoding="UTF-8"?>\n'):
    main = (
        "<MainTrack><AutomationEnvelopes><Envelopes /></AutomationEnvelopes><DeviceChain><Mixer>"
        '<Tempo><Manual Value="120" /><AutomationTarget Id="8" /></Tempo></Mixer></DeviceChain></MainTrack>'
        '<Transport><CurrentTime Value="48.5" /></Transport>'  # where the song stood when the set was saved
        '<NextPointeeId Value="5000" />'
    )
    xml = (
        '%s<Ableton MajorVersion="5" Creator="Ableton Live 12.4.17"><LiveSet><Tracks>%s</Tracks>%s</LiveSet></Ableton>'
    )
    with gzip.open(path, "wb") as f:
        f.write((xml % (head, "".join(tracks), main)).encode())


def envelope(element, target):
    """The automation of one target: [(time, value)]."""
    for found in element.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
        if found.find("EnvelopeTarget/PointeeId").get("Value") == str(target):
            return [(float(e.get("Time")), e.get("Value")) for e in found.find("Automation/Events")]


def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        ablebuild.main([str(arg) for arg in args])
    return out.getvalue()


# --- the tests -------------------------------------------------------------


class HelpersTest(unittest.TestCase):
    def test_gain_is_lives_fader(self):
        self.assertAlmostEqual(ablebuild.gain(0.85), 1.0)  # 0 dB
        self.assertAlmostEqual(ablebuild.gain(1.0), 10 ** (6 / 20))  # +6 dB
        self.assertAlmostEqual(ablebuild.gain(0.4), 10 ** (-18 / 20))
        self.assertAlmostEqual(ablebuild.gain(0.3125), 10 ** (-23.204 / 20), places=4)  # measured in a set
        self.assertEqual(ablebuild.gain(0), ablebuild.SILENT)
        steps = [ablebuild.gain(i / 200) for i in range(201)]
        self.assertEqual(steps, sorted(steps))

    def test_read_log_takes_the_longest_copy_and_skips_a_cut_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "log.jsonl")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"seq": 1, "e": "session"}\n{"seq": 2, "e": "end"}\n')
                f.write(
                    '{"seq": 1, "e": "session"}\n{"seq": 2, "e": "snapshot"}\n{"seq": 3, "e": "end"}\n{"seq": 4, "e"'
                )
            self.assertEqual([event["e"] for event in ablebuild.read_log(path)], ["session", "snapshot", "end"])

    def test_breakpoints_hold_and_then_ramp(self):
        moves = [(10, 0.5, 0.2), (10.2, 0.6, 0.2), (20, 0.9, 0.2)]
        first, points = ablebuild.breakpoints(0.1, moves, 0)
        self.assertEqual(first, 0.1)
        self.assertEqual(points, [(9.8, 0.1), (10, 0.5), (10.2, 0.6), (19.8, 0.6), (20, 0.9)])

    def test_a_move_before_the_arrangement_begins_is_where_the_control_starts(self):
        self.assertEqual(
            ablebuild.breakpoints(0.1, [(10, 0.5, 0.2), (20, 0.9, 0.2)], 16), (0.5, [(3.8, 0.5), (4, 0.9)])
        )

    def test_a_preset_that_loads_is_not_a_hand(self):
        log = Log(version=None).snapshot([track("t0", "Bass", devices=[RACK])])
        for number in range(40):  # abledump before 0.3 logged every parameter of the preset
            log.add("param", 8, track="t0", device="0/0/0", device_name="Synth", param="P%d" % number, value=0.5)
        log.add("param", 12, track="t0", device="0/0/0", device_name="Synth", param="P1", value=0.7)
        replay = log.replay()
        self.assertEqual(list(replay.moves), [("t0", "0/0/0", "Synth", "P1")])
        self.assertEqual(replay.first["t0", "0/0/0", "Synth", "P1"], 0.5)

    def test_played_notes_are_in_clips_that_begin_and_end_on_bar_lines(self):
        notes = [[60, 0.5, 1.0, 100, False], [62, 3.75, 0.5, 100, False], [64, 9.0, 1.0, 100, False]]
        late = [65, 20.0, 5.0, 100, False]
        self.assertEqual(ablebuild.phrases([late] + notes, 4), [[0, 12, notes], [20, 28, [late]]])
        self.assertEqual(ablebuild.phrases([], 4), [])

    def test_the_instrument_of_a_track_is_the_device_that_live_calls_one(self):
        arp = {"device": "0", "class": "MidiArpeggiator", "type": "midi_effect"}
        inner = {"device": "1/0/0", "class": "Operator", "type": "instrument"}
        outer = {
            "device": "1",
            "class": "InstrumentGroupDevice",
            "type": "instrument",
            "chains": [{"devices": [inner]}],
        }
        echo = {"device": "2", "class": "Echo", "type": "audio_effect"}
        flat = {"mixer": {"params": []}, "0": arp, "1": outer, "1/0/0": inner, "2": echo}
        self.assertEqual(ablebuild.instrument(flat), "1")
        self.assertIsNone(ablebuild.instrument({"mixer": {"params": []}, "0": arp, "1": echo}))

    def test_before_abledump_08_only_a_drum_rack_tells_that_it_is_the_instrument(self):
        untyped = {
            "0": {"device": "0", "class": "MidiArpeggiator"},
            "1": {"device": "1", "class": "InstrumentGroupDevice"},
        }
        self.assertIsNone(ablebuild.instrument(untyped))
        self.assertEqual(ablebuild.instrument({**untyped, "1/0/0": kit(path="1/0/0")}), "1")


class ReplayTest(unittest.TestCase):
    def test_a_launch_starts_on_its_grid_line_and_live_saying_it_again_is_no_launch(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})])
        log.launch("t0", 0, 16.02)
        log.add("track", 24.6, track="t0", prop="playing_slot_index", value=0)  # as when recording ends
        log.add("track", 31.97, track="t0", prop="playing_slot_index", value=-2)
        self.assertEqual(segments(log.replay()), [("t0", "A", 16.0, 32.0)])

    def test_a_pressed_launch_button_starts_the_clip_anew(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})])
        log.launch("t0", 0, 16).launch("t0", 0, 24).launch("t0", -2, 32, pressed=False)
        self.assertEqual(segments(log.replay()), [("t0", "A", 16.0, 24.0), ("t0", "A", 24.0, 32.0)])

    def test_a_launch_off_the_grid_keeps_its_time(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})])
        log.launch("t0", 0, 17.5).launch("t0", -2, 32, pressed=False)
        self.assertEqual(segments(log.replay()), [("t0", "A", 17.5, 32.0)])

    def test_a_clip_that_still_plays_ends_with_the_log(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})]).launch("t0", 0, 16).add("end", 40)
        self.assertEqual(segments(log.replay()), [("t0", "A", 16.0, 40.0)])

    def test_playback_that_starts_again_further_back_goes_behind_what_was_played(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})]).launch("t0", 0, 16)
        log.add("song", 38, prop="is_playing", value=False)
        log.add("song", 8, prop="is_playing", value=True)  # the next bar line after 38 is 40
        log.launch("t0", -2, 16, pressed=False)
        self.assertEqual(segments(log.replay()), [("t0", "A", 16.0, 38.0), ("t0", "A", 40.0, 48.0)])

    def test_an_old_log_counts_its_tracks_anew_in_every_snapshot(self):
        log = Log(version=None).snapshot([track("t0", "Bass", {0: info("A")}), track("t1", "Keys", {0: info("B")})])
        log.snapshot([track("t0", "New"), track("t1", "Bass", {0: info("A")}), track("t2", "Keys", {0: info("B")})], 8)
        log.launch("t2", 0, 16).launch("t2", -2, 32, pressed=False)
        replay = log.replay()
        self.assertEqual(replay.tracks, ["t+1", "t0", "t1"])
        self.assertEqual([replay.names[tid] for tid in replay.tracks], ["New", "Bass", "Keys"])
        self.assertEqual(segments(replay), [("t1", "B", 16.0, 32.0)])

    def test_a_new_log_keeps_its_track_ids(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")}), track("t1", "Keys", {0: info("B")})])
        log.add("tracks", 8, order=["t2", "t1"], added=[track("t2", "New", {0: info("C")})], removed=["t0"])
        log.launch("t1", 0, 16).launch("t2", 0, 16).add("end", 32)
        replay = log.replay()
        self.assertEqual(replay.tracks, ["t2", "t1"])
        self.assertEqual(sorted(segments(replay)), [("t1", "B", 16.0, 32.0), ("t2", "C", 16.0, 32.0)])

    def test_notes_that_were_played_into_a_running_clip_hold_from_one_loop_before_the_dump(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})]).launch("t0", 0, 16)
        first, second = [[60, 0.0, 1.0, 100, False]], [[60, 0.0, 1.0, 100, False], [64, 2.0, 1.0, 90, False]]
        log.add("notes", 20, track="t0", slot=0, clip="A", notes=first)
        log.add("song", 30, prop="session_record", value=True)
        log.add("notes", 40, track="t0", slot=0, clip="A", notes=second)  # quiet for 2.4 beats, and a loop of 4
        log.add("end", 48)
        ((_, clip, start, end, _),) = log.replay().segments
        pieces = [(a, b, notes) for a, b, _, notes in ablebuild.pieces(clip, start, end)]
        self.assertEqual([(a, b) for a, b, _ in pieces], [(16.0, 33.6), (33.6, 48.0)])
        self.assertEqual([notes for _, _, notes in pieces], [first, second])

    def test_notes_that_were_drawn_hold_from_the_edit(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A")})]).launch("t0", 0, 16)
        log.add("notes", 20, track="t0", slot=0, clip="A", notes=[[60, 0.0, 1.0, 100, False]])
        log.add("notes", 40, track="t0", slot=0, clip="A", notes=[])
        clip = log.add("end", 48).replay().slots["t0"][0]
        self.assertEqual([round(version[0], 4) for version in clip.versions], [0.0, 37.6])

    def test_a_duplicated_scene_is_told_from_the_scene_below_by_the_other_tracks(self):
        same = info("Take")  # two clips of one track that look the same and hold other notes
        log = Log().snapshot(
            [track("t0", "Bass", {0: same, 1: same}), track("t1", "Keys", {0: info("X"), 1: info("Y")})]
        )
        log.add("notes", 4, track="t0", slot=0, clip="Take", notes=[[60, 0.0, 1.0, 100, False]])
        log.add("notes", 4, track="t0", slot=1, clip="Take", notes=[[72, 0.0, 1.0, 100, False]])
        was = log.replay().slots["t0"]
        grid = {"t0": {"0": same, "1": same, "2": same}, "t1": {"0": info("X"), "1": info("X"), "2": info("Y")}}
        now = log.add("scenes", 8, scenes=[], clips=grid).replay().slots["t0"]
        self.assertEqual([now[slot].notes[0][0] for slot in (0, 1, 2)], [60, 60, 72])
        self.assertEqual(was[1].notes, now[2].notes)

    def captured(self, grid, slot=1, late=0.4, clips=None):
        """A launches at 16. At 26.3 the scene is captured into this slot: Live plays the copy at once, and the log has
        the scenes only after that."""
        log = Log().snapshot([track("t0", "Bass", clips or {0: info("A", 8.0)})]).launch("t0", 0, 16)
        log.add("track", 26.3, track="t0", prop="playing_slot_index", value=slot, clip="A")
        log.add("param", 26.4, track="t0", device="mixer", param="Track Volume", value=0.5)
        return log.add("scenes", 26.3 + late, scenes=[], clips={"t0": grid})

    def test_a_captured_scene_plays_on_where_its_clips_were(self):
        log = self.captured({"0": info("A", 8.0), "1": info("A", 8.0)}).add("end", 40)
        replay = log.replay()
        self.assertEqual([segment[2:] for segment in replay.segments], [(16.0, 26.3, 16.0), (26.3, 40.0, 16.0)])
        self.assertEqual([clip for _, clip, *_ in replay.segments], [replay.slots["t0"][0], replay.slots["t0"][1]])
        self.assertEqual(replay.unknown, 0)

    def test_a_captured_scene_is_found_when_live_was_busy_for_seconds(self):
        log = self.captured({"0": info("A", 8.0), "1": info("A", 8.0)}, late=6).add("end", 40)  # 3 s
        self.assertEqual(segments(log.replay()), [("t0", "A", 16.0, 26.3), ("t0", "A", 26.3, 40.0)])

    def test_a_scene_captured_above_another_does_not_play_the_clip_that_was_in_its_place(self):
        grid = {"0": info("A", 8.0), "1": info("A", 8.0), "2": info("B")}
        log = self.captured(grid, clips={0: info("A", 8.0), 1: info("B")}).add("end", 40)
        played = log.replay().segments
        self.assertEqual({(clip.info["name"], launch) for _, clip, _, _, launch in played}, {("A", 16.0)})
        self.assertEqual(sum(end - start for _, _, start, end, _ in played), 24.0)

    def test_a_captured_clip_has_the_notes_of_the_clip_that_played_not_of_the_one_above(self):
        same = info("A", 8.0)
        log = Log().snapshot([track("t0", "Bass", {0: same, 1: same})])
        log.add("notes", 4, track="t0", slot=0, clip="A", notes=[[60, 0.0, 1.0, 100, False]])
        log.add("notes", 4, track="t0", slot=1, clip="A", notes=[[72, 0.0, 1.0, 100, False]])
        log.launch("t0", 0, 16).add("track", 26.3, track="t0", prop="playing_slot_index", value=2, clip="A")
        log.add("scenes", 26.5, scenes=[], clips={"t0": {"0": same, "1": same, "2": same}})
        self.assertEqual(log.add("end", 40).replay().segments[-1][1].notes[0][0], 60)

    def test_a_clip_that_did_not_wait_for_the_grid_plays_on_from_where_the_track_was(self):
        """Push makes a clip, or doubles one, and starts it at once "in legato". What is expected
        here is where Live 12.4.17 played when that was done to it."""

        def made(log, slot, beat, **more):
            log.add("clip_added", beat - 0.1, track="t0", slot=slot, **info("N%d" % slot, 7.0, **more))
            return log.launch("t0", slot, beat, pressed=False)

        def launches(log):
            return [(start, launch) for _, _, start, _, launch in log.add("end", 60).replay().segments]

        def log(**song):
            return Log().snapshot([track("t0", "Bass", {0: info("A", 5.0), 1: info("B", 5.0)})], **song)

        # Over a clip that plays: from where that one was. On a silent track: from where the song is.
        self.assertEqual(launches(made(log().launch("t0", 0, 4), 5, 25.17)), [(4, 4), (25.17, 4)])
        self.assertEqual(launches(made(log(), 6, 34.11)), [(34.11, 0)])
        # Record was pressed while a launched clip waited for the bar.
        waited = log().launch("t0", 0, 4).launch("t0", 1, 46.83)
        waited.add("song", 46.83, prop="session_record", value=True)  # the log has it after the launch
        self.assertEqual(launches(waited), [(4, 4), (46.83, 4)])
        # A Follow Action, a clip with a quantization of its own, a launch that was logged early or late:
        # they are off the grid too, and begin at the clip's start.
        for pressed in (True, False):
            other = log().launch("t0", 0, 4).launch("t0", 1, 10.5, pressed)
            self.assertEqual(launches(other), [(4, 4), (10.5, 10.5)])
        # With the quantization off every launch is off the grid, and begins at the clip's start.
        free = log().add("song", 1, prop="clip_trigger_quantization", value=0).launch("t0", 0, 8.05, pressed=False)
        self.assertEqual(launches(free), [(8.05, 8.05)])
        # A new recording begins at its own start.
        self.assertEqual(launches(made(log(), 6, 34.11, is_recording=True)), [(34.11, 34.11)])

    def test_every_track_of_a_captured_scene_has_the_notes_that_played_if_they_are_logged_one_by_one(self):
        same = info("A", 8.0)
        log = Log().snapshot([track(tid, tid, {0: same, 1: same}) for tid in ("t0", "t1")])
        for tid in ("t0", "t1"):
            log.add("notes", 4, track=tid, slot=0, clip="A", notes=[[60, 0.0, 1.0, 100, False]])
            log.add("notes", 4, track=tid, slot=1, clip="A", notes=[[72, 0.0, 1.0, 100, False]])
        log.launch("t0", 0, 16).launch("t1", 0, 16)
        log.add("track", 26.3, track="t0", prop="playing_slot_index", value=2, clip="A")
        log.add("track", 26.31, track="t1", prop="playing_slot_index", value=2, clip="A")
        log.add("scenes", 26.5, scenes=[], clips={tid: {"0": same, "1": same, "2": same} for tid in ("t0", "t1")})
        slots = log.add("end", 40).replay().slots
        self.assertEqual([slots[tid][2].notes[0][0] for tid in ("t0", "t1")], [60, 60])

    def test_a_scene_captured_twice_before_the_log_has_the_scenes(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A", 8.0)})]).launch("t0", 0, 16)
        for beat, slot in ((26.3, 1), (29.1, 2)):
            log.add("track", beat, track="t0", prop="playing_slot_index", value=slot, clip="A")
        log.add("scenes", 29.5, scenes=[], clips={"t0": {str(slot): info("A", 8.0) for slot in range(3)}})
        starts = [segment[2:] for segment in log.add("end", 40).replay().segments]
        self.assertEqual(starts, [(16.0, 26.3, 16.0), (26.3, 29.1, 16.0), (29.1, 40.0, 16.0)])

    def test_a_clip_plays_on_when_a_scene_above_it_is_deleted(self):
        same = info("A", 8.0)  # the scene that is deleted looks as the one that plays
        log = Log().snapshot([track("t0", "Bass", {0: same, 1: same})])
        log.add("notes", 4, track="t0", slot=0, clip="A", notes=[[60, 0.0, 1.0, 100, False]])
        log.add("notes", 4, track="t0", slot=1, clip="A", notes=[[72, 0.0, 1.0, 100, False]])
        log.launch("t0", 1, 16).add("track", 26.3, track="t0", prop="playing_slot_index", value=0, clip="A")
        log.add("scenes", 26.5, scenes=[], clips={"t0": {"0": same}}).add("end", 40)
        replay = log.replay()
        self.assertEqual([segment[2:] for segment in replay.segments], [(16.0, 40.0, 16.0)])
        self.assertEqual(replay.segments[0][1].notes[0][0], 72)
        self.assertIs(replay.slots["t0"][0], replay.segments[0][1])

    def test_a_captured_clip_has_the_notes_that_came_just_before(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A", 8.0)})]).launch("t0", 0, 16)
        # An undo gives the slot another clip: the log has that first, and its notes a second later.
        log.add("clip_added", 24.6, track="t0", slot=0, **info("A", 8.0))
        log.add("track", 24.6, track="t0", prop="playing_slot_index", value=0, clip="A")
        log.add("notes", 26, track="t0", slot=0, clip="A", notes=[[60, 0.0, 1.0, 100, False]])
        log.add("track", 26.3, track="t0", prop="playing_slot_index", value=1, clip="A")
        log.add("scenes", 26.5, scenes=[], clips={"t0": {"0": info("A", 8.0), "1": info("A", 8.0)}}).add("end", 40)
        self.assertEqual(log.replay().slots["t0"][1].notes, [[60, 0.0, 1.0, 100, False]])

    def test_a_recording_that_starts_before_a_scene_is_added_is_a_clip_of_its_own(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A", 8.0)})]).launch("t0", 0, 16)
        new = info("A", 8.0, is_recording=True, loop_end=63072000.0)
        log.add("clip_added", 26.3, track="t0", slot=1, **new)
        log.add("track", 26.3, track="t0", prop="playing_slot_index", value=1, clip="A")
        log.add("scenes", 27, scenes=[], clips={"t0": {"0": info("A", 8.0), "1": new}}).add("end", 40)
        self.assertEqual([segment[2:] for segment in log.replay().segments], [(16.0, 26.3, 16.0), (26.3, 40.0, 26.3)])

    def test_a_clip_of_a_captured_scene_starts_anew_when_it_is_launched(self):
        log = self.captured({"0": info("A", 8.0), "1": info("A", 8.0)}).launch("t0", 0, 32).launch("t0", 1, 36)
        starts = [segment[2:] for segment in log.add("end", 40).replay().segments]
        self.assertEqual(starts, [(16.0, 26.3, 16.0), (26.3, 32.0, 16.0), (32.0, 36.0, 32.0), (36.0, 40.0, 36.0)])

    def test_a_scene_that_was_added_while_a_launch_waited_leaves_the_launch_as_it_was(self):
        log = Log().snapshot([track("t0", "Bass", {0: info("A"), 1: info("B")})]).launch("t0", 0, 16)
        log.launch("t0", 1, 24).add("scenes", 24.5, scenes=[], clips={"t0": {"0": info("A"), "2": info("B")}})
        starts = [segment[2:] for segment in log.add("end", 40).replay().segments]
        self.assertEqual(starts, [(16.0, 24.0, 16.0), (24.0, 40.0, 24.0)])


PUSH = "Ableton Push 3 Live Port"


def kit(first=52, path="0", chains=()):
    """A Drum Rack as abledump 0.7 logs it, showing the sixteen pads from this pitch."""
    pads = list(range(first, first + 16)) if first else []
    return {"device": path, "name": "Kit", "class": "DrumGroupDevice", "pads": pads, "chains": list(chains)}


def played_log(*tracks, **song):
    tracks = tracks or (track("t0", "Drums", devices=[kit()]),)
    return Log(version="0.7.0").snapshot(list(tracks), **song).add("select", 0, track="t0")


def press(log, beat, note, length=0.5, velocity=100, channel=1, port=PUSH, late=0.0):
    """A pad or a key, pressed at this beat and let go after its length. The log has both lines late."""
    for at, how in ((beat, velocity), (beat + length, 0)):
        log.add("midi", at + late, port=port, at=1000 + at / 2, channel=channel, note=note, velocity=how)
    return log


class PlayedTest(unittest.TestCase):
    def test_a_pad_of_a_drum_rack_plays_the_pitch_that_the_rack_shows_for_it(self):
        log = press(played_log(), 4, 36, velocity=72)  # lower left
        press(log, 5, 39)  # the fourth of the first row
        press(log, 6, 44, length=1.5)  # the row above, first pad
        press(log, 8, 63)  # the fourth row, fourth pad
        self.assertEqual(
            log.replay().played,
            {
                "t0": [
                    [52, 4, 0.5, 72, False],
                    [55, 5, 0.5, 100, False],
                    [56, 6, 1.5, 100, False],
                    [67, 8, 0.5, 100, False],
                ]
            },
        )

    def test_a_note_is_where_it_was_played_not_where_its_line_was_logged(self):
        replay = press(played_log(), 4, 36, late=0.2).replay()
        [[_, start, length, _, _]] = replay.played["t0"]
        self.assertAlmostEqual(start, 4)
        self.assertAlmostEqual(length, 0.5)

    def test_the_rack_shows_other_pads_after_a_pads_event(self):
        log = press(played_log(), 4, 36)
        log.add("pads", 5, track="t0", device="0", pads=list(range(84, 100)))
        press(log, 6, 36)
        log.add("devices", 7, track="t0", devices=[kit(36)])  # the tree anew: it has the pads as they are
        press(log, 8, 36)
        self.assertEqual([note[0] for note in log.replay().played["t0"]], [52, 84, 36])

    def test_a_drum_rack_inside_a_drum_rack_is_played_by_the_pads_of_the_outer_one(self):
        outer = kit(36, chains=[{"name": "All", "in_note": -1, "devices": [kit(0, path="0/0/0")]}])
        log = press(played_log(track("t0", "Kicks", devices=[outer])), 4, 37)
        self.assertEqual([note[0] for note in log.replay().played["t0"]], [37])

    def test_what_was_recorded_is_in_its_clip_and_is_not_kept_again(self):
        log = played_log().add("song", 2, prop="session_record", value=True)
        press(log, 4, 36)
        log.add("song", 6, prop="session_record", value=False)
        log.add("clip_added", 7, track="t0", slot=0, **info("take", is_recording=True))
        press(log, 8, 36)
        log.add("clip", 10, track="t0", slot=0, **info("take"))
        press(log, 12, 36)
        self.assertEqual([note[1] for note in log.replay().played["t0"]], [12])

    def test_a_note_needs_a_running_transport_and_ends_when_it_stops(self):
        log = played_log()
        down = dict(port=PUSH, channel=1, velocity=100)
        log.add("midi", 4, at=1002, note=36, **down)
        log.add("song", 6, prop="is_playing", value=False)  # the beat stands from here
        log.add("midi", 6, at=1004, note=36, **{**down, "velocity": 0})
        press(log, 6, 37, length=0)
        log.add("song", 6, prop="is_playing", value=True)
        log.add("midi", 7, at=1003.5, note=38, **{**down, "velocity": 90})  # held when the log ends
        log.add("end", 9)
        replay = log.replay()
        self.assertEqual(replay.played["t0"], [[52, 4, 2, 100, False], [54, 7, 2, 90, False]])
        self.assertEqual(replay.skipped, {"stood": 1})

    def test_a_pad_without_a_pitch_in_the_log_is_counted_and_left_out(self):
        synth = track("t1", "Keys", devices=[{"device": "0", "name": "Synth", "class": "InstrumentVector"}])
        log = played_log(track("t0", "Drums", devices=[kit()]), synth)
        press(log, 4, 40)  # right of the sixteen
        press(log, 5, 68)  # above them
        log.add("select", 6, track="t1")
        press(log, 7, 36)  # no Drum Rack: the layout of its pads is in no log
        replay = log.replay()
        self.assertEqual(replay.played, {})
        self.assertEqual(replay.skipped, {"pitch": 3})

    def test_nothing_is_selected_until_the_log_says_so(self):
        log = Log(version="0.7.0").snapshot([track("t0", "Drums", devices=[kit()])])
        replay = press(log, 4, 36).replay()
        self.assertEqual((replay.played, replay.skipped), ({}, {"pitch": 1}))

    def test_a_snapshot_of_abledump_08_says_what_is_selected(self):
        log = Log(version="0.8.0").snapshot([track("t0", "Drums", devices=[kit()])])
        log.events[-1]["selected"] = {"track": "t0", "scene": 0}
        self.assertEqual([note[0] for note in press(log, 4, 36).replay().played["t0"]], [52])

    def test_in_session_mode_a_pad_launches_a_clip_and_plays_no_note(self):
        log = played_log().add("midi", 1, port=PUSH, at=1000.5, channel=0, cc=51, value=127, n=1)
        press(log, 4, 36)
        log.add("midi", 5, port=PUSH, at=1002.5, channel=0, cc=50, value=127, n=1)
        press(log, 6, 36)
        self.assertEqual([note[1] for note in log.replay().played["t0"]], [6])

    def test_a_touched_encoder_is_no_pad_and_another_port_is_no_push(self):
        log = press(played_log(), 4, 3, channel=0)  # an encoder is a note on channel 0
        press(log, 5, 36, channel=0)
        press(log, 6, 36, port="Ableton Push 3 User Port")
        press(log, 7, 36, port="Some Keyboard")
        replay = log.replay()
        self.assertEqual((replay.played, replay.skipped), ({}, {}))

    def test_the_keys_of_a_port_that_was_named_are_pitches_on_the_selected_track(self):
        synth = track("t0", "Keys", devices=[{"device": "0", "name": "Synth", "class": "InstrumentVector"}])
        log = press(played_log(synth), 4, 60, velocity=80, channel=0, port="Some Keyboard")
        press(log, 5, 36)  # the Push, on a track without a Drum Rack
        replay = ablebuild.Replay(log.events, ports=["Keyboard"])
        self.assertEqual(replay.played, {"t0": [[60, 4, 0.5, 80, False]]})
        self.assertEqual(replay.skipped, {"pitch": 1})

    def test_the_notes_of_a_port_that_was_not_named_are_counted(self):
        log = press(played_log(), 4, 60, channel=0, port="Some Keyboard")
        press(log, 5, 36, port="Ableton Push 3 User Port")  # another port of the Push says the same again
        self.assertEqual(log.replay().unread, {"Some Keyboard": 1, "Ableton Push 3 User Port": 0})
        self.assertEqual(ablebuild.Replay(log.events, ports=["keyboard"]).unread, {"Ableton Push 3 User Port": 0})


class ClipTest(unittest.TestCase):
    def clip(self):
        return ET.fromstring(clip_xml("A", [(60, 0, 1), (62, 1, 1), (64, 2, 1)]))

    def test_set_notes_keeps_what_the_log_does_not_know_of_a_note(self):
        clip = self.clip()
        ablebuild.set_notes(clip, [[60, 0.0, 1.0, 100, False], [65, 3.0, 0.5, 90, True]])
        notes = {
            int(key.find("MidiKey").get("Value")): dict(note.attrib)
            for key in clip.find("Notes/KeyTracks")
            for note in key.find("Notes")
        }
        self.assertEqual(sorted(notes), [60, 65])
        self.assertEqual((notes[60]["OffVelocity"], notes[60]["NoteId"]), ("33", "1"))
        self.assertEqual(
            notes[65],
            {"Time": "3", "Duration": "0.5", "Velocity": "90", "OffVelocity": "64"}
            | {
                "IsEnabled": "false",
                "NoteId": "4",
            },
        )
        self.assertEqual(clip.find("Notes/NoteIdGenerator/NextId").get("Value"), "5")
        self.assertEqual([c.get("NoteId") for c in clip.find("Notes/PerNoteEventStore/EventLists")], ["1"])
        self.assertEqual([key.get("Id") for key in clip.find("Notes/KeyTracks")], ["0", "1"])

    def test_a_looped_clip_that_was_cut_starts_inside_its_loop(self):
        clip = self.clip()
        ablebuild.place(clip, 3, 22, 30, info("A"), 16)  # launched at 16, and this piece begins at 22
        loop = {child.tag: child.get("Value") for child in clip.find("Loop")}
        self.assertEqual((clip.get("Id"), clip.get("Time")), ("3", "22"))
        self.assertEqual((clip.find("CurrentStart").get("Value"), clip.find("CurrentEnd").get("Value")), ("22", "30"))
        self.assertEqual(
            (loop["LoopStart"], loop["LoopEnd"], loop["StartRelative"], loop["LoopOn"]), ("0", "4", "2", "true")
        )

    def test_a_clip_without_a_loop_is_the_part_that_sounded(self):
        clip = self.clip()
        ablebuild.place(clip, 0, 22, 30, info("A", 16.0, looping=False, muted=True), 16)
        loop = {child.tag: child.get("Value") for child in clip.find("Loop")}
        self.assertEqual(
            (loop["LoopStart"], loop["LoopEnd"], loop["LoopOn"], loop["OutMarker"]), ("6", "14", "false", "14")
        )
        self.assertEqual(clip.find("Disabled").get("Value"), "true")


class BuildTest(unittest.TestCase):
    """The whole way: a log and a set in, a set out."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.set = os.path.join(folder.name, "my set.als")
        self.log = os.path.join(folder.name, "log.jsonl")
        self.out = os.path.join(folder.name, "my set (rebuilt).als")
        # Bass plays "A", which has automation of its own volume (100) and a MIDI controller envelope.
        bass = track_xml(
            0, "Bass", [clip_xml("A", [(60, 0, 1), (62, 1, 1)], envelopes=(100, 16200)), None], True, "<Old />"
        )
        write_set(self.set, [bass, track_xml(1, "Keys", [clip_xml("B", [(48, 0, 4)]), None])])

    def performance(self):
        rack = {"track": "t0", "device": "0", "device_name": "Rack"}
        synth = {"track": "t0", "device": "0/0/0", "device_name": "Synth"}
        log = Log(path=self.set)
        log.snapshot([track("t0", "Bass", {0: info("A")}, [RACK]), track("t1", "Keys", {0: info("B")})])
        log.launch("t0", 0, 16.03)
        log.add(
            "notes", 18, track="t0", slot=0, clip="A", notes=[[60, 0.0, 1.0, 100, False], [62, 1.0, 1.0, 100, False]]
        )
        log.add("param", 20, track="t0", device="mixer", param="Track Volume", value=0.6)
        log.add("param", 20.2, track="t0", device="mixer", param="Track Volume", value=0.4)
        log.add("param", 21, track="t0", device="mixer", param="A-Reverb", value=0.5)
        log.add("track", 22, track="t0", prop="mute", value=True)
        log.add("track", 23, track="t0", prop="mute", value=False)
        log.add("param", 24, param="Device On", value=0.0, **rack)
        log.add("param", 26, param="Device On", value=1.0, **rack)
        log.add("param", 28, param="Macro 1", value=64.0, **rack)
        log.add("param", 28, param="Cutoff", value=0.75, **synth)  # mapped to the macro: it only follows
        log.add("param", 29, param="Drive", value=0.25, **synth)
        log.add("song", 30, prop="tempo", value=100.0)
        # Keys records a new clip into slot 1, and deletes it later.
        log.add("clip_added", 32, track="t1", slot=1, **info("C", ablebuild.FOREVER, is_recording=True))
        log.launch("t1", 1, 32)
        log.add("clip", 36, track="t1", slot=1, **info("C"))
        log.add("notes", 38, track="t1", slot=1, clip="C", notes=[[70, 0.5, 1.0, 90, False]])
        log.add("clip_removed", 44, track="t1", slot=1)
        log.launch("t0", -2, 48, pressed=False)
        return log.add("end", 48)

    def build(self):
        self.performance().write(self.log)
        with open(self.set, "rb") as f:
            before = f.read()
        report = run(self.log)  # the set is where the log says it is
        with open(self.set, "rb") as f:
            self.assertEqual(f.read(), before, "the set that was read has changed")
        with gzip.open(self.out) as f:
            return report, ET.parse(f).getroot()

    def test_the_report(self):
        report, _ = self.build()
        self.assertIn("check: 1 of the 1 clips that the log ends with are in the set, note for note", report)
        self.assertIn("clips: 2 placed on 2 tracks, 8 bars long", report)
        self.assertIn("automation: 5 parameters with 11 breakpoints, and 2 breakpoints of the tempo", report)
        self.assertIn("note: 1 clip not in the set any more", report)
        self.assertIn("note: automation that was recorded into Session clips is left out, in 1 placed clip", report)
        self.assertIn("note: 1 moved parameter left out, they are sends: A-Reverb of Bass", report)
        self.assertNotIn("Cutoff", report)
        self.assertNotIn("warning", report)
        self.assertTrue(report.rstrip().endswith("wrote " + self.out))

    def test_a_clip_is_placed_where_it_played_with_what_the_set_knows_of_it(self):
        root = self.build()[1]
        bass = root.find("LiveSet/Tracks")[0]
        (clip,) = bass.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")  # <Old /> is gone
        self.assertEqual((clip.get("Time"), clip.find("CurrentEnd").get("Value")), ("0", "32"))
        self.assertEqual({note.get("OffVelocity") for note in clip.iter("MidiNoteEvent")}, {"33"})
        self.assertEqual(len(clip.find("Notes/PerNoteEventStore/EventLists")), 2)
        targets = [e.find("EnvelopeTarget/PointeeId").get("Value") for e in clip.find("Envelopes/Envelopes")]
        self.assertEqual(targets, ["16200"])  # the MIDI controller stays, the track's volume does not
        self.assertEqual(bass.find("SavedPlayingSlot").get("Value"), "-1")  # the track plays its Arrangement
        self.assertEqual(root.find("LiveSet/Transport/CurrentTime").get("Value"), "0")
        self.assertEqual(
            len(bass.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value/MidiClip")), 1
        )

    def test_a_clip_of_a_captured_scene_is_placed_from_where_its_loop_was(self):
        write_set(self.set, [track_xml(0, "Bass", [clip_xml("A", [(60, 0, 1)])] * 2)])
        log = Log(path=self.set).snapshot([track("t0", "Bass", {0: info("A")})]).launch("t0", 0, 16)
        log.add("track", 25.5, track="t0", prop="playing_slot_index", value=1, clip="A")
        log.add("scenes", 25.7, scenes=[], clips={"t0": {"0": info("A"), "1": info("A")}}).add("end", 40)
        log.write(self.log)
        self.assertNotIn("does not describe", run(self.log))
        with gzip.open(self.out) as f:
            bass = ET.parse(f).getroot().find("LiveSet/Tracks/MidiTrack")
        clips = bass.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")
        found = [
            tuple(clip.find(path).get("Value") for path in ("CurrentStart", "CurrentEnd", "Loop/StartRelative"))
            for clip in clips
        ]
        self.assertEqual(found, [("0", "9.5", "0"), ("9.5", "24", "1.5")])

    def test_a_clip_that_was_deleted_is_made_from_the_notes_of_the_log(self):
        keys = self.build()[1].find("LiveSet/Tracks")[1]
        (clip,) = keys.find("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events")
        self.assertEqual((clip.get("Time"), clip.find("CurrentEnd").get("Value")), ("16", "28"))
        self.assertEqual(clip.find("Name").get("Value"), "C")
        self.assertEqual({child.tag: child.get("Value") for child in clip.find("Loop")}["LoopEnd"], "4")
        notes = [
            (key.find("MidiKey").get("Value"), n.get("Time"))
            for key in clip.iter("KeyTrack")
            for n in key.find("Notes")
        ]
        self.assertEqual(notes, [("70", "0.5")])
        self.assertEqual(len(clip.find("Envelopes/Envelopes")), 0)

    def test_what_a_hand_moved_is_automation(self):
        root = self.build()[1]
        bass = root.find("LiveSet/Tracks")[0]
        volume = envelope(bass, 100)  # the Arrangement begins at beat 16, and a tick is 0.2 beats
        self.assertEqual([time for time, _ in volume], [-ablebuild.FOREVER, 3.8, 4.0, 4.2])
        self.assertEqual([round(float(v), 4) for _, v in volume], [1.0, 1.0, round(ablebuild.gain(0.6), 4), 0.1259])
        self.assertEqual(envelope(bass, 102), [(-ablebuild.FOREVER, "true"), (6.0, "false"), (7.0, "true")])  # mute
        self.assertEqual(envelope(bass, 120), [(-ablebuild.FOREVER, "true"), (8.0, "false"), (10.0, "true")])
        self.assertEqual(envelope(bass, 121), [(-ablebuild.FOREVER, "0"), (11.8, "0"), (12.0, "64")])
        self.assertEqual(envelope(bass, 124), [(-ablebuild.FOREVER, "0"), (12.8, "0"), (13.0, "0.25")])
        self.assertIsNone(envelope(bass, 123))  # Cutoff follows the macro
        self.assertEqual(
            envelope(root.find("LiveSet/MainTrack"), 8), [(-ablebuild.FOREVER, "120"), (13.8, "120"), (14.0, "100")]
        )

    def test_it_writes_over_nothing_unless_told_to(self):
        self.build()
        with self.assertRaisesRegex(SystemExit, "is there already"):
            run(self.log)
        run(self.log, "-f")
        with self.assertRaisesRegex(SystemExit, "does not change the set it reads"):
            run(self.log, self.set, "-o", self.set, "-f")

    def test_it_says_what_is_wrong_with_what_it_was_given(self):
        self.performance().write(self.log)
        other = self.set + ".other.als"
        write_set(other, [track_xml(0, "Bass", [None])])
        with self.assertRaisesRegex(SystemExit, "The log ends with 2 tracks and the set has 1"):
            run(self.log, other)
        write_set(other, [], head='<!DOCTYPE lol [<!ENTITY a "aaaa">]>')
        with self.assertRaisesRegex(SystemExit, "not a Live Set"):
            run(self.log, other)
        with self.assertRaisesRegex(SystemExit, "not a Live Set"):
            run(self.log, self.log)
        with self.assertRaisesRegex(SystemExit, "not an abledump log"):
            run(self.set, self.log)  # the two the wrong way round
        with self.assertRaisesRegex(SystemExit, "No such file"):
            run(self.log + ".none", self.set)
        self.assertFalse(os.path.exists(self.out))


class PlayedBuildTest(unittest.TestCase):
    """What was played and not recorded: on new tracks, after the others."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.set = os.path.join(folder.name, "my set.als")
        self.log = os.path.join(folder.name, "log.jsonl")
        self.out = os.path.join(folder.name, "out.als")
        self.tracks = [
            track_xml(0, "Drums", [clip_xml("A", [(52, 0, 1)], envelopes=(100,)), None], True, "<Old />"),
            track_xml(1, "Keys", [clip_xml("B", [(48, 0, 4)]), None]),
        ]
        self.devices = [kit()]

    def performance(self):
        drums = track("t0", "Drums", {0: info("A")}, self.devices)
        log = Log(version="0.7.0", path=self.set).snapshot([drums, track("t1", "Keys", {0: info("B")})])
        log.add("select", 0, track="t0").launch("t0", 0, 16)
        press(log, 20, 36, velocity=72)
        press(log, 21, 39)
        return press(log, 30, 44, length=1.5)

    def build(self, *options, log=None):
        write_set(self.set, self.tracks)
        (log or self.performance()).add("end", 48).write(self.log)
        report = run(self.log, "-f", "-o", self.out, *options)
        with gzip.open(self.out) as f:
            return report, ET.parse(f).getroot()

    def test_what_was_played_is_on_a_new_track_that_plays_the_instrument_and_is_switched_off(self):
        report, root = self.build()
        self.assertIn("played: 3 notes that no clip recorded, on 1 new track after the others, switched off", report)
        drums, keys, new = root.find("LiveSet/Tracks")
        self.assertEqual([t.get("Id") for t in (drums, keys, new)], ["0", "1", "2"])
        self.assertEqual(new.find("Name/UserName").get("Value"), "Drums played")
        self.assertEqual(new.find("DeviceChain/MidiOutputRouting/Target").get("Value"), "MidiOut/Track.0/DeviceIn.0.0")
        self.assertEqual(new.find("DeviceChain/MidiOutputRouting/UpperDisplayString").get("Value"), "Drums")
        self.assertEqual(new.find("DeviceChain/MidiOutputRouting/LowerDisplayString").get("Value"), "1-Kit")
        self.assertEqual(new.find("DeviceChain/Mixer/Speaker/Manual").get("Value"), "false")
        self.assertEqual(len(new.find("DeviceChain/DeviceChain/Devices")), 0)
        self.assertEqual(ablebuild.LiveSet.session(new), {})
        self.assertEqual(len(new.find("AutomationEnvelopes/Envelopes")), 0)
        found = {path: new.find(path).get("Value") for path in ("TrackGroupId", "SavedPlayingSlot")}
        self.assertEqual(found, {"TrackGroupId": "-1", "SavedPlayingSlot": "-1"})
        sequencer = new.find("DeviceChain/MainSequencer")
        self.assertEqual(sequencer.find("Recorder/IsArmed").get("Value"), "false")
        self.assertEqual(sequencer.find("MonitoringEnum").get("Value"), "1")
        first, second = ablebuild.LiveSet.arrangement(new)
        self.assertEqual(
            [(c.get("Time"), c.find("CurrentEnd").get("Value")) for c in (first, second)], [("4", "8"), ("12", "16")]
        )
        self.assertEqual(first.find("Name").get("Value"), "played")
        self.assertEqual(first.find("Loop/LoopOn").get("Value"), "false")
        notes = [
            (key.find("MidiKey").get("Value"), n.get("Time"), n.get("Duration"), n.get("Velocity"))
            for clip in (first, second)
            for key in clip.find("Notes/KeyTracks")
            for n in key.find("Notes")
        ]
        self.assertEqual(notes, [("52", "0", "0.5", "72"), ("55", "1", "0.5", "100"), ("56", "2", "1.5", "100")])
        self.assertEqual(len(first.find("Envelopes/Envelopes")), 0)

    def test_the_new_track_is_named_after_the_track_without_the_number_that_live_gave_it(self):
        self.tracks[0] = self.tracks[0].replace('"Drums"', '"1-Kit"')
        _, root = self.build()
        new = root.find("LiveSet/Tracks")[2]
        self.assertEqual(new.find("Name/UserName").get("Value"), "Kit played")
        self.assertEqual(new.find("DeviceChain/MidiOutputRouting/UpperDisplayString").get("Value"), "1-Kit")
        self.tracks[0] = self.tracks[0].replace('<UserName Value="" />', '<UserName Value="2-Step" />')
        _, root = self.build()
        self.assertEqual(root.find("LiveSet/Tracks")[2].find("Name/UserName").get("Value"), "2-Step played")

    def test_what_can_be_automated_on_the_new_track_has_numbers_of_its_own(self):
        _, root = self.build()
        targets = [e.get("Id") for e in root.iter("AutomationTarget")]
        self.assertEqual(len(targets), len(set(targets)))
        new = root.find("LiveSet/Tracks")[2]
        self.assertEqual([e.get("Id") for e in new.iter("AutomationTarget")], ["5000", "5001", "5002"])
        self.assertEqual(root.find("LiveSet/NextPointeeId").get("Value"), "5003")

    def test_the_other_tracks_are_as_they_are_without_what_was_played(self):
        _, with_played = self.build()
        report, without = self.build("--no-played")
        self.assertNotIn("played", report)
        self.assertEqual(len(without.find("LiveSet/Tracks")), 2)
        self.assertEqual(
            [ET.tostring(t) for t in with_played.find("LiveSet/Tracks")][:2],
            [ET.tostring(t) for t in without.find("LiveSet/Tracks")],
        )
        self.assertEqual(without.find("LiveSet/NextPointeeId").get("Value"), "5000")

    def test_a_log_in_which_nothing_was_played_adds_no_track_and_says_nothing_of_it(self):
        log = Log(version="0.7.0", path=self.set).snapshot(
            [track("t0", "Drums", {0: info("A")}, self.devices), track("t1", "Keys", {0: info("B")})]
        )
        report, root = self.build(log=log.launch("t0", 0, 16))
        self.assertNotIn("played", report)
        self.assertEqual(len(root.find("LiveSet/Tracks")), 2)

    def test_the_arrangement_begins_with_what_was_played_before_the_first_clip(self):
        _, root = self.build(log=press(self.performance(), 9, 36))
        drums, _, new = root.find("LiveSet/Tracks")
        self.assertEqual(
            ablebuild.LiveSet.arrangement(drums)[0].get("Time"), "8"
        )  # the bar of beat 9 is where it begins
        self.assertEqual(ablebuild.LiveSet.arrangement(new)[0].get("Time"), "0")

    def test_two_tracks_that_were_played_get_a_track_each(self):
        self.tracks[1] = track_xml(1, "Keys", [clip_xml("B", [(48, 0, 4)]), None], True)
        synth = {"device": "0", "name": "Synth", "class": "InstrumentGroupDevice", "type": "instrument"}
        log = Log(version="0.8.0", path=self.set).snapshot(
            [track("t0", "Drums", {0: info("A")}, self.devices), track("t1", "Keys", {0: info("B")}, [synth])]
        )
        log.events[-1]["selected"] = {"track": "t1"}
        press(log, 4, 60, channel=0, port="Some Keyboard")
        log.add("select", 6, track="t0")
        press(log, 8, 36)
        report, root = self.build("--ports", "keyboard", log=log)
        self.assertIn("played: 2 notes that no clip recorded, on 2 new tracks", report)
        names = [t.find("Name/UserName").get("Value") for t in root.find("LiveSet/Tracks")]
        self.assertEqual(names, ["", "", "Drums played", "Keys played"])
        targets = [t.find("DeviceChain/MidiOutputRouting/Target").get("Value") for t in root.find("LiveSet/Tracks")]
        self.assertEqual(targets[2:], ["MidiOut/Track.0/DeviceIn.0.0", "MidiOut/Track.1/DeviceIn.0.0"])
        self.assertEqual(len({t.get("Id") for t in root.find("LiveSet/Tracks")}), 4)
        report, root = self.build(log=log)
        self.assertIn('note: 1 note of "Some Keyboard" not read. --ports names a keyboard to read', report)
        self.assertEqual(len(root.find("LiveSet/Tracks")), 3)

    def test_what_cannot_be_placed_is_counted_with_the_reason(self):
        self.devices = [{"device": "0", "class": "MidiArpeggiator"}, kit(path="1")]
        log = self.performance()
        press(log, 31, 40)  # no pad of the sixteen
        log.add("song", 32, prop="is_playing", value=False)
        report, root = self.build(log=press(log, 32, 36))
        self.assertIn(
            "note: 3 played notes left out: the set does not have their instrument where the log has it", report
        )
        self.assertIn("note: 1 played note left out: only the pads of a Drum Rack have their pitch in the log", report)
        self.assertIn("note: 1 played note left out: the song stood, so the log has no beat for them", report)
        self.assertEqual(len(root.find("LiveSet/Tracks")), 2)

    def test_an_instrument_behind_another_device_is_named_by_its_id_not_its_place(self):
        self.devices = [{"device": "0", "class": "MidiArpeggiator"}, kit(path="1")]
        self.tracks[0] = self.tracks[0].replace("<Devices>", '<Devices><MidiArpeggiator Id="7" />')
        report, root = self.build()
        self.assertIn("played: 3 notes that no clip recorded, on 1 new track", report)
        routing = root.find("LiveSet/Tracks")[2].find("DeviceChain/MidiOutputRouting")
        self.assertEqual(routing.find("Target").get("Value"), "MidiOut/Track.0/DeviceIn.0.0")  # the rack has the id 0
        self.assertEqual(routing.find("LowerDisplayString").get("Value"), "1-Kit")

    def test_what_is_left_out_does_not_move_what_is_placed(self):
        self.devices = [{"device": "0", "class": "MidiArpeggiator"}, kit(path="1")]  # the set has no such device
        early = press(self.performance(), 9, 36)  # before the first clip, which is launched at beat 16
        report, with_played = self.build(log=early)
        self.assertIn("note: 4 played notes left out", report)
        self.devices = [kit()]
        _, without = self.build("--no-played", log=press(self.performance(), 9, 36))
        self.assertEqual(
            [ET.tostring(t) for t in with_played.find("LiveSet/Tracks")],
            [ET.tostring(t) for t in without.find("LiveSet/Tracks")],
        )
        self.assertEqual(ablebuild.LiveSet.arrangement(with_played.find("LiveSet/Tracks")[0])[0].get("Time"), "0")

    def test_a_track_without_a_drum_rack_has_no_pitches_for_its_pads(self):
        self.devices = [{"device": "0", "class": "Operator", "type": "instrument"}]
        report, _ = self.build()
        self.assertIn("note: 3 played notes left out: only the pads of a Drum Rack have their pitch in the log", report)

    def test_a_set_without_a_midi_clip_has_nothing_to_make_a_clip_from(self):
        self.tracks = [track_xml(0, "Drums", [None, None], True), track_xml(1, "Keys", [None, None])]
        log = Log(version="0.7.0", path=self.set).snapshot(
            [track("t0", "Drums", devices=self.devices), track("t1", "Keys")]
        )
        report, root = self.build(log=press(log.add("select", 0, track="t0"), 4, 36))
        self.assertIn("note: 1 played note left out: the set has no MIDI clip to make theirs from", report)
        self.assertEqual(len(root.find("LiveSet/Tracks")), 2)


class SampleTest(unittest.TestCase):
    """What abledump writes, for every version that changed it: a session with a Push 3, with every
    name made up and its clock moved. ablesim runs its tests on the same file."""

    def test_a_log_of_abledump_07_is_read(self):
        # Four pads are recorded into a clip. The clip is launched from a pad and from a scene
        # button, and pads of two Drum Racks are played over it.
        sample = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples")
        replay = ablebuild.Replay(ablebuild.read_log(os.path.join(sample, "abledump-0.7.jsonl")))
        self.assertEqual(replay.tracks, ["t0", "t1", "t3", "t2", "r0", "master"])
        self.assertEqual([(tid, round(end - start)) for tid, _, start, end, _ in replay.segments][0][0], "t0")
        self.assertEqual(len(replay.segments), 4)
        self.assertEqual({tid: len(notes) for tid, notes in replay.played.items()}, {"t0": 12, "t1": 17})
        self.assertLessEqual({note[0] for note in replay.played["t1"]}, set(replay.pitches("t1")))
        self.assertEqual(replay.skipped, {"pitch": 1})  # a pad of a track without a Drum Rack
        self.assertEqual(replay.unread, {})


class ReleaseTest(unittest.TestCase):
    def test_the_changelog_begins_with_the_version(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            newest = re.search(r"^## \[(.+?)\] - \d{4}-\d\d-\d\d$", f.read(), re.M)
        self.assertEqual(newest and newest.group(1), ablebuild.__version__)


if __name__ == "__main__":
    unittest.main()
