"""
Stage 6: Kinetic Subtitle & Frame-Accurate Typography Engine.
Compiles broadcast-grade Submagic / Alex Hormozi style subtitles with dynamic style rotation:
- 3 Rotating Typography Presets: Hormozi Punch (Impact/Gold), MrBeast Lime (Arial Black/Lime), Cyber Cyan (Trebuchet/Cyan)
- Grouped into punchy 2-3 word chunks (optimal mobile reading pace)
- Millisecond-accurate discrete word highlighting with contextual emotion color tags
- Dynamic scale bounce pop (115% - 118%)
- Strictly anchored in the safe lower-third zone (MarginV=420) above all YouTube Shorts UI overlays.
"""
from story_pipeline.structured_log import log_print, log_recoverable_error

import re
from pathlib import Path

TYPOGRAPHY_PRESETS = [
    {
        "id": "hormozi_punch",
        "name": "Hormozi Gold",
        "font": "Anton",
        "size": 86,
        "primary": "&H00FFFFFF&",     # Pure Crisp White
        "upcoming": "&H00B8C2D4&",    # Soft Cool Silver (guides reading eye)
        "secondary": "&H0000E5FF&",   # Electric Gold Yellow
        "default_highlight": "&H0000E5FF&",
        "outline": 7,
        "shadow": 4,
        "scale_pop": 116,
    },
    {
        "id": "mrbeast_lime",
        "name": "Creator Lime",
        "font": "Anton",
        "size": 86,
        "primary": "&H00FFFFFF&",     # Pure Crisp White
        "upcoming": "&H00B8C2D4&",
        "secondary": "&H0066FF55&",   # Crisp Neon Mint Green
        "default_highlight": "&H0066FF55&",
        "outline": 7,
        "shadow": 4,
        "scale_pop": 116,
    },
    {
        "id": "cyber_cyan",
        "name": "Cyber Cyan",
        "font": "Anton",
        "size": 84,
        "primary": "&H00FFFFFF&",     # Ice White
        "upcoming": "&H00B8C2D4&",
        "secondary": "&H00FFE600&",   # High-Contrast Electric Cyan
        "default_highlight": "&H00FFE600&",
        "outline": 7,
        "shadow": 4,
        "scale_pop": 115,
    },
]


def get_typography_preset(episode_num: int = 1, preset_id: str | None = None) -> dict:
    """Selects the typography preset, rotating across episodes to eliminate viewer visual fatigue."""
    if preset_id:
        for p in TYPOGRAPHY_PRESETS:
            if p["id"] == preset_id:
                return p
    idx = episode_num % len(TYPOGRAPHY_PRESETS)
    return TYPOGRAPHY_PRESETS[idx]


def _parse_ass_sec(ts: str) -> float:
    parts = ts.strip().split(":")
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])


def enforce_non_overlapping_timings(
    entries: list[tuple[float, float, str]],
    min_gap_sec: float = 0.02,
    max_end_sec: float | None = None,
) -> list[tuple[float, float, str]]:
    """
    Guarantees strictly non-overlapping sequential subtitle cues at ASS centisecond resolution:
    prev_end = min(prev_end, next_start - min_gap_sec).
    """
    if not entries:
        return []
    gap_cs = max(1, int(round(min_gap_sec * 100)))
    max_cs = int(round(max_end_sec * 100)) if (max_end_sec is not None and max_end_sec > 0) else None
    ordered = sorted(entries, key=lambda item: (item[0], item[1]))
    cleaned: list[tuple[int, int, str]] = []
    for raw_st, raw_en, txt in ordered:
        st_cs = max(0, int(round(raw_st * 100)))
        en_cs = max(st_cs + 2, int(round(raw_en * 100)))
        if max_cs is not None:
            en_cs = min(en_cs, max_cs)
            if st_cs >= max_cs:
                continue
        if cleaned:
            p_st, p_en, p_txt = cleaned[-1]
            if st_cs <= p_st:
                st_cs = p_st + gap_cs + 2
                en_cs = max(st_cs + 2, en_cs)
                if max_cs is not None and st_cs >= max_cs:
                    continue
            clamped_p_en = min(p_en, st_cs - gap_cs)
            if clamped_p_en <= p_st:
                if p_st + gap_cs + 1 <= en_cs:
                    st_cs = max(st_cs, p_st + 2 + gap_cs)
                    en_cs = max(st_cs + 2, en_cs)
                    cleaned[-1] = (p_st, st_cs - gap_cs, p_txt)
                else:
                    cleaned.pop()
            else:
                cleaned[-1] = (p_st, clamped_p_en, p_txt)
        cleaned.append((st_cs, en_cs, txt))
    return [(st_cs / 100.0, en_cs / 100.0, txt) for st_cs, en_cs, txt in cleaned if en_cs > st_cs]


