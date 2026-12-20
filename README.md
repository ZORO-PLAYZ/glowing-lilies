# glowing lilies

Glass-pink lilies drawn entirely with code — as a real-time canvas animation, plus an ASCII-art renderer that can export a 1080×1920 video.

## Live version

**Demo: https://glowing-lilies-mu.vercel.app** (ASCII video page: [/ascii.html](https://glowing-lilies-mu.vercel.app/ascii.html))

Open `index.html`: a single self-contained canvas animation. Three stems grow from the bottom, a light pulse runs up each one, and the buds open into smooth glowing lilies in drifting violet smoke.

## ASCII version

`glowing_lilies.py` renders the same choreography as glowing ASCII art. It only needs the Python standard library for terminal playback; video / PNG export additionally uses [Pillow](https://python-pillow.org/), `ffmpeg` and (optionally) `numpy`.

```bash
python3 glowing_lilies.py                    # live in a terminal
python3 glowing_lilies.py --plain 12.5       # one frame as text
python3 glowing_lilies.py --still 12.5 a.png # one frame as PNG
python3 glowing_lilies.py --video lily.mp4   # 1080x1920 mp4
```

See `ascii.html` for the rendered `glowing_lilies.mp4`.

## Files

- `index.html` — real-time canvas lilies
- `ascii.html` — ASCII video page
- `glowing_lilies.py` — ASCII generator / terminal player / video exporter
- `glowing_lilies.mp4` — 1080×1920, 24 fps, 18 s loop
- `poster.png` — poster frame for the ASCII video
