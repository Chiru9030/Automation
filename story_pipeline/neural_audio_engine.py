"""
Stage 4 & 5: Neural Audio & Exact Frame Synchronization Engine.
Synthesizes cinema-grade multi-character voiceovers with boundary="WordBoundary".
Extracts exact millisecond neural word timings and locks total duration strictly to 58.0s (1740 frames @ 30fps).
"""
from story_pipeline.structured_log import log_print, log_recoverable_error

import asyncio
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PUBLIC_AUDIO_DIR = BASE_DIR / "video-app" / "public" / "audio"

# Curated warm broadcast narrators (1 consistent master narrator per episode; 2nd character reserved only for dialogue skits)
VOICE_SUITES = [
    {
        "anchor": {"voice": "en-US-AndrewNeural", "rate": "-2%", "pitch": "-1Hz", "name": "Warm Cinematic Storyteller (US)"},
        "analyst": {"voice": "en-US-BrianNeural", "rate": "-1%", "pitch": "+0Hz", "name": "Documentary Co-Host (US)"},
    },
    {
        "anchor": {"voice": "en-US-ChristopherNeural", "rate": "-2%", "pitch": "-2Hz", "name": "Deep Documentary Anchor (US)"},
        "analyst": {"voice": "en-US-EricNeural", "rate": "-1%", "pitch": "+0Hz", "name": "Analytical Co-Host (US)"},
    },
    {
        "anchor": {"voice": "en-US-BrianNeural", "rate": "-1%", "pitch": "-1Hz", "name": "Expressive Narrator (US)"},
        "analyst": {"voice": "en-US-SteffanNeural", "rate": "+0%", "pitch": "+0Hz", "name": "Investigative Lead (US)"},
    },
    {
        "anchor": {"voice": "en-GB-ThomasNeural", "rate": "-2%", "pitch": "-1Hz", "name": "British Documentarian (GB)"},
        "analyst": {"voice": "en-GB-RyanNeural", "rate": "-1%", "pitch": "+0Hz", "name": "Academic Co-Host (GB)"},
    },
    {
        "anchor": {"voice": "en-US-SteffanNeural", "rate": "-1%", "pitch": "-1Hz", "name": "Modern Thriller Host (US)"},
        "analyst": {"voice": "en-US-AndrewNeural", "rate": "+0%", "pitch": "+0Hz", "name": "Narrator Lead (US)"},
    },
]


def get_voice_for_beat(
    beat_number: int,
    episode_num: int = 1,
    text: str = "",
    category: str = "",
    speaker_role: str = "speaker_1",
    total_beats: int = 5,
) -> dict:
    """
    Keeps ONE signature broadcast voice across an entire monologue episode for zero-jarring cohesion,
    while modulating beat-by-beat pacing and pitch across the 5-act story arc.
    Switches to the co-host voice only when a beat explicitly specifies a 2nd speaker.
    """
    suite = VOICE_SUITES[episode_num % len(VOICE_SUITES)]
    use_secondary = str(speaker_role).lower() in ("speaker_2", "analyst", "character_2", "b")
    base = suite["analyst"] if use_secondary else suite["anchor"]

    base_rate = int(base["rate"].replace("%", "").replace("+", ""))
    base_pitch = int(base["pitch"].replace("Hz", "").replace("+", ""))

    # Emotional storytelling arc: punchy hook (Beat 1), steady clarity (2-3), high-drive climax (4), resonant close
    if beat_number == 1:
        arc_rate, arc_pitch = +1, +0
    elif beat_number >= total_beats:
        arc_rate, arc_pitch = +0, -1
    elif beat_number == max(2, total_beats - 1):
        arc_rate, arc_pitch = +3, +1
    else:
        arc_rate, arc_pitch = +1, 0

    return {
        "voice": base["voice"],
        "rate": f"{base_rate + arc_rate:+d}%",
        "pitch": f"{base_pitch + arc_pitch:+d}Hz",
        "name": base["name"],
    }


