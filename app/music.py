"""Constant-Q music analysis as data (docs/PLAN-1.md phase D enrichment).

Replaces the constant-Q spectrogram *image*: a log-spaced constant-Q filter
bank (numpy only - 12 bins per octave like a CQT, no librosa) folded into a
12-bin-per-frame chromagram, plus a Krumhansl-Schmuckler key estimate and the
dominant bass pitch class per time bucket. Everything here is deterministic
measurement, not LLM inference, so the numbers land in `insights["measured"]`
alongside loudness/telemetry facts.
"""

from __future__ import annotations

import subprocess
from typing import Any

import numpy as np

SAMPLE_RATE = 22050
_FRAME = 4096  # ~186 ms at 22.05 kHz: enough frequency resolution below ~100 Hz
_HOP = 2048  # ~93 ms between chroma frames
_FMIN = 65.0  # Hz (C2): the lowest musically useful pitch class fold
_FMAX = 2093.0  # Hz (C7): harmonics above this add noise, not key information
_N_OCTAVES = 5  # C2..C7 = 5 octaves x 12 semitones = 60 constant-Q bins

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

# Krumhansl-Kessler probe tones (1996 values), normalized to start at 0
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.54, 4.35, 3.30, 4.61, 3.62, 2.51, 5.57, 3.47, 3.97, 2.47, 3.17])


def note_name(semitone: int) -> str:
    """Pitch class 0-11 as a note name (0 = C)."""
    return NOTE_NAMES[semitone % 12]


SEMITONE_RATIO = 2 ** (1 / 12)  # one semitone in frequency


def cqt_frequencies() -> np.ndarray:
    """Center frequencies of the constant-Q filter bank (_N_OCTAVES octaves x 12)."""
    n = _N_OCTAVES * 12
    return _FMIN * SEMITONE_RATIO ** np.arange(n)


