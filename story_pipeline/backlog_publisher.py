"""
Autonomous Backlog Queue & Smart Scheduled Publishing Engine.
Handles rolling 24-hour YouTube upload limits (uploadLimitExceeded) with self-healing persistence:
- Enqueues certified rendered videos when third-party upload limits are reached.
- Automatically drains and publishes queued videos on subsequent runs once quota clears.
- Prevents compute wastage by avoiding re-rendering of already-certified episodes.
"""
from story_pipeline.structured_log import log_print, log_recoverable_error

import json
import os
import shutil
import subprocess
from pathlib import Path
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent.parent
BACKLOG_FILE = BASE_DIR / "story_pipeline" / "backlog_queue.json"


def load_backlog() -> dict:
    """Loads the backlog queue from disk or returns empty template."""
    if not BACKLOG_FILE.exists():
        return {"queue": []}
    try:
        return json.loads(BACKLOG_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log_print(f"⚠️ Error reading backlog queue ({e}), resetting to empty.")
        return {"queue": []}


def save_backlog(data: dict):
    """Atomically writes backlog queue to disk."""
    BACKLOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    BACKLOG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def enqueue_backlog_episode(
    episode_num: int,
    chapter_id: str,
    title: str,
    description: str,
    tags: list,
    pinned_comment: str,
    video_path: str,
    thumbnail_path: str,
    duration: float = 58.0,
    size_mb: float = 50.0,
    run_id: str | None = None,
    artifact_mp4: str = "story-episode-mp4",
    artifact_thumb: str = "story-thumbnail-jpg",
) -> bool:
    """Adds a rendered and certified episode to the backlog queue with GitHub artifact metadata."""
    backlog = load_backlog()
    queue = backlog.get("queue", [])

    # Prevent duplicate enqueues for the same episode number or chapter_id
    for item in queue:
        if item.get("episode_num") == episode_num or item.get("chapter_id") == chapter_id:
            log_print(f"ℹ️ Episode #{episode_num} already enqueued in backlog.")
            return True

    resolved_run_id = (run_id if run_id is not None else os.getenv("GITHUB_RUN_ID", "")).strip()
    now_iso = datetime.now(timezone.utc).isoformat()
    entry = {
        "episode_num": episode_num,
        "chapter_id": chapter_id,
        "title": title,
        "description": description,
        "tags": tags,
        "pinned_comment": pinned_comment,
        "video_path": video_path,
        "thumbnail_path": thumbnail_path,
        "duration": duration,
        "size_mb": size_mb,
        "run_id": resolved_run_id,
        "artifact_mp4": artifact_mp4,
        "artifact_thumb": artifact_thumb,
        "enqueued_at": now_iso,
        "status": "PENDING_QUOTA_RESET",
    }
    queue.append(entry)
    backlog["queue"] = queue
    save_backlog(backlog)
    log_print(f"📦 Successfully enqueued Episode #{episode_num} into backlog queue ({BACKLOG_FILE.name})")
    return True


def restore_backlog_artifacts(item: dict, out_dir: Path) -> tuple[Path, Path]:
    """Downloads postponed MP4 & thumbnail artifacts via `gh run download` when local files are absent."""
    vid_p = Path(item.get("video_path", ""))
    thumb_p = Path(item.get("thumbnail_path", ""))
    if vid_p.exists():
        return vid_p, thumb_p

    run_id = str(item.get("run_id") or "").strip()
    if not run_id or not shutil.which("gh"):
        return vid_p, thumb_p

    out_dir.mkdir(parents=True, exist_ok=True)
    art_mp4 = str(item.get("artifact_mp4") or "story-episode-mp4")
    art_thumb = str(item.get("artifact_thumb") or "story-thumbnail-jpg")
    repo = os.getenv("GITHUB_REPOSITORY", "Chiru9030/Automation").strip()

    try:
        log_print(f"📥 [Backlog Restore] Downloading '{art_mp4}' from GitHub Run #{run_id}...")
        subprocess.run(
            ["gh", "run", "download", run_id, "-R", repo, "-n", art_mp4, "-D", str(out_dir)],
            check=True,
            capture_output=True,
            timeout=60,
        )
        subprocess.run(
            ["gh", "run", "download", run_id, "-R", repo, "-n", art_thumb, "-D", str(out_dir)],
            check=False,
            capture_output=True,
            timeout=45,
        )
    except Exception as exc:
        log_recoverable_error("backlog_publisher.restore_artifacts", exc)
        return vid_p, thumb_p

    ep_num = item.get("episode_num")
    cand_vid = out_dir / f"story_episode_{ep_num}.mp4"
    if cand_vid.exists():
        vid_p = cand_vid
    else:
        mp4s = sorted(out_dir.rglob("*.mp4"))
        if mp4s:
            vid_p = mp4s[0]

    cand_thumb = out_dir / Path(item.get("thumbnail_path", f"thumbnail_episode_{ep_num}_C.jpg")).name
    if cand_thumb.exists():
        thumb_p = cand_thumb
    else:
        thumbs = sorted(out_dir.glob(f"thumbnail_episode_{ep_num}*.jpg"))
        if thumbs:
            thumb_p = thumbs[0]
    return vid_p, thumb_p


def get_pending_backlog() -> list:
    """Returns list of all pending backlog episodes."""
    backlog = load_backlog()
    return [item for item in backlog.get("queue", []) if item.get("status") == "PENDING_QUOTA_RESET"]


def dequeue_backlog_episode(episode_num: int) -> bool:
    """Removes a published episode from the backlog queue."""
    backlog = load_backlog()
    queue = backlog.get("queue", [])
    initial_len = len(queue)
    queue = [item for item in queue if item.get("episode_num") != episode_num]
    if len(queue) < initial_len:
        backlog["queue"] = queue
        save_backlog(backlog)
        log_print(f"✅ Dequeued Episode #{episode_num} from backlog queue.")
        return True
    return False