def _safe_ass_callout_label(raw: str) -> str:
    """Normalizes stat badge labels into crisp ASCII readable by Anton in libass."""
    txt = str(raw).replace("°C", " deg C").replace("°F", " deg F").replace("°", " deg")
    txt = re.sub(r"[^A-Za-z0-9$%.,/+ -]", "", txt)
    return re.sub(r"\s+", " ", txt).strip().upper()[:22]


_STAT_UNIT_WORDS = {
    "billion", "million", "trillion", "thousand", "percent", "km/h", "mph",
    "miles", "kilometers", "years", "months", "days", "hours", "minutes",
    "seconds", "ms", "gb", "tb", "mb", "ghz", "mhz", "watts", "folds",
    "devices", "objects", "planets", "stars", "feet", "meters", "times",
}


def extract_numeric_callouts(
    beats: list[dict],
    fps: int = 30,
    max_callouts: int = 4,
    min_gap_sec: float = 3.2,
) -> list[dict]:
    """
    Detects key numeric facts ($7.4B, 122,000 km/h, 25%, 6,000) across synchronized word
    timings and returns animated pop-up badge events within the video timeline.
    """
    total_dur = sum(float(b.get("duration_in_frames", 348)) / fps for b in beats)
    callouts: list[dict] = []
    running_sec = 0.0
    last_start = -min_gap_sec

    for beat in beats:
        beat_dur = float(beat.get("duration_in_frames", 348)) / fps
        words = beat.get("words") or []
        for idx, w in enumerate(words):
            raw_tok = str(w.get("word") or "").strip(".,!?;:\"'()")
            if not raw_tok or not re.search(r"\d", raw_tok):
                continue
            has_symbol = any(sym in raw_tok for sym in ("$", "%", "/", "°"))
            digits_only = re.sub(r"[^0-9.]", "", raw_tok)
            try:
                num_val = float(digits_only) if digits_only else 0.0
            except ValueError:
                num_val = 0.0

            label = raw_tok
            if idx + 1 < len(words):
                nxt_clean = str(words[idx + 1].get("word") or "").strip(".,!?;:\"'()")
                nxt_low = nxt_clean.lower()
                if nxt_low in ("percent", "pct"):
                    label = f"{raw_tok.rstrip('%')}%"
                elif nxt_low in _STAT_UNIT_WORDS or nxt_low.endswith(("/h", "/s", "°c", "°f")):
                    label = f"{raw_tok} {nxt_clean}"
                elif not has_symbol and num_val < 100 and "." not in digits_only:
                    # Skip bare small integers unless accompanied by a unit/currency/percent
                    continue
            elif not has_symbol and num_val < 100 and "." not in digits_only:
                continue

            clean_label = _safe_ass_callout_label(label)
            if not clean_label or len(clean_label) < 2:
                continue

            st_sec = round(max(0.0, running_sec + float(w.get("start_frame", 0) or 0) / fps), 2)
            if st_sec - last_start < min_gap_sec:
                continue
            en_sec = round(min(total_dur, st_sec + 1.85), 2)
            if en_sec - st_sec < 0.45:
                continue

            callouts.append({"text": clean_label, "start_sec": st_sec, "end_sec": en_sec})
            last_start = st_sec
            break  # At most 1 punchy stat badge per beat
        running_sec += beat_dur
        if len(callouts) >= max_callouts:
            break
    return callouts


