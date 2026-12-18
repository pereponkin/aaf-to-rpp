from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aaf2
import media_resolver
from rpp_writer import source_type_for_path
from aaf2.ama import get_wave_fmt
from aaf2.rational import AAFRational

from aaf_to_rpp import main as cli_main
from aaf_to_rpp_lib import (
    AUTO_COMPOSITION,
    audio_slot_channel_index,
    convert_aaf_to_rpp,
    default_output_paths,
    file_url_to_path,
    list_compositions,
    load_channel_map,
    load_media_map,
    rate_to_float,
    reaper_channel_mode,
    resolve_media,
    select_compositions,
    units_to_seconds,
    write_rpp,
)
from timeline_normalizer import (
    infer_stereo_pair_pans,
    AAFMetadataCache,
    audio_channel_count,
    source_media_metadata,
    transition_parameter_report,
)


def write_wav(path: Path, seconds: float = 1) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(48000)
        wav.writeframes(b"\x00\x00\x00\x00" * int(48000 * seconds))


def set_clip_color(f, clip, rgb):
    for channel, value in zip("RGB", rgb):
        tag = f.create.TaggedValue("_COLOR_" + channel, value)
        clip["ComponentAttributeList"].append(tag)


def create_linked_audio_aaf(
    aaf_path: Path,
    media_path: Path,
    gain_name: str = "Mono Audio Gain",
    *,
    gain_auid: str = "22222222-2222-2222-2222-222222222222",
    timeline_kind: str = "sound",
    channel_colors=None,
) -> None:
    with aaf2.open(str(aaf_path), "w") as f:
        source_mob = f.create.SourceMob("Dialogue Source")
        f.content.mobs.append(source_mob)
        descriptor = f.create.WAVEDescriptor()
        descriptor["Length"].value = 48000 * 10
        descriptor["SampleRate"].value = 48000
        descriptor["Summary"].value = get_wave_fmt(str(media_path))
        locator = f.create.NetworkLocator()
        locator["URLString"].value = media_path.as_uri()
        descriptor["Locator"].append(locator)
        source_mob.descriptor = descriptor
        source_slot = source_mob.create_empty_slot(edit_rate=48000, media_kind="sound", slot_id=1)
        source_slot.segment.length = 48000 * 10
        second_source_slot = source_mob.create_empty_slot(edit_rate=48000, media_kind="sound", slot_id=2)
        second_source_slot.segment.length = 48000 * 10

        master_mob = f.create.MasterMob("Dialogue Clip")
        f.content.mobs.append(master_mob)
        master_slot = master_mob.create_timeline_slot(edit_rate=48000, slot_id=1)
        master_clip = f.create.SourceClip(media_kind="sound")
        master_clip.mob = source_mob
        master_clip.slot = source_slot
        master_clip.start = 24000
        master_clip.length = 48000
        master_slot.segment = master_clip
        second_master_slot = master_mob.create_timeline_slot(edit_rate=48000, slot_id=2)
        second_master_clip = f.create.SourceClip(media_kind="sound")
        second_master_clip.mob = source_mob
        second_master_clip.slot = second_source_slot
        second_master_clip.start = 24000
        second_master_clip.length = 48000
        second_master_slot.segment = second_master_clip

        comp = f.create.CompositionMob("Mix Prep")
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)
        comp_slot = comp.create_empty_sequence_slot(edit_rate=48000, media_kind=timeline_kind)
        comp_slot.name = "DX 1"
        filler = f.create.Filler(media_kind="sound")
        filler.length = 48000
        comp_clip = f.create.SourceClip(media_kind="sound")
        comp_clip.mob = master_mob
        comp_clip.slot = master_slot
        comp_clip.start = 0
        comp_clip.length = 48000
        comp_slot.segment.components.append(filler)
        second_comp_clip = f.create.SourceClip(media_kind="sound")
        second_comp_clip.mob = master_mob
        second_comp_clip.slot = second_master_slot
        second_comp_clip.start = 0
        second_comp_clip.length = 48000
        if channel_colors:
            set_clip_color(f, comp_clip, channel_colors[0])
            set_clip_color(f, second_comp_clip, channel_colors[1])

        combiner_def = f.create.OperationDef(
            "11111111-1111-1111-1111-111111111111",
            "Audio Channel Combiner",
        )
        combiner_def.media_kind = "sound"
        combiner_def.number_inputs = 2
        f.dictionary.register_def(combiner_def)

        combiner = f.create.OperationGroup(
            combiner_def,
            length=48000,
            media_kind="sound",
        )
        combiner.segments.append(comp_clip)
        combiner.segments.append(second_comp_clip)

        gain_def = f.create.OperationDef(
            gain_auid,
            gain_name,
        )
        gain_def.media_kind = "sound"
        gain_def.number_inputs = 1
        f.dictionary.register_def(gain_def)

        gain = f.create.OperationGroup(
            gain_def,
            length=48000,
            media_kind=timeline_kind,
        )
        gain.segments.append(combiner)
        comp_slot.segment.components.append(gain)


def write_mono_wav(path: Path, seconds: int = 1) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(48000)
        wav.writeframes(b"\x00\x00" * 48000 * seconds)


def add_mono_source(f, name: str, media_path: Path):
    """A mono file: source mob with a single audio slot."""
    source_mob = f.create.SourceMob(name)
    f.content.mobs.append(source_mob)
    descriptor = f.create.WAVEDescriptor()
    descriptor["Length"].value = 48000 * 10
    descriptor["SampleRate"].value = 48000
    descriptor["Summary"].value = get_wave_fmt(str(media_path))
    locator = f.create.NetworkLocator()
    locator["URLString"].value = media_path.as_uri()
    descriptor["Locator"].append(locator)
    source_mob.descriptor = descriptor
    source_slot = source_mob.create_empty_slot(edit_rate=48000, media_kind="sound", slot_id=1)
    source_slot.segment.length = 48000 * 10

    master_mob = f.create.MasterMob(name)
    f.content.mobs.append(master_mob)
    master_slot = master_mob.create_timeline_slot(edit_rate=48000, slot_id=1)
    master_clip = f.create.SourceClip(media_kind="sound")
    master_clip.mob = source_mob
    master_clip.slot = source_slot
    master_clip.start = 0
    master_clip.length = 48000 * 10
    master_slot.segment = master_clip
    return master_mob, master_slot


def create_multi_composition_aaf(
    aaf_path: Path, media_path: Path, dissolve_name: str = "Audio Dissolve"
) -> None:
    """Two top-level compositions; the first has a transition and a mono
    channel combiner whose second input names a slot the mob does not have -
    exactly what Premiere writes for a mono clip on a stereo track."""
    with aaf2.open(str(aaf_path), "w") as f:
        master_mob, master_slot = add_mono_source(f, "Mono Take", media_path)

        combiner_def = f.create.OperationDef(
            "33333333-3333-3333-3333-333333333333", "Audio Channel Combiner"
        )
        combiner_def.media_kind = "sound"
        combiner_def.number_inputs = 2
        f.dictionary.register_def(combiner_def)

        def make_clip(start):
            clip = f.create.SourceClip(media_kind="sound")
            clip.mob = master_mob
            clip.slot = master_slot
            clip.start = start
            clip.length = 48000
            return clip

        def make_combiner(start):
            group = f.create.OperationGroup(combiner_def, length=48000, media_kind="sound")
            group.segments.append(make_clip(start))
            phantom = make_clip(start)
            # The slot Premiere points at does not exist on a mono mob.
            phantom["SourceMobSlotID"].value = 2
            group.segments.append(phantom)
            return group

        dissolve_def = f.create.OperationDef(
            "44444444-4444-4444-4444-444444444444", dissolve_name
        )
        dissolve_def.media_kind = "sound"
        dissolve_def.number_inputs = 2
        f.dictionary.register_def(dissolve_def)

        first = f.create.CompositionMob("Reel A")
        first.usage = "Usage_TopLevel"
        f.content.mobs.append(first)
        slot = first.create_sound_slot(edit_rate=48000)
        slot.name = "DX 1"
        filler = f.create.Filler(media_kind="sound")
        filler.length = 48000
        transition = f.create.Transition(media_kind="sound", length=12000)
        transition.cutpoint = 6000
        transition["OperationGroup"].value = f.create.OperationGroup(
            dissolve_def, length=12000, media_kind="sound"
        )
        slot.segment.components.append(filler)
        slot.segment.components.append(make_combiner(0))
        slot.segment.components.append(transition)
        slot.segment.components.append(make_combiner(96000))

        second = f.create.CompositionMob("Reel B")
        second.usage = "Usage_TopLevel"
        f.content.mobs.append(second)
        second_slot = second.create_sound_slot(edit_rate=48000)
        second_slot.name = "FX 1"
        second_slot.segment.components.append(make_clip(0))


