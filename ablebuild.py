#!/usr/bin/env python3
"""ablebuild: rebuild a Live performance in Arrangement View.

It replays an abledump log (https://github.com/ktamas77/abledump) against the set that was saved
after the performance. Every clip that played is put on the Arrangement timeline where it played,
as it was at that moment, and every control that was moved by hand becomes automation. The result
is a new set next to the old one. The old set is only read.
"""

import argparse
import collections
import copy
import difflib
import gzip
import json
import math
import os
import re
import xml.etree.ElementTree as ET

__version__ = "0.2.2"  # also in CHANGELOG.md

FOREVER = 63072000  # Live's "no end": the loop end of a clip while it records, and where an envelope begins
QUIET_S = 1.2  # abledump dumps a clip's notes once they were quiet for 1 s, on a 100 ms tick
TICK_S = 0.1  # abledump logs a parameter at most once a tick
JUST = 0.5  # beats. Push starts a clip that it made at once: the log had 0.13 beats between the two at most
BUSY_S = 5  # abledump logs new scenes on its next tick. Live was seen to take 3 s to call it
BURST = 32  # more parameters than this in one tick are a preset that loaded, not a hand: abledump's own rule
# Song.clip_trigger_quantization -> beats. The settings that are not here are bars, or None (0).
GRID = {5: 2, 6: 4 / 3, 7: 1, 8: 2 / 3, 9: 0.5, 10: 1 / 3, 11: 0.25, 12: 1 / 6, 13: 0.125}
# A launch is logged when Live's main thread hears of it, a little off the grid line it happened on.
# Beats before and after a grid line that still mean the line. ponytail: fixed, and in beats. In a
# 96-minute set 93% of the launches were within these, the rest spread evenly: clips that were
# deleted while they played. Make them seconds if a slow tempo ever pulls a launch out.
EARLY, LATE = 0.05, 0.3
POINTEES = ("Pointee", "ControllerTargets.")  # with every tag that ends in Target: what has a number of its own
SHORT = 1 / 64  # beats: the shortest note that a pad plays, should a log have its release before its press
SHAPE = ("looping", "loop_start", "loop_end", "start_marker", "end_marker", "muted")
ACTIVATOR = "Track Activator"  # a track's mute button, as Live names the control
SILENT = 0.0003162277571  # -70 dB: the gain of a fader that is all the way down
PUSH = re.compile(r"push.*live port", re.I)  # the MIDI port that has the pads of a Push, as abledump names it
NOTE, SESSION = 50, 51  # controller numbers of the two mode buttons, as a Push 3 sent them


def gain(value):
    """Live's volume fader: its position (0..1, as the log has it) -> the gain that a set stores.

    From 0.4 up the fader is 40 dB long and 0.85 is 0 dB. That is exact: ten faders of a saved set
    agree with it to 0.01 dB. Below 0.4 (-18 dB) it bends down. ponytail: that bend is a curve
    through the three faders that were measured there (-23, -43 and -46 dB), right to 0.01 dB at
    those and unmeasured between them and below. Measure more faders if a fade-out sounds wrong.
    """
    if value <= 0:
        return SILENT
    db = 40 * value - 34
    if value < 0.4:
        db -= 190.985 * (0.4 - value) ** 1.9373
    return max(SILENT, 10 ** (db / 20))


def num(x):
    """A number as a set has it: 4, 0.25, -63072000."""
    return format(round(x, 6) + 0.0, ".12g")


def note_key(pitch, start):
    """A note, named so that the log and the set agree on it: the log has 4 decimals."""
    return int(pitch), round(float(start), 4)


def look(info):
    """What tells one clip from another when slots move: everything but where it is."""
    return tuple(sorted((k, v) for k, v in info.items() if k not in ("track", "slot")))


def read_log(path):
    """The events of a log. A capture of the TCP stream holds the log again from seq 1 for every
    connection: the longest copy is the log."""
    copies = [[]]
    with open(path, encoding="utf-8", errors="replace") as f:  # a file that is no log has no events
        for line in f:
            try:
                event = json.loads(line)
            except ValueError:
                continue  # the line that a crash cut short
            if event.get("seq") == 1:
                copies.append([])
            copies[-1].append(event)
    return max(copies, key=len)


class Clip:
    """A Session clip as the log tells it: [time it holds from, info, notes] for every state it
    had, oldest first. Notes are None until the log has them."""

    def __init__(self, time, info, notes=None):
        self.versions = [[time, info, notes]]

    @property
    def info(self):
        return self.versions[-1][1]

    @property
    def notes(self):
        return self.versions[-1][2]


