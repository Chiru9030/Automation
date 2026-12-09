"""
Stage 4 & 5: Neural Audio & Exact Frame Synchronization Engine.
Synthesizes cinema-grade multi-character voiceovers with boundary="WordBoundary".
Extracts exact millisecond neural word timings and locks total duration strictly to 58.0s (1740 frames @ 30fps).
"""
from story_pipeline.structured_log import log_print, log_recoverable_error

import asyncio
import difflib
import re
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PUBLIC_AUDIO_DIR = BASE_DIR / "video-app" / "public" / "audio"

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
    "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_HW_PREFIXES = {
    "intel", "amd", "ibm", "nvidia", "arm", "mos", "zilog", "motorola", "geforce",
    "rtx", "gtx", "rx", "ryzen", "core", "pentium", "celeron", "xeon", "chip",
    "microchip", "processor", "coprocessor", "cpu", "gpu", "series", "model", "chipset",
}
_CHEMICAL_SKIP = {"co2", "h2o", "o2", "n2", "ch4", "no2", "so2", "nh3", "c02"}


def _two_digit_words(n: int, leading_oh: bool = False) -> str:
    if n < 0 or n > 99:
        return str(n)
    if n == 0:
        return "oh" if leading_oh else "zero"
    if n < 10:
        return f"oh {_ONES[n]}" if leading_oh else _ONES[n]
    if n < 20:
        return _ONES[n]
    t, r = divmod(n, 10)
    return _TENS[t] if r == 0 else f"{_TENS[t]} {_ONES[r]}"


def _expand_chip_digits(digits: str) -> str:
    """Renders 4-5 digit hardware/chip model codes consistently (e.g., 8087 -> eighty eighty seven)."""
    if len(digits) == 4:
        hi, lo = int(digits[:2]), int(digits[2:])
        if lo == 0:
            return f"{_two_digit_words(hi)} hundred"
        return f"{_two_digit_words(hi)} {_two_digit_words(lo, leading_oh=True)}"
    if len(digits) == 5 and digits.startswith("80"):
        return f"eighty {_ONES[int(digits[2])]} {_two_digit_words(int(digits[3:]), leading_oh=True)}"
    return digits


def _strip_possessive(core: str) -> tuple[str, str]:
    m = re.match(r"^(.*?)((?:'s|’s|s'|s’))$", core)
    if m and m.group(1):
        base, poss = m.groups()
        if poss in ("'s", "’s"):
            return base, poss
    return core, ""


def collect_episode_chip_tokens(beats: list[dict]) -> set[str]:
    """Scans all beats to catch 4-5 digit model numbers even when a later beat omits the brand word."""
    chip_tokens: set[str] = set()
    for b in beats or []:
        words = re.sub(r"\s+", " ", str(b.get("narration") or "")).split()
        for idx, tok in enumerate(words):
            core_raw = tok.strip(".,!?;:\"'()[]")
            core, _ = _strip_possessive(core_raw)
            if not core.isdigit() or len(core) not in (4, 5):
                continue
            val = int(core)
            prev_clean = _strip_possessive(words[idx - 1].strip(".,!?;:\"'()-[]"))[0].lower() if idx > 0 else ""
            if len(core) == 5 and core.startswith("80") and core.endswith("86"):
                chip_tokens.add(core)
            elif len(core) == 4 and (
                prev_clean in _HW_PREFIXES
                or ((val < 1400 or val > 2099) and val % 1000 != 0)
            ):
                chip_tokens.add(core)
    return chip_tokens