def create_track_operation_aaf(
    aaf_path: Path,
    media_path: Path,
    operation_name: str = "Audio Track Pan",
    pan_value=None,
) -> None:
    """A slot whose segment is an OperationGroup wrapping the sequence.

    Premiere emits this for a track-level pan or gain; the timeline lives in the
    group's single input, and a converter that only looks for a Sequence at slot
    level loses the whole track.
    """
    with aaf2.open(str(aaf_path), "w") as f:
        master_mob, master_slot = add_mono_source(f, "Take", media_path)

        pan_def = f.create.OperationDef(
            "55555555-5555-5555-5555-555555555555", operation_name
        )
        pan_def.media_kind = "sound"
        pan_def.number_inputs = 1
        f.dictionary.register_def(pan_def)
        pan_parameter_def = None
        if pan_value is not None:
            pan_parameter_def = f.create.ParameterDef(
                "66666666-6666-6666-6666-666666666666",
                "Pan value",
                typedef="Rational",
            )
            f.dictionary.register_def(pan_parameter_def)
            pan_def.parameters.append(pan_parameter_def)

        comp = f.create.CompositionMob("Reel")
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)
        slot = comp.create_sound_slot(edit_rate=48000)
        slot.name = "Audio 1_L"

        sequence = f.create.Sequence(media_kind="sound")
        filler = f.create.Filler(media_kind="sound")
        filler.length = 48000
        sequence.components.append(filler)
        clip = f.create.SourceClip(media_kind="sound")
        clip.mob = master_mob
        clip.slot = master_slot
        clip.start = 0
        clip.length = 48000
        sequence.components.append(clip)

        group = f.create.OperationGroup(pan_def, length=96000, media_kind="sound")
        if pan_parameter_def is not None:
            group.parameters.append(
                f.create.ConstantValue(
                    pan_parameter_def,
                    AAFRational(str(pan_value)),
                )
            )
        group.segments.append(sequence)
        slot.segment = group


def create_nested_source_sequence_aaf(aaf_path: Path, media_path: Path) -> None:
    with aaf2.open(str(aaf_path), "w") as f:
        source_mob, source_slot = add_mono_source(f, "File Source", media_path)

        nested_mob = f.create.MasterMob("Nested Source")
        f.content.mobs.append(nested_mob)
        nested_slot = nested_mob.create_timeline_slot(edit_rate=48000, slot_id=1)
        nested_sequence = f.create.Sequence(media_kind="sound")
        filler = f.create.Filler(media_kind="sound")
        filler.length = 96000
        nested_clip = f.create.SourceClip(media_kind="sound")
        nested_clip.mob = source_mob
        nested_clip.slot = source_slot
        nested_clip.start = 48000
        nested_clip.length = 192000
        nested_sequence.components.append(filler)
        nested_sequence.components.append(nested_clip)
        nested_slot.segment = nested_sequence

        comp = f.create.CompositionMob("Nested Edit")
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)
        comp_slot = comp.create_sound_slot(edit_rate=48000)
        comp_slot.name = "DX 1"
        comp_clip = f.create.SourceClip(media_kind="sound")
        comp_clip.mob = nested_mob
        comp_clip.slot = nested_slot
        comp_clip.start = 144000
        comp_clip.length = 48000
        comp_slot.segment.components.append(comp_clip)


def create_mixed_rate_handle_aaf(aaf_path: Path, media_path: Path) -> None:
    """Premiere stores the 3-second handle as 75 units on a 25 fps track.

    The referenced master slot is 48 kHz, so using the target slot's rate turns
    the intended 3 seconds into 75 / 48000 = 0.0015625 seconds.
    """
    with aaf2.open(str(aaf_path), "w") as f:
        source_mob = f.create.SourceMob("Rendered Handle")
        f.content.mobs.append(source_mob)
        descriptor = f.create.WAVEDescriptor()
        descriptor["Length"].value = 48000 * 7
        descriptor["SampleRate"].value = 48000
        descriptor["Summary"].value = get_wave_fmt(str(media_path))
        locator = f.create.NetworkLocator()
        locator["URLString"].value = media_path.as_uri()
        descriptor["Locator"].append(locator)
        source_mob.descriptor = descriptor
        source_slot = source_mob.create_empty_slot(
            edit_rate=48000, media_kind="sound", slot_id=1
        )
        source_slot.segment.length = 48000 * 7

        master_mob = f.create.MasterMob("Rendered Handle")
        f.content.mobs.append(master_mob)
        master_slot = master_mob.create_timeline_slot(edit_rate=48000, slot_id=1)
        master_clip = f.create.SourceClip(media_kind="sound")
        master_clip.mob = source_mob
        master_clip.slot = source_slot
        master_clip.start = 0
        master_clip.length = 48000 * 7
        master_slot.segment = master_clip

        comp = f.create.CompositionMob("Mixed Rate")
        comp.usage = "Usage_TopLevel"
        f.content.mobs.append(comp)
        comp_slot = comp.create_sound_slot(edit_rate=25)
        comp_slot.name = "DX 1"
        comp_clip = f.create.SourceClip(media_kind="sound")
        comp_clip.mob = master_mob
        comp_clip.slot = master_slot
        comp_clip.start = 75
        comp_clip.length = 25
        comp_slot.segment.components.append(comp_clip)