class Replay:
    """The log, played back: which clip sounded when, and which control was moved when.

    Times are beats on one timeline: the song time of the log, and when the transport was started
    again further back, the new part is moved behind the old one.
    """

    def __init__(self, events, ports=()):
        self.ports = ports  # names of MIDI ports whose notes are pitches: keyboards
        self.selected = None  # the selected track: what is played, plays it
        self.shown = {}  # (track id, device path) -> the pads that a Drum Rack shows since a "pads" event
        self.mode = None  # what the pads of the Push are for: "note" or "session", None before its buttons say
        self.held = {}  # (port, channel, note) -> [track id, pitch, time, velocity]: a played note that sounds
        self.played = collections.defaultdict(list)  # track id -> notes that were played and not recorded
        self.skipped = collections.Counter()  # why a played note is left out -> how many
        self.unread = collections.Counter()  # a port that is no Push and was not named -> the notes it sent
        self.tracks = []  # track ids in the set's order: t0.. then r0.. then master
        self.names = {}  # track id -> name
        self.slots = {}  # track id -> {slot: Clip}
        self.playing = {}  # track id -> (Clip, time it started in this slot, time it was launched)
        self.paused = {}  # the same, while the transport stands
        self.segments = []  # (track id, Clip, start, end, launch): a clip sounded. Its loop counts from the launch
        self.devices = {}  # track id -> {device path: device}, the mixer as "mixer"
        self.moves = {}  # (track id, device path, device name, parameter) -> [(time, value, a tick in beats)]
        self.first = {}  # the same key -> the value before it was moved
        self.tempo = []  # [(time, bpm, a tick in beats)]
        self.tempo_first = None
        self.bpm = 120.0
        self.bar = 4.0  # beats
        self.quant = 4  # 1 bar
        self.is_playing = True
        self.rec_until = -math.inf  # the last time Session recording was on
        self.shift = 0.0  # timeline = song time + shift
        self.time = self.end = 0.0
        self.unknown = 0  # launches of a clip that the log never described
        self.groups = set()  # track ids of group tracks
        self.fired = {}  # track id -> the slot whose launch button was pressed last
        self.at = {}  # track id -> the slot that Live said plays
        self.ahead = (None, 0.0)  # a "scenes" event that was read before its turn, and when
        self.ids = None  # an old log's track id -> our name for the track, see rekey()
        self.made = 0
        for event in bursts(foretold(events)):
            if self.ids and "track" in event:
                event = {**event, "track": self.ids.get(event["track"], event["track"])}
            self.time = event.get("beat", 0.0) + self.shift
            handler = getattr(self, "on_" + str(event.get("e")), None)
            if handler:
                handler(event)
            self.end = max(self.end, self.time)
        for tid in list(self.playing):
            self.stop(tid, self.end)
        self.release(self.end)

    # --- the set -----------------------------------------------------------

    def on_session(self, e):
        version = [int(n) for n in re.findall(r"\d+", str(e.get("version", "0.1")))[:2]]
        if version < [0, 3]:
            self.ids = {}

    def rekey(self, tracks):
        """Before abledump 0.3 a track's id was its position, and every snapshot counted anew: t2
        was another track once a track was added above it. Find each track that we know in the
        new snapshot, by its name and its clips, and keep our name for it."""
        ids = {"master": "master"}
        for kind in "tr":
            old = [key for key in self.tracks if key[0] == kind]
            new = [track for track in tracks if track["id"][0] == kind]
            for with_clips in (True, False):  # by name alone for a track whose clips are not as we know them
                mine = [(self.names.get(key), with_clips and self.looks(self.slots.get(key, {}))) for key in old]
                theirs = [(track.get("name"), with_clips and self.looks(track.get("clips", {}))) for track in new]
                blocks = difflib.SequenceMatcher(None, mine, theirs, False).get_matching_blocks()
                for a, b, size in blocks:
                    for k in range(size):
                        ids[new[b + k]["id"]] = old[a + k]
                old = [key for key in old if key not in ids.values()]
                new = [track for track in new if track["id"] not in ids]
            for track in new:
                self.made += 1
                ids[track["id"]] = "%s+%d" % (kind, self.made)
        self.ids = ids

    @staticmethod
    def looks(clips):
        return tuple(
            look(c.info if isinstance(c, Clip) else c) for _, c in sorted((int(s), c) for s, c in clips.items())
        )

    def on_snapshot(self, e):
        if self.ids is not None:
            if self.tracks:
                self.rekey(e["tracks"])
            else:
                self.ids = {track["id"]: track["id"] for track in e["tracks"]}
            e = {**e, "tracks": [{**track, "id": self.ids[track["id"]]} for track in e["tracks"]]}
        song = e.get("song", {})
        self.selected = e.get("selected", {}).get("track", self.selected)  # since abledump 0.8
        if self.tempo_first is None:
            self.tempo_first = self.bpm = e["tempo"]
            self.quant = song.get("clip_trigger_quantization", 4)
            self.bar = 4.0 * song.get("signature_numerator", 4) / song.get("signature_denominator", 4)
            self.is_playing = song.get("is_playing", True)
        for tid in set(self.slots) - {t["id"] for t in e["tracks"]}:
            self.drop(tid)
        self.tracks = [t["id"] for t in e["tracks"]]
        for track in e["tracks"]:
            self.add_track(track)

    def on_tracks(self, e):
        for tid in e.get("removed", []):
            self.drop(tid)
        for track in e.get("added", []):
            self.add_track(track)
        self.tracks = e["order"] + [tid for tid in self.tracks if tid[0] != "t"]

    def add_track(self, track):
        tid = track["id"]
        new = tid not in self.slots
        self.names[tid] = track.get("name", tid)
        if track.get("is_foldable"):
            self.groups.add(tid)  # a group's slots launch the clips of its tracks, and those are logged
        self.first.setdefault((tid, "mixer", "", ACTIVATOR), float(not track.get("mute")))
        self.regrid(tid, track.get("clips", {}))
        self.set_devices(tid, track.get("devices", []), track.get("mixer", []))
        clip = self.slots[tid].get(track.get("playing_slot_index", -1))
        if new and clip:
            # ponytail: a clip that already played when the log began is placed from its start.
            # Where in its loop it was is not in the log.
            (self.playing if self.is_playing else self.paused)[tid] = (clip, self.time, self.time)

    def drop(self, tid):
        self.stop(tid, self.time)
        self.slots.pop(tid, None)

    def regrid(self, tid, infos):
        """A track's slots after scenes or tracks moved. The log has no name for a clip, so a clip
        is known again by its look, in the order the clips had."""
        old = sorted(self.slots.get(tid, {}).items())
        new = sorted((int(slot), info) for slot, info in infos.items())
        match = difflib.SequenceMatcher(None, [look(c.info) for _, c in old], [look(i) for _, i in new], False)
        slots = {}
        for a, b, size in match.get_matching_blocks():
            for k in range(size):
                slots[new[b + k][0]] = old[a + k][1]
        kept = {id(clip) for clip in slots.values()}
        for slot, info in new:
            if slot in slots:
                continue
            here = dict(old).get(slot)
            if here and id(here) not in kept:  # the same slot with another look: the clip changed
                here.versions[-1][1] = info
                slots[slot] = here
            else:  # a copy: a duplicated scene brings clips that the log gives no notes for
                twin = next((c for _, c in old if look(c.info) == look(info)), None)
                slots[slot] = Clip(self.time, info, twin and twin.notes)
        self.slots[tid] = slots

    def on_scenes(self, e):
        """Scenes were added, removed or moved, and their clips with them. A row of clips is known
        again by the looks of all its clips. That tells apart what one track cannot: two of its
        clips that look the same and hold other notes."""
        ids = self.ids or {}
        grids = {
            ids.get(tid, tid): {int(slot): info for slot, info in infos.items()}
            for tid, infos in e["clips"].items()
            if ids.get(tid, tid) in self.slots  # a track that is new brings its clips itself
        }
        tids = sorted(grids)
        was = [
            tuple(look(self.slots[tid][row].info) if row in self.slots.get(tid, {}) else None for tid in tids)
            for row in range(1 + max((slot for tid in tids for slot in self.slots.get(tid, {})), default=-1))
        ]
        now = [
            tuple(look(grids[tid][row]) if row in grids[tid] else None for tid in tids)
            for row in range(1 + max((slot for grid in grids.values() for slot in grid), default=-1))
        ]
        moved = {}
        for a, b, size in difflib.SequenceMatcher(None, was, now, False).get_matching_blocks():
            moved.update((a + k, b + k) for k in range(size))
        for tid in tids:
            old = self.slots.get(tid, {})
            slots = {moved[row]: clip for row, clip in old.items() if row in moved}
            kept = {id(clip) for clip in slots.values()}
            for slot, info in sorted(grids[tid].items()):
                here = old.get(slot)
                if slot in slots:
                    continue
                if here and id(here) not in kept:  # the same slot with another look: the clip changed
                    here.versions[-1][1] = info
                    slots[slot] = here
                    kept.add(id(here))
                else:
                    # A copy, and the log gives no notes for it. A duplicated scene copies the
                    # row above, and a captured scene copies the clips that play.
                    twins = [slots.get(slot - 1), self.playing.get(tid, (None,))[0], *old.values()]
                    twin = next((c for c in twins if c and look(c.info) == look(info)), None)
                    slots[slot] = Clip(self.time, info, twin and twin.notes)
            self.slots[tid] = slots

    def set_devices(self, tid, tree, mixer=None):
        flat = {"mixer": self.devices.get(tid, {}).get("mixer", {"params": []})}
        if mixer is not None:
            flat["mixer"] = {"params": mixer}

        def walk(devices):
            for device in devices:
                flat[device["device"]] = device
                for chain in device.get("chains", []):
                    walk(chain["devices"])

        walk(tree)
        self.devices[tid] = flat
        self.shown = {key: pads for key, pads in self.shown.items() if key[0] != tid}  # the tree has them as they are
        for path, device in flat.items():
            for name, value, *_ in device.get("params", []):
                self.first.setdefault((tid, path, device.get("name", ""), name), value)

    def on_devices(self, e):
        self.set_devices(e["track"], e["devices"])

    # --- clips -------------------------------------------------------------

    def on_clip_added(self, e):
        info = {k: v for k, v in e.items() if k not in ("seq", "t", "beat", "e")}
        self.slots.setdefault(e["track"], {})[e["slot"]] = Clip(self.time, info)

    def on_clip_removed(self, e):
        clip = self.slots.get(e["track"], {}).pop(e["slot"], None)
        if clip and self.playing.get(e["track"], (None,))[0] is clip:
            self.stop(e["track"], self.time)

    def on_clip(self, e):
        clip = self.slots.get(e["track"], {}).get(e["slot"])
        if not clip:
            return self.on_clip_added(e)
        info = {k: v for k, v in e.items() if k not in ("seq", "t", "beat", "e")}
        last = clip.versions[-1]
        # A recording has no length until it ends, so the pass that was recorded gets the loop
        # that came of it. And a new name or colour is no reason to cut the clip.
        if last[1].get("is_recording") or all(last[1].get(k) == info.get(k) for k in SHAPE):
            last[1] = info
        else:
            clip.versions.append([self.time, info, last[2]])

    def on_notes(self, e):
        clip = self.slots.get(e["track"], {}).get(e["slot"])
        if not clip:
            return
        notes = sorted(e["notes"])
        info = clip.info
        # The dump comes a quiet second after the last change. A note that was played into a
        # running clip sounded when it was played, up to one loop before the dump, so the notes
        # hold from one loop back. A note that was drawn or deleted holds from the edit.
        since = self.time - QUIET_S * self.bpm / 60
        loop = info.get("loop_end", 0) - info.get("loop_start", 0)
        if info.get("is_recording"):
            since = -math.inf
        elif self.rec_until >= since - loop:
            since -= loop
        before = clip.versions[0]
        for version in clip.versions:
            if version[0] <= since:
                before = version
            else:
                version[2] = notes
        if before[2] is None or before[0] >= since:
            before[2] = notes
        elif before[2] != notes:
            clip.versions.insert(clip.versions.index(before) + 1, [since, before[1], notes])

    def on_track(self, e):
        tid, value = e["track"], e["value"]
        if e["prop"] == "name":
            self.names[tid] = value
        elif e["prop"] == "mute":  # the Track Activator is the mute button, and it can be automated
            moves = self.moves.setdefault((tid, "mixer", "", ACTIVATOR), [])
            moves.append((self.time, float(not value), TICK_S * self.bpm / 60))
        elif e["prop"] == "fired_slot_index" and value >= 0:
            self.fired[tid] = value
        elif e["prop"] == "playing_slot_index":
            clip = self.slots.get(tid, {}).get(value)
            now = self.playing.get(tid) or self.paused.get(tid)
            pressed = self.fired.pop(tid, None) == value
            elsewhere, self.at[tid] = value != self.at.get(tid), value
            if not pressed and clip and now and now[0] is clip:
                # Live says it again when the clip only changes its state, as when recording
                # ends: the clip plays on. Only a pressed launch button starts it anew.
                return
            line, playing = self.snap(e["beat"]), self.playing.get(tid)
            time = launch = (e["beat"] if line is None else line) + self.shift
            if line is None and clip and clip.info.get("looping") and not clip.info.get("is_recording"):
                # Push does not wait for the grid when it made or doubled the clip just now, or when Record is
                # pressed. Live then plays it from where the track's clip was, or the song if it was silent.
                # Any other start off the grid, as by a Follow Action, is from the clip's beginning.
                if e.get("record") or self.time - clip.versions[0][0] < JUST:
                    launch = playing[2] if playing else self.shift
            if not pressed and elsewhere and now and self.same(now[0], clip, e.get("info")):
                # The clip that plays is in another slot, and nobody launched it: it plays on where it was.
                if self.ahead[0] is not e["scenes"]:  # once for all tracks
                    self.ahead = (e["scenes"], self.time)
                    self.on_scenes(e["scenes"])
                if now[0] not in self.slots[tid].values():  # a scene above it was deleted
                    self.slots[tid][value] = now[0]
                clip, launch = self.slots[tid].get(value), now[2]
                if clip is now[0]:
                    return
                if clip and clip.versions[0][0] == self.ahead[1]:  # the scene was captured: a copy, made just now
                    clip.versions[0][2] = now[0].notes
            self.stop(tid, time)
            if clip:
                (self.playing if self.is_playing else self.paused)[tid] = (clip, time, launch)
            elif value >= 0 and tid in self.slots and tid not in self.groups:
                self.unknown += 1

    @staticmethod
    def same(now, clip, info):
        """Is this the clip that plays, in a slot of scenes that the log has only later? By its look,
        or by its name if the log knows no clip there yet: what has no clip yet was not launched."""
        if not info:
            return False
        return look(info) == look(now.info) or (not clip and info.get("name") == now.info.get("name"))

    def snap(self, beat):
        """A launch to the grid line it was quantized to. None if no line is close: it did not wait for one."""
        grid = GRID.get(self.quant, self.bar if self.quant else 0)
        if not grid:
            return beat
        line = round(beat / grid) * grid
        return line if -EARLY <= beat - line <= LATE else None

    def stop(self, tid, time):
        self.paused.pop(tid, None)
        if tid in self.playing:
            clip, start, launch = self.playing.pop(tid)
            if time > start:
                self.segments.append((tid, clip, start, time, launch))

    # --- the song and its controls -----------------------------------------

    def on_song(self, e):
        prop, value = e["prop"], e["value"]
        if prop == "tempo":
            self.tempo.append((self.time, value, TICK_S * self.bpm / 60))
            self.bpm = value
        elif prop == "clip_trigger_quantization":
            self.quant = value
        elif prop == "session_record":
            self.rec_until = math.inf if value else self.time
        elif prop == "is_playing" and not value:
            self.is_playing = False
            self.release(self.time)
            for tid, (clip, *_) in list(self.playing.items()):
                self.stop(tid, self.time)
                self.paused[tid] = (clip, None, None)
        elif prop == "is_playing":
            self.is_playing = True
            if self.time < self.end:  # the transport went back: this part goes behind the last one, on a bar line
                self.shift = math.ceil(self.end / self.bar) * self.bar - e["beat"] // self.bar * self.bar
                self.time = e["beat"] + self.shift
            for tid, (clip, *_) in self.paused.items():  # Live starts the clips that were launched from their start
                self.playing[tid] = (clip, self.time, self.time)
            self.paused = {}

    def on_param(self, e):
        key = (e["track"], e["device"], e.get("device_name", ""), e["param"])
        self.moves.setdefault(key, []).append((self.time, e["value"], TICK_S * self.bpm / 60))

    def on_params(self, e):
        """A preset or a set that loaded. Automation cannot load a preset, so these are no moves,
        but they are where a later move starts from."""
        ids = self.ids or {}
        for change in e["changes"]:
            tid = ids.get(change["track"], change["track"])
            key = (tid, change["device"], change.get("device_name", ""), change["param"])
            if key in self.moves:
                self.moves[key].append((self.time, change["value"], 0.0))
            else:
                self.first[key] = change["value"]

    # --- what was played ----------------------------------------------------

    def on_select(self, e):
        self.selected = e.get("track", self.selected)

    def on_pads(self, e):
        self.shown[e["track"], e["device"]] = e["pads"]

    def pitches(self, tid):
        """The sixteen pitches that the pads of a track's Drum Rack play now, or None. The rack is
        the outermost one: a Drum Rack inside it has no pads."""
        for path, device in self.devices.get(tid, {}).items():
            pads = self.shown.get((tid, path), device.get("pads"))
            if pads:
                return pads

    def on_midi(self, e):
        """What a MIDI port sent, since abledump 0.6. A played note that no clip recorded is kept,
        for the track that was selected: that is the track a Push plays."""
        port, pad = e.get("port", ""), bool(PUSH.search(e.get("port", "")))
        if pad and not e.get("channel") and e.get("value") and e.get("cc") in (NOTE, SESSION):
            self.mode = "note" if e["cc"] == NOTE else "session"
        if "velocity" not in e:
            return
        if not (pad or any(name.lower() in port.lower() for name in self.ports)):
            self.unread[port] += bool(e["velocity"]) and "push" not in port.lower()
            return
        key = (port, e.get("channel"), e["note"])
        # abledump's rule 6: a note was played at `at`, which is t - at seconds before the beat of its line
        when = self.time - (e["t"] - e.get("at", e["t"])) * self.bpm / 60
        if not e["velocity"]:
            if key in self.held:
                self.sounded(self.held.pop(key), when)
            return
        pitch = e["note"]
        if pad:
            if not e.get("channel") or pitch < 36 or self.mode == "session":
                return  # an encoder that is touched, or a pad that launches a clip
            pads = self.pitches(self.selected)
            column, row = (pitch - 36) % 8, (pitch - 36) // 8
            if not pads or column > 3 or row > 3:
                self.skipped["pitch"] += 1  # only the pads of a Drum Rack have their pitch in the log
                return
            pitch = pads[4 * row + column]
        if self.selected not in self.slots:
            self.skipped["track"] += 1
        elif not self.is_playing:
            self.skipped["stood"] += 1
        elif not self.records(self.selected):
            self.held[key] = [self.selected, pitch, when, e["velocity"]]

    def records(self, tid):
        """Is what is played on this track recorded? Then a clip has it, as Live made it."""
        return self.rec_until == math.inf or any(c.info.get("is_recording") for c in self.slots[tid].values())

    def sounded(self, held, end):
        tid, pitch, start, velocity = held
        self.played[tid].append([pitch, start, max(end - start, SHORT), velocity, False])

    def release(self, time):
        """The transport stopped, or the log ended: what was held, ends."""
        for held in self.held.values():
            self.sounded(held, time)
        self.held = {}


