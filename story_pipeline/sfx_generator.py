"""
Procedural Cinematic Sound Effects (SFX) & Dynamic Soundtrack Synthesizer (v2.0).
Generates broadcast-grade whooshes, cinematic sub-bass impact booms, risers,
thematic ambient soundbeds, and 3-stage dynamic soundtrack arcs
using Python's standard 'wave', 'math', and 'struct' libraries (zero external dependencies).
"""
from story_pipeline.structured_log import log_print

import math
import random
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 44100
PUBLIC_SFX_DIR = Path(__file__).resolve().parent.parent / "video-app" / "public" / "sfx"
PUBLIC_AUDIO_DIR = Path(__file__).resolve().parent.parent / "video-app" / "public" / "audio"


def clamp(val, min_val=-1.0, max_val=1.0):
    return max(min_val, min(max_val, val))


def write_wav(path: Path, frames: bytearray):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)  # Stereo
        wf.setsampwidth(2)  # 16-bit
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(frames)
    log_print(f"🔊 Generated SFX: {path.name}")


def generate_whoosh(output_path: Path, duration: float = 0.48):
    """
    Generates a studio-grade stereo air whip-whoosh using swept 2-pole resonant bandpass
    pink-noise filtering + warm sub air thump (replaces harsh sine sweeps).
    """
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    random.seed(101)

    # Simple pink-ish filter state & dual L/R biquad bandpass state
    b0 = b1 = b2 = 0.0
    bp_l1 = bp_l2 = 0.0
    bp_r1 = bp_r2 = 0.0

    for i in range(num_samples):
        t = i / SAMPLE_RATE
        p = t / duration

        # White -> Pink noise approximation for natural moving air
        white = random.random() * 2.0 - 1.0
        b0 = 0.997 * b0 + white * 0.029
        b1 = 0.985 * b1 + white * 0.032
        b2 = 0.950 * b2 + white * 0.048
        pink = (b0 + b1 + b2 + white * 0.18) * 1.4

        # Swept cutoff peaking cleanly at transition midpoint (p = 0.5)
        fc = 160.0 + 2500.0 * (math.sin(p * math.pi) ** 2.2)
        alpha = min(0.48, 2.0 * math.pi * fc / SAMPLE_RATE)

        # Dual slight stereo-offset resonant filter for wide 3D sweep
        bp_l1 += alpha * (pink - bp_l1)
        bp_l2 += alpha * 0.85 * (bp_l1 - bp_l2)
        bp_r1 += (alpha * 1.08) * (pink - bp_r1)
        bp_r2 += (alpha * 0.90) * (bp_r1 - bp_r2)

        sub_air = math.sin(2.0 * math.pi * (85.0 - 40.0 * p) * t) * 0.25
        env = math.sin(p * math.pi) ** 1.5

        sig_l = clamp(((bp_l1 - bp_l2) * 2.6 + sub_air) * env * 0.90)
        sig_r = clamp(((bp_r1 - bp_r2) * 2.6 + sub_air) * env * 0.90)
        frames.extend(struct.pack("<hh", int(sig_l * 32767.0), int(sig_r * 32767.0)))

    write_wav(output_path, frames)


def generate_impact_boom(output_path: Path, duration: float = 1.15):
    """Generates a warm tanh-saturated trailer sub-drop impact with crisp transient snap."""
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    random.seed(202)
    lp = 0.0

    for i in range(num_samples):
        t = i / SAMPLE_RATE
        pitch = 34.0 + 82.0 * math.exp(-t * 11.0)
        sub = math.sin(2.0 * math.pi * pitch * t) * 0.85 + math.sin(2.0 * math.pi * (pitch * 0.5) * t) * 0.45
        snap_noise = (random.random() * 2.0 - 1.0) * math.exp(-t * 42.0) * 0.55
        lp += 0.25 * (snap_noise - lp)
        env = math.exp(-t * 3.8)
        raw = (sub * env + lp * 0.4) * 1.15
        # Soft trailer saturation for fat punch on mobile speakers
        sig_l = clamp(math.tanh(raw * 1.35) * 0.90)
        sig_r = clamp(math.tanh((raw + 0.04 * lp) * 1.35) * 0.90)
        frames.extend(struct.pack("<hh", int(sig_l * 32767.0), int(sig_r * 32767.0)))

    write_wav(output_path, frames)