def get_audio_duration(file_path: Path) -> float:
    """Gets audio duration in seconds using ffprobe."""
    try:
        cmd = [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(file_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return float(result.stdout.strip())
    except Exception as e:
        log_recoverable_error("neural_audio_engine.probe_duration", e)
        return 4.0


async def _collect_tts_stream(edge_tts_mod, text: str, voice: str, rate: str, pitch: str, fps: int = 30) -> tuple[bytearray, list[dict]]:
    """Streams edge-tts audio chunks and exact WordBoundary timestamps into memory."""
    audio_bytes = bytearray()
    raw_words: list[dict] = []
    comm = edge_tts_mod.Communicate(text, voice=voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            audio_bytes.extend(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            start_sec = chunk["offset"] / 10_000_000
            end_sec = start_sec + (chunk["duration"] / 10_000_000)
            raw_words.append({
                "word": chunk["text"],
                "start_sec": start_sec,
                "end_sec": end_sec,
                "start_frame": max(0, int(round(start_sec * fps))),
                "end_frame": max(1, int(round(end_sec * fps))),
            })
    return audio_bytes, raw_words


async def synthesize_beat_audios(beats: list[dict], episode_num: int = 1) -> list[dict]:
    """Generates voiceover for each beat with exact neural word timestamps."""
    import edge_tts

    PUBLIC_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    fps = 30
    total_frames = 0
    tts_backup = False
    tts_retries = 0
    voice_used = VOICE_SUITES[episode_num % len(VOICE_SUITES)]["anchor"]["voice"]

    for i, beat in enumerate(beats):
        b_num = beat.get("scene_number") or beat.get("beat_number", i + 1)
        narration = beat["narration"]
        cfg = get_voice_for_beat(
            b_num,
            episode_num,
            text=narration,
            category=beat.get("category", ""),
            speaker_role=beat.get("speaker", "speaker_1"),
            total_beats=len(beats),
        )
        speaker_name = cfg.get("name", "Narrator")

        audio_filename = f"beat_{b_num}.mp3"
        audio_path = PUBLIC_AUDIO_DIR / audio_filename

        audio_bytes = bytearray()
        raw_words = []

        # Preserve natural dramatic cadence without multi-second stalls
        import re
        clean_narration = re.sub(r'\.{2,}', ', ', narration)
        clean_narration = re.sub(r'—|–', ', ', clean_narration)
        clean_narration = re.sub(r'\s+', ' ', clean_narration).strip()

        try:
            audio_bytes, raw_words = await _collect_tts_stream(
                edge_tts, clean_narration, cfg["voice"], cfg["rate"], cfg["pitch"], fps=fps
            )
            if i == 0:
                voice_used = cfg["voice"]
        except Exception as e_tts:
            tts_retries += 1
            tts_backup = True
            voice_used = "en-US-ChristopherNeural"
            try:
                from story_pipeline.telegram_notifier import RUN_TRACKER
                RUN_TRACKER.record_model_failure(cfg["voice"], str(e_tts))
            except Exception as _exc:
                log_recoverable_error("neural_audio_engine.tracker", _exc)
            log_print(f"⚠️ TTS notice on {cfg['voice']} ({e_tts}), retrying with default neural voice...")
            audio_bytes, raw_words = await _collect_tts_stream(
                edge_tts, clean_narration, "en-US-ChristopherNeural", cfg["rate"], "+0Hz", fps=fps
            )

        audio_path.write_bytes(audio_bytes)

        # Clean broadcast voice mastering (de-boxed, de-essed, zero double-EQ stacking) at 48kHz 320k
        temp_raw = audio_path.with_suffix(".raw.mp3")
        try:
            audio_path.rename(temp_raw)
            master_chain = (
                "aresample=48000,"
                "areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold=-46dB,areverse,"
                "highpass=f=85,"
                "equalizer=f=135:t=q:w=1.0:g=2.0,"
                "equalizer=f=400:t=q:w=1.6:g=-2.2,"
                "equalizer=f=2850:t=q:w=1.4:g=1.4,"
                "equalizer=f=6800:t=q:w=2.0:g=-2.0,"
                "acompressor=threshold=-18dB:ratio=3.0:attack=4:release=85:makeup=2.0,"
                "alimiter=limit=0.92"
            )
            cmd_mastering = [
                "ffmpeg", "-y", "-i", str(temp_raw),
                "-af", master_chain,
                "-ar", "48000", "-ac", "2", "-b:a", "320k",
                str(audio_path),
            ]
            subprocess.run(cmd_mastering, check=True, capture_output=True)
            temp_raw.unlink(missing_ok=True)
        except Exception as exc_m:
            log_recoverable_error("neural_audio_engine.mastering", exc_m)
            if temp_raw.exists() and not audio_path.exists():
                temp_raw.rename(audio_path)

        dur_sec = get_audio_duration(audio_path)

        # Fallback word timestamps if boundaries missing
        if not raw_words:
            words_list = clean_narration.split()
            step = dur_sec / max(1, len(words_list))
            for idx, w in enumerate(words_list):
                s_s = idx * step
                e_s = (idx + 1) * step
                raw_words.append({
                    "word": w,
                    "start_sec": s_s,
                    "end_sec": e_s,
                    "start_frame": max(0, int(round(s_s * fps))),
                    "end_frame": max(1, int(round(e_s * fps))),
                })

        # Tight energetic inter-scene breath (0.12s) eliminating sluggish dead pauses between cuts
        dur_frames = max(30, int(round((dur_sec + 0.12) * fps)))

        beat["audio_url"] = f"audio/{audio_filename}"
        beat["audio_duration_sec"] = round(dur_sec, 2)
        beat["duration_in_frames"] = dur_frames
        beat["words"] = raw_words

        total_frames += dur_frames
        log_print(f"🎙️ [Stage 4/5: Audio Engine] Beat #{b_num} [{speaker_name}]: {dur_sec:.2f}s ({dur_frames}f, {len(raw_words)} words) -> {audio_filename}")

    # High-retention natural timeline: No artificial padding to 58s!
    # Max hard ceiling is 58.0s (1740 frames). Optimal viral window is 28-40s.
    max_hard_ceiling = 1740  # 58.0s
    if total_frames > max_hard_ceiling:
        scale = max_hard_ceiling / total_frames
        for b in beats:
            b["duration_in_frames"] = max(45, int(round(b["duration_in_frames"] * scale)))
        now_total = sum(b["duration_in_frames"] for b in beats)
        beats[-1]["duration_in_frames"] += (max_hard_ceiling - now_total)
        log_print(f"⏱️ Clamped total duration to 58.0s hard ceiling ({sum(b['duration_in_frames'] for b in beats)} frames).")
    else:
        actual_sec = total_frames / fps
        log_print(f"⚡ [Pacing Engine] Optimized high-retention video duration: {actual_sec:.2f}s ({total_frames} frames).")

    try:
        from story_pipeline.telegram_notifier import RUN_TRACKER
        short_v = voice_used.replace("en-US-", "").replace("en-GB-", "")
        RUN_TRACKER.record_stage_model("Voice", f"Edge-TTS {short_v}", is_backup=tts_backup, retries=tts_retries)
        RUN_TRACKER.voice = f"Edge-TTS {short_v}"
    except Exception as _exc:
        log_recoverable_error("neural_audio_engine.stage_tracker", _exc)

    return beats


def build_audio_and_timings_sync(beats: list[dict], episode_num: int = 1) -> list[dict]:
    return asyncio.run(synthesize_beat_audios(beats, episode_num))