def render_top_progress_bar_events(total_dur_sec: float) -> list[str]:
    """
    Renders a sleek 4px glowing progress bar across the upper Shorts safe edge (y=232, x=80..898).
    """
    end_ts = format_ass_time(max(0.1, float(total_dur_sec)))
    dur_ms = max(100, int(round(float(total_dur_sec) * 1000)))
    track = (
        f"Dialogue: 3,0:00:00.00,{end_ts},Default,,0,0,0,,"
        r"{\an7\pos(80,232)\p1\bord0\shad0\c&HFFFFFF&\alpha&HCC&}m 0 0 l 818 0 l 818 4 l 0 4{\p0}"
    )
    beam = (
        f"Dialogue: 4,0:00:00.00,{end_ts},Default,,0,0,0,,"
        rf"{{\an7\pos(80,232)\p1\bord3\blur6\3c&H00FFE600&\3a&H55&\c&H00FFE600&"
        rf"\clip(80,224,84,244)\t(0,{dur_ms},\clip(80,224,898,244))}}m 0 0 l 818 0 l 818 4 l 0 4{{\p0}}"
    )
    return [track, beam]


def verify_mobile_safe_zones(ass_path: Path) -> tuple[bool, list[str]]:
    """
    Verifies 1080x1920 YouTube Shorts UI safe-zone margins inside an .ass file:
    - TopHookBanner & ProgressBar stay below top 12% (>=231px) and left of right 15% rail (>=162px).
    - StatCallout stays cleanly between TopHookBanner and KineticSub.
    - KineticSub stays above bottom 24% (MarginV >= 461) and left of right 15% rail (MarginR >= 162).
    """
    if not ass_path.exists():
        return False, ["Missing ASS subtitle file"]
    issues: list[str] = []
    for ln in ass_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if ln.startswith("Dialogue:") and r"\p1" in ln and r"\pos(" in ln:
            m_pos = re.search(r"\\pos\((\d+),(\d+)\)", ln)
            if m_pos:
                px, py = int(m_pos.group(1)), int(m_pos.group(2))
                if py < 231:
                    issues.append(f"ProgressBar y={py} intrudes into top 12% (<231px)")
                if px < 60:
                    issues.append(f"ProgressBar x={px} too close to left edge")
            continue
        if not ln.startswith("Style:"):
            continue
        parts = ln.split(",")
        if len(parts) <= 21:
            continue
        sname = parts[0].split(":", 1)[-1].strip()
        try:
            mr = int(parts[20].strip())
            mv = int(parts[21].strip())
        except Exception as exc_sz:
            log_recoverable_error("kinetic_subtitle_engine.safe_zone_parse", exc_sz)
            continue
        if sname == "TopHookBanner":
            if mv < 231:
                issues.append(f"TopHookBanner MarginV={mv} intrudes into top 12% (<231px)")
            if mr < 162:
                issues.append(f"TopHookBanner MarginR={mr} intrudes into right 15% rail (<162px)")
        elif sname == "StatCallout":
            if mv < 340:
                issues.append(f"StatCallout MarginV={mv} overlaps top header (<340px)")
            if mr < 162:
                issues.append(f"StatCallout MarginR={mr} intrudes into right 15% rail (<162px)")
        elif sname == "KineticSub":
            if mv < 461:
                issues.append(f"KineticSub MarginV={mv} intrudes into bottom 24% (<461px)")
            if mr < 162:
                issues.append(f"KineticSub MarginR={mr} intrudes into right 15% rail (<162px)")
    return (len(issues) == 0), issues