def generate_cinematic_riser(output_path: Path, duration: float = 2.0):
    """Generates a D-minor harmonic tension swell + filtered air sweep cutting right onto a climax transition."""
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    random.seed(303)
    lp = 0.0

    for i in range(num_samples):
        t = i / SAMPLE_RATE
        p = t / duration
        # D2 (73.4Hz) -> D3 + A3 fifth harmonic glide + filtered air
        f1 = 73.4 * (1.0 + 0.5 * (p ** 2))
        f2 = 110.0 * (1.0 + 0.5 * (p ** 2))
        harm = math.sin(2.0 * math.pi * f1 * t) * 0.42 + math.sin(2.0 * math.pi * f2 * t) * 0.28
        air_in = (random.random() * 2.0 - 1.0) * (p ** 2) * 0.55
        alpha = 0.04 + 0.35 * (p ** 2)
        lp += alpha * (air_in - lp)
        env = (p ** 1.7) * (1.0 - math.exp(-(duration - t) * 28.0))
        sig = clamp(math.tanh((harm + lp * 1.2) * env * 1.1) * 0.85)
        frames.extend(struct.pack("<hh", int(sig * 32767.0), int(sig * 32767.0)))

    write_wav(output_path, frames)


def generate_pop(output_path: Path, duration: float = 0.09):
    """Generates a clean studio tactile woodblock/click accent."""
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    for i in range(num_samples):
        t = i / SAMPLE_RATE
        pitch = 260.0 + 420.0 * math.exp(-t * 60.0)
        sine = math.sin(2.0 * math.pi * pitch * t)
        env = math.exp(-t * 50.0)
        sig = clamp(sine * env * 0.72)
        sample = int(sig * 32767.0)
        frames.extend(struct.pack("<hh", sample, sample))
    write_wav(output_path, frames)


def generate_thematic_ambience(output_path: Path, category: str, duration: float = 58.0):
    """Synthesizes a warm D-minor sub-ambient air bed harmonized with story_bg.wav."""
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    random.seed(404)
    lp = 0.0
    is_bio = any(k in category.lower() for k in ["body", "brain", "dna", "cell", "medical", "bio"])
    for i in range(num_samples):
        t = i / SAMPLE_RATE
        lfo = 0.5 + 0.5 * math.sin(2.0 * math.pi * 0.09 * t)
        pad = math.sin(2.0 * math.pi * 73.42 * t) * 0.25 + math.sin(2.0 * math.pi * 110.0 * t) * (0.14 + 0.06 * lfo)
        white = (random.random() * 2.0 - 1.0) * 0.08
        lp += 0.025 * (white - lp)
        pulse = 0.0
        if is_bio:
            hp = t % 1.15
            if hp < 0.14:
                pulse = math.sin(2.0 * math.pi * 55.0 * hp) * math.exp(-hp * 24.0) * 0.28
        sig = clamp((pad + lp + pulse) * 0.42)
        sample = int(sig * 32767.0)
        frames.extend(struct.pack("<hh", sample, sample))
    write_wav(output_path, frames)