def foretold(events):
    """The events. A clip that begins to play has with it what the log says of its slot up to a tick
    later: Live starts the clips of a new scene at once, and abledump logs that at once, but the
    new scenes on its next tick. And it has with it whether Record was switched on with it."""
    events, scenes, record = list(events), None, math.inf
    for i in reversed(range(len(events))):
        event = events[i]
        if event.get("e") == "scenes":
            scenes = event
        elif event.get("prop") == "session_record" and event["value"]:
            record = event["t"]
        elif event.get("prop") == "playing_slot_index":
            events[i] = event = {**event, "record": record - event["t"] < TICK_S}
            if scenes and scenes["t"] - event["t"] < BUSY_S:
                event["scenes"] = scenes
                event["info"] = scenes["clips"].get(event["track"], {}).get(str(event["value"]))
    return events


def bursts(events):
    """The events, with a preset that loaded as one "params" event. abledump does that itself
    since 0.3: before, every parameter of the preset was logged as if it had been moved."""
    run = []
    for event in [*events, {}]:
        if event.get("e") == "param" and (not run or event["t"] - run[0]["t"] < TICK_S / 2):
            run.append(event)
            continue
        if len(run) > BURST:
            yield {**run[0], "e": "params", "changes": run}
        else:
            yield from run
        run = [event] if event.get("e") == "param" else []
        if event and not run:
            yield event