def enforce_non_overlapping_ass_file(ass_path: Path, min_gap_sec: float = 0.02) -> Path:
    """Normalizes any existing .ass file's KineticSub dialogues so zero cues overlap."""
    if not ass_path.exists():
        return ass_path
    lines = ass_path.read_text(encoding="utf-8", errors="replace").splitlines()
    other_lines: list[str] = []
    kinetic_raw: list[tuple[float, float, str]] = []
    insert_idx: int | None = None
    for ln in lines:
        if ln.startswith("Dialogue:") and ",KineticSub," in ln:
            cols = ln.split(",", 9)
            if len(cols) == 10:
                try:
                    if insert_idx is None:
                        insert_idx = len(other_lines)
                    kinetic_raw.append((_parse_ass_sec(cols[1]), _parse_ass_sec(cols[2]), cols[9]))
                    continue
                except Exception as exc_ts:
                    log_recoverable_error("kinetic_subtitle_engine.parse_ass_ts", exc_ts)
        other_lines.append(ln)
    if not kinetic_raw:
        return ass_path
    clean_cues = enforce_non_overlapping_timings(kinetic_raw, min_gap_sec=min_gap_sec)
    formatted = [f"Dialogue: 2,{format_ass_time(st)},{format_ass_time(en)},KineticSub,,0,0,0,,{txt}" for st, en, txt in clean_cues]
    at = len(other_lines) if insert_idx is None else insert_idx
    merged = other_lines[:at] + formatted + other_lines[at:]
    ass_path.write_text("\n".join(merged), encoding="utf-8")
    return ass_path


def format_ass_time(seconds: float) -> str:
    """Formats seconds to ASS subtitle timestamp: H:MM:SS.cs"""
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        cs = 99
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def build_subtitle_chunks(words: list[dict], max_words_per_chunk: int = 3, max_chars: int = 16) -> list[dict]:
    """Groups words into crisp single-line mobile chunks (never wrapping awkwardly)."""
    if not words:
        return []

    chunks = []
    idx = 0
    while idx < len(words):
        group = []
        char_len = 0
        while idx < len(words) and len(group) < max_words_per_chunk:
            w_txt = str(words[idx].get("word", "")).strip()
            projected = char_len + len(w_txt) + (1 if group else 0)
            if group and projected > max_chars:
                break
            group.append(words[idx])
            char_len = projected
            idx += 1
        if not group:
            group = [words[idx]]
            idx += 1

        chunks.append({
            "chunk_id": len(chunks),
            "text": " ".join(w["word"] for w in group).upper(),
            "start_frame": group[0]["start_frame"],
            "end_frame": group[-1]["end_frame"],
            "words": [
                {
                    "word": w["word"].upper().replace("{", "").replace("}", ""),
                    "start_frame": w["start_frame"],
                    "end_frame": w["end_frame"],
                }
                for w in group
            ],
        })

    # Keep chunks continuous between quick phrases without blank flicker
    for i in range(len(chunks) - 1):
        if chunks[i]["end_frame"] < chunks[i + 1]["start_frame"]:
            gap = chunks[i + 1]["start_frame"] - chunks[i]["end_frame"]
            if gap <= 8:
                chunks[i]["end_frame"] = chunks[i + 1]["start_frame"]

    return chunks


def _normalize_ass_color(raw: str) -> str:
    val = str(raw).replace(r"{\c", "").replace("}", "").strip()
    if not val.startswith("&H"):
        return "&H0000E5FF&"
    return val if val.endswith("&") else f"{val}&"


def get_word_highlight_tags(
    word: str,
    default_highlight: str = "&H0000E5FF&",
    scale_pop: int = 116,
) -> tuple[str, str, str]:
    """
    Returns clean inline ASS kinetic tags for the actively spoken word without \\r side effects.
    """
    w_clean = word.lower().strip(".,!?;:\"'")
    emoji = ""

    if any(c.isdigit() for c in w_clean) or w_clean in (
        "hundred", "thousand", "million", "billion", "trillion", "zero",
        "percent", "years", "hours", "seconds", "liters", "miles", "gravity", "double",
    ):
        fill_color = "&H0066FF55&"  # Vivid Mint Green
    elif w_clean in (
        "die", "death", "kill", "destroyed", "terror", "crushed", "shattered",
        "exploded", "fatal", "suffocate", "warning", "catastrophe", "violently",
        "radiation", "lethal", "toxic", "fall", "collapse", "danger", "vanish", "dead",
    ):
        fill_color = "&H005252FF&"  # Crisp Hot Coral Red
    elif w_clean in (
        "what", "why", "how", "secret", "never", "mystery", "shocking",
        "hidden", "truth", "discovered", "impossible", "imagine", "paradox",
    ):
        fill_color = "&H00FFE600&"  # Electric Cyan
    else:
        fill_color = _normalize_ass_color(default_highlight)

    peak_pop = scale_pop + 6
    bounce_tags = rf"\t(0,50,\fscx{peak_pop}\fscy{peak_pop})\t(50,125,\fscx{scale_pop}\fscy{scale_pop})"
    pop_prefix = rf"{{\c{fill_color}\bord8{bounce_tags}}}"
    reset_suffix = r"{\fscx100\fscy100\bord7\c&H00FFFFFF&}"
    return pop_prefix, emoji, reset_suffix