def generate_full_soundtrack_arc(output_path: Path, category: str, duration: float = 58.0):
    """
    Synthesizes a 3-act cinematic D-minor film-score BGM (Dm -> Bb -> F -> C progression)
    with detuned dark analog string pads, sub-bass groove, soft 16th hi-hat pulse, and headroom < 2.2kHz.
    """
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    random.seed(505)
    lp_l = lp_r = 0.0
    hat_lp = 0.0

    # D-minor film-score progression: (root bass Hz, chord triad Hz tuple) cycling every 6.0s
    progression = [
        (73.42, (146.83, 174.61, 220.00)),  # Dm (D3, F3, A3)
        (58.27, (116.54, 146.83, 174.61)),  # Bb (Bb2, D3, F3)
        (87.31, (174.61, 220.00, 261.63)),  # F  (F3, A3, C4)
        (65.41, (130.81, 164.81, 196.00)),  # C  (C3, E3, G3)
    ]

    for i in range(num_samples):
        t = i / SAMPLE_RATE
        bar_idx = int(t // 6.0) % len(progression)
        bar_pos = (t % 6.0) / 6.0
        bass_f, triad = progression[bar_idx]

        # Smooth cross-bar chord amplitude swell (never harsh step clicks between chords)
        chord_env = min(1.0, bar_pos * 12.0) * min(1.0, (1.0 - bar_pos) * 14.0 + 0.35)

        # Warm detuned stereo string pad + fifths shimmer
        pad_l = 0.0
        pad_r = 0.0
        for idx_n, f in enumerate(triad):
            det = 1.0 + 0.003 * (idx_n - 1)
            pad_l += math.sin(2.0 * math.pi * f * det * t) * 0.14
            pad_r += math.sin(2.0 * math.pi * (f / det) * t) * 0.14
            pad_l += math.sin(2.0 * math.pi * (f * 2.0) * t) * 0.04
            pad_r += math.sin(2.0 * math.pi * (f * 2.0) * t) * 0.04

        bass = math.sin(2.0 * math.pi * bass_f * t) * 0.24 * (0.7 + 0.3 * math.sin(2.0 * math.pi * 0.5 * t))

        # 3-act intensity & brushed suspense percussion
        if t < 12.0:
            stage_gain, kick, hat = 0.62, 0.0, 0.0
        elif t < 32.0:
            stage_gain = 0.85
            beat = t % 0.5
            kick = math.sin(2.0 * math.pi * (78.0 * math.exp(-beat * 14.0)) * beat) * math.exp(-beat * 16.0) * 0.24
            h_phase = t % 0.25
            hat_n = (random.random() * 2.0 - 1.0) * math.exp(-h_phase * 48.0) * 0.10
            hat_lp += 0.35 * (hat_n - hat_lp)
            hat = hat_lp
        else:
            stage_gain = 1.0
            beat = t % 0.25
            kick = math.sin(2.0 * math.pi * (62.0 * math.exp(-beat * 12.0)) * beat) * math.exp(-beat * 14.0) * 0.28
            h_phase = t % 0.125
            hat_n = (random.random() * 2.0 - 1.0) * math.exp(-h_phase * 55.0) * 0.12
            hat_lp += 0.35 * (hat_n - hat_lp)
            hat = hat_lp

        # Gentle fade-in (0.4s) & fade-out tail (1.0s)
        fade_io = min(1.0, t / 0.4) * min(1.0, max(0.0, (duration - t) / 1.0))

        raw_l = (pad_l * chord_env + bass + kick + hat) * stage_gain
        raw_r = (pad_r * chord_env + bass + kick + hat * 0.85) * stage_gain
        # Warm analog lowpass filter keeping vocal mid/presence completely uncluttered
        lp_l += 0.26 * (raw_l - lp_l)
        lp_r += 0.26 * (raw_r - lp_r)

        sig_l = clamp(math.tanh(lp_l * 1.15) * fade_io * 0.72)
        sig_r = clamp(math.tanh(lp_r * 1.15) * fade_io * 0.72)
        frames.extend(struct.pack("<hh", int(sig_l * 32767.0), int(sig_r * 32767.0)))

    write_wav(output_path, frames)


def generate_all_sfx(category: str = "Deep Sea"):
    """Generates the full core sound effects & soundtrack suite for the video engine."""
    PUBLIC_SFX_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    generate_whoosh(PUBLIC_SFX_DIR / "whoosh.wav")
    generate_impact_boom(PUBLIC_SFX_DIR / "impact_boom.wav")
    generate_cinematic_riser(PUBLIC_SFX_DIR / "riser.wav")
    generate_pop(PUBLIC_SFX_DIR / "pop.wav")
    generate_thematic_ambience(PUBLIC_AUDIO_DIR / "ambient_bed.wav", category=category)
    generate_full_soundtrack_arc(PUBLIC_AUDIO_DIR / "story_bg.wav", category=category)


if __name__ == "__main__":
    generate_all_sfx("Deep Sea Thriller")
