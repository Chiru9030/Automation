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
    """Synthesizes a cohesive 3-act D-minor underscore arc (D2/A2/F3/C3) without muddy low-mid clashes."""
    num_samples = int(SAMPLE_RATE * duration)
    frames = bytearray()
    for i in range(num_samples):
        t = i / SAMPLE_RATE
        # D2 (73.42) + A2 (110.0) + soft dark minor third F3 (174.61) pad swell
        chord = (
            math.sin(2.0 * math.pi * 73.42 * t) * 0.28
            + math.sin(2.0 * math.pi * 110.0 * t) * 0.18
            + math.sin(2.0 * math.pi * 174.61 * t) * (0.06 + 0.04 * math.sin(2.0 * math.pi * 0.12 * t))
        )
        if t < 16.0:
            gain, perc = 0.52, 0.0
        elif t < 38.0:
            gain = 0.78
            bp = (t - 16.0) % 0.5
            perc = math.sin(2.0 * math.pi * 92.0 * bp) * math.exp(-bp * 22.0) * 0.28
        else:
            gain = 0.90
            bp = (t - 38.0) % 0.25
            perc = math.sin(2.0 * math.pi * 68.0 * bp) * math.exp(-bp * 18.0) * 0.32
        sig = clamp((chord + perc) * gain * 0.44)
        sample = int(sig * 32767.0)
        frames.extend(struct.pack("<hh", sample, sample))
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