def normalize_text_for_tts(text: str, chip_tokens: set[str] | None = None) -> tuple[str, list[tuple[str, list[str]]]]:
    """
    Rewrites technical chip/model numbers deterministically so Edge-TTS uses identical pronunciation
    across every scene while tracking display-to-spoken token alignment for captions.
    """
    known_chips = chip_tokens if chip_tokens is not None else collect_episode_chip_tokens([{"narration": text}])
    orig_tokens = text.split()
    mapping: list[tuple[str, list[str]]] = []
    spoken_parts: list[str] = []

    for tok in orig_tokens:
        m = re.match(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", tok)
        pfx, core_raw, sfx = m.groups() if m else ("", tok, "")
        core, poss = _strip_possessive(core_raw)
        core_low = core.lower()
        spoken_core = core

        if core.isdigit() and core in known_chips:
            spoken_core = _expand_chip_digits(core)
        else:
            alpha_num = re.match(r"^([A-Za-z]{1,4})-?(\d{1,4})$", core)
            if alpha_num and core_low not in _CHEMICAL_SKIP:
                letters, digits = alpha_num.groups()
                d_val = int(digits)
                if len(digits) == 4 and (d_val < 1400 or d_val > 2099) and d_val % 1000 != 0:
                    d_spoken = _expand_chip_digits(digits)
                elif d_val == 100:
                    d_spoken = "one hundred"
                elif d_val == 200:
                    d_spoken = "two hundred"
                elif d_val < 100:
                    d_spoken = _two_digit_words(d_val, leading_oh=(len(digits) == 2 and digits.startswith("0")))
                elif len(digits) == 3 and digits.endswith("00"):
                    d_spoken = f"{_ONES[int(digits[0])]} hundred"
                else:
                    d_spoken = digits
                spoken_core = f"{letters} {d_spoken}"

        spoken_tok = f"{pfx}{spoken_core}{poss}{sfx}".strip()
        sub_words = [w for w in spoken_tok.split() if w] or [tok]
        mapping.append((tok, sub_words))
        spoken_parts.append(" ".join(sub_words))

    return " ".join(spoken_parts), mapping


def _align_word_boundaries_to_display(
    raw_words: list[dict],
    token_map: list[tuple[str, list[str]]],
    dur_sec: float,
    fps: int = 30,
) -> list[dict]:
    """Maps spoken Edge-TTS WordBoundary spans back to the exact original display tokens."""
    if not token_map:
        return raw_words
    flat_expected: list[str] = []
    owners: list[int] = []
    for orig_idx, (_, sub_words) in enumerate(token_map):
        for sw in sub_words:
            flat_expected.append(re.sub(r"[^a-z0-9]", "", sw.lower()))
            owners.append(orig_idx)

    if raw_words and len(raw_words) == len(owners):
        grouped: dict[int, list[dict]] = {}
        for pos, rw in enumerate(raw_words):
            grouped.setdefault(owners[pos], []).append(rw)
        out: list[dict] = []
        for idx, (orig_tok, _) in enumerate(token_map):
            grp = grouped.get(idx)
            if not grp:
                continue
            s_s = float(grp[0]["start_sec"])
            e_s = float(grp[-1]["end_sec"])
            out.append({
                "word": orig_tok,
                "start_sec": s_s,
                "end_sec": e_s,
                "start_frame": max(0, int(round(s_s * fps))),
                "end_frame": max(1, int(round(e_s * fps))),
            })
        if out:
            return out

    if raw_words:
        raw_norm = [re.sub(r"[^a-z0-9]", "", str(rw.get("word", "")).lower()) for rw in raw_words]
        sm = difflib.SequenceMatcher(None, flat_expected, raw_norm)
        orig_spans: dict[int, list[tuple[float, float]]] = {}
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if j1 == j2 or i1 == i2:
                continue
            span = raw_words[j1:j2]
            seg_len = max(1, i2 - i1)
            for offset_i in range(i1, i2):
                k = min(len(span) - 1, int(((offset_i - i1) / seg_len) * len(span)))
                rw = span[k]
                orig_spans.setdefault(owners[offset_i], []).append((float(rw["start_sec"]), float(rw["end_sec"])))

        n_orig = len(token_map)
        out = []
        prev_end = 0.0
        for idx, (orig_tok, _) in enumerate(token_map):
            spans = orig_spans.get(idx)
            if spans:
                s_s = max(prev_end, spans[0][0])
                e_s = max(s_s + 0.03, spans[-1][1])
            else:
                step = dur_sec / max(1, n_orig)
                s_s = max(prev_end, idx * step)
                e_s = max(s_s + 0.03, (idx + 1) * step)
            prev_end = e_s
            out.append({
                "word": orig_tok,
                "start_sec": s_s,
                "end_sec": e_s,
                "start_frame": max(0, int(round(s_s * fps))),
                "end_frame": max(1, int(round(e_s * fps))),
            })
        return out
    return []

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
    episode_chip_tokens = collect_episode_chip_tokens(beats)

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

        # Preserve natural dramatic cadence without multi-second stalls & normalize chip/model numbers
        clean_narration = re.sub(r'\.{2,}', ', ', narration)
        clean_narration = re.sub(r'—|–', ', ', clean_narration)
        clean_narration = re.sub(r'\s+', ' ', clean_narration).strip()
        spoken_narration, token_map = normalize_text_for_tts(clean_narration, chip_tokens=episode_chip_tokens)

        try:
            audio_bytes, raw_words = await _collect_tts_stream(
                edge_tts, spoken_narration, cfg["voice"], cfg["rate"], cfg["pitch"], fps=fps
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
                edge_tts, spoken_narration, "en-US-ChristopherNeural", cfg["rate"], "+0Hz", fps=fps
            )

        audio_path.write_bytes(audio_bytes)

        # Clean broadcast voice mastering (de-boxed, de-essed, zero double-EQ stacking) at 48kHz 320k
        temp_raw = audio_path.with_suffix(".raw.mp3")
        try:
            audio_path.rename(temp_raw)
            master_chain = (
                "aresample=48000,"
                "areverse,silenceremove=start_periods=1:start_duration=0.06:start_threshold=-55dB,areverse,"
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

        raw_words = _align_word_boundaries_to_display(raw_words, token_map, dur_sec, fps=fps)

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

        # Tight energetic inter-scene breath (0.12s); extra tail cushion (0.24s) on final beat prevents syllable clip
        tail_pad = 0.24 if i == len(beats) - 1 else 0.12
        dur_frames = max(30, int(round((dur_sec + tail_pad) * fps)))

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
