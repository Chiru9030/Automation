"""
Autonomous Dynamic Story-to-Shorts Pipeline Runner (7-Stage Viral Production Engine).
Runs continuously on a 5-hour schedule or 1-click cloud trigger without manual book uploads:
1. Stage 1: Unique Viral Curiosity Topic Generator ("What If", Paradoxes, Shocking Science).
2. Stage 2: Hook-Driven 59-Second Narrative Script Engine (Retention hooks every 10 seconds).
   -> Auditor Gate 1: Narrative structure, pacing, word count verification.
3. Stage 3: High-Definition 3D Pixar & CGI Image Generator (Imagen 3 / Pollinations Free Tier).
   -> Auditor Gate 2: Resolution & image asset integrity verification.
4. Stage 4 & 5: Multi-Speaker Neural Voiceover & Exact Frame-Accurate Timing Engine.
   -> Auditor Gate 3: Neural audio alignment & strict <59s duration verification.
5. Stage 6: Kinetic Subtitle & Typography Engine (Submagic / Hormozi discrete word highlighting).
   -> Auditor Gate 4: Frame-accurate ASS event verification.
6. Stage 7 & Render: Native Hardware-Accelerated Video Synthesis with multi-track audio mix.
   -> Auditor Gate 5: Deep ffprobe quality certification (1080x1920, <59s, AAC audio).
7. High-CTR Thumbnail Generation & Social Publishing (YouTube Shorts & Instagram Reels).
8. Perpetual History Tracking.
"""
import warnings

warnings.filterwarnings("ignore", category=FutureWarning, module=r"google\.api_core\._python_package_support")

from story_pipeline.structured_log import log_print, log_recoverable_error

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
VIDEO_APP_DIR = BASE_DIR / "video-app"
PUBLIC_DIR = VIDEO_APP_DIR / "public"
PUBLIC_AUDIO_DIR = PUBLIC_DIR / "audio"
PUBLIC_IMAGES_DIR = PUBLIC_DIR / "images"
PUBLIC_SFX_DIR = PUBLIC_DIR / "sfx"
DATA_JSON_PATH = VIDEO_APP_DIR / "src" / "storyData.json"
OUTPUT_DIR = VIDEO_APP_DIR / "out"

from prompts.script_prompts import clip_clean_words as _clip_words
from story_pipeline.story_extractor import (
    extract_next_story_slice,
    load_history,
    save_history,
)
from story_pipeline.viral_topic_engine import generate_unique_viral_topic
from story_pipeline.news_trend_engine import generate_news_grounded_topic
from story_pipeline.viral_script_engine import generate_viral_script
from story_pipeline.hd_image_engine import (
    generate_all_beat_images,
    generate_and_audit_stage3_visuals,
    generate_hd_image,
)
from story_pipeline.neural_audio_engine import build_audio_and_timings_sync
from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles
from story_pipeline.text_to_video_engine import generate_all_scene_videos
from story_pipeline.quota_planner import (
    can_upload_youtube_today,
    mark_youtube_quota_exhausted,
    print_daily_monthly_budget_banner,
    record_render_stats,
    record_youtube_upload,
    use_custom_thumbnails,
)
from story_pipeline.self_trainer import (
    attach_youtube_video_id,
    learn_from_rejection,
    load_learned_rules,
    optimize_ab_titles_24h,
    record_episode_outcome,
    sync_youtube_analytics_feedback,
)
from story_pipeline.strict_auditor_v2 import (
    AuditFailure as AuditFailureV2,
    gate1_script_structure,
    gate2_llm_quality,
    gate3_image_assets,
    gate4_video_clips,
    gate5_audio,
    gate6_subtitles,
    gate7_final_video,
)
from story_pipeline.strict_pipeline_auditor import (
    audit_story_script,
    audit_scientific_factuality,
    audit_visual_assets,
    audit_audio_sync,
    audit_subtitles_file,
    audit_final_rendered_video,
    QualityAuditError,
)
from story_pipeline.sfx_generator import generate_all_sfx
from story_pipeline.fast_video_engine import render_fast_story_video
from story_pipeline.thumbnail_generator import generate_high_ctr_thumbnail
from story_pipeline.telegram_notifier import (
    notify_success,
    notify_error,
    notify_fallback,
    notify_zero_upload_blocked,
    notify_audit_rejection,
    notify_quota_exceeded,
    notify_auth_required,
    RUN_TRACKER,
)
from story_pipeline.backlog_publisher import (
    enqueue_backlog_episode,
    get_pending_backlog,
    dequeue_backlog_episode,
    restore_backlog_artifacts,
)
from story_pipeline.storage_cleaner import cleanup_storage
from story_pipeline.training_pipeline import auto_heal_pipeline_state, trigger_failure_training
from audio_generator import generate_music_for_genre
from main import upload_to_youtube, upload_to_instagram


def get_category_weighted_tags(genre: str, chapter_title: str, base_seo_tags: list) -> list:
    """Dynamically weights and injects category-specific keywords for maximum search reach."""
    genre_lower = (genre or "").lower()
    title_lower = (chapter_title or "").lower()

    cat_tags = []
    if any(k in genre_lower or k in title_lower for k in ["space", "astronomy", "black hole", "galaxy", "planet", "solar", "alien", "cosmos"]):
        cat_tags = ["space exploration", "astrophysics", "black hole paradox", "cosmic mysteries", "nasa", "james webb", "astronomy facts"]
    elif any(k in genre_lower or k in title_lower for k in ["ocean", "deep sea", "megalodon", "mariana", "underwater", "creature", "shark", "monster"]):
        cat_tags = ["deep sea creatures", "ocean mysteries", "mariana trench", "prehistoric monsters", "marine biology", "ancient predators"]
    elif any(k in genre_lower or k in title_lower for k in ["biology", "human body", "medical", "brain", "body", "dna", "pee", "heart", "organ", "sleep"]):
        cat_tags = ["human body facts", "medical mysteries", "biology what if", "anatomy facts", "science experiments", "health bizarre"]
    elif any(k in genre_lower or k in title_lower for k in ["earth", "geology", "volcano", "lava", "tsunami", "earthquake", "weather", "atmosphere"]):
        cat_tags = ["geology facts", "natural disasters", "supervolcano", "earth science", "planet earth", "extreme conditions"]
    elif any(k in genre_lower or k in title_lower for k in ["quantum", "physics", "time", "dimension", "multiverse", "relativity"]):
        cat_tags = ["quantum physics", "time travel paradox", "parallel universe", "physics mind blown", "quantum mechanics"]
    else:
        cat_tags = ["mind blowing science", "unsolved mysteries", "crazy facts", "hypothetical scenario", "bizarre phenomena"]

    combined = list(dict.fromkeys(base_seo_tags + cat_tags + ["shorts", "viral", "facts", "whatif", "animation", "science", "story"]))
    return combined[:25]


