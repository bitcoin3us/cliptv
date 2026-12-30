# ClipTV

A soundboard app for [MicroPythonOS](https://micropythonos.com), part of the
[ZapTV](https://www.zaptv.org) suite alongside ZapTV, BlockTV and ClankerTV: assign
audio and video clips to big colour-coded buttons and play them with a single
tap.

Four sounds are bundled so it plays out of the box (a 1990s phone ring, a dog,
a pig and a cat); add your own from a microSD card.

**Get it from the app store on your MicroPythonOS device, or scan the QR code on
[www.ZapTV.org](https://www.zaptv.org/#cliptv). Its store page is on
[BadgeHub](https://badgehub.eu/page/project/org.zaptv.cliptv).**

## Features

- Grid of soundboard buttons; tap to play, long-press to edit. A bouncing
  equaliser shows which button is playing.
- A button plays a fixed clip, an ordered or shuffled playlist of hand-picked
  clips, or a random action: random audio clip, random video clip, or
  completely random.
- Optional per-button infinite loop: a fixed clip repeats forever; a random
  button keeps rolling a fresh clip each time one finishes. Looping buttons
  show an infinity icon; tap them again, or the stop button, to end it.
- Multiple screens of buttons with prev/next navigation; add screens with the
  + button in the assign-buttons view and remove empty ones with the - button.
- Configurable buttons per screen: 4, 6, 8, 9 or 12.
- Buttons can be renamed, colour-coded (eighteen colours) and assigned to any
  clip, bundled or from the SD card.
- Volume control in the header, remembered between sessions.
- Audio clips: WAV. Video clips: MJPEG (`.mjpeg`) or raw RGB565 (`.rgb565`),
  with an optional companion `.wav` soundtrack of the same basename.
- Leaving the app stops playback. Backing out of a video also ends the
  playlist or random loop it was part of.
- Settings page: assign buttons, buttons per screen, volume, DAC pin
  configuration (2" board), a Help page (buttons, playlists, wiring and
  clip formats) and an About page (versions, credits and licence, laid out
  like the other ZapTV apps').

## Hardware

### Waveshare ESP32-S3-Touch-LCD-3.5

Works out of the box: sound plays through the onboard ES8311 codec and
speaker, and the TF card slot is mounted automatically at `/sdcard` (1-bit
SDMMC on GPIO 11/10/9 with its chip-select on the board's IO expander).

Playback notes for this board: ClipTV keeps the codec and I2S clocks warm for
30 s after a clip so rapid back-to-back presses play without a click (the OS
releases them on idle). MJPEG clips play at close to their declared rate up to
24 fps at 160x120 and 8 fps at 320x240 with the native decoder; raw RGB565
clips are scaled to fill the 480x320 screen and top out around 4 to 6 fps.

### Waveshare ESP32-S3-Touch-LCD-2 with a PCM5102A I2S DAC

All three signal pins are next to each other on the board's header and are
configurable in the app's settings:

| PCM5102A pin | Board pin | Notes                          |
| ------------ | --------- | ------------------------------ |
| VIN          | 3V3       |                                |
| GND          | GND       |                                |
| BCK          | GPIO17    | Bit clock                      |
| LRCK / LCK   | GPIO18    | Word select                    |
| DIN          | GPIO21    | Data (shared with camera I2C: do not use the camera while ClipTV uses the default pins) |
| SCK          | GND       | DAC generates the system clock internally |

Most PCM5102A breakouts also expose FLT, DMP, FMT and XSMT; the common purple
breakout already ties them correctly (FLT/DMP/FMT low, XSMT high). If yours has
them floating: FLT -> GND, DMP -> GND, FMT -> GND (I2S), XSMT -> 3V3.

The TF card slot on this board shares the LCD SPI bus (CLK=39, MOSI=38,
MISO=40, CS=41); ClipTV initialises and mounts it automatically at `/sdcard`.

## Preparing clips

Use a FAT32-formatted microSD card and put clips in `/sdcard/clips/` (any
folder works; the file picker starts there when it exists).

Audio (WAV, 16-bit PCM; mono keeps files small):

```bash
ffmpeg -i input.mp3 -ar 22050 -ac 1 -c:a pcm_s16le clips/airhorn.wav
```

Video comes in two formats. The filename carries the frame rate, and for raw
RGB565 also the dimensions: `<name>_<W>x<H>_<fps>fps.<ext>`. MJPEG reads its
size from the stream, so `<name>_<fps>fps.mjpeg` is enough there (a name
without a frame rate plays at 12 fps).

Files whose name starts with a dot are ignored. macOS writes such companions
(`._dance.wav`) next to every file it copies to a FAT card.

**MJPEG** (`.mjpeg`) is the recommended format: a plain stream of JPEG frames
that the firmware decodes from RAM, so files are 10 to 20 times smaller than
raw video and storage speed stops being the limit. Frames are shown at their
encoded size, centred on the screen, so encode at the size you want to see.
ClipTV keeps a clip in real time by skipping frames when it falls behind, so
encode at a rate the device can sustain. With the native `jpegdec` decoder
module (in MicroPythonOS since 0.20.0, ESP32 boards), decoding costs 5 ms at
160x120 and 17 ms at 320x240, and playback is bound by storage reads instead:
160x120 plays at close to its declared rate up to 24 fps, 320x240 up to about
8 fps (a 24 fps clip plays at 9 to 12 fps). The `-q:v` value trades quality for
size; 5 to 8 is good:

```bash
ffmpeg -i input.mp4 -vf "scale=160:120,fps=15" -c:v mjpeg -q:v 7 -f mjpeg clips/dance_160x120_15fps.mjpeg
ffmpeg -i input.mp4 -vf "scale=320:240,fps=8" -c:v mjpeg -q:v 7 -f mjpeg clips/dance_320x240_8fps.mjpeg
```

Without that module (desktop builds, firmware before 0.20.0) ClipTV falls back
to LVGL's own JPEG decoder, which needs `LV_USE_FS_MEMFS` (also in
MicroPythonOS since 0.20.0) and is much slower: 8 to 12 fps at 160x120, 2 to
4 fps at 320x240. On firmware with neither, the MJPEG video area stays black;
raw RGB565 works everywhere.

**Raw RGB565** (`.rgb565`) needs no decoder (frames stream straight from
storage to the screen) and is scaled up to fill the display, but at about
460 KB/s for 160x120 @ 12 fps it is limited by storage speed:

```bash
ffmpeg -i input.mp4 -vf "scale=160:120,fps=12" -f rawvideo -pix_fmt rgb565le clips/dance_160x120_12fps.rgb565
```

Optional soundtrack for a video clip (same basename, `.wav` extension):

```bash
ffmpeg -i input.mp4 -ar 22050 -ac 1 -c:a pcm_s16le clips/dance_160x120_12fps.wav
```

Raw video is large: keep such clips short or use a big card. MJPEG clips
are small enough to keep many on the card.

The `samples/` folder contains ready-made test clips: the four bundled sounds,
a 3-second tone (`tone3s.wav`) and a bouncing-square video with soundtrack
(`bounce_160x120_12fps.rgb565` + `.wav`). Copy them to the card (or, for
desktop testing, into `internal_filesystem/data/audio/`) and assign them to
buttons.

## Installing

The easiest way is the app store on the device, which also brings updates over
the air.

To copy ClipTV over USB instead: the app lives in `org.zaptv.cliptv/`, a
standard MicroPythonOS app folder. It comes with this repository, or unzip the `.mpk` from the
[releases page](https://github.com/bitcoin3us/cliptv/releases) (it is an
ordinary ZIP file) to get the same folder.

On a device, connected over USB, with
[`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html)
(`pip install mpremote`):

```bash
mpremote cp -r org.zaptv.cliptv :/apps/
```

then reset the device (or run `AppManager.refresh_apps()`).

For desktop development, symlink the app into a MicroPythonOS checkout:

```bash
ln -s "$(pwd)/org.zaptv.cliptv" /path/to/MicroPythonOS/internal_filesystem/apps/
```

On desktop builds the app plays through the host's audio output; the PCM5102A
pin settings only appear when running on ESP32 hardware.

### Package as .mpk

From the repo root, a deterministic package for BadgeHub, built from the
committed tree (so local caches never sneak in) with the licence files
alongside the app:

```bash
v=<version>; out="$PWD/dist/org.zaptv.cliptv_$v.mpk"; stage=$(mktemp -d)
git archive HEAD org.zaptv.cliptv | tar -x -C "$stage"
git archive HEAD LICENSE THIRD_PARTY.md | tar -x -C "$stage/org.zaptv.cliptv"
find "$stage/org.zaptv.cliptv" -exec touch -t 202501010000.00 {} +
(cd "$stage" && (find org.zaptv.cliptv -type d; find org.zaptv.cliptv -type f) | LC_ALL=C sort | TZ=CET zip -X -0 "$out" -@)
cp org.zaptv.cliptv/icon_64x64.png "dist/org.zaptv.cliptv_${v}_64x64.png"
```

## Artwork

The launcher icon (`org.zaptv.cliptv/icon_64x64.png`) and the app store icon
set (`store_icons/`) are generated from `artwork/cliptv-logo.svg`, the ZapTV
family TV mark. The About screen's logo
(`org.zaptv.cliptv/res/cliptv_lockup.png`) is the family lockup: that mark
beside `artwork/cliptv-wordmark.svg`. After changing either SVG, regenerate
them with:

```bash
python3 tools/build_assets.py           # --check only reports what would change
```

It needs `rsvg-convert` (`brew install librsvg`) and Pillow.

## Tests

`tests/test_cliptv_about.py` checks the About screen (content, fit on a
320x240 screen with the longest board name, the back button's corner, the
OS light/dark theme) and the Help page's text. `tests/test_cliptv_playback.py`
checks the parts that have no screen of their own: filename and JPEG header
parsing, hidden files, screen removal, MJPEG framing and frame skipping, a
random loop that mixes video formats, damaged clips, and what leaving the
app or a video does to playback. Both are graphical tests for the
MicroPythonOS desktop build: from a MicroPythonOS checkout with the app
linked in (see Installing), run

```bash
./scripts/test_runner.py /path/to/ClipTV/tests/test_cliptv_about.py /path/to/ClipTV/tests/test_cliptv_playback.py
```

## Licence

ClipTV is free software, released under the [GNU GPL, version 3 or later](LICENSE).

The bundled sounds in `org.zaptv.cliptv/clips/` carry their own licences,
listed with sources and attribution in
[`org.zaptv.cliptv/clips/README.md`](org.zaptv.cliptv/clips/README.md):
the phone ring and cat are CC0, the pig is public domain, and the dog bark is
CC BY-SA 4.0 (Dr. Nono YesMaybe, Wikimedia Commons).
