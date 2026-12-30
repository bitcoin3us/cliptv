# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ZapTV.org
#
# This file is part of ClipTV. ClipTV is free software: you can redistribute
# it and/or modify it under the terms of the GNU General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT
# ANY WARRANTY; see the GNU General Public License (LICENSE) for details.

"""Playback behaviour that has no screen of its own.

Covers the parsing helpers (video filenames, JPEG frame headers, button
keys), clip listing (hidden files, the scan cache), screen removal, the
video player (MJPEG framing and frame skipping, the frame size read from
the stream, both decode paths (the LVGL one down to the pixels drawn),
damaged clips, a random loop that mixes
MJPEG and raw clips) and the soundboard's sequences (leaving the app,
backing out of a video, a clip that ends while Settings is open).

No sound is played: clip playback is replaced by a recorder. The native
decoder only exists on ESP32, so its path runs here against a stand-in
that records what it was asked to decode.

This is a graphical test for the MicroPythonOS desktop build. From a
MicroPythonOS checkout, with the app linked in:

    ln -s /path/to/org.zaptv.cliptv internal_filesystem/apps/
    ./scripts/test_runner.py /path/to/tests/test_cliptv_playback.py
"""
import os
import sys
import unittest
from binascii import unhexlify

import lvgl as lv
from mpos import Intent, SharedPreferences
from mpos.activity_navigator import ActivityNavigator
from mpos.ui.testing import wait_for_render
from mpos.ui.view import back_screen, screen_stack

FULLNAME = "org.zaptv.cliptv"
APP = "apps/" + FULLNAME
if APP not in sys.path:
    sys.path.insert(0, APP)
import cliptv
import cliptv_common
import cliptv_settings
import video_player

TEST_PREFS = "org.zaptv.cliptv.test"
BASE = "data/cliptv_test"          # scratch files, removed after every test
CLIPS = BASE + "/clips"
# Frames to let a screen settle (MicroPythonOS slides each new one in).
SETTLE = 40

# Three real baseline JPEGs (solid colour, Pillow quality 40): two 16x16 and
# one 24x16. Each holds exactly one start and one end marker.
JPEG_RED = unhexlify(
    "ffd8ffe000104a46494600010100000100010000ffdb004300140e0f120f0d141210"
    "12171514181e32211e1c1c1e3d2c2e243249404c4b47404645505a736250556d5645"
    "466488656d777b8182814e608d978c7d96737e817cffdb0043011517171e1a1e3b21"
    "213b7c5346537c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c"
    "7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7cffc000110800100010030122"
    "00021101031101ffc4001f0000010501010101010100000000000000000102030405"
    "060708090a0bffc400b5100002010303020403050504040000017d01020300041105"
    "122131410613516107227114328191a1082342b1c11552d1f02433627282090a1617"
    "18191a25262728292a3435363738393a434445464748494a535455565758595a6364"
    "65666768696a737475767778797a838485868788898a92939495969798999aa2a3a4"
    "a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1"
    "e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffc4001f0100030101010101010101"
    "010000000000000102030405060708090a0bffc400b5110002010204040304070504"
    "0400010277000102031104052131061241510761711322328108144291a1b1c10923"
    "3352f0156272d10a162434e125f11718191a262728292a35363738393a4344454647"
    "48494a535455565758595a636465666768696a737475767778797a82838485868788"
    "898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6"
    "c7c8c9cad2d3d4d5d6d7d8d9dae2e3e4e5e6e7e8e9eaf2f3f4f5f6f7f8f9faffda00"
    "0c03010002110311003f00a345145721f447ffd9"
)
JPEG_BLUE = unhexlify(
    "ffd8ffe000104a46494600010100000100010000ffdb004300140e0f120f0d141210"
    "12171514181e32211e1c1c1e3d2c2e243249404c4b47404645505a736250556d5645"
    "466488656d777b8182814e608d978c7d96737e817cffdb0043011517171e1a1e3b21"
    "213b7c5346537c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c"
    "7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7cffc000110800100010030122"
    "00021101031101ffc4001f0000010501010101010100000000000000000102030405"
    "060708090a0bffc400b5100002010303020403050504040000017d01020300041105"
    "122131410613516107227114328191a1082342b1c11552d1f02433627282090a1617"
    "18191a25262728292a3435363738393a434445464748494a535455565758595a6364"
    "65666768696a737475767778797a838485868788898a92939495969798999aa2a3a4"
    "a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1"
    "e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffc4001f0100030101010101010101"
    "010000000000000102030405060708090a0bffc400b5110002010204040304070504"
    "0400010277000102031104052131061241510761711322328108144291a1b1c10923"
    "3352f0156272d10a162434e125f11718191a262728292a35363738393a4344454647"
    "48494a535455565758595a636465666768696a737475767778797a82838485868788"
    "898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6"
    "c7c8c9cad2d3d4d5d6d7d8d9dae2e3e4e5e6e7e8e9eaf2f3f4f5f6f7f8f9faffda00"
    "0c03010002110311003f00c9a28a2be80e63ffd9"
)
JPEG_WIDE = unhexlify(
    "ffd8ffe000104a46494600010100000100010000ffdb004300140e0f120f0d141210"
    "12171514181e32211e1c1c1e3d2c2e243249404c4b47404645505a736250556d5645"
    "466488656d777b8182814e608d978c7d96737e817cffdb0043011517171e1a1e3b21"
    "213b7c5346537c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c"
    "7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7c7cffc000110800100018030122"
    "00021101031101ffc4001f0000010501010101010100000000000000000102030405"
    "060708090a0bffc400b5100002010303020403050504040000017d01020300041105"
    "122131410613516107227114328191a1082342b1c11552d1f02433627282090a1617"
    "18191a25262728292a3435363738393a434445464748494a535455565758595a6364"
    "65666768696a737475767778797a838485868788898a92939495969798999aa2a3a4"
    "a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1"
    "e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffc4001f0100030101010101010101"
    "010000000000000102030405060708090a0bffc400b5110002010204040304070504"
    "0400010277000102031104052131061241510761711322328108144291a1b1c10923"
    "3352f0156272d10a162434e125f11718191a262728292a35363738393a4344454647"
    "48494a535455565758595a636465666768696a737475767778797a82838485868788"
    "898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6"
    "c7c8c9cad2d3d4d5d6d7d8d9dae2e3e4e5e6e7e8e9eaf2f3f4f5f6f7f8f9faffda00"
    "0c03010002110311003f007514515e79e1851451401fffd9"
)