USE_DYNAMIC_TOPICS = os.getenv("USE_DYNAMIC_TOPICS", "true").lower() == "true"
RENDER_ENGINE = os.getenv("RENDER_ENGINE", "fast")
MAX_RENDER_RETRIES = 2
RENDER_TIMEOUT_SECONDS = 600


def render_with_remotion(cmd: list, cwd: str, out_file: Path) -> bool:
    """Executes Remotion video render with breakout logic."""
    for attempt in range(1, MAX_RENDER_RETRIES + 1):
        log_print(f"\n🎬 [Attempt {attempt}/{MAX_RENDER_RETRIES}] Rendering Remotion composition...")
        try:
            result = subprocess.run(
                cmd,
                cwd=cwd,
                timeout=RENDER_TIMEOUT_SECONDS,
                check=False,
            )
            if result.returncode == 0 and out_file.exists() and out_file.stat().st_size > 100_000:
                log_print(f"✅ Render succeeded on attempt {attempt}!")
                return True
            else:
                log_print(f"⚠️ Render failed with exit code: {result.returncode}")
        except subprocess.TimeoutExpired:
            log_print(f"⏱️ TIMEOUT: Rendering exceeded {RENDER_TIMEOUT_SECONDS}s.")
            if out_file.exists():
                out_file.unlink(missing_ok=True)
        except Exception as e:
            log_print(f"⚠️ Unexpected render exception: {e}")

        if attempt < MAX_RENDER_RETRIES:
            time.sleep(5)

    return False


PIPELINE_VERSION = "v3.4"

_BANNED_SHORTS_HASHTAGS = {"#viral", "#reels", "#fyp", "#trending", "#viralvideos"}


def _extract_news_source_name(topic_data: dict, script_data: dict) -> str:
    """Extracts clean publisher attribution (e.g. 'The Guardian', 'NASA') from Stage 1 news metadata."""
    explicit = str(topic_data.get("news_source_name") or script_data.get("news_source_name") or "").strip()
    if explicit and explicit.lower() not in ("unknown", "none", "n/a", "science & technology viral curiosity"):
        return explicit[:45]
    headline = str(topic_data.get("news_source_headline") or script_data.get("news_inspiration") or "").strip()
    if " - " in headline:
        cand = headline.rsplit(" - ", 1)[-1].strip()
        if 2 <= len(cand) <= 45 and not cand.endswith("."):
            return cand
    low = headline.lower()
    for token, pub in (("nasa", "NASA"), ("techcrunch", "TechCrunch"), ("nature", "Nature")):
        if token in low:
            return pub
    return ""


def _build_clean_shorts_hashtags(raw_tags: list[str] | None, genre: str, topic: str) -> list[str]:
    """Keeps #shorts plus 2-3 topic-specific hashtags only (drops generic #viral/#reels spam)."""
    cleaned: list[str] = ["#shorts"]
    seen = {"#shorts"}
    for tag in (raw_tags or []):
        t = str(tag or "").strip()
        if not t:
            continue
        if not t.startswith("#"):
            t = f"#{re.sub(r'[^A-Za-z0-9_]', '', t)}"
        low = t.lower()
        if len(low) < 3 or low in seen or low in _BANNED_SHORTS_HASHTAGS:
            continue
        seen.add(low)
        cleaned.append(low)
        if len(cleaned) >= 4:
            return cleaned
    g_low = f"{genre} {topic}".lower()
    pool = (
        ["#space", "#astronomy", "#nasa"] if any(k in g_low for k in ("space", "nasa", "planet", "orbit", "star", "cosmic", "meteor"))
        else ["#cybersecurity", "#ai", "#tech"] if any(k in g_low for k in ("ai", "hack", "chip", "tech", "crypto", "code", "server"))
        else ["#medicine", "#biology", "#science"] if any(k in g_low for k in ("measles", "immune", "brain", "body", "virus", "health"))
        else ["#science", "#discoveries", "#facts"]
    )
    for tag in pool:
        if tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
        if len(cleaned) >= 4:
            break
    return cleaned[:4]


def build_shorts_description(
    chapter_title: str,
    ep_num: int,
    full_text: str,
    script_data: dict,
    topic_data: dict,
    raw_hashtags: list[str] | None = None,
    genre: str = "",
) -> tuple[str, list[str]]:
    """
    Formats high-trust Shorts descriptions:
      - Line 1: 1-sentence hook + topic-specific engagement question
      - Body: Full narration text for YouTube Search SEO
      - Footer: Episode {N} (• Source: {source_name}) + #shorts & 2-3 topic hashtags
    """
    hook_override = " ".join(str(script_data.get("description_hook") or "").split()).strip()
    if hook_override and "?" in hook_override:
        line_1 = hook_override
    else:
        hook_part = str(topic_data.get("hook_premise") or script_data.get("hook_premise") or "").strip().split(". ")[0].strip()
        if hook_part and not hook_part.endswith((".", "!", "?")):
            hook_part += "."
        if not hook_part:
            hook_part = f"{chapter_title.rstrip('?!.')}."
        q_raw = str(script_data.get("pinned_comment") or "").strip()
        q_match = re.search(r"([^.!?]*\?)", q_raw)
        question = q_match.group(1).strip() if q_match else f"What surprises you most about {chapter_title.rstrip('?!.')}?"
        line_1 = f"{hook_part} {question}".strip()

    source_name = _extract_news_source_name(topic_data, script_data)
    footer_meta = f"Episode {ep_num} • Source: {source_name}" if source_name else f"Episode {ep_num}"
    clean_hashtags = _build_clean_shorts_hashtags(raw_hashtags, genre, chapter_title)
    desc = f"{line_1}\n\n{full_text.strip()}\n\n{footer_meta}\n{' '.join(clean_hashtags)}"
    return desc, clean_hashtags