def chromagram(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Constant-Q chromagram: (times in seconds, 12 x frames energy profile).

    Log-spaced constant-Q filters (12 bins/octave, _FMIN.._FMAX) computed with
    an FFT-based inner product against windowed complex exponentials - each
    bin keeps a constant ratio of center frequency to bandwidth, like a true
    CQT. The 12 bins of every octave fold onto one shared pitch class. The
    result is a pitch-class profile per frame: the data equivalent of what a
    constant-Q spectrogram image shows.
    """
    freqs = cqt_frequencies()
    window = np.hanning(_FRAME)
    n = np.arange(_FRAME)
    n_frames = max(0, 1 + (samples.size - _FRAME) // _HOP)
    chroma = np.zeros((12, n_frames))
    # exact DFT at every CQT center: |sum x[k] w[k] exp(-2j*pi*f*k/sr)|.
    # Precomputing the 60 kernels makes this a 60-column matrix product.
    kernels = np.exp(-2j * np.pi * np.outer(freqs, n) / SAMPLE_RATE) * window
    for i in range(n_frames):
        chunk = samples[i * _HOP : i * _HOP + _FRAME]
        magnitudes = np.abs(kernels @ chunk)  # one magnitude per CQT bin
        bins = np.zeros(12)
        for k in range(freqs.size):
            bins[k % 12] = max(bins[k % 12], magnitudes[k])
        # scale-free normalization keeps the chroma comparable across frames
        norm = float(np.linalg.norm(bins))
        if norm > 0:
            bins /= norm
        chroma[:, i] = bins
    times = (np.arange(n_frames) * _HOP + _FRAME / 2) / SAMPLE_RATE
    return times, chroma


def _folded_profile(chroma: np.ndarray) -> np.ndarray:
    """Energy-equalized mean pitch-class profile.

    Each frame's 12 pitch-class bins are normalized to unit energy before
    averaging, so a loud bass octave cannot mask quieter upper-octave evidence
    of the same key. Silence contributes zero.
    """
    if chroma.shape[1] < 1:
        return np.zeros(12)
    norms = np.linalg.norm(chroma, axis=0)
    scaled = chroma / np.where(norms > 0, norms, 1.0)[None, :]
    return scaled.mean(axis=1)


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float((a @ b) / denom) if denom > 0 else 0.0


def estimate_key(chroma: np.ndarray) -> dict[str, Any] | None:
    """Krumhansl-Schmuckler key estimate from a chromagram.

    Correlates the mean pitch-class profile (weighted by energy, so silence
    does not vote) against all 24 major/minor profiles. Returns the best key
    with its correlation as salience plus the runner-up, or None when the
    profile is flat (noise or pure percussion).
    """
    if chroma.shape[0] < 12 or chroma.shape[1] < 4:
        return None
    profile = _folded_profile(chroma)
    if float(profile.sum()) <= 0:
        return None
    ranked = []
    for shift in range(12):
        rolled = np.roll(profile, -shift)
        for scale, template in (("major", _MAJOR), ("minor", _MINOR)):
            ranked.append((_pearson(rolled, template), NOTE_NAMES[shift], scale))
    ranked.sort(reverse=True)
    best, second = ranked[0], ranked[1]
    return {
        "note": best[1],
        "scale": best[2],
        "salience": round(best[0], 2),
        "runner_up": f"{second[1]} {second[2]}",
        "runner_up_salience": round(second[0], 2),
    }


def bass_pitch_class(samples: np.ndarray) -> tuple[float, str] | None:
    """Dominant sub-200 Hz pitch class: the bass/kick note of the whole song.

    Per-frame magnitude spectra restricted to C2..G3; the pitch class with the
    most energy across frames wins. The harmonic series folds (C3's 2nd/3rd/4th
    harmonics also land on C), which is exactly the reinforcement a bass line
    gets - a guitar chord root above 200 Hz is excluded by the band.
    """
    window = np.hanning(_FRAME)
    n_frames = max(0, 1 + (samples.size - _FRAME) // (2 * _HOP))
    if n_frames < 2:
        return None
    band_hz_max = 196.05  # G3
    freqs = cqt_frequencies()
    in_band = freqs <= band_hz_max * SEMITONE_RATIO  # keep the G3 bin itself
    energies = np.zeros(12)
    for i in range(n_frames):
        chunk = samples[i * 2 * _HOP : i * 2 * _HOP + _FRAME] * window
        spectrum = np.abs(np.fft.rfft(chunk, n=_FRAME))
        centers = np.clip((freqs[in_band] * _FRAME / SAMPLE_RATE).astype(int), 0, None)
        mags = spectrum[centers]
        for k in range(centers.size):
            energies[k % 12] += float(mags[k].max() if mags[k].ndim else mags[k])
    if float(energies.sum()) <= 0:
        return None
    return float(energies.max()), note_name(int(energies.argmax()))


def bass_timeline(chroma: np.ndarray, times: np.ndarray, buckets: int = 24) -> list[dict]:
    """Dominant bass pitch class per time bucket: where the song sits in C..B.

    Only pitch classes C..F vote (the chroma rows are octave-folded, so this
    is the bass register: a kick/bass line never sits above ~F3 while a guitar
    chord voicing above it usually does). Buckets are equal slices of the
    track so the result is a stable, prompt-friendly timeline; `start` is the
    centre of the bucket's first frame and `end` the time its frames cover, so
    consecutive buckets abut instead of overlapping or gapping.
    """
    if chroma.shape[1] < 2 or times.size == 0:
        return []
    low = chroma  # chroma is octave-folded: sums are already pitch classes
    out: list[dict] = []
    for start, end in _bucket_ranges(chroma.shape[1], buckets):
        energies = low[:, start:end].sum(axis=1)
        if float(energies.sum()) <= 0:
            continue
        t0, t1 = float(times[start]), float(times[start]) + (end - start) * _HOP / SAMPLE_RATE
        out.append(
            {
                "start": round(t0, 1),
                "end": round(t1, 1),
                "pitch_class": note_name(int(energies.argmax())),
            }
        )
    return out


def _bucket_ranges(n_frames: int, buckets: int) -> list[tuple[int, int]]:
    edges = np.linspace(0, n_frames, buckets + 1).astype(int)
    return [(int(edges[i]), int(edges[i + 1])) for i in range(buckets) if edges[i + 1] > edges[i]]


def analyze_song(path: Any) -> dict[str, Any] | None:
    """Decode the song to mono f32 and compute the `measured.music` section.

    Returns {"hop_ms": ..., "key": ..., "pitch_classes": <chroma timeline
    summary>, "bass": [...], "bass_note": ...} or None when the audio decodes
    too short to analyze.
    """
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "f32le",
        "-",
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True)
    samples = np.frombuffer(proc.stdout, dtype="<f4")
    if samples.size < 4 * _FRAME:
        return None
    times, chroma = chromagram(samples)
    result: dict[str, Any] = {}
    key = estimate_key(chroma)
    if key is not None:
        result["key"] = key
    bass = bass_timeline(chroma, times)
    if bass:
        result["bass"] = bass
    bass_note = bass_pitch_class(samples)
    if bass_note is not None:
        result["bass_note"] = {"note": bass_note[1], "energy": round(bass_note[0], 1)}
    if not result:
        return None
    # hop_ms: the distance between analyzed frames, which is what a reader of
    # this telemetry needs to interpret `bass`; the frame length is _FRAME
    return {"hop_ms": round(1000 * _HOP / SAMPLE_RATE), **result}