def get_word_highlight_color(word: str) -> str:
    """Backward compatibility shim."""
    prefix, _, _ = get_word_highlight_tags(word)
    return prefix


def compile_kinetic_subtitles(
    beats: list[dict],
    output_ass_path: Path,
    episode_num: int = 1,
    preset_id: str | None = None,
    top_hook_banner: str | None = None,
    riddle_options: list[str] | None = None,
) -> Path:
    """Compiles creator-grade Anton ASS subtitles with persistent hook badge & 3-state karaoke."""
    preset = get_typography_preset(episode_num=episode_num, preset_id=preset_id)
    log_print(f"  ✨ [Typography Engine] Active Subtitle Style: '{preset['name']}' (Font: {preset['font']}, Size: {preset['size']}px, Pop: {preset['scale_pop']}%)")

    if not top_hook_banner and beats:
        top_hook_banner = beats[0].get("top_hook_banner") or beats[0].get("banner") or ""

    # Safe-zone locked header (MarginV=252 sits cleanly below 4px progress bar at y=232; MarginR=175 > 162px)
    banner_style = "Style: TopHookBanner,Anton,56,&H0000E5FF,&H00FFFFFF,&H55080A12,&H77000000,0,0,0,0,100,100,2,0,3,14,2,8,80,175,252,1\n"
    stat_style = "Style: StatCallout,Anton,50,&H0066FF55,&H00FFFFFF,&H00080A12,&HCC080A12,1,0,0,0,100,100,2,0,3,16,3,8,80,175,415,1\n"
    riddle_style = "Style: RiddleCard,Anton,46,&H00FFFFFF,&H00FFFFFF,&H00000000,&HCC101018,0,0,0,0,100,100,2,0,1,6,3,5,65,175,0,1\n"

    upcoming_col = preset.get("upcoming", "&H00B8C2D4&")
    header = f"""[Script Info]
Title: Kinetic Viral Story Subtitles
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{banner_style}{stat_style}{riddle_style}Style: KineticSub,{preset['font']},{preset['size']},{preset['primary']},{preset['secondary']},&H00000000&,&H96000000,0,0,0,0,100,100,3,0,1,{preset['outline']},{preset['shadow']},2,65,175,485,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    fps = 30
    total_frames = sum(beat.get("duration_in_frames", 348) for beat in beats)
    total_dur_sec = total_frames / fps

    events.extend(render_top_progress_bar_events(total_dur_sec))

    if top_hook_banner:
        clean_banner = top_hook_banner.strip().upper()
        events.append(f"Dialogue: 1,0:00:00.00,{format_ass_time(total_dur_sec)},TopHookBanner,,0,0,0,,{clean_banner}")
        log_print(f"  📌 [Top Hook Banner] Injected persistent header: '{clean_banner}' (0.0s -> {total_dur_sec:.1f}s)")

    callouts = extract_numeric_callouts(beats, fps=fps)
    for co in callouts:
        badge_txt = rf"{{\fscx65\fscy65\t(0,110,\fscx112\fscy112)\t(110,180,\fscx100\fscy100)\fad(80,140)}}[ {co['text']} ]"
        events.append(f"Dialogue: 4,{format_ass_time(co['start_sec'])},{format_ass_time(co['end_sec'])},StatCallout,,0,0,0,,{badge_txt}")
    if callouts:
        log_print(f"  📊 [Motion Graphics] Injected 4px progress bar + {len(callouts)} animated stat callout(s): {[c['text'] for c in callouts]}")

    running_time = 0.0
    visual_preroll_sec = 0.035
    kinetic_raw: list[tuple[float, float, str]] = []

    for beat in beats:
        beat_dur = beat.get("duration_in_frames", 348) / fps
        words = beat.get("words", [])
        chunks = build_subtitle_chunks(words, max_words_per_chunk=3, max_chars=16)
        beat["subtitle_chunks"] = chunks

        for chunk in chunks:
            chunk_words = chunk["words"]
            for i, target_word in enumerate(chunk_words):
                w_start = max(0.0, running_time + (target_word["start_frame"] / fps) - visual_preroll_sec)
                w_end = max(w_start + 0.04, running_time + (target_word["end_frame"] / fps) - visual_preroll_sec * 0.5)

                parts = []
                for j, w in enumerate(chunk_words):
                    if j < i:
                        parts.append(rf"{{\c&H00FFFFFF&\bord7}}{w['word']}")
                    elif j == i:
                        pop_pfx, emo, rst_sfx = get_word_highlight_tags(
                            w["word"],
                            default_highlight=preset["default_highlight"],
                            scale_pop=preset["scale_pop"],
                        )
                        parts.append(pop_pfx + w["word"] + emo + rst_sfx)
                    else:
                        parts.append(rf"{{\c{upcoming_col}\bord7}}{w['word']}")

                entry_fx = r"{\fscx93\fscy93\t(0,55,\fscx100\fscy100)}" if i == 0 else ""
                line_text = entry_fx + " ".join(parts)
                kinetic_raw.append((w_start, w_end, line_text))

            last_w_end = max(0.0, running_time + (chunk_words[-1]["end_frame"] / fps) - visual_preroll_sec * 0.5)
            chunk_end = min(total_dur_sec, running_time + (chunk["end_frame"] / fps))
            if chunk_end > last_w_end + 0.04:
                plain_text = " ".join(w["word"] for w in chunk_words)
                kinetic_raw.append((last_w_end, chunk_end, plain_text))

        running_time += beat_dur

    for k_st, k_en, line_text in enforce_non_overlapping_timings(kinetic_raw, min_gap_sec=0.02, max_end_sec=total_dur_sec):
        events.append(f"Dialogue: 2,{format_ass_time(k_st)},{format_ass_time(k_en)},KineticSub,,0,0,0,,{line_text}")

    # Interactive Riddle Options Card (Injected during the final 4-6 seconds)
    if not riddle_options and beats:
        riddle_options = beats[0].get("riddle_options")

    if riddle_options and len(riddle_options) >= 4:
        clean_opts = [re.sub(r"[^\x00-\x7F]+", "", str(o)).strip() for o in riddle_options]
        r_start = max(0.0, total_dur_sec - 5.5)
        opt_text = (
            rf"{{\an5\pos(540,1180)\bord5\shad0\c&H0000FFFF&\b1\fs44}}"
            rf"[ A: {clean_opts[0]} ]      [ B: {clean_opts[1]} ]\N\N"
            rf"{{\c&H0000FFFF&\b1\fs44}}[ C: {clean_opts[2]} ]      [ D: {clean_opts[3]} ]\N\N"
            rf"{{\fs32\c&HFFFFFF&\b1}}COMMENT YOUR ANSWER BELOW!"
        )
        events.append(f"Dialogue: 3,{format_ass_time(r_start)},{format_ass_time(total_dur_sec)},RiddleCard,,0,0,0,,{opt_text}")
        log_print(f"  🎯 [Riddle Overlay] Injected interactive options card: {clean_opts} ({r_start:.1f}s -> {total_dur_sec:.1f}s)")

    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    output_ass_path.write_text(header + "\n".join(events), encoding="utf-8")
    return output_ass_path