def _normalize_ab_title(raw_title: str, ep_num: int, fallback: str) -> str:
    """Normalizes candidate Short title to <=95 chars cleanly with #shorts suffix."""
    base = (raw_title or "").strip() or fallback
    suffix = f" (Ep {ep_num}) #shorts"
    if "#shorts" in base.lower():
        if len(base) <= 95:
            return base
        clean_core = re.sub(r"#shorts\b", "", base, flags=re.IGNORECASE).strip(" -|:")
        return f"{_clip_words(clean_core, 85)} #shorts"[:95]
    max_body = 94 - len(suffix)
    return f"{_clip_words(base, max_body)}{suffix}"[:95]


def _resolve_ab_title_pair(chapter_title: str, ep_num: int, script_data: dict) -> tuple[str, str]:
    """Returns distinct (title_a, title_b) pair, preferring LLM A/B titles with clean fallbacks."""
    clean_concept = re.sub(
        r"^(?:What happens if you(?: accidentally)?|What happens if|What if you(?: accidentally)?|What if)\s+",
        "",
        chapter_title,
        flags=re.IGNORECASE,
    ).strip("?!. ")
    clean_concept = (clean_concept[:1].upper() + clean_concept[1:]) if clean_concept else chapter_title
    suffix = f" (Ep {ep_num}) #shorts"
    short_chapter = _clip_words(chapter_title, 94 - len(suffix))
    short_truth = _clip_words(clean_concept, 94 - len("The Shocking Truth: ") - len(suffix))
    fallback_a = f"{short_chapter}{suffix}"[:95]
    fallback_b = f"The Shocking Truth: {short_truth}{suffix}"[:95]

    raw_a = str(script_data.get("title_a") or "").strip()
    raw_b = str(script_data.get("title_b") or "").strip()
    title_a = _normalize_ab_title(raw_a, ep_num, fallback_a) if raw_a else fallback_a
    title_b = _normalize_ab_title(raw_b, ep_num, fallback_b) if raw_b else fallback_b
    if title_b.lower() == title_a.lower():
        alt_inside = _clip_words(clean_concept, 94 - len("Inside: ") - len(suffix))
        title_b = f"Inside: {alt_inside}{suffix}"[:95]
    return title_a, title_b