def pieces(clip, start, end):
    """A stretch that a clip played, cut where the clip changed: (from, to, info, notes)."""
    cuts = [start] + [v[0] for v in clip.versions[1:] if start < v[0] < end] + [end]
    for a, b in zip(cuts, cuts[1:]):
        version = [v for v in clip.versions if v[0] <= a] or clip.versions[:1]
        yield a, b, version[-1][1], version[-1][2]


def breakpoints(first, moves, origin):
    """Logged values -> the value before them and [(time, value)]. A move ramps from the tick
    before it, and between two moves the value holds."""
    points, value, last = [], first, -math.inf
    for time, new, tick in moves:
        time -= origin
        if time <= 0:  # before the Arrangement begins: this is where the control starts
            first = value = new
            continue
        if time - last > 2.5 * tick:
            points.append((max(time - tick, last, 0.0), value))
        points.append((time, new))
        value, last = new, time
    return first, points


# --- the set ---------------------------------------------------------------


def child(element, tag):
    """A child by its tag. Parameter names can hold what a path cannot ("Dry/Wet")."""
    return next((c for c in element if c.tag == tag), None)


def value(element, path, default=None):
    found = element.find(path)
    return default if found is None else found.get("Value", default)


def note_keys(clip):
    """A MIDI clip's notes, as the log would name them: (pitch, start)."""
    return {
        note_key(value(key, "MidiKey"), note.get("Time"))
        for key in clip.findall("Notes/KeyTracks/KeyTrack")
        for note in key.find("Notes")
    }


def set_notes(clip, notes):
    """Make a MIDI clip hold these notes. A note that it has already stays as it is, with what the
    log does not know of it: its release velocity and its MPE curves."""
    tracks = clip.find("Notes/KeyTracks")
    want = {note_key(n[0], n[1]): n for n in notes}
    gone = set()
    for key in list(tracks):
        pitch = int(value(key, "MidiKey"))
        for note in list(key.find("Notes")):
            if want.pop(note_key(pitch, note.get("Time")), None) is None:
                key.find("Notes").remove(note)
                gone.add(note.get("NoteId"))
    for curves in clip.findall("Notes/PerNoteEventStore/EventLists"):
        for curve in list(curves):
            if curve.get("NoteId") in gone:
                curves.remove(curve)
    next_id = clip.find("Notes/NoteIdGenerator/NextId")
    for (pitch, _), (_, start, duration, velocity, muted) in sorted(want.items()):
        key = next((k for k in tracks if int(value(k, "MidiKey")) == pitch), None)
        if key is None:
            key = ET.SubElement(tracks, "KeyTrack")
            ET.SubElement(key, "Notes")
            ET.SubElement(key, "MidiKey", Value=str(pitch))
        note = {"Time": num(start), "Duration": num(duration), "Velocity": num(velocity), "OffVelocity": "64"}
        if muted:
            note["IsEnabled"] = "false"
        ET.SubElement(key.find("Notes"), "MidiNoteEvent", note, NoteId=next_id.get("Value"))
        next_id.set("Value", str(int(next_id.get("Value")) + 1))
    for key in list(tracks):
        if len(key.find("Notes")):
            key.find("Notes")[:] = sorted(key.find("Notes"), key=lambda note: float(note.get("Time")))
        else:
            tracks.remove(key)
    for number, key in enumerate(tracks):
        key.set("Id", str(number))


