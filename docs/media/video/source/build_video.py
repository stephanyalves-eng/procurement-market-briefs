"""Render the Procurement Market Briefs portfolio video (1920x1080, 30 fps, H.264 + AAC).

Run from the repository root:

    python docs/media/video/source/build_video.py            # full render
    python docs/media/video/source/build_video.py --stills   # key frames only, for review

Inputs, all committed in the repository: the pages and manifests of editions 2026-10-29 and
2026-11-21 in editions/ (the panel shows the English PNGs, the left column reads the manifests);
the public data files in data/public (the spoken figures are recomputed from them);
.github/workflows/monthly-briefs.yml and briefs/vintage.py (schedule, test step, partial-coverage
line); assets/sa-monogram-1024.png.

Narration: for each scene, narration/scene_<id>.mp3 with its character timings is used when
present (ElevenLabs take). Otherwise a draft clip per cue is made with the Windows System.Speech
voice named by --draft-voice. Timing, subtitles and motion follow the takes.

Needs: Python 3.11+, Pillow, numpy, pandas, imageio-ffmpeg; IBM Plex Sans, IBM Plex Mono and
Newsreader installed (Windows font folders are searched).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import wave
from dataclasses import dataclass, field
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageFont


SRC = Path(__file__).resolve().parent
OUT = SRC.parent
ROOT = SRC.parents[3]
EDITIONS = ROOT / "editions"
PUB = ROOT / "data" / "public"
CACHE = SRC / ".cache"
NARR = SRC / "narration"
FF = imageio_ffmpeg.get_ffmpeg_exe()

W, H, FPS, SR = 1920, 1080, 30, 48000
NAME = "procurement-market-briefs-portfolio"
PROJECT = "Procurement Market Briefs"
REPO = "github.com/stephanyalves-eng/procurement-market-briefs"

# The video is pinned to these editions, so later monthly runs do not change what it shows
EDITION, EARLIER = "2026-11-21", "2026-10-29"
KEYS = ["Aerospace", "Brazil_EV", "Monthly_Procurement", "Monthly_Supplier", "Six_Sigma", "Supplier_Non"]
# GitHub Actions run history (gh run list), not stored in the repository
RUN = "16 Nov 2026  ·  success  ·  6 min"

# SA Design System 2.0 (brief values; text, muted and grid from the design system tokens)
FOREST, SAGE, IVORY, BRONZE = "#06402B", "#8FAF9E", "#F6F3E8", "#C97A3A"
TEXT, MUTED, GRID, APPBG = "#2B2F2E", "#4F615A", "#E2DCCB", "#FBF9F4"
PAGEBG = "#ECE7D9"  # ground behind a brief page in the panel

# timing (seconds)
LEAD, GAP, TAIL, XFADE = 0.4, 0.25, 0.45, 0.4
# narration clean-up: rumble high-pass at 80 Hz, light non-local-means denoise (removes the
# clone's mic hiss in pauses without dulling speech), loudness to -16 LUFS. The denoiser is
# ffmpeg's anlmdn (s=0.0005, p=0.002, r=0.006, m=15) reimplemented in numpy (`nlmeans`), because
# anlmdn in the bundled ffmpeg 9.0.2 crashes intermittently with heap corruption on Windows.
NLM = {"s": 0.0005, "p": 0.002, "r": 0.006, "m": 15.0}


# ----------------------------------------------------------------------------- helpers
def hexrgb(h: str | tuple) -> tuple[int, int, int]:
    if isinstance(h, tuple):
        return h  # type: ignore[return-value]
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def mix(c1: str | tuple, c2: str | tuple, a: float) -> tuple[int, int, int]:
    """Colour c1 blended over c2 with opacity a."""
    a = max(0.0, min(1.0, a))
    x, y = hexrgb(c1), hexrgb(c2)
    return tuple(round(y[i] + (x[i] - y[i]) * a) for i in range(3))  # type: ignore[return-value]


def ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * t * (t * (6 * t - 15) + 10)  # smootherstep


def fade(t: float, t0: float, dur: float = 0.45) -> float:
    return ease((t - t0) / dur)


def lerp(a: float, b: float, e: float) -> float:
    return a + (b - a) * e


def ffpipe(args: list, data: np.ndarray | None) -> bytes:
    """Run ffmpeg with mono float32 PCM on stdin (when data is given) or stdout (when not)."""
    cmd = [FF, "-y", "-hide_banner", "-loglevel", "error"]
    if data is not None:
        cmd += ["-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-", *map(str, args)]
        stdin = data.astype(np.float32).tobytes()
    else:
        cmd += [*map(str, args), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
        stdin = None
    return subprocess.run(cmd, input=stdin, capture_output=True, check=True).stdout


def nlmeans(
    x: np.ndarray,
    s: float = NLM["s"],
    p: float = NLM["p"],
    r: float = NLM["r"],
    m: float = NLM["m"],
) -> np.ndarray:
    """Audio non-local means, as ffmpeg's anlmdn computes it (libavfilter/af_anlmdn.c).

    Each sample becomes a weighted mean of the samples within +/- r seconds whose surrounding
    patch (+/- p seconds) is similar: weight exp(-ssd * sw), sw = 65536 / (4K + 2) / sqrt(s),
    dropped when ssd * sw >= m. Checked against anlmdn's own output on the FlowForge narration:
    correlation 0.99999, residual -52 dB, same pause noise (anlmdn adds an 8 ms delay, this
    does not).
    """
    k, srch = round(p * SR), round(r * SR)
    sw = (65536.0 / (4 * k + 2)) / math.sqrt(s)
    pad = k + srch
    xp = np.concatenate([np.zeros(pad), x.astype(np.float64), np.zeros(pad)])
    n = len(xp)
    num, den = xp.copy(), np.ones(n)
    for d in range(1, srch + 1):
        c = np.concatenate([[0.0], np.cumsum((xp[: n - d] - xp[d:]) ** 2)])
        i = np.arange(k, n - d - k)
        w = np.zeros(n - d)
        ssd = (c[i + k + 1] - c[i - k]) * sw
        w[k : n - d - k] = np.where(ssd < m, np.exp(-np.minimum(ssd, m)), 0.0)
        num[: n - d] += w * xp[d:]
        den[: n - d] += w
        num[d:] += w * xp[: n - d]
        den[d:] += w
    return (num / den)[pad : pad + len(x)].astype(np.float32)


def ffrun(*args: object) -> None:
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", *map(str, args)], check=True)


_FONT_DIRS = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
    Path("C:/Windows/Fonts"),
    Path.home() / ".fonts",
    Path("/usr/share/fonts"),
    Path("/Library/Fonts"),
]
_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def font(file: str, size: int) -> ImageFont.FreeTypeFont:
    key = (file, size)
    if key not in _font_cache:
        for d in _FONT_DIRS:
            hits = list(d.rglob(file)) if d.is_dir() else []
            if hits:
                _font_cache[key] = ImageFont.truetype(str(hits[0]), size)
                break
        else:
            sys.exit(f"Font {file} not found; install IBM Plex Sans/Mono and Newsreader.")
    return _font_cache[key]


def serif(s: int) -> ImageFont.FreeTypeFont:
    return font("Newsreader-Medium.ttf", s)


def serif_i(s: int) -> ImageFont.FreeTypeFont:
    return font("Newsreader-Italic.ttf", s)


def sans(s: int) -> ImageFont.FreeTypeFont:
    return font("IBMPlexSans-Regular.ttf", s)


def sans_m(s: int) -> ImageFont.FreeTypeFont:
    return font("IBMPlexSans-Medium.ttf", s)


def sans_sb(s: int) -> ImageFont.FreeTypeFont:
    return font("IBMPlexSans-SemiBold.ttf", s)


def mono(s: int) -> ImageFont.FreeTypeFont:
    return font("IBMPlexMono-Regular.ttf", s)


def mono_m(s: int) -> ImageFont.FreeTypeFont:
    return font("IBMPlexMono-Medium.ttf", s)


def wrap(text: str, f: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        trial = f"{cur} {w}".strip()
        if f.getlength(trial) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def tracked(d: ImageDraw.ImageDraw, xy, text, f, fill, track=0.12, anchor="l"):
    """Letter-spaced text (mono kickers). anchor: l, m or r on the x axis; y is the top."""
    x, y = xy
    total = sum(f.getlength(c) for c in text) + track * f.size * (len(text) - 1)
    x = x - total / 2 if anchor == "m" else x - total if anchor == "r" else x
    for c in text:
        d.text((x, y), c, font=f, fill=fill)
        x += f.getlength(c) + track * f.size
    return total




# ----------------------------------------------------------------------------- data
def brief_png(edition: str, key: str) -> Path:
    hits = sorted((EDITIONS / edition / "en").glob(f"{key}*.png"))
    if not hits:
        sys.exit(f"editions/{edition}/en: no page {key}*.png")
    return hits[0]


@dataclass
class Facts:
    man: dict  # editions/<EDITION>/manifest.json
    man0: dict  # editions/<EARLIER>/manifest.json
    editions: list[str]  # edition folders up to EDITION
    status: dict  # data/public/sources_status.json
    workflow: str  # .github/workflows/monthly-briefs.yml
    vintage: str  # briefs/vintage.py
    html: dict[str, str]  # English HTML of each brief in EDITION, by key
    aero_g: float  # NCM 8807 imports, Jan-Oct 2026 vs 2025 (recomputed from the Comex Stat file)
    avionics: float  # PPI PCU334511, Oct 2026 vs Oct 2025 (recomputed from the BLS file)
    ev_units: tuple[float, float]  # electrified car units Jan-Oct 2025, 2026 (Comex Stat file)
    ev_china: float  # China share of 2026 units

    def b(self, key: str, first: bool = False) -> dict:
        m = self.man0 if first else self.man
        return next(x for x in m["briefs"]["en"] if x["name"].startswith(key))


EV_NCM = ["870340", "870350", "870360", "870370", "870380"]  # HEV, PHEV, BEV (briefs/ev.py)


def load_facts() -> Facts:
    ed = sorted(p.name for p in EDITIONS.iterdir() if (p / "manifest.json").exists())
    man = lambda e: json.loads((EDITIONS / e / "manifest.json").read_text(encoding="utf-8"))
    html = {
        k: brief_png(EDITION, k).with_suffix(".html").read_text(encoding="utf-8")
        for k in KEYS
    }
    a = pd.read_csv(PUB / "comex_aero_8807_8411.csv")
    a = a[(a.ncm_posicao == 8807) & (a.mes.str[5:].astype(int) <= 10)]
    fob = a.groupby(a.mes.str[:4]).valor_fob_usd.sum()
    ppi = pd.read_csv(PUB / "bls_ppi_aeroespacial_metais_mensal.csv").set_index("mes")
    av = ppi["ppi_avionica_navegacao_PCU334511"]
    e = pd.read_csv(PUB / "comex_auto_8703_8708_8507.csv", dtype={"ncm": str})
    e = e[e.ncm.str[:6].isin(EV_NCM) & (e.mes.str[5:].astype(int) <= 10)]
    u = e.groupby(e.mes.str[:4]).qtd_estatistica.sum()
    e26 = e[e.mes.str[:4] == "2026"]
    return Facts(
        man=man(EDITION),
        man0=man(EARLIER),
        editions=[x for x in ed if x <= EDITION],
        status=json.loads((PUB / "sources_status.json").read_text(encoding="utf-8")),
        workflow=(ROOT / ".github" / "workflows" / "monthly-briefs.yml").read_text(encoding="utf-8"),
        vintage=(ROOT / "briefs" / "vintage.py").read_text(encoding="utf-8"),
        html=html,
        aero_g=fob["2026"] / fob["2025"] - 1,
        avionics=av["2026-10"] / av["2025-10"] - 1,
        ev_units=(u["2025"], u["2026"]),
        ev_china=e26[e26.pais_origem == "China"].qtd_estatistica.sum() / e26.qtd_estatistica.sum(),
    )


def check_narration(f: Facts) -> None:
    """The narration states these figures in words; stop if the data no longer supports them."""
    aero, aero0, ev = f.b("Aerospace"), f.b("Aerospace", True), f.b("Brazil_EV")
    wf = f.workflow
    synth = ["Monthly_Procurement", "Monthly_Supplier", "Six_Sigma", "Supplier_Non"]
    checks = {
        "three public sources: BCB, BLS, Comex Stat (sources_status.json)": set(f.status)
        == {"bcb", "bls", "comex"},
        "each month: cron on the 16th at 11:23 UTC (on screen)": '"23 11 16 * *"' in wf,
        "runs the tests before the build": 0 < wf.index("pytest") < wf.index("run_edition.py"),
        "commits a new edition": 'git commit -m "Edition' in wf,
        "English and Portuguese, six briefs each": set(f.man["briefs"]) == {"en", "pt"}
        and len(f.man["briefs"]["en"]) == len(f.man["briefs"]["pt"]) == 6,
        "when a source is late, the page says so (partial-coverage line)": "Partial coverage: "
        in f.vintage,
        "aircraft parts imports up 11.5% (manifest and Comex Stat file)": abs(aero["g"] - 11.5)
        < 0.06
        and round(f.aero_g * 100, 1) == 11.5,
        "U.S. avionics producer prices up 22.6% (manifest and BLS file)": round(
            aero["avionics_ppi"], 1
        )
        == 22.6
        and round(f.avionics * 100, 1) == 22.6,
        "29 Oct edition on screen: +11.1%, +17.2%, PTAX 5.3420": round(aero0["g"], 1) == 11.1
        and round(aero0["avionics_ppi"], 1) == 17.2
        and aero0["usd"] == 5.342,
        "21 Nov edition on screen: PTAX 5.6518": aero["usd"] == 5.6518,
        "actions: index-linked avionics renewals and a fresh look at FX assumptions": (
            "index-linked" in f.html["Aerospace"]
            and "stronger BRL no longer holds" in f.html["Aerospace"]
        ),
        "EV: electrified car imports up 165% (manifest and Comex Stat file)": round(ev["growth"])
        == 165
        and round((f.ev_units[1] / f.ev_units[0] - 1) * 100) == 165,
        "EV: 476k units on screen": round(ev["units"] / 1000) == 476
        and round(f.ev_units[1] / 1000) == 476,
        "EV: ninety-three percent from China": round(ev["china"]) == 93
        and round(f.ev_china * 100) == 93,
        "four companion reports run on labeled synthetic data": all(
            "ynthetic data" in f.html[k] for k in synth
        )
        and not any("Synthetic data" in f.html[k] for k in ("Aerospace", "Brazil_EV")),
        "five editions archived up to the one shown (on screen)": len(f.editions) == 5,
    }
    bad = [k for k, ok in checks.items() if not ok]
    if bad:
        sys.exit(f"Narration no longer matches the data: {bad}")
    print(f"narration figures verified against the data ({len(checks)} checks)")


# ----------------------------------------------------------------------------- audio
def draft_tts(text: str, voice: str, rate: int) -> Path:
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:16]
    out = CACHE / f"tts_{key}.wav"
    if out.exists():
        return out
    CACHE.mkdir(exist_ok=True)
    txt = CACHE / f"tts_{key}.txt"
    txt.write_text(text, encoding="utf-8")
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.SelectVoice('{voice}');$s.Rate={rate};"
        f"$s.SetOutputToWaveFile('{out}');"
        f"$s.Speak([IO.File]::ReadAllText('{txt}'));$s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    return out


def decode(path: Path) -> np.ndarray:
    """Decode any audio file to 48 kHz mono float32 (cached)."""
    key = hashlib.sha1(f"{path}|{path.stat().st_mtime_ns}".encode()).hexdigest()[:16]
    wav = CACHE / f"pcm_{key}.wav"
    if not wav.exists():
        CACHE.mkdir(exist_ok=True)
        ffrun("-i", path, "-ac", 1, "-ar", SR, "-sample_fmt", "s16", wav)
    with wave.open(str(wav)) as w:
        return (
            np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        )


def edge_fades(a: np.ndarray, ms: float = 25) -> np.ndarray:
    """Short raised-cosine fades so no clip starts or stops on a non-zero sample."""
    n = min(int(SR * ms / 1000), len(a) // 2)
    if n:
        r = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n, dtype=np.float32))
        a = a.copy()
        a[:n] *= r
        a[-n:] *= r[::-1]
    return a


def trim_quiet(a: np.ndarray, thr_db: float = -50, pad: float = 0.12) -> np.ndarray:
    """Trim leading/trailing silence with a low threshold and a generous pad (draft clips)."""
    loud = np.flatnonzero(np.abs(a) > 10 ** (thr_db / 20))
    if len(loud):
        p = int(pad * SR)
        a = a[max(0, loud[0] - p) : loud[-1] + p]
    return edge_fades(a)


@dataclass
class Cue:
    id: str
    text: str
    caption: str
    start: float = 0.0
    end: float = 0.0
    show_end: float = 0.0  # subtitle end: 0.15 s after speech, never past the next cue


@dataclass
class Scene:
    id: str
    cues: list[Cue]
    start: float = 0.0
    end: float = 0.0
    segments: list[tuple[float, np.ndarray]] = field(default_factory=list)
    words: list[tuple[str, float]] = field(default_factory=list)  # (word, absolute start)

    def c(self, i: int) -> float:
        """Start time of the scene's i-th cue, relative to the scene."""
        return self.cues[i].start - self.start

    def w(self, word: str, n: int = 0) -> float:
        """Start of the n-th spoken word beginning with `word`, relative to the scene."""
        hits = [t for w, t in self.words if w.lower().startswith(word.lower())]
        if len(hits) <= n:
            sys.exit(f"Scene {self.id}: no word {word!r} (#{n}) in the narration.")
        return hits[n] - self.start