class SourceTypeTests(unittest.TestCase):
    """REAPER's SOURCE type names its decoder, not the file's container."""

    @staticmethod
    def write_ogg(path, packet, trailing=b""):
        """Write a real first Ogg page: 27-byte header, segment table, packet."""
        header = (
            b"OggS"
            + b"\x00"  # stream structure version
            + b"\x02"  # header type: first page of the stream
            + b"\x00" * 8  # granule position
            + b"\x01\x00\x00\x00"  # bitstream serial number
            + b"\x00" * 4  # page sequence number
            + b"\x00" * 4  # checksum
            + bytes([1])  # one segment on this page
            + bytes([len(packet)])  # that segment's length
        )
        path.write_bytes(header + packet + trailing)

    def test_aiff_uses_the_wave_source_type(self) -> None:
        for name in ("take.aif", "take.aiff", "take.aifc"):
            self.assertEqual(source_type_for_path(f"D:/media/{name}"), "WAVE")

    def test_ogg_source_type_follows_the_codec_inside(self) -> None:
        cases = {
            "opus_in.ogg": (b"OpusHead" + b"\x00" * 11, "OPUS"),
            "vorbis_in.ogg": (b"\x01vorbis" + b"\x00" * 23, "VORBIS"),
            "flac_in.oga": (b"\x7fFLAC" + b"\x00" * 46, "FLAC"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, (packet, expected) in cases.items():
                path = Path(tmp) / name
                self.write_ogg(path, packet)

                self.assertEqual(source_type_for_path(str(path)), expected, name)

    def test_a_codec_named_in_a_comment_does_not_win(self) -> None:
        """Only the identification packet names the decoder, never a comment."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "vorbis_with_opus_comment.ogg"
            self.write_ogg(
                path,
                b"\x01vorbis" + b"\x00" * 23,
                trailing=b"OggS" + b"\x00" * 22 + b"\x03vorbisOpusHead encoder",
            )

            self.assertEqual(source_type_for_path(str(path)), "VORBIS")

    def test_a_truncated_ogg_page_falls_back_to_the_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cut.opus"
            path.write_bytes(b"OggS" + b"\x00" * 10)

            self.assertEqual(source_type_for_path(str(path)), "OPUS")

    def test_unreadable_ogg_falls_back_to_the_extension(self) -> None:
        self.assertEqual(source_type_for_path("D:/gone/take.ogg"), "VORBIS")
        self.assertEqual(source_type_for_path("D:/gone/take.oga"), "VORBIS")
        self.assertEqual(source_type_for_path("D:/gone/take.opus"), "OPUS")

    def test_a_non_ogg_file_named_ogg_falls_back_to_the_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mislabelled.ogg"
            path.write_bytes(b"RIFF" + b"\x00" * 64)

            self.assertEqual(source_type_for_path(str(path)), "VORBIS")


class StereoPairInferenceTests(unittest.TestCase):
    """Avid keeps default track pan out of the AAF, so split-mono pairs are inferred."""

    @staticmethod
    def track(name, number, clips, **extra):
        built = {
            "name": name,
            "composition": "Reel",
            "physical_track_number": number,
            "clips": [
                {
                    "name": clip_name,
                    "position_seconds": position,
                    "length_seconds": length,
                    "source_offset_seconds": 0.0,
                    "source_channels": [1],
                    "source_channel_count": 1,
                }
                for clip_name, position, length in clips
            ],
        }
        built.update(extra)
        return built

    def pair_tracks(self):
        return [
            self.track("A", 1, [("take_1_AB12.aif", 0.0, 4.0), ("take_3_CD34.aif", 8.0, 2.0)]),
            self.track("A", 2, [("take_2_EF56.aif", 0.0, 4.0), ("take_4_GH78.aif", 8.0, 2.0)]),
        ]

    def test_split_mono_pair_is_panned_hard_left_and_right(self) -> None:
        tracks = self.pair_tracks()

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual([track["pan"] for track in tracks], [-1.0, 1.0])
        self.assertEqual(
            [track["pan_source"] for track in tracks],
            ["inferred_stereo_pair", "inferred_stereo_pair"],
        )
        self.assertEqual(len(report), 1)
        self.assertTrue(report[0]["applied"])
        self.assertEqual(report[0]["physical_track_numbers"], [1, 2])

    def test_explicit_pan_is_never_overwritten(self) -> None:
        tracks = self.pair_tracks()
        tracks[0]["pan"] = 0.25
        tracks[0]["aaf_pan"] = 0.625

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual(tracks[0]["pan"], 0.25)
        self.assertNotIn("pan", tracks[1])
        self.assertEqual(tracks[0]["pan_source"], "explicit_pan")
        self.assertEqual(report[0]["reason"], "explicit_pan_present")

    def test_differing_clip_geometry_leaves_pan_centred(self) -> None:
        tracks = self.pair_tracks()
        tracks[1]["clips"][0]["position_seconds"] = 0.5

        report = infer_stereo_pair_pans(tracks)

        self.assertNotIn("pan", tracks[0])
        self.assertNotIn("pan", tracks[1])
        self.assertEqual(report[0]["reason"], "clip_geometry_mismatch")
        self.assertEqual(tracks[0]["pan_source"], "centered_no_match")

    def test_unrelated_source_names_leave_pan_centred(self) -> None:
        tracks = self.pair_tracks()
        tracks[1]["clips"][0]["name"] = "another_2_EF56.aif"

        report = infer_stereo_pair_pans(tracks)

        self.assertNotIn("pan", tracks[0])
        self.assertEqual(report[0]["reason"], "source_names_do_not_match")

    def test_non_consecutive_channel_numbers_leave_pan_centred(self) -> None:
        tracks = self.pair_tracks()
        tracks[1]["clips"][0]["name"] = "take_4_EF56.aif"

        report = infer_stereo_pair_pans(tracks)

        self.assertNotIn("pan", tracks[0])
        self.assertEqual(report[0]["reason"], "source_channels_not_consecutive")

    def test_stereo_sources_leave_pan_centred(self) -> None:
        tracks = self.pair_tracks()
        for clip in tracks[1]["clips"]:
            clip["source_channel_count"] = 2
            clip["source_channels"] = [1, 2]

        report = infer_stereo_pair_pans(tracks)

        self.assertNotIn("pan", tracks[0])
        self.assertEqual(report[0]["reason"], "sources_not_mono")

    def test_a_third_matching_track_blocks_the_whole_group(self) -> None:
        """Six mono tracks of one 5.1 stem share geometry; guessing L/R would be wrong."""
        tracks = self.pair_tracks()
        tracks.append(
            self.track("A", 3, [("take_5_IJ90.aif", 0.0, 4.0), ("take_7_KL12.aif", 8.0, 2.0)])
        )

        report = infer_stereo_pair_pans(tracks)

        self.assertTrue(all("pan" not in track for track in tracks))
        self.assertEqual(report[0]["reason"], "ambiguous_multichannel")
        self.assertEqual(tracks[0]["pan_source"], "ambiguous_multichannel")

    def test_track_pan_automation_is_never_overridden(self) -> None:
        """Automation leaves no single pan value, which is not the same as no pan."""
        tracks = self.pair_tracks()
        tracks[0]["pan_operation_unapplied"] = True

        report = infer_stereo_pair_pans(tracks)

        self.assertTrue(all("pan" not in track for track in tracks))
        self.assertEqual(report[0]["reason"], "unapplied_track_pan_present")
        self.assertEqual(tracks[0]["pan_source"], "unapplied_track_pan")
        self.assertEqual(tracks[1]["pan_source"], "centered_no_match")

    def test_another_composition_does_not_block_a_pair(self) -> None:
        """--composition all must not change what one composition yields."""
        alone = infer_stereo_pair_pans(self.pair_tracks())

        tracks = self.pair_tracks()
        for track in tracks:
            track["composition_index"] = 0
        tracks.append(
            self.track(
                "B",
                1,
                [("other_1_MN34.aif", 0.0, 4.0), ("other_3_OP56.aif", 8.0, 2.0)],
                composition="Other reel",
                composition_index=1,
            )
        )

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual([track["pan"] for track in tracks[:2]], [-1.0, 1.0])
        self.assertTrue(alone[0]["applied"])
        self.assertTrue(report[0]["applied"])
        self.assertNotIn("pan", tracks[2])

    def test_same_named_compositions_never_pair_across(self) -> None:
        """Two compositions may share a name; their tracks are still separate."""
        tracks = [
            self.track("A1", 1, [("take_1_AB12.aif", 0.0, 4.0)], composition_index=0),
            self.track("A2", 2, [("take_2_CD34.aif", 0.0, 4.0)], composition_index=1),
        ]

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual(report, [])
        self.assertTrue(all("pan" not in track for track in tracks))

    def test_an_unpaired_track_is_left_alone(self) -> None:
        tracks = [self.pair_tracks()[0]]

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual(report, [])
        self.assertNotIn("pan", tracks[0])
        self.assertEqual(tracks[0]["pan_source"], "centered_no_match")

    def test_stereo_pair_uses_one_track_group_without_item_groups(self) -> None:
        tracks = self.pair_tracks()

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual([track["track_group"] for track in tracks], [1, 1])
        self.assertEqual(report[0]["track_group"], 1)
        self.assertEqual(report[0]["item_groups"], [])
        for track in tracks:
            for clip in track["clips"]:
                self.assertNotIn("item_group", clip)

    def test_rejected_pairs_are_not_grouped(self) -> None:
        tracks = self.pair_tracks()
        tracks[1]["clips"][0]["position_seconds"] = 0.5

        infer_stereo_pair_pans(tracks)

        for track in tracks:
            self.assertNotIn("track_group", track)
            for clip in track["clips"]:
                self.assertNotIn("item_group", clip)

    def test_group_numbers_are_unique_across_pairs(self) -> None:
        tracks = self.pair_tracks() + [
            self.track("A", 3, [("other_1_MN11.aif", 0.0, 1.0)]),
            self.track("A", 4, [("other_2_OP22.aif", 0.0, 1.0)]),
        ]

        other = self.pair_tracks()
        for track in other:
            track["composition"] = "Second reel"
        tracks.extend(other)
        report = infer_stereo_pair_pans(tracks)
        self.assertEqual([track["track_group"] for track in tracks], [1, 1, 2, 2, 3, 3])
        self.assertEqual([pair["track_group"] for pair in report], [1, 2, 3])

    def test_stereo_group_is_written_on_tracks_only(self) -> None:
        tracks = self.pair_tracks()
        tracks.append(self.track("Mono", 3, [("other.wav", 9.0, 1.0)]))
        infer_stereo_pair_pans(tracks)
        timeline = {
            "input_aaf": "memory.aaf",
            "composition": "Reel",
            "compositions": ["Reel"],
            "tracks": tracks,
        }

        with tempfile.TemporaryDirectory() as tmp:
            rpp = Path(tmp) / "grouped.rpp"
            write_rpp(timeline, rpp)
            text = rpp.read_text(encoding="utf-8")

        self.assertNotIn("\n      GROUP ", text)
        left, right, mono = text.split("\n  <TRACK ")[1:]
        for side in (left, right):
            flags = next(line for line in side.splitlines() if "GROUP_FLAGS " in line)
            self.assertEqual(flags.split()[0], "GROUP_FLAGS")
            fields = list(map(int, flags.split()[1:]))
            self.assertEqual(len(fields), 25)
            self.assertEqual(
                {i: v for i, v in enumerate(fields, 1) if v},
                {1: 1, 2: 1, 5: 1, 6: 1, 7: 1, 8: 1, 24: 1, 25: 1},
            )
        self.assertNotIn("    GROUP_FLAGS", mono)

    def test_group_banks_never_wrap_around_to_another_stereo_pair(self) -> None:
        tracks = []
        for index in range(129):
            pair = self.pair_tracks()
            for track in pair:
                track["composition_index"] = index
            tracks.extend(pair)
        report = infer_stereo_pair_pans(tracks)
        self.assertEqual(report[-1]["grouping_skipped"], "track_group_limit")
        self.assertEqual([track["pan"] for track in tracks[-2:]], [-1.0, 1.0])
        self.assertTrue(all("track_group" not in track for track in tracks[-2:]))

        with tempfile.TemporaryDirectory() as tmp:
            rpp = Path(tmp) / "banks.rpp"
            write_rpp({"tracks": tracks}, rpp)
            lines = rpp.read_text(encoding="utf-8").splitlines()
        groups = [line.split() for line in lines if line.startswith("    GROUP_FLAGS")]
        self.assertEqual(len(groups), 256)
        for group, key, mask in [
            (32, "GROUP_FLAGS", "2147483648"),
            (33, "GROUP_FLAGS_HIGH", "1"),
            (65, "GROUP_FLAGS2", "1"),
            (97, "GROUP_FLAGS2_HIGH", "1"),
            (128, "GROUP_FLAGS2_HIGH", "2147483648"),
        ]:
            left, right = groups[2 * group - 2:2 * group]
            self.assertEqual(left, right)
            self.assertEqual(left[0], key)
            self.assertEqual(left[1:3] + left[5:9] + left[24:26], [mask] * 8)

    def test_pairs_are_scoped_to_their_composition(self) -> None:
        tracks = self.pair_tracks()
        tracks[1]["composition"] = "Other reel"

        report = infer_stereo_pair_pans(tracks)

        self.assertEqual(report, [])
        self.assertTrue(all("pan" not in track for track in tracks))


class TrackOperationTests(unittest.TestCase):
    def test_constant_track_pan_is_written_to_the_rpp(self) -> None:
        cases = ((0, -1), (0.5, 0), (1, 1))
        for aaf_pan, reaper_pan in cases:
            with self.subTest(aaf_pan=aaf_pan), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                media = root / "take.wav"
                aaf = root / "panned.aaf"
                rpp = root / "panned.rpp"
                write_mono_wav(media)
                create_track_operation_aaf(
                    aaf,
                    media,
                    operation_name="Mono Audio Pan",
                    pan_value=aaf_pan,
                )

                report = convert_aaf_to_rpp(
                    aaf, rpp, root / "panned.report.json"
                )
                text = rpp.read_text(encoding="utf-8")

            self.assertIn(f"    VOLPAN 1 {reaper_pan} -1 -1 1", text)
            self.assertEqual(
                report["track_pans"],
                [{
                    "composition": "Reel",
                    "track": "Audio 1_L",
                    "physical_track_number": None,
                    "aaf_pan": float(aaf_pan),
                    "reaper_pan": reaper_pan,
                    "pan_source": "explicit_pan",
                }],
            )

    def test_track_wrapped_in_an_operation_group_survives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "take.wav"
            aaf = root / "wrapped.aaf"
            rpp = root / "wrapped.rpp"
            report_path = root / "wrapped.report.json"
            write_mono_wav(media)
            create_track_operation_aaf(aaf, media)

            report = convert_aaf_to_rpp(aaf, rpp, report_path)
            text = rpp.read_text(encoding="utf-8")

        self.assertEqual(report["tracks"], 1)
        self.assertEqual(report["items"], 1)
        self.assertIn('NAME "Audio 1_L"', text)
        self.assertIn("POSITION 1", text)

        wrappers = [u for u in report["unsupported"] if u.get("component") == "track_operation"]
        self.assertEqual(len(wrappers), 1)
        self.assertEqual(wrappers[0]["reason"], "effects_ignored")
        self.assertIn("Audio Track Pan", wrappers[0]["operations"])

    def test_unknown_track_operation_is_not_flattened(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "take.wav"
            aaf = root / "timewarp.aaf"
            write_mono_wav(media)
            create_track_operation_aaf(aaf, media, "Audio Timewarp")

            report = convert_aaf_to_rpp(
                aaf, root / "timewarp.rpp", root / "timewarp.report.json"
            )

        self.assertEqual(report["items"], 0)
        wrapper = next(
            entry for entry in report["unsupported"]
            if entry.get("component") == "track_operation"
        )
        self.assertEqual(wrapper["reason"], "unsupported_operation")


class _FakeProperty:
    def __init__(self, value):
        self.value = value


class _FakeSlot:
    def __init__(self, slot_id, physical):
        self.slot_id = slot_id
        self.media_kind = "sound"
        self._properties = {"PhysicalTrackNumber": _FakeProperty(physical)}

    def getvalue(self, key, default=None):
        prop = self._properties.get(key)
        return prop.value if prop is not None else default


class _FakeMob:
    def __init__(self, slots, descriptor=None):
        self.slots = slots
        self.descriptor = descriptor


class _FakeSegment:
    def __init__(self, length):
        self.length = length


class _FakeDescriptor:
    def __init__(self, **values):
        self.values = values

    def getvalue(self, key, default=None):
        return self.values.get(key, default)


class MultipleDescriptor(_FakeDescriptor):
    pass


class PCMDescriptor(_FakeDescriptor):
    pass


class CDCIDescriptor(_FakeDescriptor):
    pass


class CompositionSelectionTests(unittest.TestCase):
    class _Composition:
        def __init__(self, name):
            self.name = name

    def setUp(self) -> None:
        self.compositions = [self._Composition(name) for name in ("Reel A", "Reel B", "Reel C")]

    def test_all_requires_an_explicit_selector(self) -> None:
        for selector in ("all", "ALL"):
            selected = select_compositions(self.compositions, selector)
            self.assertEqual([name for name, _ in selected], ["Reel A", "Reel B", "Reel C"])

        for selector in (AUTO_COMPOSITION, "", None):
            with self.assertRaisesRegex(ValueError, "--composition all explicitly"):
                select_compositions(self.compositions, selector)

    def test_auto_selects_the_only_composition(self) -> None:
        selected = select_compositions([self._Composition("Only")], AUTO_COMPOSITION)
        self.assertEqual([name for name, _ in selected], ["Only"])

    def test_index_and_name_select_one(self) -> None:
        self.assertEqual(select_compositions(self.compositions, "2")[0][0], "Reel B")
        self.assertEqual(select_compositions(self.compositions, "Reel C")[0][0], "Reel C")
        self.assertEqual(select_compositions(self.compositions, "reel c")[0][0], "Reel C")

    def test_unknown_selector_reports_what_is_available(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            select_compositions(self.compositions, "9")
        self.assertIn("1..3", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            select_compositions(self.compositions, "Reel Z")
        self.assertIn("Reel A", str(ctx.exception))


class ChannelIndexTests(unittest.TestCase):
    def test_physical_track_number_wins_over_slot_order(self) -> None:
        slots = [_FakeSlot(slot_id=2, physical=5), _FakeSlot(slot_id=3, physical=6)]
        mob = _FakeMob(slots)
        self.assertEqual(audio_slot_channel_index(mob, slots[0]), 5)
        self.assertEqual(audio_slot_channel_index(mob, slots[1]), 6)

    def test_slot_order_is_the_fallback_when_unset(self) -> None:
        slots = [_FakeSlot(slot_id=2, physical=0), _FakeSlot(slot_id=3, physical=0)]
        mob = _FakeMob(slots)
        self.assertEqual(audio_slot_channel_index(mob, slots[0]), 1)
        self.assertEqual(audio_slot_channel_index(mob, slots[1]), 2)

    def test_audio_metadata_uses_pcm_child_and_slot_duration(self) -> None:
        video = CDCIDescriptor(SampleRate=25, Length=62)
        audio = PCMDescriptor(
            SampleRate=48000,
            AudioSamplingRate=48000,
            Length=62,
            Channels=2,
        )
        descriptor = MultipleDescriptor(
            SampleRate=0,
            Length=0,
            FileDescriptors=[video, audio],
        )
        slot = _FakeSlot(slot_id=2, physical=1)
        slot.edit_rate = 25
        slot.segment = _FakeSegment(62)
        mob = _FakeMob([slot], descriptor)

        metadata = source_media_metadata(mob, slot)

        self.assertEqual(metadata["source_sample_rate"], 48000)
        self.assertEqual(metadata["source_channel_count"], 2)
        self.assertEqual(
            metadata["source_duration_candidates"],
            [
                {"seconds": 62 / 48000, "basis": "descriptor_length/sample_rate"},
                {"seconds": 62 / 25, "basis": "source_slot_length/edit_rate"},
            ],
        )

    def test_conversion_cache_reuses_mob_and_slot_metadata(self) -> None:
        class CountingMob:
            mob_id = "source-mob"

            def __init__(self, slots, descriptor):
                self._slots = slots
                self.descriptor = descriptor
                self.slot_reads = 0

            @property
            def slots(self):
                self.slot_reads += 1
                return self._slots

        slot = _FakeSlot(slot_id=1, physical=1)
        slot.edit_rate = 48000
        slot.segment = _FakeSegment(48000)
        mob = CountingMob([slot], PCMDescriptor(SampleRate=48000, Length=48000))
        cache = AAFMetadataCache()

        self.assertEqual(audio_channel_count(mob, cache), 1)
        self.assertEqual(audio_channel_count(mob, cache), 1)
        first = source_media_metadata(mob, slot, cache)
        second = source_media_metadata(mob, slot, cache)

        self.assertEqual(mob.slot_reads, 1)
        self.assertIs(first, second)
        source_media_metadata(mob, slot, AAFMetadataCache())
        self.assertEqual(mob.slot_reads, 2)


def one_track_timeline(clips):
    return {"tracks": [{"name": "Audio 2", "composition": "Reel A", "clips": clips}]}


def clip(name, path, has_locator=True, channels=(1,), mode=3):
    return {
        "name": name,
        "has_locator": has_locator,
        "source_path": path,
        "source_channels": list(channels),
        "channel_mode": mode,
    }


class MediaResolutionTests(unittest.TestCase):
    def test_windows_aaf_path_parts_are_platform_independent(self) -> None:
        source = media_resolver.aaf_path_parts(r"X:\edit-machine\take.wav")

        self.assertEqual(source.name, "take.wav")
        self.assertEqual(source.stem, "take")
        self.assertEqual(source.suffix, ".wav")

    def test_reuses_compatibility_check_for_identical_clip_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "take.wav"
            write_mono_wav(media)
            item = clip("a", r"X:\edit-machine\take.wav")
            item.update({
                "source_sample_rate": 48000,
                "source_channel_count": 1,
                "source_duration_seconds": 1.0,
            })

            with mock.patch.object(
                media_resolver,
                "evaluate_media_metadata",
                wraps=media_resolver.evaluate_media_metadata,
            ) as evaluate:
                out = resolve_media(
                    one_track_timeline([item, dict(item)]),
                    [root],
                )

        self.assertEqual(out["media"]["online"], 2)
        self.assertEqual(evaluate.call_count, 1)

    def test_duration_alternative_accepts_inconsistent_aaf_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "Kom-1-01T02.WAV"
            write_wav(media, seconds=10)

            item = clip("dialogue", r"X:\voice\Kom-1-01T02.WAV", channels=(1, 2), mode=67)
            item.update({
                "source_sample_rate": 48000,
                "source_channel_count": 2,
                "source_duration_seconds": 250 / 48000,
                "source_duration_candidates": [
                    {
                        "seconds": 250 / 48000,
                        "basis": "descriptor_length/sample_rate",
                    },
                    {
                        "seconds": 10.0,
                        "basis": "source_slot_length/edit_rate",
                    },
                ],
                "source_offset_seconds": 3.0,
                "length_seconds": 2.0,
            })
            out = resolve_media(one_track_timeline([item]), [root])

        self.assertEqual(out["media"]["online"], 1)
        self.assertEqual(out["media"]["relinked"], 1)
        self.assertEqual(len(out["media"]["duration_fallbacks"]), 1)
        self.assertEqual(
            out["media"]["duration_fallbacks"][0]["accepted_basis"],
            "source_slot_length/edit_rate",
        )

    def test_stem_match_reports_format_substitution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "Отбивка.wav"
            write_wav(media, seconds=2.48)

            item = clip("bumper", r"C:\Graphics\Отбивка.mov", channels=(1, 2), mode=67)
            item.update({
                "source_sample_rate": 48000,
                "source_channel_count": 2,
                "source_duration_candidates": [
                    {
                        "seconds": 2.48,
                        "basis": "source_slot_length/edit_rate",
                    }
                ],
                "source_offset_seconds": 0.0,
                "length_seconds": 2.48,
            })
            out = resolve_media(one_track_timeline([item, dict(item)]), [root])

        self.assertEqual(out["media"]["online"], 2)
        self.assertEqual(out["media"]["relinked"], 2)
        self.assertEqual(
            out["media"]["format_substitutions"],
            [{
                "wanted": "Отбивка.mov",
                "used": str(media),
                "from_extension": ".mov",
                "to_extension": ".wav",
                "items": 2,
                "tracks": ["Audio 2"],
                "reason": "audio_stream_replacement",
            }],
        )

    def test_relinks_by_file_name_ignoring_case_and_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            takes = Path(tmp) / "delivered" / "21_05"
            takes.mkdir(parents=True)
            media = takes / "TAKE_A.WAV"
            write_mono_wav(media)

            timeline = one_track_timeline([clip("a", r"X:\edit-machine\take_a.wav")])
            out = resolve_media(timeline, [Path(tmp)])

        found = out["tracks"][0]["clips"][0]
        self.assertEqual(found["source_path"], str(media))
        self.assertEqual(found["original_source_path"], r"X:\edit-machine\take_a.wav")
        self.assertEqual(out["media"]["relinked"], 1)
        self.assertEqual(out["media"]["online"], 1)
        self.assertEqual(out["media"]["offline"], 0)

    def test_ambiguous_file_name_stays_offline_and_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "day_1" / "take.wav"
            second = root / "day_2" / "take.wav"
            first.parent.mkdir()
            second.parent.mkdir()
            write_mono_wav(first)
            write_mono_wav(second)

            original = r"X:\edit-machine\take.wav"
            timeline = one_track_timeline([clip("a", original)])
            out = resolve_media(timeline, [root])

        found = out["tracks"][0]["clips"][0]
        self.assertEqual(found["source_path"], original)
        self.assertEqual(out["media"]["relinked"], 0)
        self.assertEqual(out["media"]["offline"], 1)
        self.assertEqual(out["media"]["ambiguous"], 1)
        self.assertEqual(
            set(out["media"]["ambiguous_matches"][0]["candidates"]),
            {str(first), str(second)},
        )

    def test_metadata_resolves_duplicate_file_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mono = root / "mono" / "take.wav"
            stereo = root / "stereo" / "take.wav"
            mono.parent.mkdir()
            stereo.parent.mkdir()
            write_mono_wav(mono)
            write_wav(stereo)

            item = clip("a", r"X:\edit-machine\take.wav")
            item.update({
                "source_sample_rate": 48000,
                "source_channel_count": 1,
                "source_duration_seconds": 1.0,
            })
            out = resolve_media(one_track_timeline([item]), [root])

        found = out["tracks"][0]["clips"][0]
        self.assertEqual(found["source_path"], str(mono))
        self.assertEqual(out["media"]["relinked"], 1)
        self.assertTrue(
            any(
                mismatch["candidate"] == str(stereo)
                and mismatch["mismatches"][0]["field"] == "channels"
                for mismatch in out["media"]["metadata_mismatches"]
            )
        )

    def test_incompatible_media_stays_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stereo = root / "take.wav"
            write_wav(stereo)

            original = r"X:\edit-machine\take.wav"
            item = clip("a", original)
            item["source_channel_count"] = 1
            out = resolve_media(one_track_timeline([item]), [root])

        self.assertEqual(out["tracks"][0]["clips"][0]["source_path"], original)
        self.assertEqual(out["media"]["offline"], 1)
        self.assertTrue(out["media"]["metadata_mismatches"])

    def test_media_map_resolves_ambiguity_and_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "day_1" / "take.wav"
            second = root / "day_2" / "take.wav"
            first.parent.mkdir()
            second.parent.mkdir()
            write_mono_wav(first)
            write_mono_wav(second)
            map_path = root / "session.media.json"
            map_path.write_text(
                json.dumps({"take.wav": "day_2/take.wav"}), encoding="utf-8"
            )

            mapping = load_media_map(map_path)
            out = resolve_media(
                one_track_timeline([clip("a", r"X:\edit-machine\take.wav")]),
                [root],
                media_map=mapping,
            )

        self.assertEqual(out["tracks"][0]["clips"][0]["source_path"], str(second))
        self.assertEqual(out["media"]["explicitly_mapped"], 1)
        self.assertEqual(out["media"]["ambiguous"], 0)

    def test_media_map_rejects_metadata_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stereo = root / "take.wav"
            write_wav(stereo)
            item = clip("a", r"X:\edit-machine\take.wav")
            item["source_channel_count"] = 1

            with self.assertRaisesRegex(ValueError, "does not match AAF metadata"):
                resolve_media(
                    one_track_timeline([item]),
                    [],
                    media_map={"take.wav": str(stereo)},
                )

    def test_keeps_clips_without_a_locator_as_offline_items(self) -> None:
        timeline = one_track_timeline([
            clip("real", r"X:\gone\take.wav"),
            clip("phantom", r"X:\gone\SourceClip.wav", has_locator=False, channels=()),
        ])
        out = resolve_media(timeline, [])

        names = [c["name"] for c in out["tracks"][0]["clips"]]
        self.assertEqual(names, ["real", "phantom"])
        self.assertEqual(out["media"]["dropped_without_source"], 0)
        self.assertEqual(out["media"]["offline"], 2)
        self.assertEqual(
            [entry["reason"] for entry in out["missing_media"]],
            ["missing_file", "no_locator"],
        )

    def test_clip_without_a_locator_is_not_auto_relinked_by_placeholder_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            accidental_match = root / "SourceClip.wav"
            write_mono_wav(accidental_match)

            placeholder = r"X:\gone\SourceClip.wav"
            timeline = one_track_timeline([
                clip("phantom", placeholder, has_locator=False, channels=()),
            ])
            out = resolve_media(timeline, [root])

        found = out["tracks"][0]["clips"][0]
        self.assertEqual(found["source_path"], placeholder)
        self.assertEqual(out["media"]["relinked"], 0)
        self.assertEqual(out["media"]["offline"], 1)
        self.assertEqual(out["missing_media"][0]["reason"], "no_locator")

    def test_a_track_with_only_offline_items_survives(self) -> None:
        timeline = one_track_timeline([
            clip("phantom", r"X:\gone\SourceClip.wav", has_locator=False, channels=()),
        ])
        out = resolve_media(timeline, [])
        self.assertEqual(len(out["tracks"]), 1)
        self.assertEqual(out["tracks"][0]["clips"][0]["name"], "phantom")

    def test_channel_override_rewrites_the_take_channel(self) -> None:
        timeline = one_track_timeline([clip("vo", r"X:\gone\Kom-1.WAV", channels=(1,), mode=3)])
        out = resolve_media(timeline, [], {"kom-1.wav": {"Audio 2": 4}})

        found = out["tracks"][0]["clips"][0]
        self.assertEqual(found["source_channels"], [4])
        self.assertEqual(found["channel_mode"], reaper_channel_mode([4]))
        self.assertEqual(out["media"]["channel_overrides"], 1)

    def test_channel_override_only_touches_the_named_track(self) -> None:
        timeline = one_track_timeline([clip("vo", r"X:\gone\Kom-1.WAV")])
        out = resolve_media(timeline, [], {"kom-1.wav": {"Audio 7": 4}})

        self.assertEqual(out["tracks"][0]["clips"][0]["source_channels"], [1])
        self.assertEqual(out["media"]["channel_overrides"], 0)

    def test_load_channel_map_normalises_keys_and_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.json"
            path.write_text(
                json.dumps({"Kom-1-01T02.WAV": {"Audio 2": "4"}}), encoding="utf-8"
            )
            mapping = load_channel_map(path)
        self.assertEqual(mapping, {"kom-1-01t02.wav": {"Audio 2": 4}})
        self.assertEqual(load_channel_map(None), {})

    def test_load_channel_map_rejects_invalid_channels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.json"
            for value in (0, 65, 1.5, True, "left"):
                path.write_text(
                    json.dumps({"take.wav": {"Audio 2": value}}), encoding="utf-8"
                )
                with self.subTest(value=value), self.assertRaises(ValueError):
                    load_channel_map(path)

    def test_channel_override_must_exist_in_the_source(self) -> None:
        item = clip("vo", r"X:\gone\Kom-1.WAV", channels=(1,), mode=3)
        item["source_channel_count"] = 2
        timeline = one_track_timeline([item])
        with self.assertRaisesRegex(ValueError, "has 2 channel"):
            resolve_media(timeline, [], {"kom-1.wav": {"Audio 2": 4}})


class MultiCompositionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.media = root / "mono.wav"
        self.aaf = root / "reels.aaf"
        self.rpp = root / "reels.rpp"
        self.report_path = root / "reels.report.json"
        write_mono_wav(self.media)
        create_multi_composition_aaf(self.aaf, self.media)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lists_every_top_level_composition(self) -> None:
        self.assertEqual(list_compositions(self.aaf), ["Reel A", "Reel B"])

    def test_all_compositions_are_converted_into_folders(self) -> None:
        report = convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path, "all")
        text = self.rpp.read_text(encoding="utf-8")

        self.assertEqual(report["compositions"], ["Reel A", "Reel B"])
        self.assertEqual(report["tracks"], 2)
        self.assertEqual(report["rpp_tracks"], 4)
        self.assertEqual(report["items"], 3)
        self.assertIn('NAME "Reel A"', text)
        self.assertIn('NAME "Reel B"', text)
        self.assertIn("ISBUS 1 1", text)
        self.assertIn("ISBUS 2 -1", text)

    def test_multiple_compositions_require_an_explicit_choice(self) -> None:
        with self.assertRaisesRegex(ValueError, "--composition all explicitly"):
            convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path)

    def test_same_named_compositions_keep_separate_folders(self) -> None:
        with aaf2.open(str(self.aaf), "rw") as f:
            for composition in f.content.toplevel():
                composition.name = "Reel"

        report = convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path, "all")
        text = self.rpp.read_text(encoding="utf-8")
        self.assertEqual(text.count("    ISBUS 1 1\n"), 2)
        self.assertEqual(text.count("    ISBUS 2 -1\n"), 2)
        self.assertEqual(text.count("  <TRACK "), report["rpp_tracks"])

    def test_empty_composition_does_not_inflate_reported_track_count(self) -> None:
        with aaf2.open(str(self.aaf), "rw") as f:
            _, second = f.content.toplevel()
            second.slots.clear()

        report = convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path, "all")
        text = self.rpp.read_text(encoding="utf-8")
        self.assertEqual(report["rpp_tracks"], 1)
        self.assertEqual(text.count("  <TRACK "), report["rpp_tracks"])

    def test_selecting_one_composition_leaves_the_other_out(self) -> None:
        report = convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path, "Reel B")
        text = self.rpp.read_text(encoding="utf-8")

        self.assertEqual(report["compositions"], ["Reel B"])
        self.assertEqual(report["tracks"], 1)
        self.assertIn('NAME "FX 1"', text)
        self.assertNotIn('NAME "DX 1"', text)
        # A single composition needs no folder wrapper.
        self.assertNotIn("ISBUS 1 1", text)
        skipped = [w for w in report["warnings"] if w["type"] == "compositions_skipped"]
        self.assertEqual(skipped[0]["skipped"], ["Reel A"])

    def test_transition_becomes_a_crossfade(self) -> None:
        report = convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path, "Reel A")
        text = self.rpp.read_text(encoding="utf-8")

        self.assertEqual(report["transitions"], 1)
        self.assertEqual(report["transitions_as_fades"], 1)
        # 12000 units at 48 kHz = 0.25 s, on the outgoing and incoming clip.
        self.assertIn("FADEOUT 1 0.25 0 1 0 0 0", text)
        self.assertIn("FADEIN 1 0.25 0 1 0 0 0", text)
        detail = report["transition_details"][0]
        self.assertEqual(detail["operation"], "Audio Dissolve")
        self.assertEqual(detail["cutpoint_units"], 6000)
        self.assertEqual(detail["cutpoint_seconds"], 0.125)
        self.assertEqual(
            detail["approximation"]["applied_as"], "symmetric_reaper_item_fades"
        )

    def test_unknown_transition_is_reported_without_fades(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "mono.wav"
            aaf = root / "unknown-transition.aaf"
            rpp = root / "unknown-transition.rpp"
            write_mono_wav(media)
            create_multi_composition_aaf(aaf, media, "Video Wipe")

            report = convert_aaf_to_rpp(
                aaf, rpp, root / "unknown-transition.report.json", "Reel A"
            )
            text = rpp.read_text(encoding="utf-8")

        self.assertEqual(report["transitions"], 1)
        self.assertEqual(report["transitions_as_fades"], 0)
        self.assertNotIn("FADEOUT 1 0.25", text)
        self.assertTrue(
            any(
                entry.get("reason") == "unsupported_transition"
                for entry in report["unsupported"]
            )
        )

    def test_mono_combiner_with_a_phantom_slot_stays_mono(self) -> None:
        report = convert_aaf_to_rpp(self.aaf, self.rpp, self.report_path, "Reel A")
        text = self.rpp.read_text(encoding="utf-8")

        # Both clips survive, pointing at the real file on channel 1.
        self.assertEqual(report["items"], 2)
        self.assertEqual(report["missing_media"], [])
        self.assertEqual(text.count("CHANMODE 3"), 2)
        self.assertNotIn("CHANMODE 0", text)
        self.assertTrue(
            any(w["type"] == "source_slot_not_found" for w in report["warnings"])
        )


class AafToRppTests(unittest.TestCase):
    def test_default_paths_preserve_dots_and_skip_existing_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            aaf = root / "Сцена.v2.aaf"
            (root / "Сцена.v2_from_aaf.report.json").touch()
            (root / "Сцена.v2_from_aaf_001.rpp").touch()
            rpp, report = default_output_paths(aaf)
            self.assertEqual(rpp.name, "Сцена.v2_from_aaf_002.rpp")
            self.assertEqual(report.name, "Сцена.v2_from_aaf_002.report.json")

    def test_timecode_and_recording_identity_survive_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "source.wav"
            aaf = root / "timecode.aaf"
            rpp = root / "timecode.rpp"
            write_wav(media, seconds=10)
            create_linked_audio_aaf(aaf, media)
            with aaf2.open(str(aaf), "rw") as f:
                comp, = list(f.content.toplevel())
                slot = comp.create_empty_sequence_slot(edit_rate=24, media_kind="Timecode")
                tc = f.create.Timecode(fps=24, length=48)
                tc.start = 86400
                slot.segment.components.append(tc)

            report = convert_aaf_to_rpp(aaf, rpp, root / "timecode.report.json")
            text = rpp.read_text(encoding="utf-8")

        self.assertIn("  SMPTESYNC 0 24 ", text)
        self.assertIn("  PROJOFFS 3600 0 0\n", text)
        self.assertIn("      POSITION 1\n", text)
        self.assertEqual(report["timecodes"][0]["start_frame"], 86400)
        self.assertEqual(report["timecodes"][0]["length_units"], 48)
        self.assertEqual(report["project_timecode"]["offset_seconds"], 3600)
        self.assertEqual({source["mob_name"] for source in report["source_recordings"]}, {"Dialogue Clip"})

    def test_only_explicit_aaf_clip_colors_override_reaper_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "take.wav"
            aaf = root / "colors.aaf"
            rpp = root / "colors.rpp"
            write_mono_wav(media, seconds=10)
            with aaf2.open(str(aaf), "w") as f:
                master, slot = add_mono_source(f, "Take", media)
                comp = f.create.CompositionMob("Colors")
                comp.usage = "Usage_TopLevel"
                f.content.mobs.append(comp)
                sequence = comp.create_sound_slot(edit_rate=48000).segment
                for rgb in [(65535, 32768, 0), (), (0, 0, 0), (0, 65535), (0, -1, 0), (0, 0, 65535)]:
                    clip = f.create.SourceClip(media_kind="sound")
                    clip.mob = master
                    clip.slot = slot
                    clip.start = 0
                    clip.length = 48000
                    set_clip_color(f, clip, rgb)
                    sequence.components.append(clip)

            convert_aaf_to_rpp(aaf, rpp, root / "colors.report.json")
            items = rpp.read_text(encoding="utf-8").split("    <ITEM\n")[1:]

        colors = [
            [int(line.split()[1]) for line in item.splitlines() if line.startswith("      COLOR ")]
            for item in items
        ]
        self.assertEqual(colors, [[0x10080FF], [], [0x1000000], [], [], [0x1FF0000]])

    def test_combined_channels_use_only_an_unambiguous_clip_color(self) -> None:
        red, blue = (65535, 0, 0), (0, 0, 65535)
        for channels, expected in [((red, red), [0x10000FF]), (((), blue), [0x1FF0000]), ((red, blue), [])]:
            with self.subTest(channels=channels), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                media = root / "stereo.wav"
                aaf = root / "stereo.aaf"
                rpp = root / "stereo.rpp"
                write_wav(media)
                create_linked_audio_aaf(aaf, media, channel_colors=channels)
                convert_aaf_to_rpp(aaf, rpp, root / "stereo.report.json")
                lines = rpp.read_text(encoding="utf-8").splitlines()
                self.assertIn("      CHANMODE 67", lines)
                colors = [int(line.split()[1]) for line in lines if line.startswith("      COLOR ")]
                self.assertEqual(colors, expected)

    def test_linear_mono_gain_is_written_as_a_take_volume_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "source.wav"
            aaf = root / "gain.aaf"
            rpp = root / "gain.rpp"
            write_mono_wav(media, seconds=10)
            with aaf2.open(str(aaf), "w") as f:
                master_mob, master_slot = add_mono_source(f, "Take", media)
                gain = f.create.OperationDef("9d2ea894-0968-11d3-8a38-0050040ef7d2", "")
                gain.media_kind = "LegacySound"
                gain.number_inputs = 1
                f.dictionary.register_def(gain)
                amplitude = f.create.ParameterDef(
                    "e4962321-2267-11d3-8a4c-0050040ef7d2", "", typedef="Rational",
                )
                f.dictionary.register_def(amplitude)
                gain.parameters.append(amplitude)
                linear = f.create.InterpolationDef("5b6c85a4-0ede-11d3-80a9-006008143e6f", "")
                f.dictionary.register_def(linear)
                curve = f.create.VaryingValue(amplitude, linear)
                curve.add_keyframe(0, 1)
                curve.add_keyframe(AAFRational("1/4"), AAFRational("1/8"))
                curve.add_keyframe(1, 1)
                comp = f.create.CompositionMob("Edit")
                comp.usage = "Usage_TopLevel"
                f.content.mobs.append(comp)
                slot = comp.create_empty_sequence_slot(edit_rate=48000, media_kind="LegacySound")
                source = f.create.SourceClip(media_kind="LegacySound")
                source.mob, source.slot = master_mob, master_slot
                source.start = 48000
                source.length = 96000
                effect = f.create.OperationGroup(gain, length=96000, media_kind="LegacySound")
                effect.segments.append(source)
                effect.parameters.append(curve)
                slot.segment.components.append(effect)

            report = convert_aaf_to_rpp(aaf, rpp, root / "gain.report.json")
            text = rpp.read_text(encoding="utf-8")

        self.assertEqual(report["items"], 1)
        self.assertEqual(report["unsupported"], [])
        self.assertIn("      <VOLENV\n", text)
        self.assertIn("        PT 0 1 0\n", text)
        self.assertIn("        PT 0.5 0.125 0\n", text)
        self.assertIn("        PT 2 1 0\n", text)

    def test_legacy_audio_and_unnamed_standard_gain_keep_the_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "source.wav"
            aaf = root / "legacy.aaf"
            rpp = root / "legacy.rpp"
            write_wav(media, seconds=10)
            create_linked_audio_aaf(
                aaf, media, "", gain_auid="9d2ea894-0968-11d3-8a38-0050040ef7d2",
                timeline_kind="LegacySound",
            )

            report = convert_aaf_to_rpp(aaf, rpp, root / "legacy.report.json")
            text = rpp.read_text(encoding="utf-8")

        self.assertEqual((report["tracks"], report["items"], report["media"]["online"]), (1, 1, 1))
        self.assertIn("POSITION 1", text)
        self.assertIn("SOFFS 0.5", text)
        self.assertEqual(report["unsupported"][0]["reason"], "effects_ignored")
        self.assertIn("Mono Audio Gain", report["unsupported"][0]["operations"])

    def test_cli_reports_empty_conversion_without_overwriting_rpp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "source.wav"
            aaf = root / "timewarp.aaf"
            rpp = root / "existing.rpp"
            report_path = root / "timewarp.report.json"
            status = root / "timewarp.status"
            write_wav(media)
            create_linked_audio_aaf(aaf, media, "Audio Timewarp")
            rpp.write_text("existing project", encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                result = cli_main([
                    "--input", str(aaf), "--output", str(rpp), "--report", str(report_path),
                    "--status", str(status),
                ])

            self.assertEqual(result, 1)
            self.assertIn("state=error\n", status.read_text(encoding="utf-8"))
            self.assertEqual(rpp.read_text(encoding="utf-8"), "existing project")
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["items"], 0)
            self.assertEqual(report["unsupported"][0]["unsupported_operations"], ["Audio Timewarp"])

    @mock.patch.object(sys, "argv", ["aaf_to_rpp.py", "--input", "unexpected.aaf"])
    def test_cli_empty_argv_does_not_fall_back_to_process_arguments(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            cli_main([])

        self.assertEqual(raised.exception.code, 2)

    def test_transition_parameter_read_error_is_reported(self) -> None:
        class BrokenParameter:
            name = "Broken value"
            interpolationdef = None
            pointlist = None

            @property
            def value(self):
                raise RuntimeError("parameter payload is unreadable")

        self.assertEqual(
            transition_parameter_report(BrokenParameter())["value_error"],
            "parameter payload is unreadable",
        )

    def test_transition_cache_keeps_values_per_parameter(self) -> None:
        class Definition:
            auid = "level-definition"

        class Parameter:
            parameterdef = Definition()
            interpolationdef = None
            pointlist = None
            name_reads = 0

            def __init__(self, value):
                self.value = value

            @property
            def name(self):
                Parameter.name_reads += 1
                return "Level"

        cache = AAFMetadataCache()
        first = transition_parameter_report(Parameter(0), cache)
        second = transition_parameter_report(Parameter(1), cache)

        self.assertEqual(Parameter.name_reads, 1)
        self.assertEqual(first["value"], 0)
        self.assertEqual(second["value"], 1)

    def test_rpp_writer_uses_empty_item_for_unresolved_source(self) -> None:
        timeline = {
            "tracks": [{
                "name": "Audio 1",
                "clips": [{
                    "name": "AAF source missing | slots 1+2 | start 3085 @ 25",
                    "source_path": "",
                    "source_less": True,
                    "position_seconds": 1.96,
                    "length_seconds": 2.04,
                    "source_offset_seconds": 123.4,
                    "source_channels": [1, 2],
                    "channel_mode": 67,
                }],
            }]
        }
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "source-less.rpp"
            write_rpp(timeline, out)
            text = out.read_text(encoding="utf-8")

        self.assertIn('NAME "AAF source missing | slots 1+2 | start 3085 @ 25"', text)
        self.assertIn("POSITION 1.96", text)
        self.assertIn("LENGTH 2.04", text)
        self.assertIn("SOFFS 123.4", text)
        self.assertIn("CHANMODE 67", text)
        self.assertNotIn("<SOURCE", text)
        self.assertNotIn("FILE ", text)
        self.assertNotIn("_AAF_OFFLINE_MEDIA", text)

    def test_conversion_searches_beside_the_aaf_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            edit_media = root / "edit-machine" / "dialogue.wav"
            delivered_media = root / "AAF Media" / "dialogue.wav"
            aaf = root / "session.aaf"
            edit_media.parent.mkdir()
            delivered_media.parent.mkdir()
            write_wav(edit_media, seconds=10)
            create_linked_audio_aaf(aaf, edit_media)
            edit_media.replace(delivered_media)

            report = convert_aaf_to_rpp(
                aaf, root / "session.rpp", root / "session.report.json"
            )

        self.assertEqual(report["media"]["search_roots"], [str(root)])
        self.assertEqual(report["media"]["relinked"], 1)
        self.assertEqual(report["media"]["online"], 1)
        self.assertEqual(report["media"]["offline"], 0)

    def test_conversion_rejects_a_missing_explicit_media_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "dialogue.wav"
            aaf = root / "session.aaf"
            write_wav(media)
            create_linked_audio_aaf(aaf, media)

            with self.assertRaisesRegex(ValueError, "Media root does not exist"):
                convert_aaf_to_rpp(
                    aaf,
                    root / "session.rpp",
                    root / "session.report.json",
                    media_roots=[root / "missing"],
                )

    def test_source_offset_uses_the_containing_track_rate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "handle.wav"
            aaf = root / "mixed-rate.aaf"
            rpp = root / "mixed-rate.rpp"
            write_mono_wav(media, seconds=7)
            create_mixed_rate_handle_aaf(aaf, media)

            convert_aaf_to_rpp(aaf, rpp, root / "mixed-rate.report.json")
            text = rpp.read_text(encoding="utf-8")

        self.assertIn("SOFFS 3", text)
        self.assertNotIn("SOFFS 0.0015625", text)

    def test_unknown_clip_operation_is_not_flattened(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "dialogue.wav"
            aaf = root / "timewarp.aaf"
            write_wav(media)
            create_linked_audio_aaf(aaf, media, "Audio Timewarp")

            report = convert_aaf_to_rpp(
                aaf, root / "timewarp.rpp", root / "timewarp.report.json"
            )

        self.assertEqual(report["items"], 0)
        operation = next(
            entry for entry in report["unsupported"]
            if entry.get("component") == "OperationGroup"
        )
        self.assertEqual(operation["reason"], "unsupported_operation")
        self.assertEqual(operation["unsupported_operations"], ["Audio Timewarp"])

    def test_time_conversion_helpers(self) -> None:
        self.assertEqual(rate_to_float(25), 25.0)
        self.assertAlmostEqual(rate_to_float("30000/1001"), 29.97002997)
        self.assertAlmostEqual(units_to_seconds(48000, 48000), 1.0)
        self.assertAlmostEqual(units_to_seconds(30000, "30000/1001"), 1001.0)
        self.assertEqual(units_to_seconds(10, 0), 0.0)
        self.assertEqual(reaper_channel_mode([1]), 3)
        self.assertEqual(reaper_channel_mode([6]), 8)
        self.assertEqual(reaper_channel_mode([1, 2]), 67)
        self.assertEqual(reaper_channel_mode([2, 3]), 68)
        self.assertEqual(reaper_channel_mode([1, 3]), 0)
        self.assertEqual(
            file_url_to_path("file:///D%3a/%d0%a0%d0%be%d1%81%d0%bc%d0%be%d0%bb%d0%be%d0%b4%d0%b5%d0%b6%d1%8c/audio.wav"),
            r"D:\Росмолодежь\audio.wav",
        )

    def test_rpp_writer_keeps_missing_media_path_and_unicode(self) -> None:
        timeline = {
            "tracks": [
                {
                    "name": "DX Юникод",
                    "clips": [
                        {
                            "name": "clip with spaces.wav",
                            "source_path": r"D:\missing media\clip with spaces.wav",
                            "position_seconds": 1.25,
                            "length_seconds": 2.5,
                            "source_offset_seconds": 0.75,
                            "channel_mode": 5,
                        }
                    ],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "test.rpp"
            write_rpp(timeline, out)
            text = out.read_text(encoding="utf-8")
        self.assertIn('NAME "DX Юникод"', text)
        self.assertIn('POSITION 1.25', text)
        self.assertIn('LENGTH 2.5', text)
        self.assertIn('SOFFS 0.75', text)
        self.assertIn("CHANMODE 5", text)
        self.assertIn(r'FILE "D:\missing media\clip with spaces.wav"', text)
        self.assertNotIn("PROJECT_SRATE", text)

    def test_convert_synthetic_linked_audio_aaf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "dialogue.wav"
            aaf = root / "session.aaf"
            rpp = root / "session.rpp"
            report_path = root / "session.report.json"
            write_wav(media)
            create_linked_audio_aaf(aaf, media)

            report = convert_aaf_to_rpp(aaf, rpp, report_path)
            rpp_text = rpp.read_text(encoding="utf-8")
            saved_report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(report["tracks"], 1)
        self.assertEqual(report["items"], 1)
        self.assertEqual(len(report["unsupported"]), 1)
        self.assertEqual(report["unsupported"][0]["reason"], "effects_ignored")
        self.assertEqual(report["unsupported"][0]["source_inputs"], 2)
        self.assertEqual(
            report["unsupported"][0]["operations"],
            ["Mono Audio Gain", "Audio Channel Combiner"],
        )
        self.assertEqual(saved_report["missing_media"], [])
        self.assertIn('NAME "DX 1"', rpp_text)
        self.assertIn("POSITION 1", rpp_text)
        self.assertIn("LENGTH 1", rpp_text)
        self.assertIn("SOFFS 0.5", rpp_text)
        self.assertIn("CHANMODE 67", rpp_text)
        self.assertNotIn("      COLOR ", rpp_text)
        self.assertIn(str(media), rpp_text)

    def test_nested_source_sequence_uses_component_local_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "nested.wav"
            aaf = root / "nested.aaf"
            rpp = root / "nested.rpp"
            report_path = root / "nested.report.json"
            write_mono_wav(media)
            create_nested_source_sequence_aaf(aaf, media)

            convert_aaf_to_rpp(aaf, rpp, report_path)
            rpp_text = rpp.read_text(encoding="utf-8")

        self.assertIn("SOFFS 2", rpp_text)
        self.assertNotIn("SOFFS 4", rpp_text)


if __name__ == "__main__":
    unittest.main()
