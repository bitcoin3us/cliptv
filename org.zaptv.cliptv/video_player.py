# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ZapTV.org
#
# This file is part of ClipTV. ClipTV is free software: you can redistribute
# it and/or modify it under the terms of the GNU General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. It is distributed WITHOUT
# ANY WARRANTY; see the GNU General Public License (LICENSE) for details.

import logging
import time

import lvgl as lv

from mpos import Activity, DisplayMetrics

import cliptv_common
import cliptv_grid

logger = logging.getLogger(__name__)

DEFAULT_FPS = 12
MIN_FPS = 1
MAX_FPS = 30
BYTES_PER_PIXEL = 2  # RGB565

MJPEG_EXTENSIONS = (".mjpeg", ".mjpg")
try:
    import jpegdec  # native decoder (MicroPythonOS 0.20+ on ESP32); else LVGL's own
except ImportError:
    jpegdec = None
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
_MJPEG_READ_CHUNK = 32 * 1024
# The most that is read while looking for one frame. A real frame is a few
# tens of KB; a file that is not MJPEG (or is damaged) would otherwise be
# read to its end inside a single UI tick, or grow the buffer without limit.
_MJPEG_MAX_SCAN = 256 * 1024
# Give up on a clip after this many frames in a row fail to decode.
_MJPEG_MAX_DECODE_ERRORS = 5
# LVGL's own decoder (used when there is no jpegdec module) keeps decoded
# images in a cache keyed by the descriptor's address, so a recycled
# descriptor would be served the previously decoded frame. With
# lv.image.cache_drop (MicroPythonOS builds since December 2026) a slot's
# decode is dropped before the slot is reused and a few slots are enough.
# Without it, descriptors are kept alive until the cache (this many bytes on
# MicroPythonOS builds) has had to evict their entries.
_LVGL_IMAGE_CACHE_BYTES = 3686400
_MJPEG_RING_WITH_DROP = 4


def _lvgl_cache_drop():
    """LVGL's "forget this image's decode" call, or None on older firmware."""
    drop = getattr(getattr(lv, "image", None), "cache_drop", None)
    return drop or getattr(lv, "image_cache_drop", None)


def parse_video_filename(path):
    """Parse "<name>[_<W>x<H>][_<fps>fps].<ext>" into (width, height, fps).

    Returns (None, None, fps) when the name carries no usable dimensions
    (raw RGB565 needs them; MJPEG reads its size from the stream), and
    DEFAULT_FPS when it carries no frame rate.
    """
    name = path.rsplit("/", 1)[-1]
    base = name.rsplit(".", 1)[0]
    width = height = None
    fps = DEFAULT_FPS
    for part in base.split("_"):
        lower = part.lower()
        if lower.endswith("fps"):
            try:
                fps = max(MIN_FPS, min(MAX_FPS, int(lower[:-3])))
            except ValueError:
                pass
        elif "x" in lower:
            try:
                w_str, h_str = lower.split("x", 1)
                w, h = int(w_str), int(h_str)
            except ValueError:
                continue
            if w > 0 and h > 0:
                width, height = w, h
    return width, height, fps


def jpeg_size(data, start=0, end=None):
    """(width, height) from the frame header of the JPEG at data[start:end],
    or None when there is none."""
    if end is None:
        end = len(data)
    i = start + 2  # past the start-of-image marker
    while i + 4 <= end:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte before a marker
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:  # markers without a length
            i += 2
            continue
        if marker == 0xD9 or marker == 0xDA:  # image data began: no frame header
            return None
        length = (data[i + 2] << 8) | data[i + 3]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if i + 9 > end:
                return None
            height = (data[i + 5] << 8) | data[i + 6]
            width = (data[i + 7] << 8) | data[i + 8]
            return (width, height) if width and height else None
        if length < 2:
            return None
        i += 2 + length
    return None


def _rgb565_dsc(width, height, data=None):
    dsc = lv.image_dsc_t({
        "header": {
            "magic": lv.IMAGE_HEADER_MAGIC,
            "w": width,
            "h": height,
            "stride": width * BYTES_PER_PIXEL,
            "cf": lv.COLOR_FORMAT.RGB565,
        },
        "data_size": width * height * BYTES_PER_PIXEL,
        "data": None,
    })
    if data is not None:
        dsc.data = data
    return dsc