def place(clip, number, start, end, info, origin):
    """Turn a copy of a Session clip into the Arrangement clip that plays from start to end.
    origin is when the clip was launched: a piece that begins later begins inside the clip."""
    clip.set("Id", str(number))
    clip.set("Time", num(start))
    first, last = info.get("loop_start", 0.0), info.get("loop_end", 0.0)
    at = info.get("start_marker", first) + start - origin
    if info.get("looping") and not info.get("is_recording") and last > first:
        if at >= last:
            at = first + (at - first) % (last - first)
        loop = {"LoopStart": first, "LoopEnd": last, "StartRelative": at - first, "LoopOn": "true"}
        loop.update(HiddenLoopStart=first, HiddenLoopEnd=last, OutMarker=max(last, info.get("end_marker", last)))
    else:  # it plays once: the clip is the part that sounded
        loop = {"LoopStart": at, "LoopEnd": at + end - start, "StartRelative": 0, "LoopOn": "false"}
        loop["OutMarker"] = at + end - start
    changes = {"CurrentStart": start, "CurrentEnd": end, "Disabled": "true" if info.get("muted") else "false"}
    for path, new in list(changes.items()) + [("Loop/" + tag, new) for tag, new in loop.items()]:
        found = clip.find(path)
        if found is not None:
            found.set("Value", new if isinstance(new, str) else num(new))


def empty(clip, name):
    """Take out of a MIDI clip what is in it, and name it: a blank for notes that the set has no clip for."""
    for path in ("Notes/KeyTracks", "Notes/PerNoteEventStore/EventLists", "Envelopes/Envelopes"):
        if clip.find(path) is not None:
            clip.find(path)[:] = []
    if clip.find("Name") is not None:
        clip.find("Name").set("Value", name)


def phrases(notes, bar):
    """Played notes as the clips that hold them: [start, end, notes]. A clip begins and ends on a
    bar line, and a bar in which nothing sounds parts two clips."""
    found = []
    for note in sorted(notes, key=lambda note: note[1]):
        start, end = note[1] // bar * bar, math.ceil((note[1] + note[2]) / bar) * bar
        if found and start <= found[-1][1]:
            found[-1][1] = max(found[-1][1], end)
            found[-1][2].append(note)
        else:
            found.append([start, end, [note]])
    return found


def instrument(devices):
    """The path of the device that the notes of a track play: its instrument. None if the log does
    not tell."""
    for path, device in devices.items():
        if "/" not in path and device.get("type") == "instrument":
            return path
    for path, device in devices.items():  # before abledump 0.8 a device has no type: a Drum Rack tells by its pads
        if device.get("pads"):
            return path.split("/")[0]


def device_at(track, path):
    """The device that the log calls 0/2/1: device 0, chain 2, device 1."""
    devices = track.find("DeviceChain/DeviceChain/Devices")
    steps = [int(step) for step in path.split("/")]
    try:
        while True:
            device = devices[steps.pop(0)]
            if not steps:
                return device
            chain = device.find("Branches")[steps.pop(0)].find("DeviceChain")
            devices = next(c.find("Devices") for c in chain if c.find("Devices") is not None)
    except (IndexError, TypeError, StopIteration):
        return None