def _top():
    return screen_stack[-1][0]


def _rm(path):
    try:
        entries = os.listdir(path)
    except OSError:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    for entry in entries:
        _rm(path + "/" + entry)
    try:
        os.rmdir(path)
    except OSError:
        pass


def _mkdirs(path):
    built = ""
    for part in path.split("/"):
        built = built + "/" + part if built else part
        try:
            os.mkdir(built)
        except OSError:
            pass


def _write(path, data):
    _mkdirs(path.rsplit("/", 1)[0])
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def _centre_colour(widget):
    """"red", "blue" or the raw RGB565 parts of the pixel drawn at the
    widget's centre."""
    widget.update_layout()
    w, h = widget.get_width(), widget.get_height()
    size = w * h * 2
    buf = bytearray(size)
    dsc = lv.image_dsc_t()
    lv.snapshot_take_to_buf(widget, lv.COLOR_FORMAT.RGB565, dsc, buf, size)
    i = ((h // 2) * w + w // 2) * 2
    px = buf[i] | (buf[i + 1] << 8)
    r, g, b = (px >> 11) & 31, (px >> 5) & 63, px & 31
    if r > 20 and b < 12:
        return "red"
    if b > 20 and r < 12:
        return "blue"
    return (r, g, b)


class _FakePlayer:
    def __init__(self, path, on_complete):
        self.path = path
        self.on_complete = on_complete
        self.repeat = None
        self.stopped = False

    def set_repeat(self, count):
        self.repeat = count

    def stop(self):
        self.stopped = True


class _AudioSpy:
    """Stands in for AudioManager inside cliptv.py."""

    def __init__(self):
        self.stops = 0

    def stop(self):
        self.stops += 1

    def set_volume(self, volume):
        pass


class _FakeJpegdec:
    """Stands in for the ESP32-only jpegdec module."""

    def __init__(self):
        self.frames = []
        self.out_sizes = []
        self.fail = False

    def decode(self, jpeg, out):
        if self.fail:
            raise ValueError("bad JPEG data")
        self.frames.append(bytes(jpeg))
        self.out_sizes.append(len(out))
        return (0, 0)


class _BrokenFile:
    def readinto(self, buf):
        raise OSError(5)

    def seek(self, pos):
        raise OSError(5)

    def close(self):
        pass


class _Case(unittest.TestCase):

    def setUp(self):
        self._patched = []
        self.plays = []
        _rm(BASE)
        _rm("prefs/" + TEST_PREFS)
        # Never the user's own ClipTV settings, never real sound.
        self._patch(cliptv_common, "get_prefs", lambda: SharedPreferences(TEST_PREFS))
        self._patch(cliptv_common, "apply_volume", lambda prefs: None)
        self._patch(cliptv_common, "play_audio_clip", self._fake_play)
        self._patch(cliptv_common, "CLIPS_DIR", CLIPS)
        cliptv_common._clip_cache.clear()

    def tearDown(self):
        ours = (cliptv.ClipTV, video_player.VideoPlayerActivity,
                cliptv_settings.CliptvSettings)
        for _ in range(8):
            if not isinstance(_top(), ours):
                break
            back_screen()
            wait_for_render(10)
        while self._patched:
            module, name, original = self._patched.pop()
            setattr(module, name, original)
        cliptv_common._clip_cache.clear()
        _rm(BASE)
        _rm("prefs/" + TEST_PREFS)

    def _patch(self, module, name, value):
        self._patched.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def _fake_play(self, path, output, on_complete=None):
        player = _FakePlayer(path, on_complete)
        self.plays.append(player)
        return player

    def _prefs(self, buttons, per_screen="6", screens="1"):
        prefs = SharedPreferences(TEST_PREFS)
        editor = prefs.edit()
        editor.put_dict("buttons", buttons)
        editor.put_string("buttons_per_screen", per_screen)
        editor.put_string("screen_count", screens)
        editor.commit()
        return SharedPreferences(TEST_PREFS)

    def _freeze(self, player):
        """Stop the player's own timer: the test shows frames by hand."""
        self.assertTrue(isinstance(player, video_player.VideoPlayerActivity))
        if player._timer:
            player._timer.delete()
            player._timer = None
        return player

    def _play_video(self, clip, **extras):
        intent = Intent(activity_class=video_player.VideoPlayerActivity)
        intent.app_fullname = FULLNAME
        intent.putExtra("clip", clip)
        for key, value in extras.items():
            intent.putExtra(key, value)
        ActivityNavigator.startActivity(intent)
        player = self._freeze(_top())
        wait_for_render(SETTLE)
        return player

    def _open_app(self):
        self.audio = _AudioSpy()
        self._patch(cliptv, "AudioManager", self.audio)
        intent = Intent(activity_class=cliptv.ClipTV)
        intent.app_fullname = FULLNAME
        ActivityNavigator.startActivity(intent)
        wait_for_render(SETTLE)
        app = _top()
        self.assertTrue(isinstance(app, cliptv.ClipTV))
        return app


class TestParsing(_Case):

    def test_video_filename(self):
        parse = video_player.parse_video_filename
        self.assertEqual(parse("/sdcard/clips/dance_160x120_12fps.rgb565"), (160, 120, 12))
        self.assertEqual(parse("dance_15fps.mjpeg"), (None, None, 15))
        self.assertEqual(parse("dance.mjpeg"), (None, None, video_player.DEFAULT_FPS))
        self.assertEqual(parse("saxophone_320x240_8FPS.MJPEG"), (320, 240, 8))
        # Clamped, and sizes that cannot be a frame are ignored.
        self.assertEqual(parse("a_0x0_99fps.rgb565"), (None, None, video_player.MAX_FPS))
        self.assertEqual(parse("a_-5x3_0fps.rgb565"), (None, None, video_player.MIN_FPS))
        self.assertEqual(parse("a_10x_3x4_160x120.rgb565")[:2], (160, 120))

    def test_jpeg_size_reads_the_frame_header(self):
        self.assertEqual(video_player.jpeg_size(JPEG_RED), (16, 16))
        self.assertEqual(video_player.jpeg_size(JPEG_WIDE), (24, 16))
        stream = b"junk" + JPEG_BLUE + JPEG_WIDE
        start = 4 + len(JPEG_BLUE)
        self.assertEqual(video_player.jpeg_size(stream, start, len(stream)), (24, 16))
        self.assertEqual(video_player.jpeg_size(bytearray(JPEG_WIDE)), (24, 16))

    def test_jpeg_size_of_something_else_is_none(self):
        self.assertEqual(video_player.jpeg_size(b""), None)
        self.assertEqual(video_player.jpeg_size(b"\xff\xd8"), None)
        self.assertEqual(video_player.jpeg_size(b"\xff\xd8" + b"\x00" * 64), None)
        self.assertEqual(video_player.jpeg_size(b"\xff\xd8\xff\xd9"), None)
        self.assertEqual(video_player.jpeg_size(JPEG_RED[:12]), None)

    def test_button_key(self):
        parse = cliptv_common.parse_button_key
        self.assertEqual(parse(cliptv_common.button_key(3, 11)), (3, 11))
        self.assertEqual(parse("s10_b0"), (10, 0))
        for other in ("", "s1", "sx_b1", "s1_bx", "t1_b1", "s1_c1", "volume"):
            self.assertEqual(parse(other), None)

    def test_the_player_keeps_the_screen_on(self):
        self.assertTrue(video_player.VideoPlayerActivity.keep_screen_on)


class TestClipListing(_Case):

    def _card(self):
        _write(CLIPS + "/a.wav", b"RIFF")
        _write(CLIPS + "/._a.wav", b"\x00\x05\x16\x07")
        _write(CLIPS + "/b_1fps.mjpeg", JPEG_RED)
        _write(CLIPS + "/._b_1fps.mjpeg", b"\x00\x05\x16\x07")
        _write(CLIPS + "/notes.txt", b"hello")
        _write(CLIPS + "/sub/d.wav", b"RIFF")
        _write(CLIPS + "/sub/._d.wav", b"\x00\x05\x16\x07")
        _write(CLIPS + "/.Trashes/gone.wav", b"RIFF")

    def _ours(self, clips):
        return sorted(c for c in clips if c.startswith(BASE))

    def test_dot_files_are_not_clips(self):
        self.assertTrue(cliptv_common.is_audio_clip("/sdcard/clips/a.wav"))
        self.assertFalse(cliptv_common.is_audio_clip("/sdcard/clips/._a.wav"))
        self.assertFalse(cliptv_common.is_video_clip("/sdcard/clips/._b_1fps.mjpeg"))
        self.assertFalse(cliptv_common.matches_kind("._a.wav", "any"))
        # A dot in a folder name does not hide what is inside it.
        self.assertTrue(cliptv_common.is_video_clip("/sdcard/v1.2/b_1fps.mjpeg"))

    def test_listing_skips_hidden_files_and_folders(self):
        self._card()
        self.assertEqual(self._ours(cliptv_common.list_clips("any")),
                         [CLIPS + "/a.wav", CLIPS + "/b_1fps.mjpeg", CLIPS + "/sub/d.wav"])
        self.assertEqual(self._ours(cliptv_common.list_clips("video")),
                         [CLIPS + "/b_1fps.mjpeg"])
        for clip in cliptv_common.list_clips("any"):
            self.assertFalse(clip.rsplit("/", 1)[-1].startswith("."))

    def test_a_reroll_reuses_the_last_scan(self):
        self._card()
        first = cliptv_common.list_clips("audio")
        _write(CLIPS + "/new.wav", b"RIFF")
        self.assertTrue(cliptv_common.list_clips("audio", rescan=False) is first)
        self.assertFalse(CLIPS + "/new.wav" in cliptv_common.list_clips("audio", rescan=False))
        self.assertTrue(CLIPS + "/new.wav" in cliptv_common.list_clips("audio"))
        # No scan yet for this kind: rescan=False scans.
        self.assertTrue(CLIPS + "/b_1fps.mjpeg" in cliptv_common.list_clips("video", rescan=False))
        picked = cliptv_common.pick_random_clip("video", rescan=False)
        self.assertTrue(picked in cliptv_common.list_clips("video", rescan=False))


class TestScreenRemoval(_Case):

    def test_hidden_buttons_do_not_block_removal(self):
        # Screen 1 only has a button beyond the four that are shown.
        prefs = self._prefs({"s0_b0": {"clip": "a.wav"},
                             "s1_b7": {"clip": "hidden.wav"},
                             "s2_b1": {"clip": "c.wav"}}, per_screen="4", screens="3")
        self.assertFalse(cliptv_common.screen_has_assignments(prefs, 1))
        self.assertTrue(cliptv_common.remove_screen(prefs, 1))
        prefs = SharedPreferences(TEST_PREFS)
        self.assertEqual(cliptv_common.get_screen_count(prefs), 2)
        buttons = prefs.get_dict("buttons")
        self.assertEqual(sorted(buttons.keys()), ["s0_b0", "s1_b1"])
        self.assertEqual(buttons["s1_b1"], {"clip": "c.wav"})

    def test_a_visible_button_still_blocks_removal(self):
        prefs = self._prefs({"s1_b3": {"clip": "b.wav"}}, per_screen="4", screens="2")
        self.assertTrue(cliptv_common.screen_has_assignments(prefs, 1))
        self.assertFalse(cliptv_common.remove_screen(prefs, 1))
        self.assertEqual(cliptv_common.get_screen_count(SharedPreferences(TEST_PREFS)), 2)
        # Screen 0 is empty and goes; screen 1's button moves down with it.
        self.assertTrue(cliptv_common.remove_screen(prefs, 0))
        self.assertEqual(sorted(SharedPreferences(TEST_PREFS).get_dict("buttons").keys()),
                         ["s0_b3"])


class TestHelpText(_Case):

    def test_audio_paragraph_follows_the_board(self):
        self._patch(cliptv_common, "onboard_output", lambda: None)
        lines = cliptv_settings.audio_help_lines()
        self.assertTrue("PCM5102A" in lines[0])
        self.assertTrue("BCK -> GPIO%d" % cliptv_common.DEFAULT_PIN_BCK in lines)
        self._patch(cliptv_common, "onboard_output", lambda: object())
        lines = cliptv_settings.audio_help_lines()
        self.assertEqual(len(lines), 1)
        self.assertTrue("own speaker" in lines[0])


class TestMjpegPlayer(_Case):

    def _failed(self, player):
        return (player._reader_file is None and player._timer is None
                and player._status_text.startswith("Could not play")
                and player._image.has_flag(lv.obj.FLAG.HIDDEN))

    def test_frames_are_found_and_the_clip_ends(self):
        # Junk before, between and after the frames is skipped. The name's
        # size is wrong on purpose: the stream's own size wins.
        clip = _write(CLIPS + "/t_99x77_1fps.mjpeg",
                      b"junk" + JPEG_RED + b"\x00\xff\x00" + JPEG_BLUE + JPEG_RED + b"tail")
        player = self._play_video(clip)
        self.assertFalse(video_player.VideoPlayerActivity.ended_naturally)
        seen = []
        for _ in range(3):
            player._show_next_frame()
            seen.append(bytes(player._mj_buf[player._mj_fs:player._mj_fe]))
        self.assertEqual(seen, [JPEG_RED, JPEG_BLUE, JPEG_RED])
        self.assertEqual((player._width, player._height), (16, 16))
        self.assertEqual(player._mj_frames_read, 3)
        self.assertTrue(player._keepalive is None)
        wait_for_render(5)
        self.assertTrue(_top() is player)
        player._show_next_frame()
        wait_for_render(SETTLE)
        self.assertFalse(_top() is player)
        self.assertTrue(video_player.VideoPlayerActivity.ended_naturally)

    def test_no_size_in_the_name_is_fine(self):
        clip = _write(CLIPS + "/wide_1fps.mjpeg", JPEG_WIDE + JPEG_WIDE)
        player = self._play_video(clip)
        player._show_next_frame()
        self.assertEqual((player._width, player._height), (24, 16))
        self.assertEqual(player._status_text, "")
        self.assertTrue(player._reader_file is not None)

    def test_lvgl_decoder_path_keeps_frames_in_a_ring(self):
        self._patch(video_player, "jpegdec", None)
        clip = _write(CLIPS + "/ring_1fps.mjpeg", JPEG_RED + JPEG_BLUE + JPEG_RED)
        player = self._play_video(clip)
        player._show_next_frame()
        player._show_next_frame()
        wait_for_render(5)
        self.assertFalse(player._mj_native)
        self.assertEqual(len(player._mj_ring), 2)
        self.assertTrue(player._mj_rgb is None)
        if video_player._lvgl_cache_drop():
            self.assertEqual(player._mj_ring_len, video_player._MJPEG_RING_WITH_DROP)
        else:
            self.assertTrue(player._mj_ring_len > 100)

    def test_a_reused_ring_slot_shows_the_new_frame(self):
        # LVGL caches a decode under its descriptor's address. Four red
        # frames, then blue: with lv.image.cache_drop the ring has four
        # slots, so the first blue frame reuses the slot of the first red
        # one and must not be drawn from that slot's cached red decode.
        self._patch(video_player, "jpegdec", None)
        frames = [JPEG_RED] * 4 + [JPEG_BLUE] * 4 + [JPEG_RED] * 4 + [JPEG_BLUE] * 2
        clip = _write(CLIPS + "/reuse_1fps.mjpeg", b"".join(frames))
        player = self._play_video(clip)
        seen = []
        for _ in frames:
            player._show_next_frame()
            wait_for_render(3)
            seen.append(_centre_colour(player._image))
        self.assertEqual(seen, ["red"] * 4 + ["blue"] * 4 + ["red"] * 4 + ["blue"] * 2)
        self.assertTrue(len(player._mj_ring) <= player._mj_ring_len)

    def test_native_decoder_reads_straight_from_the_buffer(self):
        fake = _FakeJpegdec()
        self._patch(video_player, "jpegdec", fake)
        clip = _write(CLIPS + "/native_99x77_1fps.mjpeg", JPEG_RED + JPEG_BLUE + JPEG_RED)
        player = self._play_video(clip)
        shown = []
        for _ in range(3):
            player._show_next_frame()
            shown.append(player._mj_rgb_i)
        self.assertTrue(player._mj_native)
        self.assertEqual(fake.frames, [JPEG_RED, JPEG_BLUE, JPEG_RED])
        # Targets sized from the stream (16x16 RGB565), used alternately.
        self.assertEqual(fake.out_sizes, [512, 512, 512])
        self.assertEqual(shown, [1, 0, 1])
        self.assertEqual(player._mj_ring, [])
        wait_for_render(5)

    def test_frames_that_keep_failing_to_decode_stop_the_clip(self):
        fake = _FakeJpegdec()
        fake.fail = True
        self._patch(video_player, "jpegdec", fake)
        clip = _write(CLIPS + "/bad_1fps.mjpeg", JPEG_RED * 8)
        player = self._play_video(clip)
        for _ in range(video_player._MJPEG_MAX_DECODE_ERRORS - 1):
            player._show_next_frame()
        self.assertTrue(player._reader_file is not None)
        player._show_next_frame()
        self.assertTrue(self._failed(player))
        self.assertTrue(_top() is player)
        self.assertFalse(video_player.VideoPlayerActivity.ended_naturally)
        # Nothing left to do on later ticks.
        player._show_next_frame()

    def test_a_file_that_is_not_mjpeg_stops_after_a_bounded_read(self):
        clip = _write(CLIPS + "/zeros_1fps.mjpeg", bytes(1200 * 1024))
        player = self._play_video(clip)
        player._show_next_frame()
        self.assertTrue(self._failed(player))
        limit = video_player._MJPEG_MAX_SCAN // video_player._MJPEG_READ_CHUNK + 2
        self.assertTrue(player._mj_prof["fills"] <= limit)

    def test_a_frame_that_never_ends_does_not_grow_the_buffer_forever(self):
        clip = _write(CLIPS + "/open_1fps.mjpeg", b"\xff\xd8" + bytes(1200 * 1024))
        player = self._play_video(clip)
        player._show_next_frame()
        self.assertTrue(self._failed(player))
        self.assertTrue(len(player._mj_buf) <= 600 * 1024)

    def test_a_file_without_a_single_frame_is_an_error_not_an_end(self):
        for name, data in (("junk_1fps.mjpeg", b"not a video"),
                           ("empty_1fps.mjpeg", b""),
                           ("short_4x4_1fps.rgb565", bytes(31))):
            for loop in (False, True):
                player = self._play_video(_write(CLIPS + "/" + name, data), loop=loop)
                player._show_next_frame()
                self.assertTrue(self._failed(player))
                self.assertFalse(video_player.VideoPlayerActivity.ended_naturally)
                back_screen()
                wait_for_render(SETTLE)

    def test_a_read_error_stops_the_clip(self):
        clip = _write(CLIPS + "/pulled_1fps.mjpeg", JPEG_RED * 4)
        player = self._play_video(clip)
        player._show_next_frame()
        player._reader_file.close()
        player._reader_file = _BrokenFile()
        player._mj_pos = player._mj_len      # nothing buffered: the next frame needs a read
        player._show_next_frame()
        self.assertTrue(self._failed(player))

    def test_a_raw_read_error_stops_the_clip(self):
        clip = _write(CLIPS + "/raw_4x4_1fps.rgb565", bytes(64))
        player = self._play_video(clip)
        player._show_next_frame()
        player._reader_file.close()
        player._reader_file = _BrokenFile()
        player._show_next_frame()
        self.assertTrue(self._failed(player))

    def test_a_short_skip_stays_inside_the_buffer(self):
        clip = _write(CLIPS + "/skip_1fps.mjpeg", JPEG_RED * 40)   # one read holds it all
        player = self._play_video(clip)
        player._show_next_frame()
        self.assertEqual(player._mj_prof["fills"], 1)
        shown = player._mj_frames_shown
        self.assertTrue(player._mj_skip_ahead(5))
        self.assertEqual(player._mj_prof["fills"], 1)
        self.assertEqual(player._mj_file_off, 0)
        self.assertEqual(player._mj_frames_shown, shown + 5)
        self.assertEqual(bytes(player._mj_buf[player._mj_fs:player._mj_fe]), JPEG_RED)
        # 1 shown + 5 skipped + the frame consumed to resynchronise.
        self.assertEqual(player._mj_fe, 7 * len(JPEG_RED))

    def test_a_long_skip_seeks(self):
        clip = _write(CLIPS + "/far_1fps.mjpeg", JPEG_RED * 300)
        player = self._play_video(clip)
        player._show_next_frame()
        fills = player._mj_prof["fills"]
        self.assertTrue(player._mj_skip_ahead(200))
        self.assertEqual(player._mj_file_off, 201 * len(JPEG_RED))
        self.assertTrue(player._mj_prof["fills"] > fills)
        self.assertTrue(player._mj_next_frame())
        self.assertEqual(bytes(player._mj_buf[player._mj_fs:player._mj_fe]), JPEG_RED)
        # Past the end: reported, not raised.
        self.assertFalse(player._mj_skip_ahead(500))

    def test_a_random_loop_can_mix_mjpeg_and_raw_clips(self):
        mjpeg = _write(CLIPS + "/m_1fps.mjpeg", JPEG_RED + JPEG_BLUE)
        raw = _write(CLIPS + "/r_4x4_1fps.rgb565", bytes(64))        # two frames
        picks = [raw]
        self._patch(cliptv_common, "pick_random_clip",
                    lambda kind="any", rescan=True: picks[0])
        player = self._play_video(mjpeg, loop=True, shuffle=True)
        player._show_next_frame()
        player._show_next_frame()
        self.assertTrue(player._mjpeg)
        player._show_next_frame()            # end of the MJPEG clip: on to the raw one
        self.assertFalse(player._mjpeg)
        self.assertEqual(player._clip, raw)
        self.assertEqual(len(player._buffers[0]), 32)
        self.assertTrue(player._mj_buf is None)
        player._show_next_frame()
        self.assertTrue(player._image_dsc is not None)
        self.assertTrue(player._keepalive is None)
        self.assertEqual((player._width, player._height), (4, 4))
        player._show_next_frame()
        wait_for_render(5)
        picks[0] = mjpeg
        player._show_next_frame()            # end of the raw clip: back to MJPEG
        self.assertTrue(player._mjpeg)
        self.assertTrue(player._buffers is None)
        player._show_next_frame()
        self.assertEqual(player._mj_frames_read, 1)
        self.assertEqual((player._width, player._height), (16, 16))
        self.assertTrue(player._reader_file is not None)
        self.assertTrue(_top() is player)
        wait_for_render(5)


class TestSequences(_Case):

    def test_leaving_the_app_stops_playback_and_the_equaliser(self):
        self._prefs({"s0_b0": {"clip": APP + "/clips/cat_meow.wav", "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        self.assertEqual(len(self.plays), 1)
        self.assertTrue(app._eq_timer is not None)
        self.assertEqual(app._loop_key, (0, 0))
        stops = self.audio.stops
        app.finish()
        wait_for_render(SETTLE)
        self.assertFalse(_top() is app)
        self.assertTrue(app._eq_timer is None)
        self.assertTrue(app._loop_key is None)
        self.assertTrue(self.audio.stops > stops)
        # A clip that reports its end afterwards starts nothing.
        self.plays[0].on_complete()
        wait_for_render(10)
        self.assertEqual(len(self.plays), 1)

    def test_the_equaliser_survives_its_bars_being_deleted(self):
        self._prefs({"s0_b0": {"clip": APP + "/clips/cat_meow.wav"}})
        app = self._open_app()
        app._button_clicked(0, 0)
        self.assertTrue(app._eq_timer is not None)
        app._grid.clean()
        app._eq_tick(None)
        self.assertTrue(app._eq_timer is None)

    def test_backing_out_of_a_video_ends_the_sequence(self):
        one = _write(CLIPS + "/one_1fps.mjpeg", JPEG_RED + JPEG_BLUE)
        two = _write(CLIPS + "/two_1fps.mjpeg", JPEG_BLUE)
        self._prefs({"s0_b0": {"playlist": [one, two], "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        player = self._freeze(_top())
        wait_for_render(SETTLE)
        self.assertEqual(player._clip, one)
        player._show_next_frame()
        back_screen()
        wait_for_render(SETTLE)
        # Not the next video: the soundboard, with the sequence over.
        self.assertTrue(_top() is app)
        self.assertTrue(app._loop_key is None)
        self.assertTrue(app._chain_on_resume is None)

    def test_a_video_that_plays_to_its_end_continues_the_sequence(self):
        one = _write(CLIPS + "/one_1fps.mjpeg", JPEG_RED + JPEG_BLUE)
        two = _write(CLIPS + "/two_1fps.mjpeg", JPEG_BLUE)
        self._prefs({"s0_b0": {"playlist": [one, two], "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        player = self._freeze(_top())
        wait_for_render(SETTLE)
        for _ in range(3):                   # two frames, then the end
            player._show_next_frame()
        second = self._freeze(_top())
        wait_for_render(SETTLE)
        self.assertFalse(second is player)
        self.assertEqual(second._clip, two)
        self.assertEqual(app._loop_key, (0, 0))

    def test_a_looping_video_button_works_again_after_backing_out(self):
        clip = _write(CLIPS + "/loop_1fps.mjpeg", JPEG_RED + JPEG_BLUE)
        self._patch(cliptv_common, "pick_random_clip",
                    lambda kind="any", rescan=True: clip)
        self._prefs({"s0_b0": {"clip": clip, "loop": True},
                     "s0_b1": {"action": cliptv_common.ACTION_RANDOM_VIDEO, "loop": True}})
        app = self._open_app()
        for button in (0, 1):
            for _ in range(2):               # the second tap must play too
                app._button_clicked(0, button)
                player = self._freeze(_top())
                wait_for_render(SETTLE)
                self.assertTrue(player._loop)
                back_screen()
                wait_for_render(SETTLE)
                self.assertTrue(_top() is app)
                self.assertTrue(app._loop_key is None)

    def _flaky_play(self, failures):
        """The next `failures` playback starts fail the way a badge short of
        internal memory does while the previous clip's thread winds down."""
        left = [failures]

        def play(path, output, on_complete=None):
            if left[0] > 0:
                left[0] -= 1
                raise OSError("can't create thread")
            return self._fake_play(path, output, on_complete)
        self._patch(cliptv_common, "play_audio_clip", play)
        return left

    def test_a_loop_survives_a_playback_thread_that_cannot_start_yet(self):
        self._patch(cliptv_common, "pick_random_clip",
                    lambda kind="any", rescan=True: APP + "/clips/dog_bark.wav")
        self._prefs({"s0_b0": {"action": cliptv_common.ACTION_RANDOM_AUDIO, "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        self.assertEqual(len(self.plays), 1)
        left = self._flaky_play(3)
        self.plays[0].on_complete()
        wait_for_render(60)
        self.assertEqual(left[0], 0)
        self.assertEqual(len(self.plays), 2)
        self.assertEqual(app._loop_key, (0, 0))
        self.assertTrue(app._eq_timer is not None)

    def test_stop_cancels_a_pending_retry(self):
        self._prefs({"s0_b0": {"clip": APP + "/clips/dog_bark.wav"}})
        app = self._open_app()
        self._flaky_play(1)
        app._button_clicked(0, 0)
        app._stop_clicked()
        wait_for_render(40)
        self.assertEqual(self.plays, [])

    def test_playback_that_never_starts_says_so(self):
        self._prefs({"s0_b0": {"clip": APP + "/clips/dog_bark.wav", "loop": True}})
        app = self._open_app()
        self._flaky_play(1000)
        app._button_clicked(0, 0)
        wait_for_render(150)
        self.assertEqual(self.plays, [])
        self.assertEqual(app._widgets[0][1].get_text(), "Playback\nfailed")
        self.assertTrue(app._loop_key is None)

    def test_a_soundtrack_is_retried_too(self):
        _write(CLIPS + "/song_1fps.wav", b"RIFF")
        clip = _write(CLIPS + "/song_1fps.mjpeg", JPEG_RED + JPEG_BLUE)
        self._flaky_play(2)
        player = self._play_video(clip, loop=True)
        self.assertEqual([p.path for p in self.plays], [CLIPS + "/song_1fps.wav"])
        self.assertTrue(player._audio_player is self.plays[0])
        self.assertEqual(self.plays[0].repeat, cliptv_common.ENDLESS_REPEAT_COUNT)

    def test_a_missing_clip_leaves_no_loop_behind(self):
        self._prefs({"s0_b0": {"clip": BASE + "/nowhere.wav", "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        self.assertEqual(self.plays, [])
        self.assertTrue(app._loop_key is None)
        self.assertEqual(app._widgets[0][1].get_text(), "Clip\nmissing")
        # So the next tap tries again instead of "switching the loop off".
        _write(BASE + "/nowhere.wav", b"RIFF")
        app._button_clicked(0, 0)
        self.assertEqual(len(self.plays), 1)

    def test_a_random_loop_with_no_clips_leaves_no_loop_behind(self):
        self._patch(cliptv_common, "pick_random_clip", lambda kind="any", rescan=True: None)
        self._prefs({"s0_b0": {"action": cliptv_common.ACTION_RANDOM_AUDIO, "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        self.assertTrue(app._loop_key is None)
        self.assertEqual(app._widgets[0][1].get_text(), "No clips\nfound")

    def test_a_clip_ending_behind_settings_waits_for_the_soundboard(self):
        rescans = []

        def pick(kind="any", rescan=True):
            rescans.append(rescan)
            return CLIPS + "/roll.wav"

        self._patch(cliptv_common, "pick_random_clip", pick)
        self._prefs({"s0_b0": {"action": cliptv_common.ACTION_RANDOM_AUDIO, "loop": True}})
        app = self._open_app()
        app._button_clicked(0, 0)
        self.assertEqual(len(self.plays), 1)
        app._settings_clicked()
        wait_for_render(SETTLE)
        self.assertTrue(isinstance(_top(), cliptv_settings.CliptvSettings))
        self.plays[0].on_complete()
        wait_for_render(10)
        # Held, not dropped: the button is still the looping one.
        self.assertEqual(len(self.plays), 1)
        self.assertEqual(app._chain_on_resume, (app._play_generation, False))
        self.assertEqual(app._loop_key, (0, 0))
        _top().finish()
        wait_for_render(SETTLE)
        self.assertTrue(_top() is app)
        self.assertEqual(len(self.plays), 2)
        self.assertTrue(app._chain_on_resume is None)
        # The press scanned the card; the re-roll did not.
        self.assertEqual(rescans, [True, False])
        # In the foreground the next roll starts at once.
        self.plays[1].on_complete()
        wait_for_render(10)
        self.assertEqual(len(self.plays), 3)