def scene_text(scene: dict) -> str:
    return " ".join(c["text"] for c in scene["cues"])


def recorded_label() -> str:
    meta = NARR / "voice.json"
    if meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        return f"{m['provider']} voice '{m['voice']}' ({m['model_id']}, one take per scene)"
    return "recorded takes"


def elevenlabs_takes(
    voice_name: str, model: str, stability: float, similarity: float, speed: float
) -> None:
    """Write narration/scene_<id>.mp3 and its character timings for scenes that have no take yet.

    One continuous take per scene keeps the prosody natural; the character timestamps place the
    subtitles. The API key is read from ELEVENLABS_API_KEY and never stored. Delete a scene's
    .mp3 and .json to regenerate it.
    """
    import base64
    import urllib.error
    import urllib.request

    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        sys.exit("Set ELEVENLABS_API_KEY in this shell to generate ElevenLabs narration.")
    hdr = {
        "xi-api-key": key,
        "Content-Type": "application/json",
        "User-Agent": "portfolio-video/1.0",
    }

    def call(req):
        try:
            with urllib.request.urlopen(req) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            sys.exit(
                f"ElevenLabs {e.code} on {req.full_url.split('?')[0]}: "
                f"{e.read().decode(errors='replace')[:500]}"
            )

    voices = json.loads(
        call(urllib.request.Request("https://api.elevenlabs.io/v1/voices", headers=hdr))
    )["voices"]
    match = [v for v in voices if v["name"].strip().lower() == voice_name.strip().lower()]
    if not match:
        sys.exit(f"Voice {voice_name!r} not found. Voices: {[v['name'] for v in voices]}")
    vid = match[0]["voice_id"]
    scenes = json.loads((SRC / "narration.json").read_text(encoding="utf-8"))["scenes"]
    texts = [scene_text(sc) for sc in scenes]
    NARR.mkdir(exist_ok=True)
    settings = {
        "stability": stability,
        "similarity_boost": similarity,
        "style": 0.0,
        "use_speaker_boost": False,
        "speed": speed,
    }
    for i, sc in enumerate(scenes):
        mp3, js = NARR / f"scene_{sc['id']}.mp3", NARR / f"scene_{sc['id']}.json"
        if mp3.exists() and js.exists():
            continue
        body = {
            "text": texts[i],
            "model_id": model,
            "voice_settings": settings,
            "previous_text": texts[i - 1] if i else None,
            "next_text": texts[i + 1] if i + 1 < len(texts) else None,
        }
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}/with-timestamps?output_format=mp3_44100_128"
        res = json.loads(
            call(
                urllib.request.Request(
                    url, data=json.dumps(body).encode(), headers=hdr, method="POST"
                )
            )
        )
        mp3.write_bytes(base64.b64decode(res["audio_base64"]))
        js.write_text(
            json.dumps({"text": texts[i], "alignment": res["alignment"]}), encoding="utf-8"
        )
        print(f"  ElevenLabs take for scene {sc['id']} written")
    (NARR / "voice.json").write_text(
        json.dumps(
            {
                "provider": "ElevenLabs",
                "voice": voice_name,
                "model_id": model,
                **settings,
                "takes": "one per scene, with character timestamps",
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def build_timeline(voice: str, rate: int) -> tuple[list[Scene], float, str]:
    spec = json.loads((SRC / "narration.json").read_text(encoding="utf-8"))
    scenes, t, sources = [], 0.0, set()
    for s in spec["scenes"]:
        cues = [Cue(c["id"], c["text"], c.get("caption", c["text"])) for c in s["cues"]]
        sc = Scene(s["id"], cues, start=t)
        t += LEAD
        mp3, js = NARR / f"scene_{s['id']}.mp3", NARR / f"scene_{s['id']}.json"
        if mp3.exists() and js.exists():
            sources.add(recorded_label())
            al = json.loads(js.read_text(encoding="utf-8"))
            text, st, en = (
                al["text"],
                al["alignment"]["character_start_times_seconds"],
                al["alignment"]["character_end_times_seconds"],
            )
            if text != scene_text(s):
                sys.exit(
                    f"Scene {s['id']}: narration.json changed; "
                    f"delete {mp3.name} and {js.name} to regenerate."
                )
            audio = decode(mp3)
            t0 = max(0.0, st[0] - 0.15)
            t1 = min(len(audio) / SR, en[-1] + 0.35)
            seg = edge_fades(audio[int(t0 * SR) : int(t1 * SR)], 30)
            pos = 0
            for cue, c in zip(cues, s["cues"], strict=True):
                i = text.index(c["text"], pos)
                j = i + len(c["text"]) - 1
                pos = j + 1
                cue.start, cue.end = t + st[i] - t0, t + en[j] - t0
            for m in re.finditer(r"[\w$'-]+", text):
                sc.words.append((m[0], t + st[m.start()] - t0))
            sc.segments.append((t, seg))
            t += len(seg) / SR
        else:
            for cue, c in zip(cues, s["cues"], strict=True):
                rec = next(
                    (p for e in ("wav", "mp3", "m4a") if (p := NARR / f"{c['id']}.{e}").exists()),
                    None,
                )
                sources.add("recorded clips" if rec else f"draft ({voice})")
                seg = trim_quiet(decode(rec or draft_tts(c["text"], voice, rate)))
                cue.start, cue.end = t + 0.1, t + len(seg) / SR - 0.1
                for m in re.finditer(r"[\w$'-]+", c["text"]):
                    k = m.start() / max(1, len(c["text"]))
                    sc.words.append((m[0], cue.start + k * (cue.end - cue.start)))
                sc.segments.append((t, seg))
                t += len(seg) / SR + GAP
            t -= GAP
        t += TAIL + float(s.get("hold", 0))
        sc.end = t
        scenes.append(sc)
    allc = [c for sc in scenes for c in sc.cues]
    for c, nxt in zip(allc, [*allc[1:], None], strict=True):
        c.show_end = c.end + 0.15 if nxt is None else min(c.end + 0.15, nxt.start - 0.04)
    return scenes, t, " + ".join(sorted(sources))


def write_narration(scenes: list[Scene], total: float) -> Path:
    buf = np.zeros(int(math.ceil(total * SR)) + SR, dtype=np.float32)
    for s in scenes:
        for t, seg in s.segments:
            i = int(round(t * SR))
            buf[i : i + len(seg)] += seg
    pcm = (np.clip(buf[: int(total * SR)], -1, 1) * 32767).astype(np.int16)
    out = CACHE / "narration_raw.wav"
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    clean = CACHE / "narration.wav"
    hp = ffpipe(["-i", out, "-af", "highpass=f=80"], None)
    den = nlmeans(np.frombuffer(hp, np.float32))
    ffpipe(["-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", SR, "-c:a", "pcm_s16le", clean], den)
    return clean


def ts(t: float, sep: str) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02}{sep}{ms:03}"


def write_subtitles(scenes: list[Scene]) -> None:
    """SRT and VTT: at most two lines of about 46 characters; longer cues are split in time."""
    import textwrap

    srt, vtt, n = [], ["WEBVTT", ""], 0
    for c in (c for s in scenes for c in s.cues):
        lines = textwrap.wrap(c.caption, 46, break_on_hyphens=False)
        if len(lines) > 1:  # balance the lines so none is a lone short word
            k, wdt = len(lines), math.ceil(len(c.caption) / len(lines))
            while len(lines := textwrap.wrap(c.caption, wdt, break_on_hyphens=False)) > k:
                wdt += 1
        chunks = [lines[i : i + 2] for i in range(0, len(lines), 2)]
        total = sum(len(" ".join(ch)) for ch in chunks)
        t0, span = c.start, c.show_end - c.start
        for ch in chunks:
            t1 = t0 + span * len(" ".join(ch)) / total
            n += 1
            srt += [str(n), f"{ts(t0, ',')} --> {ts(t1, ',')}", *ch, ""]
            vtt += [f"{ts(t0, '.')} --> {ts(t1, '.')}", *ch, ""]
            t0 = t1
    (OUT / f"{NAME}.en.srt").write_text("\n".join(srt), encoding="utf-8")
    (OUT / f"{NAME}.en.vtt").write_text("\n".join(vtt), encoding="utf-8")



# ----------------------------------------------------------------------------- visuals
_img_cache: dict[str, Image.Image] = {}
PAD = 800


LOGO = Image.open(SRC / "assets" / "sa-monogram-1024.png").convert("RGBA")
LOGO = LOGO.crop(LOGO.getbbox())
_logo_cache: dict[int, Image.Image] = {}


def logo(h: int) -> Image.Image:
    if h not in _logo_cache:
        _logo_cache[h] = LOGO.resize((round(LOGO.width * h / LOGO.height), h), Image.LANCZOS)
    return _logo_cache[h]


# panel (image viewport) geometry: 16:9, like the 1440x810 screenshots
PX, PY, PW, PH = 688, 190, 1136, 639
LX, LW = 96, 520  # left text column
FULL = None  # set below: the whole screenshot


@dataclass
class Cam:
    cx: float
    cy: float
    w: float


FULL = Cam(720, 405, 1440)


def cam_at(a: Cam, b: Cam, e: float) -> Cam:
    return Cam(lerp(a.cx, b.cx, e), lerp(a.cy, b.cy, e), lerp(a.w, b.w, e))


def cam_path(t: float, keys: list[tuple[float, Cam]], dur: float = 1.2) -> Cam:
    """Eased moves: keys are (start time, camera); each move lasts `dur` seconds."""
    cam = keys[0][1]
    for t0, nxt in keys[1:]:
        cam = cam_at(cam, nxt, ease((t - t0) / dur))
    return cam


def panel_view(name: str, cam: Cam, hl: list[tuple[tuple, float]]) -> Image.Image:
    """Image viewport with highlight boxes given in source pixels and opacity."""
    src = source(name)
    h = cam.w * PH / PW
    x0, y0 = cam.cx - cam.w / 2 + PAD, cam.cy - h / 2 + PAD
    view = src.resize((PW, PH), Image.BICUBIC, box=(x0, y0, x0 + cam.w, y0 + h))
    if any(a > 0 for _, a in hl):
        ov = Image.new("RGBA", (PW, PH), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        k = PW / cam.w
        for (bx0, by0, bx1, by1), a in hl:
            if a <= 0:
                continue
            r = [(bx0 + PAD - x0) * k - 6, (by0 + PAD - y0) * k - 6]
            r += [(bx1 + PAD - x0) * k + 6, (by1 + PAD - y0) * k + 6]
            od.rounded_rectangle(r, radius=10, outline=(*hexrgb(BRONZE), round(255 * a)), width=5)
        view = Image.alpha_composite(view.convert("RGBA"), ov).convert("RGB")
    return view


def put_panel(img: Image.Image, view: Image.Image, label: str) -> None:
    img.paste(view, (PX, PY))
    d = ImageDraw.Draw(img)
    d.rectangle((PX - 1, PY - 1, PX + PW, PY + PH), outline=GRID, width=1)
    d.text((PX + PW, PY + PH + 12), label, font=mono(15), fill=MUTED, anchor="ra")


def chrome(img: Image.Image, d: ImageDraw.ImageDraw) -> None:
    lg = logo(46)
    img.paste(lg, (LX, 52), lg)
    x = LX + lg.width + 18
    d.text((x, 50), PROJECT, font=sans_sb(23), fill=FOREST)
    tracked(d, (x, 82), "SIGNAL & STRUCTURE", mono(15), MUTED, 0.18)
    label, f = "PUBLIC DATA  ·  SYNTHETIC REPORTS LABELED", mono_m(16)
    wch = f.getlength(label) + 0.16 * 16 * (len(label) - 1) + 40
    d.rounded_rectangle((W - 96 - wch, 56, W - 96, 92), radius=18, outline=FOREST, width=2)
    tracked(d, (W - 96 - wch / 2, 64), label, f, FOREST, 0.16, anchor="m")


def kicker(d, t, t0, num, label, y=210):
    a = fade(t, t0)
    tracked(d, (LX, y), f"{num}  {label}", mono_m(18), mix(BRONZE, IVORY, a), 0.2)


def text_block(d, t, t0, xy, text, f, color, width, lh=1.22, rise=14):
    a = fade(t, t0, 0.5)
    if a <= 0:
        return xy[1]
    x, y = xy
    y += (1 - a) * rise
    for line in wrap(text, f, width):
        d.text((x, y), line, font=f, fill=mix(color, IVORY, a))
        y += f.size * lh
    return y


def stat(d, t, t0, x, y, value, label, color=FOREST, size=64, width=LW):
    a = fade(t, t0, 0.5)
    if a <= 0:
        return
    y += (1 - a) * 12
    d.text((x, y), value, font=serif(size), fill=mix(color, IVORY, a))
    yy = y + size * 1.08
    for line in wrap(label, sans(21), width):
        d.text((x, yy), line, font=sans(21), fill=mix(MUTED, IVORY, a))
        yy += 28


_bal: dict[str, list[str]] = {}


def balanced(text: str, f: ImageFont.FreeTypeFont, width: int) -> list[str]:
    """Wrap to the fewest lines, then narrow the width so the lines come out even."""
    if text not in _bal:
        lines = wrap(text, f, width)
        w = width
        while len(lines) > 1 and len(wrap(text, f, w - 20)) == len(lines):
            w -= 20
        _bal[text] = wrap(text, f, w)
    return _bal[text]


def caption(d: ImageDraw.ImageDraw, scenes: list[Scene], T: float) -> None:
    for s in scenes:
        for c in s.cues:
            if c.start - 0.05 <= T <= c.show_end:
                a = min(fade(T, c.start - 0.05, 0.12), 1 - fade(T, c.show_end - 0.12, 0.12))
                f = sans_m(36)
                lines = balanced(c.caption, f, 1500)
                y = 1012 - len(lines) * 46
                for ln in lines:
                    d.text((W / 2, y), ln, font=f, fill=mix(FOREST, IVORY, a), anchor="ma")
                    y += 46
                return


def card(d, box, a: float) -> None:
    d.rectangle(box, fill=mix(APPBG, IVORY, a), outline=mix(GRID, IVORY, a))


def pct(v: float, nd: int = 1) -> str:
    return f"{v * 100:.{nd}f}%"



# ----------------------------------------------------------------------------- scenes
def thumb(key: str, w: int) -> Image.Image:
    k = f"thumb|{key}|{w}"
    if k not in _img_cache:
        im = Image.open(brief_png(EDITION, key)).convert("RGB")
        _img_cache[k] = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
    return _img_cache[k]


GRID6 = [
    ("Aerospace", "Aerospace market", "PUBLIC"),
    ("Brazil_EV", "Brazil EV supply chain", "PUBLIC"),
    ("Monthly_Procurement", "Procurement KPIs", "SYNTHETIC"),
    ("Monthly_Supplier", "Supplier quality", "SYNTHETIC"),
    ("Six_Sigma", "Six Sigma quality", "SYNTHETIC"),
    ("Supplier_Non", "Non-conformances", "SYNTHETIC"),
]


def page_grid(img, d, t, t0, step=0.16) -> None:
    """The six English pages of the edition, labeled public or synthetic."""
    tw, gx, gy = 178, 44, 18
    th = thumb("Aerospace", tw).height
    x0 = PX + (PW - 3 * tw - 2 * gx) / 2
    for i, (key, name, tag) in enumerate(GRID6):
        a = fade(t, t0 + i * step, 0.5)
        if a <= 0:
            continue
        r, c = divmod(i, 3)
        x = round(x0 + c * (tw + gx))
        y = round(PY + 4 + r * (th + 58 + gy) + (1 - a) * 16)
        im = thumb(key, tw)
        d.rectangle((x + 4, y + 5, x + tw + 4, y + th + 5), fill=mix(GRID, IVORY, a))
        img.paste(Image.blend(Image.new("RGB", im.size, hexrgb(IVORY)), im, a), (x, y))
        d.rectangle((x - 1, y - 1, x + tw, y + th), outline=mix(GRID, IVORY, a))
        d.text((x, y + th + 12), name, font=sans_m(17), fill=mix(TEXT, IVORY, a))
        col = FOREST if tag == "PUBLIC" else BRONZE
        tracked(d, (x, y + th + 36), tag, mono_m(13), mix(col, IVORY, a), 0.16)


def sc_problem(img, d, s: Scene, t, f: Facts):
    chrome(img, d)
    kicker(d, t, 0.1, "01", "THE PROBLEM")
    y = text_block(d, t, 0.25, (LX, 262), "Market data,", serif(60), FOREST, 900, 1.1)
    y = text_block(d, t, s.c(1) - 0.3, (LX, y), "one page,", serif(60), FOREST, 900, 1.1)
    text_block(d, t, s.c(1) - 0.1, (LX, y), "every month.", serif_i(60), BRONZE, 900, 1.1)
    text_block(
        d, t, s.c(1) + 0.3, (LX, 560),
        "Six one-page briefs per edition, each answering one sourcing question and ending "
        "with actions. English and Portuguese, from the same code.",
        sans(23), MUTED, LW, 1.4,
    )
    page_grid(img, d, t, s.w("scattered") - 0.2)
    a = fade(t, s.w("English"))
    if a > 0:
        tracked(
            d, (PX + PW, PY + PH + 12), f"EDITION {EDITION}  ·  EN + PT",
            mono(15), mix(MUTED, IVORY, a), 0.12, anchor="r",
        )


SOURCES = [
    (
        "01  BCB · BRAZIL",
        "Exchange rates and inflation",
        "Banco Central do Brasil, SGS API: USD and EUR PTAX selling rates, daily, and the IPCA "
        "consumer price index, monthly.",
        ["SGS 1 · 21619 · 433", "daily PTAX", "aerospace, EV, FX context"],
    ),
    (
        "02  BLS · UNITED STATES",
        "Producer price indexes",
        "U.S. Bureau of Labor Statistics, API v2: PPI for avionics, aircraft parts and engines. "
        "Revised for four months after release.",
        ["PCU334511 · 336413 · 336412", "monthly, mid-month", "aerospace brief"],
    ),
    (
        "03  COMEX STAT · MDIC",
        "Imports by NCM code",
        "Brazil's foreign trade statistics: FOB USD, weight and units by country of origin, for "
        "aircraft, vehicle and battery headings.",
        ["8807 · 8411 · 8703 · 8708 · 8507", "monthly, early month", "aerospace and EV briefs"],
    ),
]


def cards3(d, t, starts, items, top=PY, height=PH, gap=28) -> None:
    cw = (PW - 2 * gap) / 3
    for i, (k, title, body, foot) in enumerate(items):
        a = fade(t, starts[i], 0.55)
        if a <= 0:
            continue
        x = PX + i * (cw + gap)
        y = top + (1 - a) * 22
        card(d, (x, y, x + cw, y + height), a)
        tracked(d, (x + 26, y + 28), k, mono_m(16), mix(BRONZE, IVORY, a), 0.16)
        yy = y + 64
        for ln in wrap(title, serif(32), cw - 52):
            d.text((x + 26, yy), ln, font=serif(32), fill=mix(FOREST, IVORY, a))
            yy += 38
        yy += 10
        for ln in wrap(body, sans(19), cw - 52):
            d.text((x + 26, yy), ln, font=sans(19), fill=mix(MUTED, IVORY, a))
            yy += 27
        by = y + height - 140
        d.line((x + 26, by - 18, x + cw - 26, by - 18), fill=mix(GRID, IVORY, a))
        for j, ln in enumerate(foot):
            fnt = mono(17) if j < 2 else sans_m(18)
            d.text((x + 26, by + j * 34), ln, font=fnt, fill=mix(FOREST if j < 2 else TEXT, IVORY, a))


def tag_rows(d, t, rows, y0, step=52, tagw=150) -> None:
    colors = {"AUTOMATED": FOREST, "PUBLIC": FOREST, "MANUAL": BRONZE, "SYNTHETIC": BRONZE,
              "NOT CLAIMED": MUTED}
    for i, (tag, txt, t0) in enumerate(rows):
        a = fade(t, t0)
        if a <= 0:
            continue
        y = y0 + i * step
        tracked(d, (LX, y + 3), tag, mono_m(15), mix(colors[tag], IVORY, a), 0.16)
        yy = y
        for ln in wrap(txt, sans(21), LW - tagw):
            d.text((LX + tagw, yy), ln, font=sans(21), fill=mix(TEXT, IVORY, a))
            yy += 28


def sc_sources(img, d, s: Scene, t, f: Facts):
    chrome(img, d)
    kicker(d, t, 0.1, "02", "DATA SOURCES")
    text_block(d, t, 0.2, (LX, 262), "Three public APIs, read every month.", serif(46), FOREST, LW)
    t1 = s.w("imports") + 0.5
    tag_rows(
        d, t,
        [
            ("AUTOMATED", "Download, metrics, charts, text, PDF, commit", t1),
            ("MANUAL", "EV duty schedule, coded from Gecex decisions", t1 + 0.35),
            ("MANUAL", "Optional note on the event behind an FX move", t1 + 0.7),
            ("SYNTHETIC", "Four companion reports, labeled on the page", t1 + 1.05),
        ],
        440, 62,
    )
    cards3(d, t, [s.w("central") - 0.2, s.w("producer") - 0.2, s.w("Brazilian") - 0.2], SOURCES)
    a = fade(t, s.w("Three"))
    if a > 0:
        d.text((PX + PW, PY + PH + 12), "PIPELINE/FETCH_PUBLIC.PY  ·  DATA/PUBLIC/",
               font=mono(15), fill=mix(MUTED, IVORY, a), anchor="ra")


STAGES = [
    ("01  TEST", "pytest", "Cutoff view, stability of past months and data vintage.", "tests/"),
    ("02  FETCH", "Public APIs", "BCB, BLS and Comex Stat. Each source fails soft and is logged.",
     "fetch_public.py"),
    ("03  BUILD", "Six briefs, EN + PT", "Every figure and sentence computed; A4 pages rendered "
     "with Playwright.", "briefs/*.py"),
    ("04  PUBLISH", "Commit the edition", "HTML, PDF and PNG per brief, a manifest and a "
     "workflow artifact.", "editions/<date>/"),
]


def sc_pipeline(img, d, s: Scene, t, f: Facts):
    chrome(img, d)
    kicker(d, t, 0.1, "03", "AUTOMATION")
    text_block(d, t, 0.2, (LX, 262), "Scheduled, tested, fail-soft.", serif(46), FOREST, LW)
    stat(d, t, s.w("Each") , LX, 410, "16th", "of every month, 11:23 UTC, by the cron in "
         ".github/workflows/monthly-briefs.yml", size=72)
    stat(d, t, s.w("commits") - 0.2, LX, 620, "12 PDFs", "per edition: six briefs in two "
         "languages, each also as HTML and PNG", size=72)
    # stage cards
    gap, ch = 22, 318
    cw = (PW - 3 * gap) / 4
    starts = [s.w("tests") - 0.25, s.w("fetches") - 0.25, s.w("data") + 0.1, s.w("commits") - 0.25]
    for i, (k, title, body, foot) in enumerate(STAGES):
        a = fade(t, starts[i], 0.5)
        if a <= 0:
            continue
        x = PX + i * (cw + gap)
        y = PY + (1 - a) * 18
        card(d, (x, y, x + cw, y + ch), a)
        tracked(d, (x + 22, y + 24), k, mono_m(15), mix(BRONZE, IVORY, a), 0.16)
        d.text((x + 22, y + 56), title, font=serif(28), fill=mix(FOREST, IVORY, a))
        yy = y + 106
        for ln in wrap(body, sans(18), cw - 44):
            d.text((x + 22, yy), ln, font=sans(18), fill=mix(MUTED, IVORY, a))
            yy += 25
        d.line((x + 22, y + ch - 58, x + cw - 22, y + ch - 58), fill=mix(GRID, IVORY, a))
        d.text((x + 22, y + ch - 42), foot, font=mono(16), fill=mix(FOREST, IVORY, a))
        if i:
            ax, ay, ac = x - gap / 2, y + ch / 2, mix(BRONZE, IVORY, a)
            d.polygon([(ax + 5, ay), (ax - 4, ay - 8), (ax - 4, ay + 8)], fill=ac)
    # schedule and run history
    y0 = PY + ch + 26
    a = fade(t, s.w("Each"), 0.5)
    if a > 0:
        card(d, (PX, y0, PX + 470, PY + PH), a)
        tracked(d, (PX + 24, y0 + 24), "SCHEDULE", mono_m(15), mix(MUTED, APPBG, a), 0.16)
        d.text((PX + 24, y0 + 58), 'cron: "23 11 16 * *"', font=mono_m(22), fill=mix(FOREST, APPBG, a))
        d.text((PX + 24, y0 + 98), "also on demand (workflow_dispatch)", font=sans(19),
               fill=mix(MUTED, APPBG, a))
        d.line((PX + 24, y0 + 140, PX + 446, y0 + 140), fill=mix(GRID, APPBG, a))
        tracked(d, (PX + 24, y0 + 158), "LAST SCHEDULED RUN", mono_m(15), mix(MUTED, APPBG, a), 0.16)
        d.text((PX + 24, y0 + 190), RUN, font=sans_m(20), fill=mix(TEXT, APPBG, a))
    # data vintage
    b = fade(t, s.c(1) - 0.1, 0.5)
    if b > 0:
        x0 = PX + 494
        card(d, (x0, y0, PX + PW, PY + PH), b)
        tracked(d, (x0 + 24, y0 + 24), "DATA VINTAGE  ·  MANIFEST.JSON", mono_m(15),
                mix(MUTED, APPBG, b), 0.16)
        x = x0 + 24
        for j, st in enumerate(["current", "carried_forward", "fetch_failed", "skipped"]):
            c = fade(t, s.c(1) + 0.1 + j * 0.15, 0.4) * b
            w = mono(18).getlength(st) + 26
            col = FOREST if j == 0 else BRONZE
            d.rounded_rectangle((x, y0 + 58, x + w, y0 + 92), radius=16, outline=mix(col, APPBG, c), width=2)
            d.text((x + 13, y0 + 63), st, font=mono(18), fill=mix(col, APPBG, c))
            x += w + 12
        c = fade(t, s.w("says") - 0.1, 0.5) * b
        yy = y0 + 128
        for ln in wrap("“Partial coverage: BLS PPI through Sep 2026 (Oct 2026 not yet available).”",
                       serif_i(27), PW - 494 - 48):
            d.text((x0 + 24, yy), ln, font=serif_i(27), fill=mix(FOREST, APPBG, c))
            yy += 34
        d.text((x0 + 24, yy + 10), "Example source line from the README: a late series is named on the page.",
               font=sans(18), fill=mix(MUTED, APPBG, c))


# ---- brief pages in the panel (900 x 1273 PNGs, padded so the camera can frame a whole page)
PAGES = {
    "aero0": lambda: brief_png(EARLIER, "Aerospace"),
    "aero": lambda: brief_png(EDITION, "Aerospace"),
    "ev": lambda: brief_png(EDITION, "Brazil_EV"),
    "proc": lambda: brief_png(EDITION, "Monthly_Procurement"),
}
PAGE_FULL = Cam(450, 636, 2400)
TOP = Cam(450, 253, 900)


def source(name: str) -> Image.Image:
    """A brief page on a neutral ground, with a thin edge, padded for the camera."""
    if name not in _img_cache:
        im = Image.open(PAGES[name]()).convert("RGB")
        bg = Image.new("RGB", (im.width + 2 * PAD, im.height + 2 * PAD), hexrgb(PAGEBG))
        dd = ImageDraw.Draw(bg)
        dd.rectangle((PAD + 5, PAD + 7, PAD + im.width + 5, PAD + im.height + 7), fill=mix(GRID, PAGEBG, 0.9))
        bg.paste(im, (PAD, PAD))
        dd.rectangle((PAD - 1, PAD - 1, PAD + im.width, PAD + im.height), outline=GRID)
        _img_cache[name] = bg
    return _img_cache[name]


def compare_rows(d, t, f: Facts, t0, hot) -> None:
    a0, a1 = f.b("Aerospace", True), f.b("Aerospace")
    rows = [
        ("Aircraft parts imports, YTD", f"+{a0['g']:.1f}%", f"+{f.aero_g * 100:.1f}%", hot[0]),
        ("U.S. avionics PPI, 12 months", f"+{a0['avionics_ppi']:.1f}%", f"+{a1['avionics_ppi']:.1f}%", hot[1]),
        ("USD/BRL PTAX", f"{a0['usd']:.4f}", f"{a1['usd']:.4f}", None),
    ]
    a = fade(t, t0)
    if a <= 0:
        return
    y = 430
    tracked(d, (LX + 330, y), "29 OCT", mono_m(15), mix(MUTED, IVORY, a), 0.16, anchor="r")
    tracked(d, (LX + LW, y), "21 NOV", mono_m(15), mix(FOREST, IVORY, a), 0.16, anchor="r")
    for i, (lab, v0, v1, th) in enumerate(rows):
        b = fade(t, t0 + 0.2 + i * 0.2)
        if b <= 0:
            continue
        yy = y + 40 + i * 92
        d.line((LX, yy, LX + LW, yy), fill=mix(GRID, IVORY, b))
        d.text((LX, yy + 14), lab, font=sans(20), fill=mix(MUTED, IVORY, b))
        d.text((LX + 330, yy + 42), v0, font=serif(34), fill=mix(MUTED, IVORY, b * 0.8), anchor="ra")
        hc = BRONZE if th is not None and t >= th else FOREST
        k = fade(t, th, 0.35) if th is not None else 0
        d.text((LX + LW, yy + 42 - 4 * k), v1, font=serif(round(34 + 8 * k)), fill=mix(hc, IVORY, b), anchor="ra")
    yy = y + 40 + 3 * 92
    d.line((LX, yy, LX + LW, yy), fill=mix(GRID, IVORY, a))
    for k, ln in enumerate(wrap("Same template; the numbers and the headline wording come from each run.", sans(19), LW)):
        d.text((LX, yy + 14 + k * 26), ln, font=sans(19), fill=mix(MUTED, IVORY, a))


def sc_brief(img, d, s: Scene, t, f: Facts):
    chrome(img, d)
    kicker(d, t, 0.1, "04", "THE OUTPUT")
    text_block(d, t, 0.2, (LX, 262), "Same page, new data.", serif(46), FOREST, LW)
    compare_rows(d, t, f, s.w("number") - 0.2, (s.w("aircraft"), s.w("avionics")))
    tx = s.w("computed") - 0.1
    cam = cam_path(t, [(0, PAGE_FULL), (s.c(1) - 0.2, TOP)])
    hl = [
        ((142, 78, 530, 168), fade(t, s.w("headline") - 0.1) * (1 - fade(t, s.c(1) - 0.2))),
        ((48, 306, 238, 410), fade(t, s.w("aircraft"))),
        ((252, 306, 442, 410), fade(t, s.w("avionics"))),
    ]
    a = fade(t, tx, 0.7)
    view = panel_view("aero0", cam, hl[:1]) if a < 1 else None
    if a > 0:
        v1 = panel_view("aero", cam, hl)
        view = v1 if view is None else Image.blend(view, v1, a)
    lab = "EDITION 2026-10-29" if a < 0.5 else f"EDITION {EDITION}"
    put_panel(img, view, f"AEROSPACE SUPPLY MARKET BRIEF  ·  {lab}")


def sc_findings(img, d, s: Scene, t, f: Facts):
    chrome(img, d)
    kicker(d, t, 0.1, "05", "WHAT A BUYER GETS")
    text_block(d, t, 0.2, (LX, 262), "Findings that end in actions.", serif(46), FOREST, LW)
    acts = [
        ("1", "Avionics: move renewals to index-linked clauses (PPI PCU334511) instead of fixed annual increases.", s.w("index") - 0.1),
        ("2", "FX: the stronger-real assumption no longer holds; revisit USD and EUR payables and budget rates.", s.w("currency") - 0.2),
    ]
    for i, (n, txt, t0) in enumerate(acts):
        a = fade(t, t0)
        if a <= 0:
            continue
        y = 400 + i * 120
        d.text((LX, y), n, font=serif(34), fill=mix(BRONZE, IVORY, a))
        yy = y + 4
        for ln in wrap(txt, sans(21), LW - 44):
            d.text((LX + 44, yy), ln, font=sans(21), fill=mix(TEXT, IVORY, a))
            yy += 28
    ev = f.b("Brazil_EV")
    stat(
        d, t, s.w("hundred") - 0.3, LX, 660, f"+{ev['growth']:.0f}%",
        f"electrified car imports, Jan–Oct 2026 vs 2025: {ev['units'] / 1000:.0f}k units, "
        f"{ev['china']:.0f}% from China",
        color=BRONZE, size=72,
    )
    impl = Cam(450, 828, 900)
    t_ev = s.c(1) - 0.3
    cam = cam_path(t, [(0, TOP), (0.05, impl)], 1.0)
    hl = [
        ((56, 712, 484, 800), fade(t, s.w("index"))),
        ((56, 805, 484, 880), fade(t, s.w("currency"))),
    ]
    a = fade(t, t_ev, 0.7)
    view = panel_view("aero", cam, hl) if a < 1 else None
    if a > 0:
        cam_e = cam_path(t, [(t_ev, Cam(450, 300, 900)), (s.w("ninety") - 0.6, Cam(450, 440, 900))])
        he = [
            ((48, 325, 238, 428), fade(t, s.w("hundred"))),
            ((596, 448, 846, 672), fade(t, s.w("ninety"))),
        ]
        v1 = panel_view("ev", cam_e, he)
        view = v1 if view is None else Image.blend(view, v1, a)
    lab = "AEROSPACE SUPPLY MARKET BRIEF" if a < 0.5 else "BRAZIL EV SUPPLY CHAIN BRIEF"
    put_panel(img, view, f"{lab}  ·  EDITION {EDITION}")


def sc_synthetic(img, d, s: Scene, t, f: Facts):
    chrome(img, d)
    kicker(d, t, 0.1, "06", "SCOPE")
    text_block(d, t, 0.2, (LX, 262), "Public where it can be, labeled where it is not.", serif(46), FOREST, LW)
    tag_rows(
        d, t,
        [
            ("PUBLIC", "Aerospace and EV briefs: official statistics only", 0.4),
            ("SYNTHETIC", "Procurement KPIs: a fictitious aerospace buyer", s.w("synthetic") - 0.2),
            ("SYNTHETIC", "Supplier quality, Six Sigma, non-conformance: a fictitious EV plant", s.w("synthetic") + 0.15),
            ("NOT CLAIMED", "Realized savings or business impact", s.w("real") - 0.1),
        ],
        470, 84, 170,
    )
    head = Cam(450, 253, 900)
    foot = Cam(450, 1020, 900)
    cam = cam_path(t, [(0, PAGE_FULL), (0.5, head), (s.w("method") - 0.7, foot)])
    hl = [
        ((131, 133, 348, 154), fade(t, s.w("labeled"))),
        ((340, 1196, 856, 1270), fade(t, s.w("method") - 0.1)),
    ]
    put_panel(img, panel_view("proc", cam, hl), f"MONTHLY PROCUREMENT PERFORMANCE REPORT  ·  SYNTHETIC  ·  {EDITION}")


def sc_close(img, d, s: Scene, t, f: Facts):
    a = fade(t, 0.15, 0.6)
    if a > 0:
        lg = logo(150).copy()
        lg.putalpha(lg.getchannel("A").point(lambda v: round(v * a)))
        img.paste(lg, (W // 2 - lg.width // 2, 200), lg)
    d.text((W / 2, 390), PROJECT, font=serif(92), fill=mix(FOREST, IVORY, a), anchor="ma")
    rw = 160 * ease((t - 0.4) / 0.6)
    if rw > 0:
        d.rectangle((W / 2 - rw / 2, 538, W / 2 + rw / 2, 542), fill=BRONZE)
    b = fade(t, s.w("Signal") - 0.1)
    tracked(d, (W / 2, 568), "SIGNAL & STRUCTURE", mono_m(28), mix(FOREST, IVORY, b), 0.3, anchor="m")
    d.text(
        (W / 2, 630),
        "Automated one-page procurement briefs from BCB, BLS and Comex Stat data, in English and Portuguese",
        font=sans(24), fill=mix(MUTED, IVORY, b), anchor="ma",
    )
    c = fade(t, s.w("Signal") + 0.5)
    d.text((W / 2, 714), f"{REPO}   ·   every edition in editions/", font=mono(22),
           fill=mix(MUTED, IVORY, c), anchor="ma")
    d.text(
        (W / 2, 760),
        "Public data plus labeled synthetic reports. Decision support; no realized savings are claimed.",
        font=sans_m(22), fill=mix(BRONZE, IVORY, c), anchor="ma",
    )


SCENES = {
    "problem": sc_problem,
    "sources": sc_sources,
    "pipeline": sc_pipeline,
    "brief": sc_brief,
    "findings": sc_findings,
    "synthetic": sc_synthetic,
    "close": sc_close,
}


# ----------------------------------------------------------------------------- outputs
def thumbnail(f: Facts) -> None:
    img = Image.new("RGB", (W, H), IVORY)
    d = ImageDraw.Draw(img)
    chrome(img, d)
    tracked(d, (LX, 222), "AUTOMATED REPORTING", mono_m(20), BRONZE, 0.2)
    y = 272
    for ln, fnt, col in (
        ("Market data,", serif(76), FOREST),
        ("one page,", serif(76), FOREST),
        ("every month.", serif_i(76), BRONZE),
    ):
        d.text((LX, y), ln, font=fnt, fill=col)
        y += 86
    for i, ln in enumerate(
        (
            "BCB, BLS and Comex Stat data,",
            "fetched and rebuilt by GitHub Actions.",
            "Six briefs, English and Portuguese.",
        )
    ):
        d.text((LX, y + 40 + i * 42), ln, font=sans(27), fill=MUTED)
    hl = [((48, 306, 238, 410), 1.0), ((252, 306, 442, 410), 1.0)]
    put_panel(img, panel_view("aero", TOP, hl), f"AEROSPACE SUPPLY MARKET BRIEF  ·  EDITION {EDITION}")
    img.save(OUT / f"{NAME}-thumbnail.png", optimize=True)


def scene_frame(s: Scene, T: float, f: Facts) -> Image.Image:
    img = Image.new("RGB", (W, H), IVORY)
    d = ImageDraw.Draw(img)
    SCENES[s.id](img, d, s, T - s.start, f)
    return img


def frame(scenes: list[Scene], T: float, f: Facts, captions: bool) -> Image.Image:
    i = next((k for k, s in enumerate(scenes) if s.end > T), len(scenes) - 1)
    s = scenes[i]
    img = scene_frame(s, T, f)
    if i > 0 and T - s.start < XFADE:
        prev = scene_frame(scenes[i - 1], T, f)
        img = Image.blend(prev, img, ease((T - s.start) / XFADE))
    if captions:
        caption(ImageDraw.Draw(img), scenes, T)
    return img



def render(scenes, total, f, captions, out: Path, audio: Path) -> None:
    n = int(round(total * FPS))
    tmp = out.with_suffix(".partial.mp4")
    cmd = [
        FF,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{W}x{H}",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-i",
        str(audio),
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-crf",
        "18",
        "-profile:v",
        "high",
        "-level",
        "4.1",
        "-x264-params",
        "colorprim=bt709:transfer=bt709:colormatrix=bt709",
        "-pix_fmt",
        "yuv420p",
        "-g",
        str(FPS * 2),
        "-bf",
        "2",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-t",
        f"{n / FPS:.3f}",
        "-movflags",
        "+faststart",
        str(tmp),
    ]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert p.stdin
    for k in range(n):
        p.stdin.write(frame(scenes, k / FPS, f, captions).tobytes())
        if k % (FPS * 5) == 0:
            print(f"  {k / FPS:5.1f}s / {total:.1f}s", flush=True)
    p.stdin.close()
    if p.wait():
        sys.exit("ffmpeg failed")
    try:
        os.replace(tmp, out)
    except PermissionError:
        sys.exit(
            f"{out.name} is open in another program; close it and rename {tmp.name} to {out.name}."
        )



def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--draft-voice", default="Microsoft Zira Desktop")
    ap.add_argument("--draft-rate", type=int, default=0)
    ap.add_argument(
        "--elevenlabs-voice", help="generate missing takes with this ElevenLabs voice name"
    )
    ap.add_argument("--elevenlabs-model", default="eleven_multilingual_v2")
    ap.add_argument("--stability", type=float, default=0.55)
    ap.add_argument("--similarity", type=float, default=0.7)
    ap.add_argument(
        "--speed", type=float, default=1.12, help="ElevenLabs speaking speed (0.7 to 1.2)"
    )
    ap.add_argument("--stills", action="store_true", help="write key frames to .cache/stills only")
    ap.add_argument(
        "--no-captions",
        action="store_true",
        help="also render a version without burned-in captions",
    )
    a = ap.parse_args()
    f = load_facts()
    check_narration(f)
    if a.elevenlabs_voice:
        elevenlabs_takes(a.elevenlabs_voice, a.elevenlabs_model, a.stability, a.similarity, a.speed)
    scenes, total, source_ = build_timeline(a.draft_voice, a.draft_rate)
    print(f"narration: {source_}; duration {total:.2f} s")
    if a.stills:
        st = CACHE / "stills"
        st.mkdir(parents=True, exist_ok=True)
        for s in scenes:
            for k, T in enumerate((s.start + 0.2, (s.start + s.end) / 2, s.end - 0.1)):
                frame(scenes, T, f, True).save(st / f"{s.id}_{k}.png")
        thumbnail(f)
        return
    audio = write_narration(scenes, total)
    write_subtitles(scenes)
    thumbnail(f)
    render(scenes, total, f, True, OUT / f"{NAME}.mp4", audio)
    if a.no_captions:
        render(scenes, total, f, False, OUT / f"{NAME}-nocaptions.mp4", audio)
    (OUT / f"{NAME}.render.json").write_text(
        json.dumps(
            {
                "duration_s": round(total, 3),
                "fps": FPS,
                "size": [W, H],
                "narration": source_,
                "cues": [
                    {"id": c.id, "start": round(c.start, 3), "end": round(c.end, 3)}
                    for s in scenes
                    for c in s.cues
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print("done")


if __name__ == "__main__":
    main()