class VideoPlayerActivity(Activity):
    """Plays an MJPEG (.mjpeg) or raw RGB565 (.rgb565) video clip.

    The frame rate comes from the filename ("dance_160x120_12fps.mjpeg");
    raw RGB565 also needs the dimensions there, MJPEG reads them from its
    first frame. A companion WAV with the same basename is played alongside
    the video when present.

    MJPEG is a plain stream of JPEG frames. With the firmware's jpegdec
    module each frame is decoded from the read buffer straight into an
    RGB565 buffer that LVGL blits; without it LVGL's own decoder is used.
    Raw RGB565 is a plain sequence of little-endian frames read straight
    into the buffer the image widget displays (the camera preview's
    pattern), which needs no decoder at all.

    lv.image_dsc_t only holds a C pointer to its pixel data, so whatever
    the image widget currently shows must stay referenced from Python.
    """

    # MicroPythonOS dims and then turns off the screen of an idle device; a
    # playing video is not idle. (Read by the OS; harmless on older ones.)
    keep_screen_on = True

    # How the most recently opened player closed: True when its clip played
    # to the end, False when the user left it (back button or a tap) or it
    # failed. ClipTV reads this when it resumes, to decide whether a chain
    # of clips goes on.
    ended_naturally = False

    def onCreate(self):
        VideoPlayerActivity.ended_naturally = False
        extras = self.getIntent().extras or {}
        self._reader_file = None
        self._timer = None
        self._mjpeg = False
        self._mj_buf = None       # read buffer
        self._mj_mv = None        # memoryview of it (replaced when it grows)
        self._mj_len = 0          # bytes of the buffer in use
        self._mj_pos = 0          # next unread byte
        self._mj_fs = 0           # the frame found by _mj_next_frame:
        self._mj_fe = 0           # buffer[_mj_fs:_mj_fe]
        self._mj_sized = False    # frame size known for the open clip
        self._mj_declared = None  # (w, h) from the filename, if any
        self._mj_ring = []        # LVGL path: [dsc, bytearray] slots, reused round-robin
        self._mj_ring_i = 0
        self._mj_ring_len = 8
        self._mj_ring_size = None  # (w, h) its descriptors were made for
        self._mj_drop = None
        self._mj_native = False   # decode with jpegdec into RGB565 buffers
        self._mj_rgb = None       # two (dsc, bytearray) RGB565 targets
        self._mj_rgb_size = None  # their (w, h)
        self._mj_rgb_i = 0
        self._mj_decode_errors = 0
        self._mj_frames_shown = 0
        self._mj_start_ms = 0
        self._mj_period_ms = 1000 // DEFAULT_FPS
        self._mj_work_ema = 0     # smoothed tick cost, ms x16
        self._mj_file_off = 0     # file offset of buffer byte 0
        self._mj_avg_frame = 0    # running average encoded frame size
        self._mj_frames_read = 0
        # Per-phase timing (microseconds) and counters, readable by test tools.
        self._mj_prof = {"skip_us": 0, "read_us": 0, "copy_us": 0, "dsc_us": 0,
                         "setsrc_us": 0, "gc_us": 0, "ticks": 0, "skipped": 0, "fills": 0}
        self._audio_player = None
        self._buffers = None
        self._buffer_index = 0
        self._image_dsc = None
        # Buffers of the previous clip that the image widget may still be
        # showing; released once the new clip's first frame is on screen.
        self._keepalive = None
        self._any_shown = False   # a frame of the open clip has been shown
        self._status_text = ""
        self._clip = extras.get("clip")
        self._loop = bool(extras.get("loop"))
        # With shuffle + loop, a new random video is picked when this one ends.
        self._shuffle = bool(extras.get("shuffle"))
        self._width = self._height = None
        self._fps = DEFAULT_FPS

        screen = lv.obj()
        screen.remove_flag(lv.obj.FLAG.SCROLLABLE)
        screen.set_style_bg_color(lv.color_hex(0x000000), lv.PART.MAIN)
        screen.set_style_pad_all(0, lv.PART.MAIN)
        screen.set_style_border_width(0, lv.PART.MAIN)

        self._image = lv.image(screen)
        self._image.center()
        self._image.add_flag(lv.obj.FLAG.CLICKABLE)
        self._image.add_event_cb(lambda e: self.finish(), lv.EVENT.CLICKED, None)

        self._status_label = lv.label(screen)
        self._status_label.set_text("")
        self._status_label.set_width(lv.pct(90))
        self._status_label.set_long_mode(lv.label.LONG_MODE.WRAP)
        self._status_label.set_style_text_color(lv.color_hex(0xFFFFFF), lv.PART.MAIN)
        self._status_label.center()

        cliptv_grid.add_floating_back_button(screen)

        self.setContentView(screen)

    def onResume(self, screen):
        super().onResume(screen)
        if self._timer or not self._clip:
            return
        if not self._open_clip(self._clip):
            return
        self._timer = lv.timer_create(self._show_next_frame, 1000 // self._fps, None)
        self._timer.set_repeat_count(-1)

    def _set_status(self, text):
        # Only on a change: setting a label's text redraws its whole strip,
        # which would be flushed to the display with every video frame.
        if text != self._status_text:
            self._status_text = text
            self._status_label.set_text(text)

    def _open_clip(self, clip):
        """(Re)open a video file, allocating buffers and starting its audio.

        On failure the clip that was playing (if any) is left untouched.
        """
        width, height, fps = parse_video_filename(clip)
        mjpeg = clip.lower().endswith(MJPEG_EXTENSIONS)
        if not mjpeg and not (width and height):
            self._set_status(
                "Video filename must include dimensions,\n"
                "e.g. clip_160x120_12fps.rgb565"
            )
            return False
        try:
            reader_file = open(clip, "rb")
        except OSError as e:
            logger.error("Could not open video %s: %s", clip, e)
            self._set_status("Could not open\n%s" % clip)
            return False
        if mjpeg:
            return self._open_mjpeg(clip, reader_file, width, height, fps)
        return self._open_raw(clip, reader_file, width, height, fps)

    def _adopt(self, clip, reader_file, fps):
        """Switch over to a newly opened file."""
        # The image widget keeps showing the previous clip's last frame until
        # the new clip's first one is set: keep that frame's memory alive.
        self._keepalive = (self._buffers, self._image_dsc, self._mj_rgb, self._mj_ring)
        self._close_reader()
        self._stop_companion_audio()
        self._clip = clip
        self._reader_file = reader_file
        self._fps = fps
        self._any_shown = False
        self._image.remove_flag(lv.obj.FLAG.HIDDEN)

    def _started(self):
        self._start_companion_audio()
        if self._timer:
            try:
                self._timer.set_period(1000 // self._fps)
            except AttributeError:
                pass
        return True

    def _open_raw(self, clip, reader_file, width, height, fps):
        frame_size = width * height * BYTES_PER_PIXEL
        buffers = self._buffers
        if not buffers or len(buffers[0]) != frame_size:
            try:
                # Double-buffered so the frame being displayed is never the
                # one being overwritten by the file read.
                buffers = (bytearray(frame_size), bytearray(frame_size))
            except MemoryError:
                reader_file.close()
                self._set_status("Video resolution too large")
                return False

        self._adopt(clip, reader_file, fps)
        self._mjpeg = False
        self._buffers = buffers
        self._buffer_index = 0
        self._width, self._height = width, height
        # The MJPEG buffers of a previous clip are not needed any more
        # (what the widget still shows is held by _keepalive).
        self._mj_buf = self._mj_mv = None
        self._mj_rgb = self._mj_rgb_size = None
        self._drop_ring()
        self._image_dsc = _rgb565_dsc(width, height)

        # Scale the video up/down to fit the display, preserving aspect ratio.
        scale_w = round(DisplayMetrics.width() * 256 / width)
        scale_h = round(DisplayMetrics.height() * 256 / height)
        self._image.set_size(width, height)
        self._image.set_scale(min(scale_w, scale_h))
        self._image.center()
        return self._started()

    # ------------------------------------------------------------------
    #  MJPEG: a plain stream of JPEG frames (ffmpeg -f mjpeg). Frames are
    #  shown at their native size, centred: scaling a decoded JPEG is not
    #  supported by the LVGL build, so encode clips at the size they should
    #  appear.
    # ------------------------------------------------------------------

    def _open_mjpeg(self, clip, reader_file, width, height, fps):
        self._adopt(clip, reader_file, fps)
        self._mjpeg = True
        # A previous raw clip's buffers are not needed any more.
        self._buffers = None
        self._image_dsc = None
        # The real frame size is read from the first frame (_mj_setup_size);
        # the filename's is only a fallback.
        self._mj_declared = (width, height) if width and height else None
        self._mj_sized = False
        if self._mj_buf is None:
            self._mj_buf = bytearray(2 * _MJPEG_READ_CHUNK)
            self._mj_mv = memoryview(self._mj_buf)
        self._mj_len = 0
        self._mj_pos = 0
        self._mj_decode_errors = 0
        self._mj_frames_shown = 0
        self._mj_start_ms = time.ticks_ms()
        self._mj_period_ms = 1000 // fps
        self._mj_work_ema = 0
        self._mj_file_off = 0
        self._mj_avg_frame = 0
        self._mj_frames_read = 0
        return self._started()

    def _mj_setup_size(self, width, height):
        """Size the image widget and the decode targets for this clip's frames."""
        self._mj_sized = True
        self._image.set_size(width, height)
        self._image.set_scale(256)
        self._image.center()
        self._width, self._height = width, height
        frame_size = width * height * BYTES_PER_PIXEL

        # Native path: the jpegdec module decodes straight into RGB565, which
        # LVGL blits like a raw frame (no decoder, no image cache involved).
        self._mj_native = jpegdec is not None
        if self._mj_native and self._mj_rgb_size != (width, height):
            try:
                self._mj_rgb = None
                targets = []
                for _ in range(2):
                    buf = bytearray(frame_size)
                    targets.append((_rgb565_dsc(width, height, buf), buf))
                self._mj_rgb = targets
                self._mj_rgb_size = (width, height)
                self._mj_rgb_i = 0
            except MemoryError:
                self._mj_native = False
                self._mj_rgb = self._mj_rgb_size = None
        if self._mj_native:
            self._drop_ring()
            return

        # LVGL path: frames are copied into a ring of descriptors.
        self._mj_drop = _lvgl_cache_drop()
        if self._mj_drop:
            ring_len = _MJPEG_RING_WITH_DROP
        else:
            ring_len = _LVGL_IMAGE_CACHE_BYTES // frame_size + 4
        if ring_len != self._mj_ring_len or self._mj_ring_size != (width, height):
            self._drop_ring()
        self._mj_ring_len = ring_len
        self._mj_ring_size = (width, height)

    def _mj_fill(self, want=None):
        """Read more of the file into the buffer; returns the bytes read
        (0 at end of file).

        Reads are the expensive part of MJPEG playback (storage delivers
        about 1 MB/s, whatever the chunk size), so `want` lets a caller
        read only what it expects to need, e.g. after a seek.
        """
        buf = self._mj_buf
        mv = self._mj_mv
        want = want or _MJPEG_READ_CHUNK
        if self._mj_pos:
            # Drop consumed bytes so the buffer only holds the pending frame.
            # Copied via memoryviews: a plain slice would allocate a temporary
            # the size of the tail, and every large allocation risks a full
            # garbage collection.
            n = self._mj_len - self._mj_pos
            buf[0:n] = mv[self._mj_pos:self._mj_len]
            self._mj_len = n
            self._mj_file_off += self._mj_pos
            self._mj_pos = 0
        if len(buf) - self._mj_len < want:
            grown = bytearray(max(len(buf) * 2, self._mj_len + want))
            grown[0:self._mj_len] = mv[0:self._mj_len]
            self._mj_buf = buf = grown
            self._mj_mv = mv = memoryview(grown)
        n = self._reader_file.readinto(mv[self._mj_len:self._mj_len + want])
        self._mj_prof["fills"] += 1
        if not n:
            return 0
        self._mj_len += n
        return n

    def _mj_next_frame(self, want=None):
        """Find the next JPEG frame; False at end of file.

        On success the frame is buffer[_mj_fs:_mj_fe] and the read position
        is just past it. Raises ValueError when no complete frame turns up
        within _MJPEG_MAX_SCAN bytes (not an MJPEG file, or a damaged one).
        """
        scanned = 0
        while True:
            buf = self._mj_buf
            start = buf.find(_JPEG_SOI, self._mj_pos, self._mj_len)
            if start < 0:
                # Keep the last byte: it may be the first half of a marker.
                self._mj_pos = max(self._mj_pos, self._mj_len - 1)
            else:
                end = buf.find(_JPEG_EOI, start + 2, self._mj_len)
                if end >= 0:
                    end += 2
                    self._mj_pos = end
                    self._mj_fs = start
                    self._mj_fe = end
                    self._mj_frames_read += 1
                    size = end - start
                    self._mj_avg_frame += (size - self._mj_avg_frame) // min(self._mj_frames_read, 16)
                    return True
                self._mj_pos = start
            if scanned > _MJPEG_MAX_SCAN:
                raise ValueError("no JPEG frame within %d bytes" % scanned)
            n = self._mj_fill(want)
            if not n:
                return False
            scanned += n

    def _mj_slot_for(self, start, end):
        """LVGL path: copy the frame into the next ring slot; return its descriptor."""
        size = end - start
        if len(self._mj_ring) < self._mj_ring_len:
            data = bytearray(max(size, self._mj_avg_frame + self._mj_avg_frame // 4))
            dsc = lv.image_dsc_t({
                "header": {
                    "magic": lv.IMAGE_HEADER_MAGIC,
                    "w": self._width,
                    "h": self._height,
                    "stride": 0,
                    "cf": lv.COLOR_FORMAT.RAW,
                },
                "data_size": size,
                "data": None,
            })
            slot = [dsc, data]
            self._mj_ring.append(slot)
        else:
            slot = self._mj_ring[self._mj_ring_i]
            self._mj_ring_i = (self._mj_ring_i + 1) % self._mj_ring_len
            if self._mj_drop:
                # Shown several frames ago: forget its decode before reuse.
                try:
                    self._mj_drop(slot[0])
                except Exception as e:
                    # Without the drop, a short ring would show stale frames.
                    logger.warning("image cache drop failed: %s", e)
                    self._mj_drop = None
                    self._mj_ring_len = max(
                        self._mj_ring_len,
                        _LVGL_IMAGE_CACHE_BYTES // (self._width * self._height * BYTES_PER_PIXEL) + 4)
            if len(slot[1]) < size:
                slot[1] = bytearray(size + size // 4)
        data = slot[1]
        data[0:size] = self._mj_mv[start:end]
        dsc = slot[0]
        dsc.data = data
        dsc.data_size = size
        return dsc

    def _drop_ring(self):
        """Forget the LVGL-path ring (and its decodes in LVGL's cache)."""
        drop = self._mj_drop
        if drop:
            for slot in self._mj_ring:
                try:
                    drop(slot[0])
                except Exception:
                    pass
        self._mj_ring = []
        self._mj_ring_i = 0

    def _mj_rewind(self):
        self._reader_file.seek(0)
        self._mj_len = 0
        self._mj_pos = 0
        self._mj_file_off = 0
        self._mj_frames_shown = 0
        self._mj_start_ms = time.ticks_ms()

    def _mj_skip_ahead(self, count):
        """Skip about `count` frames without decoding them.

        A raw MJPEG stream has no index, so the target is estimated from the
        average encoded frame size and the stream is resynchronised on the
        next start-of-image marker from there. Landing a frame early or
        late is fine for pacing. Bytes that are already in the buffer are
        skipped in place; only a target beyond them costs a seek (reading
        the skipped frames would cost as much as playing them). Returns
        False if the skip ran past the end.
        """
        if count <= 0 or not self._mj_avg_frame:
            return True
        ahead = count * self._mj_avg_frame
        if self._mj_pos + ahead < self._mj_len:
            self._mj_pos += ahead
        else:
            target = self._mj_file_off + self._mj_pos + ahead
            try:
                self._reader_file.seek(target)
            except OSError:
                return False
            self._mj_file_off = target
            self._mj_len = 0
            self._mj_pos = 0
        # Resync: consume the (partial) frame we landed in, reading only
        # about one frame's worth to find its end.
        if not self._mj_next_frame(self._mj_avg_frame + self._mj_avg_frame // 2):
            return False
        self._mj_frames_shown += count
        return True

    def _show_next_mjpeg_frame(self):
        try:
            self._mj_tick()
        except Exception as e:
            # A card pulled mid-clip, a file that is not MJPEG, no memory:
            # stop here rather than raise again on every timer tick.
            logger.error("MJPEG playback failed for %s: %s", self._clip, e)
            self._fail("Could not play\n%s" % self._clip.rsplit("/", 1)[-1])

    def _mj_tick(self):
        # Wall-clock pacing: when decoding falls behind the declared rate,
        # skip frames instead of slowing the clip down, so it keeps real
        # time and stays in sync with its soundtrack.
        tick_start = time.ticks_ms()
        prof = self._mj_prof
        elapsed = time.ticks_diff(tick_start, self._mj_start_ms)
        target = elapsed * self._fps // 1000
        behind = target - self._mj_frames_shown
        t = time.ticks_us()
        # Skipping costs up to one frame's worth of reading (seek + resync),
        # so tolerate up to half a second of drift, then skip it all at once.
        if behind >= max(3, self._fps // 2):
            prof["skipped"] += behind - 1
            self._mj_skip_ahead(behind - 1)
        prof["skip_us"] += time.ticks_diff(time.ticks_us(), t)
        t = time.ticks_us()
        found = self._mj_next_frame()
        prof["read_us"] += time.ticks_diff(time.ticks_us(), t)
        if not found:
            self._check_ended()
            if not self._next_after_end():
                self._finish_ended()
                return
            if not self._mjpeg:
                return  # shuffled to a raw clip: the next tick plays it
            if not self._mj_next_frame():
                raise ValueError("no frames")
        self._mj_frames_shown += 1
        start, end = self._mj_fs, self._mj_fe
        if not self._mj_sized:
            size = jpeg_size(self._mj_buf, start, end) or self._mj_declared
            if not size:
                raise ValueError("no JPEG frame header")
            self._mj_setup_size(size[0], size[1])
        t = time.ticks_us()
        if self._mj_native:
            dsc = self._mj_decode_native(start, end)
            if dsc is None:
                return
        else:
            dsc = self._mj_slot_for(start, end)
        prof["copy_us"] += time.ticks_diff(time.ticks_us(), t)
        self._set_status("")
        t = time.ticks_us()
        self._image.set_src(dsc)
        self._keepalive = None
        self._any_shown = True
        prof["setsrc_us"] += time.ticks_diff(time.ticks_us(), t)
        prof["ticks"] += 1
        self._mj_adapt_period(time.ticks_diff(time.ticks_ms(), tick_start))

    def _mj_decode_native(self, start, end):
        """Decode buffer[start:end] into the RGB565 target that is not on
        screen; returns its descriptor, or None when the frame is bad."""
        target_dsc, target_buf = self._mj_rgb[self._mj_rgb_i]
        try:
            jpegdec.decode(self._mj_mv[start:end], target_buf)
        except Exception as e:
            self._mj_decode_errors += 1
            if self._mj_decode_errors >= _MJPEG_MAX_DECODE_ERRORS:
                raise
            logger.warning("jpegdec failed on a frame: %s", e)
            return None
        self._mj_decode_errors = 0
        self._mj_rgb_i = 1 - self._mj_rgb_i
        return target_dsc

    def _mj_adapt_period(self, work_ms):
        # Frame work happens inside the UI loop, so the timer period follows
        # the smoothed per-tick cost (skipping keeps the clip in real time
        # regardless). A moving average rather than single spikes, or one
        # garbage-collection pause would throttle the whole clip.
        nominal = 1000 // self._fps
        ema = self._mj_work_ema
        ema += (work_ms * 16 - ema) // 4 if ema else work_ms * 16
        self._mj_work_ema = ema
        avg = ema // 16
        # Leave at least a third of every period, and never less than 15 ms,
        # to the rest of the system (touch, the REPL, other apps' timers):
        # ticks that fill the period starve them and can wedge the device.
        period = max(nominal, avg + avg // 2 + 4, avg + 15)
        if period != self._mj_period_ms and self._timer:
            self._mj_period_ms = period
            try:
                self._timer.set_period(period)
            except AttributeError:
                pass

    def _start_companion_audio(self, attempt=0):
        dot = self._clip.rfind(".")
        wav_path = (self._clip[:dot] if dot > 0 else self._clip) + ".wav"
        if not cliptv_common.path_exists(wav_path):
            return
        try:
            prefs = cliptv_common.get_prefs()
            output = cliptv_common.ensure_audio_output(prefs)
            self._audio_player = cliptv_common.play_audio_clip(wav_path, output)
            if self._loop and not self._shuffle:
                self._audio_player.set_repeat(cliptv_common.ENDLESS_REPEAT_COUNT)
        except Exception as e:
            if attempt < cliptv_common.PLAY_RETRIES:
                # Usually the previous clip's audio thread is not gone yet.
                reader_file = self._reader_file

                def retry():
                    # Same clip, still playing?
                    if self._reader_file and self._reader_file is reader_file:
                        self._start_companion_audio(attempt + 1)
                cliptv_common.retry_play_later(retry)
                return
            logger.warning("Could not play companion audio %s: %s", wav_path, e)

    def _next_after_end(self):
        """Handle end of file: shuffle to a new clip, rewind, or finish."""
        if self._loop and self._shuffle:
            # Re-roll a random video (from the scan made when the button was
            # pressed); try a few in case one cannot be opened.
            for _ in range(5):
                next_clip = cliptv_common.pick_random_clip("video", rescan=False)
                if next_clip and self._open_clip(next_clip):
                    return True
            return False
        if self._loop:
            try:
                if self._mjpeg:
                    self._mj_rewind()
                else:
                    self._reader_file.seek(0)
                return True
            except OSError:
                return False
        return False

    def _show_next_frame(self, timer=None):
        if not self._reader_file:
            return
        if self._mjpeg:
            self._show_next_mjpeg_frame()
            return
        buffer = self._buffers[self._buffer_index]
        self._buffer_index = 1 - self._buffer_index
        try:
            bytes_read = self._reader_file.readinto(buffer)
            if bytes_read != len(buffer):
                self._check_ended()
                if not self._next_after_end():
                    self._finish_ended()
                    return
                if self._mjpeg:
                    return  # shuffled to an MJPEG clip: the next tick plays it
                buffer = self._buffers[self._buffer_index]
                self._buffer_index = 1 - self._buffer_index
                bytes_read = self._reader_file.readinto(buffer)
                if bytes_read != len(buffer):
                    # Still short after rewinding/shuffling: corrupt or empty.
                    raise OSError("no complete frame")
        except (OSError, ValueError) as e:
            logger.error("Video read failed for %s: %s", self._clip, e)
            self._fail("Could not play\n%s" % self._clip.rsplit("/", 1)[-1])
            return
        self._set_status("")
        self._image_dsc.data = buffer
        self._image.set_src(self._image_dsc)
        self._keepalive = None
        self._any_shown = True

    def _check_ended(self):
        """At end of file: a clip that never showed a frame has not played,
        it is not a video. Reporting that as a normal end would make a
        looping playlist of such files reopen the player forever. A random
        loop just rolls another clip."""
        if not self._any_shown and not (self._loop and self._shuffle):
            raise ValueError("no frames")

    def _finish_ended(self):
        """Close because the clip played to its end (not because the user left)."""
        VideoPlayerActivity.ended_naturally = True
        self.finish()

    def _fail(self, message):
        """Stop playback and leave a message up until the user goes back."""
        self._halt()
        # A hidden image is not drawn, so nothing reads its (stale) frame.
        self._image.add_flag(lv.obj.FLAG.HIDDEN)
        self._set_status(message)

    def _stop_companion_audio(self):
        if self._audio_player:
            try:
                self._audio_player.stop()
            except Exception:
                pass
            self._audio_player = None

    def _close_reader(self):
        if self._reader_file:
            try:
                self._reader_file.close()
            except Exception:
                pass
            self._reader_file = None

    def _halt(self):
        """Stop the frame timer, the soundtrack and the file."""
        if self._timer:
            self._timer.delete()
            self._timer = None
        self._stop_companion_audio()
        self._close_reader()

    def onStop(self, screen):
        # The screen (and the frame the image shows) can stay visible under
        # whatever slides in over it, so the frame buffers are kept here and
        # only released in onDestroy.
        self._halt()

    def onDestroy(self, screen):
        self._halt()
        self._drop_ring()
        self._buffers = None
        self._image_dsc = None
        self._mj_buf = self._mj_mv = None
        self._mj_rgb = self._mj_rgb_size = None
        self._keepalive = None