class LiveSet:
    def __init__(self, path):
        parser = ET.XMLParser()
        try:
            with gzip.open(path) as f:
                head = f.read(256)
                # A set begins with its root element. Anything before it could declare entities,
                # which is how a crafted XML file grows without end: such a file is not read.
                if not re.match(rb"\s*(<\?xml[^>]*\?>)?\s*<Ableton\s", head):
                    raise SystemExit("%s: not a Live Set" % path)
                while head:
                    parser.feed(head)
                    head = f.read(1 << 20)
            self.root = parser.close()
        except (OSError, EOFError, ET.ParseError) as e:
            raise SystemExit("%s: not a Live Set (%s)" % (path, e)) from None
        self.live = self.root.find("LiveSet")
        if self.live is None or self.live.find("Tracks") is None:
            raise SystemExit("%s: not a Live Set" % path)
        tracks = self.live.find("Tracks")
        self.tracks = {"t": [t for t in tracks if t.tag != "ReturnTrack"], "r": tracks.findall("ReturnTrack")}
        main = self.live.find("MainTrack")  # MasterTrack before Live 12
        self.tracks["m"] = [self.live.find("MasterTrack") if main is None else main]
        self.automation = {target.get("Id") for target in self.root.iter("AutomationTarget")}
        self.midi = [c for track in self.tracks["t"] for c in self.session(track).values() if c.tag == "MidiClip"]
        self._keys = {}

    def save(self, path):
        with gzip.open(path, "wb") as f:
            f.write(b'<?xml version="1.0" encoding="UTF-8"?>\n')
            ET.ElementTree(self.root).write(f, encoding="utf-8", xml_declaration=False)

    def track(self, tid, order):
        """The set's track for a track id of the log: they are in the same order."""
        same = [other for other in order if other[0] == tid[0]]
        tracks = self.tracks[tid[0]]
        return tracks[same.index(tid)] if tid in same and same.index(tid) < len(tracks) else None

    @staticmethod
    def arrangement(track):
        """Where a track's Arrangement clips are, or None for a track that has no clips."""
        for path in ("ClipTimeable", "Sample"):
            events = track.find("DeviceChain/MainSequencer/%s/ArrangerAutomation/Events" % path)
            if events is not None:
                return events

    @staticmethod
    def session(track):
        """A track's Session clips: {slot: clip}."""
        slots = track.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot")
        clips = {i: slot.find("ClipSlot/Value") for i, slot in enumerate(slots)}
        return {i: holder[0] for i, holder in clips.items() if holder is not None and len(holder)}

    def keys(self, clip):
        if id(clip) not in self._keys:
            self._keys[id(clip)] = note_keys(clip) if clip.tag == "MidiClip" else set()
        return self._keys[id(clip)]

    def base(self, track, slot, info, notes):
        """The clip of the set to copy for a clip of the log: (clip, whether it is that clip or
        one like it). The clip itself has what the log lacks: MPE, release velocities, envelopes."""
        session = self.session(track)
        if not info.get("is_midi_clip", True):
            audio = [c for c in session.values() if c.tag == "AudioClip"]
            own = session.get(slot)
            path = info.get("file_path")
            same = [c for c in audio if c is own or (path and value(c, "SampleRef/FileRef/Path") == path)]
            return (same[0], True) if same else (None, False)
        keys = {note_key(n[0], n[1]) for n in notes or ()}
        own = session.get(slot)
        if own is not None and own.tag == "MidiClip" and (not keys or keys & self.keys(own)):
            return own, True
        # A clip that was deleted since, or changed beyond knowing: the clip that shares the most
        # notes with it, on this track first. A clip may have been moved to another track.
        for clips in (session.values(), self.midi):
            best = max(clips, key=lambda c: (c.tag == "MidiClip") and len(keys & self.keys(c)), default=None)
            if best is not None and best.tag == "MidiClip" and keys & self.keys(best):
                return best, True
        return (self.midi[0] if self.midi else None), False

    def add_played(self, track, device, shown):
        """Add a MIDI track for what was played on this track and not recorded. It has no devices
        and no clips, and its notes play a device of this track: "MIDI To" this track, with the
        device chosen below it and not "Track In", so this track keeps playing its own clips.
        The new track comes after every other track, so no track of the set moves or gets
        another number, and it is switched off: the set sounds as it does without it, until
        someone turns it on. shown is the name of the device. Returns the new track, or None
        for a set that stores a track in a way that ablebuild does not know."""
        tracks = self.live.find("Tracks")
        counter = self.live.find("NextPointeeId")
        new = copy.deepcopy(track)
        routing = new.find("DeviceChain/MidiOutputRouting")
        devices = new.find("DeviceChain/DeviceChain/Devices")
        speaker = new.find("DeviceChain/Mixer/Speaker/Manual")
        parts = [counter, routing, devices, speaker, self.arrangement(new), new.find("Name/UserName")]
        if track.tag != "MidiTrack" or any(part is None for part in parts) or routing.find("Target") is None:
            return None
        name = value(track, "Name/EffectiveName", "")
        # A track that was not named has Live's own name, which begins with its number: "1-Kit".
        own = value(track, "Name/UserName") or re.sub(r"^\d+-", "", name)
        new.set("Id", str(1 + max(int(other.get("Id")) for other in tracks)))
        for tag in ("EffectiveName", "UserName"):
            new.find("Name/" + tag).set("Value", own + " played")
        speaker.set("Value", "false")
        devices[:] = []
        self.arrangement(new)[:] = []
        for holder in new.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value"):
            holder[:] = []
        for path, idle in (
            ("AutomationEnvelopes/Envelopes", None),
            ("TrackGroupId", "-1"),  # in no group
            ("SavedPlayingSlot", "-1"),  # it plays its Arrangement
            ("SavedPlayingOffset", "0"),
            ("Name/MemorizedFirstClipName", ""),
            ("DeviceChain/Mixer/SoloSink", "false"),
            ("DeviceChain/MainSequencer/Recorder/IsArmed", "false"),
            ("DeviceChain/MainSequencer/MonitoringEnum", "1"),  # Auto: with In it would not play its clips
        ):
            found = new.find(path)
            if found is not None and idle is None:
                found[:] = []
            elif found is not None:
                found.set("Value", idle)
        # What can be automated or mapped has a number that no other thing in the set has.
        for element in new.iter():
            if element.get("Id") and (element.tag.endswith("Target") or element.tag.startswith(POINTEES)):
                element.set("Id", counter.get("Value"))
                counter.set("Value", str(int(counter.get("Value")) + 1))
        # As Live wrote it in two sets: to a Drum Rack that is the first device of its track, and to
        # an instrument with the id 10 behind a MIDI effect. The device is named by its id, not by
        # its place. The two other values are what Live shows until it has found the device.
        routing.find("Target").set("Value", "MidiOut/Track.%s/DeviceIn.%s.0" % (track.get("Id"), device.get("Id")))
        for tag, text in (("UpperDisplayString", name), ("LowerDisplayString", "1-" + shown)):
            if routing.find(tag) is not None:
                routing.find(tag).set("Value", text)
        last = max(i for i, other in enumerate(tracks) if other.tag != "ReturnTrack")
        tracks.insert(last + 1, new)
        return new

    def target(self, track, path, name, device):
        """Where a logged parameter is automated: (AutomationTarget id, logged value -> stored
        value), or the reason why it is not."""
        if (path, name) == ("mixer", ACTIVATOR):
            speaker = track.find("DeviceChain/Mixer/Speaker/AutomationTarget")
            return "are stored in a way that ablebuild does not know" if speaker is None else (speaker.get("Id"), bool)
        params = device.get("params", [])
        names = [p[0] for p in params]
        if names.count(name) != 1:
            return "have a name that the device has twice, or not at all"
        index = names.index(name)
        convert = float
        if path == "mixer":
            if index > 1:
                # ponytail: no send has been measured between off and full, so their fader is not known.
                return "are sends"
            param = track.find("DeviceChain/Mixer/" + ("Volume", "Pan")[index])
            convert = (gain, float)[index]
        else:
            xml = device_at(track, path)
            if xml is None or xml.tag != device.get("class", xml.tag):
                return "are on a device that the set does not have there"
            if index == 0 and name == "Device On":
                param, convert = xml.find("On"), bool
            elif xml.find("MacroControls.0") is not None:  # a rack: Device On, then its macros
                param = xml.find("MacroControls.%d" % (index - 1)) if index else None
            elif xml.find("ParameterList") is not None:  # a plug-in
                named = [p for p in xml.find("ParameterList") if value(p, "ParameterName") == name]
                param = named[0].find("ParameterValue") if len(named) == 1 else None
            else:  # a Live device: some parameters have the name in the set that Live gives them
                param = child(xml, name)
            if param is not None and value(param, "KeyMidi/Channel") == "16":
                return "follow a macro, which is automated"
            # The same name is no proof of the same unit: the set must give the range that Live gave.
            limits = (
                [float(value(param, "MidiControllerRange/" + tag, "nan")) for tag in ("Min", "Max")]
                if param is not None
                else []
            )
            if convert is float and not all(
                math.isclose(limit, logged, rel_tol=1e-3, abs_tol=1e-6)
                for limit, logged in zip(limits or [math.nan], params[index][2:4])
            ):
                return "are stored in a way that ablebuild does not know"
        if param is None or param.find("AutomationTarget") is None:
            return "are stored in a way that ablebuild does not know"
        return param.find("AutomationTarget").get("Id"), convert

    @staticmethod
    def automate(track, pointee, first, points):
        """Give a parameter this automation, in place of what it had. Returns its breakpoints."""
        envelopes = track.find("AutomationEnvelopes/Envelopes")
        for old in list(envelopes):
            if value(old, "EnvelopeTarget/PointeeId") == pointee:
                envelopes.remove(old)
        number = 1 + max((int(e.get("Id")) for e in envelopes), default=-1)
        envelope = ET.SubElement(envelopes, "AutomationEnvelope", Id=str(number))
        ET.SubElement(ET.SubElement(envelope, "EnvelopeTarget"), "PointeeId", Value=pointee)
        automation = ET.SubElement(envelope, "Automation")
        events = ET.SubElement(automation, "Events")
        last = None
        for time, new in [(-FOREVER, first)] + points:
            if isinstance(new, bool):  # a switch has no ramps: only its changes
                if new != last:
                    ET.SubElement(events, "BoolEvent", Id=str(len(events)), Time=num(time), Value=str(new).lower())
                last = new
            else:
                ET.SubElement(events, "FloatEvent", Id=str(len(events)), Time=num(time), Value=num(new))
        state = ET.SubElement(automation, "AutomationTransformViewState")
        ET.SubElement(state, "IsTransformPending", Value="false")
        ET.SubElement(state, "TimeAndValueTransforms")
        return len(events) - 1