def process_next_story(custom_topic: str | None = None, publish: bool = True) -> dict:
    RUN_TRACKER.reset()
    log_print("\n==================================================================")
    log_print(f" 🚀 Autonomous Viral Story Video Pipeline ({PIPELINE_VERSION}) Initiated")
    log_print("==================================================================")
    auto_heal_pipeline_state()
    sync_youtube_analytics_feedback()
    if publish:
        optimize_ab_titles_24h()
    print_daily_monthly_budget_banner()

    current_stage = "Stage 1: Trending News Viral Topic Generator"
    ep_num: int = max(1, int(load_history().get("episode_count", 0)) + 1)
    chapter_title: str = (custom_topic or os.getenv("CUSTOM_TOPIC") or "").strip() or f"Episode #{ep_num}"
    RUN_TRACKER.set_topic(chapter_title, ep_num)
    try:
        # -------------------------------------------------------------
        # STAGE 0.0: Pre-Flight Storage Pruning (Prevents Disk Exhaustion)
        # -------------------------------------------------------------
        try:
            cleanup_storage(keep_episodes=3, verbose=True)
        except Exception as e_clean:
            log_print(f"⚠️ [Storage Cleaner Notice] Pre-flight cleanup warning: {e_clean}")

        # -------------------------------------------------------------
        # STAGE 0: Quota Budget & Backlog Queue Drainage
        # -------------------------------------------------------------
        if publish:
            pending_backlog = get_pending_backlog()
            allowed_today, quota_msg, allow_comment = can_upload_youtube_today()
            log_print(f"🧮 [Quota Gate] {quota_msg}")

            if pending_backlog:
                item = pending_backlog[0]
                queued_ep = item.get("episode_num")
                RUN_TRACKER.set_topic(item.get("title") or f"Episode #{queued_ep}", queued_ep or ep_num)
                vid_p = Path(item.get("video_path", ""))
                thumb_p = Path(item.get("thumbnail_path", ""))
                if not allowed_today:
                    log_print(f"⚠️ [Quota Gate] {quota_msg} Skipping backlog upload & preserving compute.")
                    return {
                        "status": "QUOTA_POSTPONED",
                        "episode": queued_ep,
                        "reason": quota_msg,
                    }
                if not vid_p.exists():
                    vid_p, thumb_p = restore_backlog_artifacts(item, OUTPUT_DIR)
                if vid_p.exists():
                    log_print(f"\n📦 [Backlog Queue Engine] Publishing queued Episode #{queued_ep}: '{item.get('title')}'")
                    yt_res = upload_to_youtube(
                        str(vid_p),
                        item.get("title"),
                        item.get("description"),
                        item.get("tags", []),
                        thumbnail_path=str(thumb_p) if (thumb_p.exists() and use_custom_thumbnails()) else None,
                        pinned_comment=item.get("pinned_comment"),
                        allow_comment=allow_comment,
                    )
                    if not (yt_res.startswith("[QUOTA_EXCEEDED]") or yt_res.startswith("[AUTH_EXPIRED]") or yt_res.startswith("[UPLOAD_FAILED]")):
                        log_print(f"🎉 [Backlog Queue Engine] Successfully published queued Episode #{queued_ep}!")
                        record_youtube_upload(used_thumbnail=(thumb_p.exists() and use_custom_thumbnails()), used_comment=allow_comment)
                        vid_m = re.search(r"Video ID:\s*([a-zA-Z0-9_-]+)", yt_res)
                        if vid_m:
                            attach_youtube_video_id(queued_ep, vid_m.group(1), topic=item.get("title", ""))
                        dequeue_backlog_episode(queued_ep)
                        history = load_history()
                        proc_list = history.get("processed_chapters", [])
                        proc_list.append(item.get("chapter_id"))
                        history["processed_chapters"] = proc_list
                        history["episode_count"] = queued_ep
                        topics = history.get("generated_topics", [])
                        topics.append(item.get("title"))
                        history["used_topics"] = list(set(history.get("used_topics", []) + [item.get("title")]))
                        save_history(history)
                        notify_success(
                            episode_num=queued_ep,
                            title=item.get("title"),
                            duration=item.get("duration", 58.0),
                            size_mb=item.get("size_mb", 50.0),
                            youtube_res=yt_res,
                            video_path=vid_p,
                        )
                        return {
                            "status": "BACKLOG_PUBLISHED",
                            "episode": queued_ep,
                            "title": item.get("title"),
                            "youtube_res": yt_res,
                        }
                    else:
                        if yt_res.startswith("[QUOTA_EXCEEDED]"):
                            mark_youtube_quota_exhausted()
                        log_print(f"⚠️ [Backlog Queue Engine] YouTube upload waiting ({yt_res}). Exiting cleanly.")
                        return {
                            "status": "UPLOAD_POSTPONED",
                            "episode": queued_ep,
                            "reason": yt_res,
                        }
                else:
                    log_print(f"🧹 [Backlog Queue Engine] Purging stale Ep #{queued_ep} (file missing on runner: {vid_p.name})")
                    dequeue_backlog_episode(queued_ep)
            elif not allowed_today:
                # Daily quota reached and queue already exists; skip unneeded re-rendering until PT reset
                log_print(f"🛑 [Quota Gate] {quota_msg} Daily upload limit cleanly honored.")
                return {
                    "status": "DAILY_QUOTA_REACHED",
                    "reason": quota_msg,
                }
        # -------------------------------------------------------------
        # STAGE 1: Dynamic Viral Topic Generator or Custom User Topic
        # -------------------------------------------------------------
        custom_override = custom_topic or os.getenv("CUSTOM_TOPIC")
        if custom_override and custom_override.strip():
            log_print(f"\n💡 [Custom User Topic Mode] Generating video for: '{custom_override.strip()}'")
            history = load_history()
            ep_num = history.get("episode_count", 0) + 1
            c_low = custom_override.lower()
            if any(k in c_low for k in ["nakli", "note", "golu", "samosa", "riddle", "paheli", "puzzle", "nuksaan"]):
                cat = "Viral Paheli / Riddle Skit"
                style = "Flat 2D vector cartoon, cute Indian shopkeeper, chibi art style, storybook aesthetic"
                banner = "GOLU SAMOSA CORNER: KUL NUKSAAN KITNA HUA?"
                r_opts = ["₹200", "₹500", "₹800", "₹1000"]
            elif any(k in c_low for k in ["jungle", "lion", "don", "king", "fable", "wild", "animal"]):
                cat = "Animated Cartoon Fable"
                style = "Flat 2D vector illustration, cute lion king on golden throne, jungle foliage, storybook art"
                banner = "JUNGLE KA ASLI DON: WHO RULES THE WILD?"
                r_opts = None
            elif any(k in c_low for k in ["brand", "reels", "comment", "friend", "skit", "comedy"]):
                cat = "Viral Skit / Relatable Comedy"
                style = "3D Pixar animation comedy Unreal Engine 5"
                banner = custom_override.strip()[:55]
                r_opts = None
            else:
                cat = "Mind-Blowing Stories & Science"
                style = "Hyper-realistic CGI dark sci-fi Unreal Engine 5 render, 8k"
                banner = custom_override.strip()[:55]
                r_opts = None

            topic_data = {
                "topic": custom_override.strip(),
                "top_hook_banner": banner,
                "hook_premise": f"The hilarious and shocking reality of {custom_override.strip()}",
                "category": cat,
                "style": style,
                "riddle_options": r_opts,
                "episode": ep_num,
            }
        else:
            log_print("\n💡 [Stage 1/8] Generating trending-news viral topic (Gen-2 News + Self-Trained Engine)...")
            history_tmp = load_history()
            backlog_topics = [b.get("title", "") for b in get_pending_backlog() if b.get("title")]
            best_topics = [b.get("topic", "") for b in load_learned_rules().get("best_episodes", []) if b.get("topic")]
            used_list = list(
                dict.fromkeys(
                    history_tmp.get("used_topics", [])
                    + history_tmp.get("generated_topics", [])
                    + backlog_topics
                    + best_topics
                )
            )
            try:
                topic_data = generate_news_grounded_topic(used_topics=used_list)
            except Exception as e_news:
                log_print(f"⚠️ [News Engine Notice] Falling back to static topic engine ({e_news})")
                topic_data = generate_unique_viral_topic()

        ep_num = topic_data.get("episode", ep_num)
        chapter_title = topic_data.get("topic", f"Episode #{ep_num}")
        RUN_TRACKER.set_topic(chapter_title, ep_num)
        genre = topic_data.get("category", "Science & Mind-Blowing Facts")
        clean_book_name = chapter_title
        chapter_id = f"dynamic::{chapter_title}::Ep{ep_num}"
        book_name = "Dynamic Viral Curiosity Universe"

        log_print(f"🎯 Target Concept: '{chapter_title}'")
        log_print(f"   Category: {genre} | Visual Style: {topic_data.get('style', '3D Pixar')}")

        # -------------------------------------------------------------
        # STAGE 2: Script Engine + Self-Refining Multi-LLM Critic Loop
        # -------------------------------------------------------------
        current_stage = "Stage 2: Script Engine & Harsh Critic Audit"
        log_print("\n✍️ [Stage 2/8] Generating viral script + self-refining critic loop...")
        script_data = None
        critique_fb = ""
        llm_eval_score = 0.0
        for script_attempt in range(1, 5):
            try:
                script_data = generate_viral_script(topic_data, critique_feedback=critique_fb, attempt=script_attempt)
                script_data["episode"] = ep_num
                script_data["genre"] = genre
                script_data["title"] = chapter_title
                if not script_data.get("news_inspiration"):
                    script_data["news_inspiration"] = topic_data.get("news_source_headline", "")
                if not script_data.get("hook_premise"):
                    script_data["hook_premise"] = topic_data.get("hook_premise", "")
                audit_story_script(script_data)
                gate1_script_structure(script_data)
                g2_info = gate2_llm_quality(script_data)
                llm_eval_score = float(g2_info.get("score", 7.5))
                RUN_TRACKER.critic_score = llm_eval_score
                audit_scientific_factuality(script_data)
                if script_attempt > 1 and "Script" in RUN_TRACKER.models_used:
                    prev_m = RUN_TRACKER.models_used["Script"]
                    prev_bk = bool(RUN_TRACKER.stage_meta.get("Script", {}).get("is_backup", False))
                    RUN_TRACKER.record_stage_model("Script", prev_m, is_backup=prev_bk, retries=script_attempt - 1)
                break
            except (QualityAuditError, AuditFailureV2) as s_err:
                log_print(f"⚠️ [Script Rejection] Attempt {script_attempt}/4 failed: {s_err}")
                learn_from_rejection("Stage 2 Script/Critic", str(s_err), script_data=script_data)
                sugg = getattr(s_err, "suggestion", "")
                if not sugg and ("hook rejection" in str(s_err).lower() or "scroll-stopping" in str(s_err).lower()):
                    sugg = (
                        "Scene 1 MUST contain explicit digits (0-9, e.g. '6,000', NOT words like 'six thousand') "
                        "AND/OR end with '?' or '!' right away — rewrite Scene 1 as an urgent hook."
                    )
                draft_lines = ""
                if isinstance(script_data, dict):
                    sc_list = script_data.get("scenes") or script_data.get("beats") or []
                    draft_lines = " | ".join(
                        f"S{idx+1}: {str(s.get('narration', ''))[:95]}"
                        for idx, s in enumerate(sc_list[:5])
                    )
                critique_fb = (
                    f"Previous draft rejected: {s_err}. "
                    f"{f'Fix required: {sugg}. ' if sugg else ''}"
                    f"{f'Rejected lines to REWRITE stronger: {draft_lines}' if draft_lines else ''}"
                )
                notify_audit_rejection(
                    gate_name="Gate 1-2: Script & Harsh Critic",
                    item_name=f"Episode #{ep_num} Script",
                    reason=str(s_err),
                    attempt=script_attempt,
                    max_attempts=4,
                    action="Refining script with exact critic feedback...",
                )
                should_pivot = not (custom_override and custom_override.strip()) and (
                    (script_attempt == 2 and any(
                        k in str(s_err).lower() for k in ("scientific hallucination", "not a verified", "physically implausible", "unsupported pseudoscience")
                    ))
                    or script_attempt == 3
                )
                if should_pivot:
                    log_print("🔄 [Self-Heal Pivot] Rejecting stalled Stage 1 concept & pivoting to a fresh verifiable headline...")
                    used_list.append(chapter_title)
                    try:
                        topic_data = generate_news_grounded_topic(used_topics=used_list)
                    except Exception as e_pivot:
                        log_recoverable_error("story_runner.topic_pivot", e_pivot)
                        topic_data = generate_unique_viral_topic()
                    chapter_title = topic_data.get("topic", chapter_title)
                    RUN_TRACKER.set_topic(chapter_title, ep_num)
                    genre = topic_data.get("category", genre)
                    clean_book_name = chapter_title
                    chapter_id = f"dynamic::{chapter_title}::Ep{ep_num}"
                    critique_fb = ""
                    log_print(f"🎯 Fresh Target Concept: '{chapter_title}'")
                if script_attempt == 4:
                    raise

        # Alias beats to scenes cleanly
        beats = script_data["beats"]
        for b in beats:
            b["scene_number"] = b["beat_number"]
            b["title"] = b.get("hook_trigger", f"Beat #{b['beat_number']}")
        script_data["scenes"] = beats

        # -------------------------------------------------------------
        # Foley SFX Verification
        # -------------------------------------------------------------
        current_stage = "Foley SFX Engine"
        PUBLIC_SFX_DIR.mkdir(parents=True, exist_ok=True)
        if not (PUBLIC_SFX_DIR / "whoosh.wav").exists():
            log_print("🔊 Synthesizing Foley SFX Suite...")
            generate_all_sfx()

        # -------------------------------------------------------------
        # STAGE 3: Image Generation OR Skip when Pure T2V Mode Active
        # -------------------------------------------------------------
        video_mode = os.getenv("VIDEO_GENERATION_MODE", "i2v").strip().lower()
        skip_images = os.getenv("SKIP_IMAGE_GENERATION", "false").lower() in ("true", "1", "yes") or video_mode == "t2v"
        images_map: dict[int, Path] = {}

        if not skip_images:
            current_stage = "Stage 3: 3D Visuals & Vision Audit"
            log_print(f"\n🎨 [Stage 3/8] Generating 1080x1920 visuals for all {len(beats)} beats...")
            PUBLIC_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
            images_map = generate_and_audit_stage3_visuals(
                beats=beats,
                ep_num=ep_num,
                public_dir=PUBLIC_DIR,
                audit_visual_fn=audit_visual_assets,
                gate3_fn=gate3_image_assets,
                tracker=RUN_TRACKER,
                max_vision_retries=3,
            )
        else:
            log_print("\n⏩ [Stage 3/8] Pure Text-to-Video (T2V) mode active — skipping batch image synthesis.")

        # -------------------------------------------------------------
        # STAGE 4: Voiceover Synthesis BEFORE Video (Locks Exact Millisecond Timings!)
        # -------------------------------------------------------------
        current_stage = "Stage 4: Neural Voiceover & Word Timings"
        log_print("\n🎙️ [Stage 4/8] Synthesizing multi-speaker voiceovers & word boundaries...")
        PUBLIC_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        beats = build_audio_and_timings_sync(beats, episode_num=ep_num)
        script_data["beats"] = beats
        script_data["scenes"] = beats

        audit_audio_sync(beats, PUBLIC_DIR)
        gate5_audio(PUBLIC_AUDIO_DIR, beats)

        # -------------------------------------------------------------
        # STAGE 5: Kinetic Subtitles Compilation & Bounds Audit
        # -------------------------------------------------------------
        current_stage = "Stage 5: Kinetic Subtitles & Bounds Audit"
        log_print(f"\n✨ [Stage 5/8] Compiling discrete kinetic subtitles (Ep #{ep_num})...")
        ass_path = OUTPUT_DIR / "fast_render_tmp" / "subtitles.ass"
        from story_pipeline.kinetic_subtitle_engine import compile_kinetic_subtitles, get_typography_preset
        active_preset = get_typography_preset(episode_num=ep_num)
        RUN_TRACKER.set_typography(f"{active_preset['name']} ({active_preset['font']})")
        banner = script_data.get("top_hook_banner") or chapter_title[:55]
        r_opts = script_data.get("riddle_options") or topic_data.get("riddle_options")
        script_data["riddle_options"] = r_opts
        compile_kinetic_subtitles(beats, ass_path, episode_num=ep_num, top_hook_banner=banner, riddle_options=r_opts)
        from story_pipeline.hud_overlay_engine import append_hud_and_progress_to_ass
        actual_total_dur = sum(b.get("duration_in_frames", 360) for b in beats) / 30.0
        append_hud_and_progress_to_ass(ass_path, category=genre, total_duration=actual_total_dur, episode_num=ep_num)

        audit_subtitles_file(ass_path)
        gate6_subtitles(ass_path, expected_duration=actual_total_dur)

        # -------------------------------------------------------------
        # STAGE 6: Image-to-Video / Text-to-Video Clip Generation (Locked to Exact Audio Duration!)
        # -------------------------------------------------------------
        current_stage = "Stage 6: AI Video Generation (I2V/T2V) & Gate 4 Motion Audit"
        prefer_ai = os.getenv("LOCAL_FAST_PARALLAX", "false").lower() not in ("true", "1", "yes")
        effective_mode = "t2v" if skip_images else ("t2v" if video_mode == "t2v" else "i2v")
        log_print(f"\n🎥 [Stage 6/8] Generating exact-duration {effective_mode.upper()} video clips (prefer_ai={prefer_ai})...")
        video_clips_dir = PUBLIC_DIR / "generated_videos" / f"ep_{ep_num}"
        scene_videos, video_stats = generate_all_scene_videos(
            script_data=script_data,
            images_map=images_map,
            output_dir=video_clips_dir,
            prefer_ai_video=prefer_ai,
            video_mode=effective_mode,
            crossfade_sec=0.0,
        )
        for idx, b in enumerate(beats):
            bn = b.get("beat_number", idx + 1)
            if bn in scene_videos:
                b["generated_video_path"] = str(scene_videos[bn])
                # In T2V skip mode, extract first frame as thumbnail fallback asset if no beat image exists
                if bn not in images_map:
                    fb_img = PUBLIC_IMAGES_DIR / f"ep_{ep_num}_scene_{bn}.jpg"
                    PUBLIC_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
                    subprocess.run(
                        ["ffmpeg", "-y", "-i", str(scene_videos[bn]), "-frames:v", "1", str(fb_img)],
                        check=False, capture_output=True, timeout=10,
                    )
                    if fb_img.exists():
                        b["image_url"] = f"images/{fb_img.name}"
                        images_map[bn] = fb_img
        script_data["beats"] = beats
        script_data["scenes"] = beats

        # HARD Gate 4: Verify every scene clip resolution, sync duration & real motion
        gate4_video_clips(scene_videos, beats, crossfade_sec=0.0)

        # Generate genre-tailored sound design & 3-act audio arc
        current_stage = "Audio Mixing & BGM Engine"
        log_print(f"🎵 Generating dynamic sound design & 3-act audio arc for '{genre}'...")
        generate_all_sfx(category=genre)
        RUN_TRACKER.sfx = "D-Minor Film Score + Stereo SFX"

        with open(DATA_JSON_PATH, "w", encoding="utf-8") as f:
            json.dump(script_data, f, indent=2)

        # -------------------------------------------------------------
        # STAGE 7: Native Video Composite + Strict Gate 7 A/V Sync Audit
        # -------------------------------------------------------------
        current_stage = "Stage 7: Native Video Composite"
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out_mp4 = OUTPUT_DIR / f"story_episode_{ep_num}.mp4"

        render_success = False
        if RENDER_ENGINE == "fast":
            try:
                render_fast_story_video(script_data, out_mp4)
                render_success = out_mp4.exists() and out_mp4.stat().st_size > 100_000
            except Exception as e:
                log_print(f"⚠️ Lightning render issue ({e}). Falling back to Remotion...")

        if not render_success:
            log_print(f"\n🎬 Rendering via Remotion composition (Timeout: {RENDER_TIMEOUT_SECONDS}s)...")
            cmd = ["npx", "remotion", "render", "src/index.ts", "StoryVideo", str(out_mp4)]
            render_success = render_with_remotion(cmd, str(VIDEO_APP_DIR), out_mp4)

        if not render_success:
            raise RuntimeError("Video rendering failed across all engines.")

        current_stage = "Gate 7: Final Composite Sync & Zero-Upload Safety Audit"
        log_print("\n🛡️ [Zero-Upload Safety Guard] Running comprehensive Gate 7 pre-upload verification...")
        try:
            cert = audit_final_rendered_video(out_mp4, ass_path=ass_path)
            gate7_final_video(out_mp4, expected_duration=actual_total_dur)
        except Exception as audit_err:
            log_print(f"🛑 [ZERO-UPLOAD SAFETY HALT] Pre-upload verification rejected video: {audit_err}")
            notify_zero_upload_blocked(episode_num=ep_num, title=chapter_title, reason=str(audit_err))
            raise

        # Build A/B titles early so both outcome telemetry and history capture title_a + title_b
        title_a, title_b = _resolve_ab_title_pair(chapter_title, ep_num, script_data)

        # Persist Self-Training outcome & Video Render Stats
        record_episode_outcome(
            episode_num=ep_num,
            topic=chapter_title,
            llm_score=llm_eval_score,
            audit_verdict="PASS",
            gates={"script": "PASS", "critic": f"{llm_eval_score:.2f}", "video": f"I2V={video_stats.get('i2v', 0)},T2V={video_stats.get('t2v', 0)},Parallax={video_stats.get('parallax', 0)}", "sync": "PASS"},
            video_stats=video_stats,
            title_a=title_a,
            title_b=title_b,
            ab_active_variant="A",
        )
        record_render_stats(
            i2v_count=video_stats.get("i2v", 0),
            t2v_count=video_stats.get("t2v", 0),
            parallax_count=video_stats.get("parallax", 0),
        )
        RUN_TRACKER.critic_score = llm_eval_score
        _real_vid = video_stats.get("i2v", 0) + video_stats.get("t2v", 0) + video_stats.get("cached", 0)
        _px_vid = video_stats.get("parallax", 0)
        RUN_TRACKER.video_mix = f"🎥 {_real_vid} Real · {_px_vid} 3D"

        # -------------------------------------------------------------
        # High-CTR Thumbnail Generation
        # -------------------------------------------------------------
        current_stage = "Thumbnail Generation"
        log_print("\n📸 Generating High-CTR A/B/C Thumbnail Suite...")
        hook_hl = script_data.get("hook_headline", "WHAT HAPPENS NEXT?!")
        from story_pipeline.thumbnail_generator import generate_abc_thumbnail_suite
        thumb_suite = generate_abc_thumbnail_suite(ep_num, hook_hl, category=genre, video_path=out_mp4)
        variant_keys = ["variant_a", "variant_b", "variant_c"]
        chosen_variant_key = variant_keys[ep_num % len(variant_keys)]
        thumb_path = thumb_suite[chosen_variant_key]
        log_print(f"🎯 Selected Production Thumbnail Split-Test: {chosen_variant_key.upper()} ({Path(thumb_path).name})")
        script_data["thumbnail_variant"] = chosen_variant_key

        # -------------------------------------------------------------
        # TikTok & Instagram Swipeable Carousel Generation (Item 19)
        # -------------------------------------------------------------
        try:
            from story_pipeline.carousel_generator import generate_swipeable_carousel
            generate_swipeable_carousel(script_data, ep_num)
        except Exception as e_car:
            log_print(f"Notice: Carousel generation skipped ({e_car})")

        # -------------------------------------------------------------
        # Automated Social Media Publishing (Skipped if publish=False)
        # -------------------------------------------------------------
        current_stage = "Stage 7: Multi-Platform Publishing"
        
        # Automated 24h A/B Title Suite (publish Variant A, hold Variant B for 24-48h auto-swap)
        yt_title = title_a
        log_print(f"🎯 Title A/B Suite: [A Active] '{title_a}' | [B Standby] '{title_b}'")
        script_data["title_suite"] = {
            "title_a": title_a,
            "title_b": title_b,
            "selected": "TITLE_A",
        }
        RUN_TRACKER.set_model_used("Title Variant", "TITLE_A (24h A/B)")

        full_text = " ".join([b["narration"] for b in beats])

        # Dynamic Topic SEO & Clean Hashtag Injection
        seo_tags = script_data.get("seo_tags") or [
            "science facts", "tech discoveries", "space exploration", "engineering",
            "science documentary", "curiosity", "physics", "biology",
        ]
        pinned_comm = script_data.get("pinned_comment") or f"What part of {chapter_title} surprised you most? Share your take below!"
        yt_desc, hashtags = build_shorts_description(
            chapter_title=chapter_title,
            ep_num=ep_num,
            full_text=full_text,
            script_data=script_data,
            topic_data=topic_data,
            raw_hashtags=script_data.get("hashtags"),
            genre=genre,
        )
        yt_tags = get_category_weighted_tags(genre, chapter_title, seo_tags)

        ig_caption = f"🚨 {chapter_title} (Ep {ep_num})\n\n{hook_hl}\n\n{' '.join(hashtags)}"

        if publish:
            allowed_now, quota_reason, allow_comment = can_upload_youtube_today()
            if not allowed_now:
                log_print(f"\n⚠️ [Quota Gate] {quota_reason} Enqueuing Episode #{ep_num} for next reset.")
                enqueue_backlog_episode(
                    episode_num=ep_num,
                    chapter_id=chapter_id,
                    title=yt_title,
                    description=yt_desc,
                    tags=yt_tags,
                    pinned_comment=pinned_comm,
                    video_path=str(out_mp4),
                    thumbnail_path=str(thumb_path),
                    duration=cert["duration"],
                    size_mb=cert["size_mb"],
                    run_id=os.getenv("GITHUB_RUN_ID", ""),
                )
                return {
                    "status": "QUOTA_POSTPONED",
                    "episode": ep_num,
                    "title": chapter_title,
                    "video_path": str(out_mp4),
                    "reason": quota_reason,
                }

            log_print(f"\n📤 Publishing to social platforms ({quota_reason})...")
            yt_res = upload_to_youtube(
                str(out_mp4),
                yt_title,
                yt_desc,
                yt_tags,
                thumbnail_path=str(thumb_path) if use_custom_thumbnails() else None,
                pinned_comment=pinned_comm,
                allow_comment=allow_comment,
            )
            log_print(f"YouTube: {yt_res}")

            if yt_res.startswith("[QUOTA_EXCEEDED]") or yt_res.startswith("[AUTH_EXPIRED]") or yt_res.startswith("[UPLOAD_FAILED]"):
                if yt_res.startswith("[QUOTA_EXCEEDED]"):
                    mark_youtube_quota_exhausted()
                status_type = "QUOTA_EXCEEDED" if yt_res.startswith("[QUOTA_EXCEEDED]") else "AUTH_REQUIRED"
                log_print(f"\n⚠️ [{status_type}] Social publishing postponed: {yt_res}")
                log_print("   Holding history counter at current episode. Enqueuing into backlog_queue.json.")
                enqueue_backlog_episode(
                    episode_num=ep_num,
                    chapter_id=chapter_id,
                    title=yt_title,
                    description=yt_desc,
                    tags=yt_tags,
                    pinned_comment=pinned_comm,
                    video_path=str(out_mp4),
                    thumbnail_path=str(thumb_path),
                    duration=cert["duration"],
                    size_mb=cert["size_mb"],
                    run_id=os.getenv("GITHUB_RUN_ID", ""),
                )
                if yt_res.startswith("[QUOTA_EXCEEDED]"):
                    notify_quota_exceeded(
                        episode_num=ep_num,
                        title=chapter_title,
                        duration=cert["duration"],
                        size_mb=cert["size_mb"],
                        video_path=out_mp4,
                    )
                else:
                    notify_auth_required(
                        episode_num=ep_num,
                        title=chapter_title,
                        duration=cert["duration"],
                        size_mb=cert["size_mb"],
                        reason=yt_res,
                        video_path=out_mp4,
                    )
                return {
                    "status": status_type,
                    "episode": ep_num,
                    "title": chapter_title,
                    "video_path": str(out_mp4),
                    "reason": yt_res,
                }

            record_youtube_upload(used_thumbnail=(Path(thumb_path).exists() and use_custom_thumbnails()), used_comment=allow_comment)
            vid_m = re.search(r"Video ID:\s*([a-zA-Z0-9_-]+)", yt_res)
            published_vid_id = vid_m.group(1) if vid_m else ""
            if published_vid_id:
                attach_youtube_video_id(
                    ep_num,
                    published_vid_id,
                    topic=chapter_title,
                    category=genre,
                    hook_headline=hook_hl,
                    title_a=title_a,
                    title_b=title_b,
                    ab_active_variant="A",
                )
            ig_res = upload_to_instagram(str(out_mp4), ig_caption)
            log_print(f"Instagram: {ig_res}")
        else:
            log_print("\n🧪 [Sample Mode Active] Video rendered & certified locally. Social publishing skipped.")
            published_vid_id = ""
            yt_res = "[LOCAL SAMPLE] Video generated locally, upload skipped."
            ig_res = "[LOCAL SAMPLE] Video generated locally, upload skipped."

        # -------------------------------------------------------------
        # Perpetual History Tracking Update
        # -------------------------------------------------------------
        history = load_history()
        processed_list = history.get("processed_chapters", [])
        processed_list.append(chapter_id)
        history["processed_chapters"] = processed_list
        history["episode_count"] = ep_num
        history["last_book"] = book_name
        topics = history.get("generated_topics", [])
        topics.append(chapter_title)
        history["used_topics"] = list(set(history.get("used_topics", []) + [chapter_title]))
        ab_hist = list(history.get("ab_titles") or [])
        ab_hist.append({
            "episode": ep_num,
            "topic": chapter_title,
            "video_id": published_vid_id,
            "title_a": title_a,
            "title_b": title_b,
            "active_variant": "A",
        })
        history["ab_titles"] = ab_hist[-30:]
        save_history(history)

        # -------------------------------------------------------------
        # Real-Time Mobile Dispatch (Video Preview + Live Link + Logs)
        # -------------------------------------------------------------
        notify_success(
            episode_num=ep_num,
            title=chapter_title,
            duration=cert["duration"],
            size_mb=cert["size_mb"],
            youtube_res=yt_res,
            video_path=out_mp4,
        )

        # -------------------------------------------------------------
        # STAGE 8: Post-Flight Storage Pruning & Temp Cache Eviction
        # -------------------------------------------------------------
        try:
            cleanup_storage(keep_episodes=3, verbose=True)
        except Exception as e_clean:
            log_print(f"⚠️ [Storage Cleaner Notice] Post-flight cleanup warning: {e_clean}")

        log_print("\n==================================================================")
        log_print(f" 🎉 Episode #{ep_num} 100% Certified & Published!")
        log_print(f"   • Video: {out_mp4.name} ({cert['duration']:.2f}s, {cert['size_mb']} MB)")
        log_print(f"   • Thumbnail: {Path(thumb_path).name}")
        log_print("==================================================================")

        return {
            "status": "SUCCESS",
            "episode": ep_num,
            "video_path": str(out_mp4),
            "thumbnail_path": str(thumb_path),
            "chapter": chapter_title,
            "duration": cert["duration"],
        }
    except Exception as e:
        log_print(f"\n🚨 [CRITICAL AUDIT HALT] Pipeline rejected at: [{current_stage}]")
        log_print(f"   Reason: {e}")
        RUN_TRACKER.set_topic(chapter_title, ep_num)
        trigger_failure_training(
            stage_name=current_stage,
            error=e,
            episode_num=ep_num,
            topic=chapter_title,
        )
        raise


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Autonomous Story Video Pipeline")
    parser.add_argument("--topic", type=str, default="", help="Custom topic or story prompt to render immediately")
    parser.add_argument("--sample", action="store_true", help="Generate sample video locally without publishing")
    parser.add_argument("--no-upload", action="store_true", help="Skip uploading to YouTube/Instagram")
    args = parser.parse_args()

    should_publish = not (
        args.sample
        or args.no_upload
        or os.getenv("SAMPLE_MODE", "false").lower() in ("true", "1", "yes")
    )

    try:
        process_next_story(
            custom_topic=args.topic if args.topic else None,
            publish=should_publish,
        )
    except Exception as e:
        log_print(f"🚨 Pipeline Fatal Error: {e}")
        notify_error(
            stage_name="Autonomous Story Pipeline",
            error_msg=str(e),
            exc=e,
            episode_num=RUN_TRACKER.episode_num,
            topic=RUN_TRACKER.topic,
        )
        sys.exit(1)