def plural(number, word):
    return "%d %s%s" % (number, word, "" if number == 1 else "s")


def rebuild(replay, live, played=True):
    """Write what the log played into the set's Arrangement. Returns the lines of the report.
    played: also what was played and no clip recorded, on new tracks."""
    order = replay.tracks
    kinds = {kind: [tid for tid in order if tid[0] == kind] for kind in "tr"}
    for kind, what in (("t", "tracks"), ("r", "return tracks")):
        if len(kinds[kind]) != len(live.tracks[kind]):
            raise SystemExit(
                "The log ends with %d %s and the set has %d. ablebuild needs the set as it was saved "
                "at the end of the log." % (len(kinds[kind]), what, len(live.tracks[kind]))
            )
    count = collections.Counter()
    lines = []
    renamed = [
        "%s is %s in the set" % (replay.names.get(tid), value(live.track(tid, order), "Name/EffectiveName"))
        for tid in kinds["t"] + kinds["r"]
        if replay.names.get(tid) != value(live.track(tid, order), "Name/EffectiveName")
    ]
    if renamed:
        lines.append("warning: tracks are matched by their order, and names differ: " + "; ".join(renamed))

    # Is this the set that the log ends with? Its clips should have the notes that the log has.
    final = {id(clip): slot for slots in replay.slots.values() for slot, clip in slots.items()}
    for tid in kinds["t"]:
        session = live.session(live.track(tid, order))
        for slot, clip in replay.slots.get(tid, {}).items():
            if clip.info.get("is_midi_clip", True) and clip.notes is not None:
                there = session.get(slot)
                same = there is not None and live.keys(there) == {note_key(n[0], n[1]) for n in clip.notes}
                count["same" if same else "differ"] += 1
    lines.append(
        "check: %d of the %d clips that the log ends with are in the set, note for note"
        % (count["same"], count["same"] + count["differ"])
    )
    if count["differ"] > count["same"]:
        lines.append("warning: is this the set as it was saved at the end of the log? The clips may be wrong.")

    # Clips that played.
    # What was played and no clip recorded gets a new track that plays the instrument it was played
    # on. Which of it can be placed is settled here: what is left out must not move the rest.
    unplaced = collections.Counter()  # why -> how many notes
    by_hand = {}  # track id -> (its new track, the notes)
    for tid in kinds["t"] if played else ():
        heard = replay.played.get(tid)
        if not heard:
            continue
        track = live.track(tid, order)
        path = instrument(replay.devices.get(tid, {}))
        device = None if path is None else device_at(track, path)
        new = None
        if path is None:
            why = "the log does not tell the instrument of their track"
        elif device is None:
            why = "the set does not have their instrument where the log has it"
        elif not live.midi:
            why = "the set has no MIDI clip to make theirs from"
        else:
            new = live.add_played(track, device, replay.devices[tid][path].get("name", ""))
            why = "the set stores its tracks in a way that ablebuild does not know"
        if new is None:
            unplaced[why] += len(heard)
        else:
            by_hand[tid] = (new, heard)
    starts = [start for _, _, start, *_ in replay.segments] + [n[1] for _, heard in by_hand.values() for n in heard]
    origin = min(starts) // replay.bar * replay.bar if starts else 0.0  # the Arrangement begins at the first clip's bar
    by_track = collections.defaultdict(list)
    for tid, clip, start, end, launch in replay.segments:
        by_track[tid].append((start - origin, end - origin, clip, launch - origin))
    length = 0.0
    for tid in kinds["t"]:
        track = live.track(tid, order)
        # -1 is a track that plays its Arrangement. A slot number is a Session clip that plays, and
        # -2 is a track that was stopped in Session View: both silence the Arrangement on that track.
        for path, idle in (("SavedPlayingSlot", "-1"), ("SavedPlayingOffset", "0")):
            if (
                track.find(path) is not None
            ):  # or the Session clips that played at the save would play over the Arrangement
                track.find(path).set("Value", idle)
        events = live.arrangement(track)
        if events is None:
            continue
        session = live.session(track)
        events[:] = []  # the Arrangement is rebuilt, not added to
        free = 0.0
        for start, end, clip, launch in sorted(by_track[tid], key=lambda segment: segment[:2]):
            start = max(start, free)
            for a, b, info, notes in pieces(clip, start + origin, end + origin):
                a, b = a - origin, b - origin
                if b <= a:
                    continue
                base, known = live.base(track, final.get(id(clip)), info, notes)
                if base is None:
                    count["lost"] += 1
                    continue
                if base.tag == "AudioClip" and not info.get("warping", True):
                    # ponytail: an unwarped clip keeps time in seconds, and none was there to test with.
                    count["unwarped"] += 1
                    continue
                new = copy.deepcopy(base)
                if new.tag == "MidiClip":
                    if not known:  # another clip, used as a blank
                        count["blank"] += 1
                        count["empty"] += notes is None
                        empty(new, str(info.get("name", "")))
                    if notes is not None:
                        set_notes(new, notes)
                envelopes = new.find("Envelopes/Envelopes")
                local = any(base is c for c in session.values())
                for envelope in list(envelopes if envelopes is not None else ()):
                    # Automation that was recorded into a Session clip: Arrangement clips have none.
                    # And the envelopes of a clip from another track are for that track's controls.
                    if value(envelope, "EnvelopeTarget/PointeeId") in live.automation:
                        envelopes.remove(envelope)
                        count["session automation"] += 1
                    elif not local:
                        envelopes.remove(envelope)
                place(new, len(events), a, b, info, launch)
                events.append(new)
                count["clips"] += 1
                length = max(length, b)
                free = b
        count["tracks with clips"] += bool(len(events))

    for new, heard in by_hand.values():
        events = live.arrangement(new)
        for start, end, phrase in phrases([[n[0], n[1] - origin] + n[2:] for n in heard], replay.bar):
            clip = copy.deepcopy(live.midi[0])
            empty(clip, "played")
            set_notes(clip, [[n[0], n[1] - start] + n[2:] for n in phrase])
            place(clip, len(events), start, end, {}, start)
            events.append(clip)
            length = max(length, end)
        count["played"] += len(heard)
        count["played tracks"] += 1

    position = live.live.find("Transport/CurrentTime")
    if position is not None:
        position.set("Value", "0")  # the set opens where the Arrangement begins, not where the song stood

    # Controls that were moved. A control in a rack that only ever moved in the same tick as a
    # macro of that rack is mapped to the macro: the macro is automated, and it follows.
    # ponytail: "the same tick" is a guess at a mapping that the set does not tell for plug-ins.
    # It would also leave out a knob that a hand moved only ever together with the macro.
    racks = collections.defaultdict(set)  # (track id, path of a rack) -> when its controls moved, in tenths of a beat
    for (tid, path, _, _), moves in replay.moves.items():
        if "chains" in replay.devices.get(tid, {}).get(path, {}):
            racks[tid, path].update(round(time * 10) for time, _, _ in moves)

    def follows(tid, path, moves):
        steps = path.split("/")
        above = set().union(*(racks[tid, "/".join(steps[:i])] for i in range(1, len(steps), 2)))
        return all(above & {round(time * 10) + d for d in (-1, 0, 1)} for time, _, _ in moves)

    left_out = collections.defaultdict(list)  # why -> the parameters
    for (tid, path, device_name, name), moves in replay.moves.items():
        first, points = breakpoints(replay.first.get((tid, path, device_name, name), moves[0][1]), moves, origin)
        if all(new == first for _, new in points) or follows(tid, path, moves):
            continue  # it was touched and stayed where it was, or its macro moved it
        track = live.track(tid, order) if tid in order else None
        device = replay.devices.get(tid, {}).get(path)
        found = "are on a track or a device that was removed since"
        if track is not None and device is not None and device.get("name", "") == device_name:
            found = live.target(track, path, name, device)
        if isinstance(found, str):
            if not found.startswith("follow"):
                left_out[found].append("%s of %s" % (name, device_name or replay.names.get(tid, tid)))
            continue
        pointee, convert = found
        count["breakpoints"] += live.automate(track, pointee, convert(first), [(t, convert(new)) for t, new in points])
        count["parameters"] += 1
    main_track = live.tracks["m"][0]
    tempo = None if main_track is None else main_track.find("DeviceChain/Mixer/Tempo/AutomationTarget")
    if tempo is not None and replay.tempo_first is not None:
        first, points = breakpoints(replay.tempo_first, replay.tempo, origin)
        count["tempo"] = live.automate(main_track, tempo.get("Id"), first, points)

    lines.append(
        "clips: %d placed on %s, %s long"
        % (count["clips"], plural(count["tracks with clips"], "track"), plural(math.ceil(length / replay.bar), "bar"))
    )
    lines.append(
        "automation: %s with %s, and %s of the tempo"
        % (
            plural(count["parameters"], "parameter"),
            plural(count["breakpoints"], "breakpoint"),
            plural(count["tempo"], "breakpoint"),
        )
    )
    if count["played"]:
        lines.append(
            "played: %s that no clip recorded, on %s after the others, switched off"
            % (plural(count["played"], "note"), plural(count["played tracks"], "new track"))
        )
    if played:
        for reason, text in (
            ("pitch", "only the pads of a Drum Rack have their pitch in the log"),
            ("stood", "the song stood, so the log has no beat for them"),
            ("track", "the log does not say which track was selected"),
        ):
            unplaced[text] += replay.skipped[reason]
        unplaced["their track was removed since"] += sum(
            len(heard) for tid, heard in replay.played.items() if tid not in by_hand
        )
        for reason, number in unplaced.items():
            if number:
                lines.append("note: %s left out: %s" % (plural(number, "played note"), reason))
        for port, number in replay.unread.items():
            if number:
                lines.append(
                    'note: %s of "%s" not read. --ports names a keyboard to read' % (plural(number, "note"), port)
                )
    for key, text in (
        ("blank", "%s not in the set any more: placed with the notes of the log, without MPE and envelopes"),
        ("empty", "%s placed empty: the log has no notes for it and the set has no such clip"),
        ("lost", "%s left out: audio that the set does not have any more"),
        ("unwarped", "%s left out: unwarped audio"),
    ):
        if count[key]:
            lines.append("note: " + text % plural(count[key], "clip"))
    if count["session automation"]:
        lines.append(
            "note: automation that was recorded into Session clips is left out, in %s"
            % plural(count["session automation"], "placed clip")
        )
    if replay.unknown:
        lines.append("note: %s of a clip that the log does not describe" % plural(replay.unknown, "launch"))
    for reason, names in left_out.items():
        some = list(dict.fromkeys(names))
        lines.append(
            "note: %s left out, they %s: %s%s"
            % (plural(len(names), "moved parameter"), reason, ", ".join(some[:4]), " and more" if some[4:] else "")
        )
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ablebuild",
        description="Rebuild a Live performance in Arrangement View, from an abledump log and the set "
        "that was saved after the performance. Writes a new set next to the old one.",
    )
    parser.add_argument("log", help="the abledump log: ~/abledump/<date>-<time> <set name>.jsonl")
    parser.add_argument("set", nargs="?", help="the saved set (.als). Default: the path that the log has for it")
    parser.add_argument("-o", "--output", help='the set to write. Default: "<set name> (rebuilt).als" next to the set')
    parser.add_argument("-f", "--force", action="store_true", help="write over the output if it is there")
    parser.add_argument(
        "--no-played",
        action="store_true",
        help="leave out what was played and no clip recorded. Without this it goes on new tracks after "
        "the others, each playing the instrument that it was played on, and switched off",
    )
    parser.add_argument(
        "--ports",
        action="append",
        default=[],
        metavar="NAME",
        help="a MIDI port of the log to read as a keyboard: its notes are the pitches, played on the "
        "selected track. A part of the name is enough. The pads of a Push are read without this",
    )
    parser.add_argument("--version", action="version", version="ablebuild " + __version__)
    args = parser.parse_args(argv)

    try:
        events = read_log(args.log)
    except OSError as e:
        raise SystemExit("%s: %s" % (args.log, e.strerror)) from None
    if not any(event.get("e") == "snapshot" for event in events):
        raise SystemExit("%s: not an abledump log: it has no snapshot of a set" % args.log)
    paths = [event.get("path") for event in events if event.get("e") in ("session", "set") and event.get("path")]
    source = args.set or (paths[-1] if paths else None)
    if not source:
        raise SystemExit("The log does not say where its set is saved. Give the set: ablebuild LOG SET.als")
    output = args.output or os.path.splitext(source)[0] + " (rebuilt).als"
    if os.path.exists(output) and os.path.samefile(source, output):
        raise SystemExit("The output is the set itself. ablebuild does not change the set it reads.")
    if os.path.exists(output) and not args.force:
        raise SystemExit("%s is there already. Give -f to write over it, or -o for another name." % output)

    live = LiveSet(source)
    replay = Replay(events, args.ports)
    creator = live.root.get("Creator", "an unknown Live")
    print("log: %d events, %d minutes" % (len(events), round((events[-1]["t"] - events[0]["t"]) / 60)))
    print("set: %s, written by %s" % (os.path.basename(source), creator))
    if not creator.startswith("Ableton Live 12"):
        print("warning: ablebuild was made with sets of Live 12, and this one is of another version")
    for line in rebuild(replay, live, not args.no_played):
        print(line)
    live.save(output)
    print("wrote %s" % output)


if __name__ == "__main__":
    main()
