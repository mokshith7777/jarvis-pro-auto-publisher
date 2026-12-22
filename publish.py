"""Drive-queue publisher for YouTube and Instagram Reels.

Each queue subfolder must contain video.mp4, metadata.json, and optionally
thumbnail.jpg or thumbnail.png. Per-platform status is persisted to status.json
in the same Drive folder, so a successful platform is skipped on later runs.
"""
from __future__ import annotations

import io
import json
import logging
import os
import random
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseUpload
from PIL import Image

LOG = logging.getLogger("jarvis_publisher")
DRIVE_FIELDS = "files(id,name,mimeType,parents,trashed)"
GRAPH = "https://graph.instagram.com/v25.0"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload/v25.0"
REQUEST_TIMEOUT = (20, 120)
TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def retry(operation, *, attempts: int = 5, label: str = "operation"):
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == attempts:
                raise
            delay = min(60, 2 ** attempt) + random.random()
            LOG.warning("%s network error (attempt %s/%s): %s; retrying in %.1fs",
                        label, attempt, attempts, exc, delay)
            time.sleep(delay)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if status not in TRANSIENT_HTTP or attempt == attempts:
                raise
            delay = min(60, 2 ** attempt) + random.random()
            LOG.warning("%s HTTP %s (attempt %s/%s); retrying in %.1fs",
                        label, status, attempt, attempts, delay)
            time.sleep(delay)
        except HttpError as exc:
            status = int(getattr(exc.resp, "status", 0) or 0)
            if status not in TRANSIENT_HTTP or attempt == attempts:
                raise
            delay = min(60, 2 ** attempt) + random.random()
            LOG.warning("%s Google API HTTP %s (attempt %s/%s); retrying in %.1fs",
                        label, status, attempt, attempts, delay)
            time.sleep(delay)
    raise RuntimeError(f"{label} failed after retries")


def google_credentials() -> Credentials:
    credentials = Credentials(
        token=None,
        refresh_token=required_env("GOOGLE_REFRESH_TOKEN"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=required_env("GOOGLE_CLIENT_ID"),
        client_secret=required_env("GOOGLE_CLIENT_SECRET"),
        # Do not send a new scope parameter during refresh. Google refresh tokens
        # are bound to the grant created during consent; asking for a different
        # scope set here can produce invalid_scope before Drive is contacted.
    )
    credentials.refresh(Request())
    return credentials


def drive_service(credentials):
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def list_children(drive, folder_id: str) -> list[dict[str, Any]]:
    request = drive.files().list(
        q=f"'{folder_id}' in parents and trashed=false",
        fields=DRIVE_FIELDS,
        pageSize=1000,
        orderBy="createdTime",
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    )
    files: list[dict[str, Any]] = []
    while True:
        result = request.execute(num_retries=5)
        files.extend(result.get("files", []))
        token = result.get("nextPageToken")
        if not token:
            return files
        request = drive.files().list(
            q=f"'{folder_id}' in parents and trashed=false",
            fields=DRIVE_FIELDS,
            pageSize=1000,
            orderBy="createdTime",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            pageToken=token,
        )


def find_named(children: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((item for item in children if item["name"] == name), None)


def download_drive_file(drive, file_id: str, destination: Path) -> None:
    request = drive.files().get_media(fileId=file_id, supportsAllDrives=True)
    with destination.open("wb") as output:
        downloader = __import__("googleapiclient.http", fromlist=["MediaIoBaseDownload"]).MediaIoBaseDownload(
            output, request, chunksize=8 * 1024 * 1024
        )
        done = False
        while not done:
            _, done = downloader.next_chunk(num_retries=5)


def upload_json(drive, folder_id: str, filename: str, data: dict[str, Any],
                existing_id: str | None) -> str:
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    media = MediaIoBaseUpload(io.BytesIO(payload), mimetype="application/json", resumable=False)
    if existing_id:
        updated = drive.files().update(
            fileId=existing_id, media_body=media, supportsAllDrives=True
        ).execute(num_retries=5)
        return updated["id"]
    created = drive.files().create(
        body={"name": filename, "mimeType": "application/json", "parents": [folder_id]},
        media_body=media,
        fields="id",
        supportsAllDrives=True,
    ).execute(num_retries=5)
    return created["id"]


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read valid JSON from {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{path.name} must contain a JSON object")
    return value


def normalize_thumbnail(source: Path, destination: Path) -> None:
    with Image.open(source) as image:
        image = image.convert("RGB")
        image.thumbnail((1280, 720), Image.Resampling.LANCZOS)
        quality = 92
        while True:
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=quality, optimize=True)
            if buffer.tell() <= 1_900_000 or quality <= 55:
                destination.write_bytes(buffer.getvalue())
                break
            quality -= 5


def youtube_publish(youtube, video: Path, thumbnail: Path | None,
                    metadata: dict[str, Any], status: dict[str, Any], save_status) -> None:
    cfg = metadata.get("youtube", {})
    if not cfg.get("enabled", True):
        return

    yt_state = status.setdefault("youtube", {})
    title = str(cfg.get("title", "")).strip()
    description = str(cfg.get("description", ""))
    if not yt_state.get("published"):
        if not title or len(title) > 100:
            raise ValueError("YouTube title is required and must be <= 100 characters")
        if len(description) > 5000:
            raise ValueError("YouTube description exceeds 5000 characters")
    default_privacy = os.getenv("YOUTUBE_DEFAULT_PRIVACY", "").strip() or "public"
    privacy = str(cfg.get("privacy_status") or default_privacy).strip().lower()
    if privacy not in {"private", "unlisted", "public"}:
        raise ValueError("YouTube privacy_status must be private, unlisted, or public")
    publish_at = cfg.get("publish_at")
    if publish_at:
        privacy = "private"

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": cfg.get("tags", []),
            "categoryId": str(cfg.get("category_id", "24")),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(cfg.get("made_for_kids", False)),
        },
    }
    for key, target in (("default_language", "defaultLanguage"),
                        ("default_audio_language", "defaultAudioLanguage")):
        if cfg.get(key):
            body["snippet"][target] = cfg[key]
    if publish_at:
        body["status"]["publishAt"] = publish_at

    if not yt_state.get("published"):
        media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                                resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            progress, response = retry(
                lambda: request.next_chunk(num_retries=5),
                label="YouTube resumable upload chunk",
            )
            if progress:
                LOG.info("YouTube upload %.1f%%", progress.progress() * 100)
        yt_state.update({"published": True, "video_id": response["id"]})
        save_status()
        LOG.info("YouTube video published: https://youtu.be/%s", response["id"])

    video_id = yt_state.get("video_id")
    if not video_id:
        raise RuntimeError("YouTube status says published but video_id is missing")

    if thumbnail and not yt_state.get("thumbnail_uploaded"):
        retry(lambda: youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(str(thumbnail), mimetype="image/jpeg")
        ).execute(num_retries=5), label="YouTube thumbnail")
        yt_state["thumbnail_uploaded"] = True
        save_status()

    playlist_id = cfg.get("playlist_id")
    if playlist_id and not yt_state.get("playlist_added"):
        retry(lambda: youtube.playlistItems().insert(
            part="snippet",
            body={"snippet": {"playlistId": playlist_id,
                              "resourceId": {"kind": "youtube#video", "videoId": video_id}}},
        ).execute(num_retries=5), label="YouTube playlist add")
        yt_state["playlist_added"] = True
        save_status()

    comment = cfg.get("first_comment")
    if comment and not yt_state.get("comment_posted"):
        retry(lambda: youtube.commentThreads().insert(
            part="snippet",
            body={"snippet": {"videoId": video_id, "topLevelComment": {
                "snippet": {"textOriginal": str(comment)}
            }}},
        ).execute(num_retries=5), label="YouTube first comment")
        yt_state["comment_posted"] = True
        save_status()


def instagram_request(method: str, url: str, *, token: str, **kwargs):
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = f"Bearer {token}"
    response = requests.request(method, url, headers=headers, timeout=REQUEST_TIMEOUT, **kwargs)
    if response.status_code >= 400:
        LOG.error("Instagram API error %s: %s", response.status_code, response.text[:1500])
    response.raise_for_status()
    return response.json() if response.content else {}


def instagram_publish(video: Path, cfg: dict[str, Any], status: dict[str, Any], save_status) -> None:
    if not cfg.get("enabled", True):
        return

    ig_state = status.setdefault("instagram", {})
    token = required_env("IG_ACCESS_TOKEN")
    user_id = required_env("IG_USER_ID")
    caption = str(cfg.get("caption", ""))
    if len(caption) > 2200:
        raise ValueError("Instagram caption exceeds 2200 characters")
    if not video.is_file() or video.stat().st_size == 0:
        raise ValueError("Instagram video file is missing or empty")

    if not ig_state.get("published"):
        create_payload: dict[str, Any] = {
            "media_type": "REELS",
            "caption": caption,
            "share_to_feed": str(bool(cfg.get("share_to_feed", True))).lower(),
            "upload_type": "resumable",
        }
        if cfg.get("thumb_offset") is not None:
            create_payload["thumb_offset"] = int(cfg["thumb_offset"])
        if cfg.get("cover_url"):
            create_payload["cover_url"] = cfg["cover_url"]
        if cfg.get("collaborators"):
            if len(cfg["collaborators"]) > 3:
                raise ValueError("Instagram supports at most 3 collaborator usernames here")
            create_payload["collaborators"] = json.dumps(cfg["collaborators"])
        if cfg.get("audio_name"):
            create_payload["audio_name"] = cfg["audio_name"]

        created = instagram_request(
            "POST", f"{GRAPH}/{user_id}/media", token=token, data=create_payload
        )
        container_id = created.get("id")
        if not container_id:
            raise RuntimeError(f"Instagram did not return a container ID: {created}")
        ig_state["container_id"] = container_id
        save_status()

        file_size = video.stat().st_size
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "video/mp4",
            "X-Goog-Upload-Protocol": "raw",
            "X-Goog-Upload-Command": "upload, finalize",
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-File-Name": video.name,
            "X-Goog-Upload-File-Size": str(file_size),
        }
        def send_instagram_upload():
            with video.open("rb") as stream:
                return requests.post(
                    f"{RUPLOAD}/{container_id}", headers=headers, data=stream,
                    timeout=(30, 900),
                )

        upload = retry(send_instagram_upload, label="Instagram resumable upload")
        upload.raise_for_status()

        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            result = instagram_request(
                "GET", f"{GRAPH}/{container_id}", token=token,
                params={"fields": "status_code,status"},
            )
            state = result.get("status_code")
            if state == "FINISHED":
                break
            if state in {"ERROR", "EXPIRED"}:
                raise RuntimeError(f"Instagram container {container_id} ended with {state}: {result}")
            time.sleep(15)
        else:
            raise TimeoutError(f"Instagram container {container_id} did not finish within 10 minutes")

        published = instagram_request(
            "POST", f"{GRAPH}/{user_id}/media_publish", token=token,
            data={"creation_id": container_id},
        )
        media_id = published.get("id")
        if not media_id:
            raise RuntimeError(f"Instagram publish returned no media ID: {published}")
        ig_state.update({"published": True, "media_id": media_id})
        save_status()
        LOG.info("Instagram Reel published. Media ID: %s", media_id)

    media_id = ig_state.get("media_id")
    if not media_id:
        raise RuntimeError("Instagram status says published but media_id is missing")
    first_comment = cfg.get("first_comment")
    if first_comment and not ig_state.get("comment_posted"):
        instagram_request(
            "POST", f"{GRAPH}/{media_id}/comments", token=token,
            data={"message": str(first_comment)},
        )
        ig_state["comment_posted"] = True
        save_status()


def process_drop(drive, youtube, drop: dict[str, Any], queue_folder: str, done_folder: str) -> bool:
    folder_id = drop["id"]
    children = list_children(drive, folder_id)
    video_item = find_named(children, "video.mp4")
    metadata_item = find_named(children, "metadata.json")
    if not video_item or not metadata_item:
        LOG.error("Drop %s is incomplete: video.mp4 and metadata.json are required", drop["name"])
        return False

    status_item = find_named(children, "status.json")
    with tempfile.TemporaryDirectory(prefix="jarvis-publisher-") as temp:
        root = Path(temp)
        video_path = root / "video.mp4"
        metadata_path = root / "metadata.json"
        download_drive_file(drive, video_item["id"], video_path)
        download_drive_file(drive, metadata_item["id"], metadata_path)
        metadata = load_json(metadata_path)

        if status_item:
            status_path = root / "status.json"
            download_drive_file(drive, status_item["id"], status_path)
            status = load_json(status_path)
        else:
            status = {}

        thumbnail_item = find_named(children, "thumbnail.jpg") or find_named(children, "thumbnail.png")
        thumbnail_path = None
        if thumbnail_item:
            original = root / thumbnail_item["name"]
            download_drive_file(drive, thumbnail_item["id"], original)
            thumbnail_path = root / "thumbnail-upload.jpg"
            normalize_thumbnail(original, thumbnail_path)

        def save_status() -> None:
            nonlocal status_item
            status_id = upload_json(
                drive, folder_id, "status.json", status,
                status_item["id"] if status_item else None,
            )
            status_item = {"id": status_id, "name": "status.json"}

        # Create status.json before platform work so a failed first attempt is visible.
        save_status()
        try:
            if metadata.get("youtube", {}).get("enabled", True):
                youtube_publish(youtube, video_path, thumbnail_path, metadata, status, save_status)
            if metadata.get("instagram", {}).get("enabled", True):
                instagram_publish(video_path, metadata.get("instagram", {}), status, save_status)
            yt_done = not metadata.get("youtube", {}).get("enabled", True) or status.get("youtube", {}).get("published")
            ig_done = not metadata.get("instagram", {}).get("enabled", True) or status.get("instagram", {}).get("published")
            if yt_done and ig_done:
                drive.files().update(
                    fileId=folder_id, addParents=done_folder,
                    removeParents=queue_folder,
                    supportsAllDrives=True, fields="id,parents",
                ).execute(num_retries=5)
                LOG.info("Drop moved to Done: %s", drop["name"])
                return True
        except Exception:
            save_status()
            raise
    return False


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Validate all required configuration before making OAuth/API calls.
    queue_id = required_env("DRIVE_QUEUE_FOLDER_ID")
    done_id = required_env("DRIVE_DONE_FOLDER_ID")
    credentials = google_credentials()
    drive = drive_service(credentials)
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)

    try:
        drops = [
            item for item in list_children(drive, queue_id)
            if item["mimeType"] == "application/vnd.google-apps.folder"
        ]
    except HttpError as exc:
        status_code = int(getattr(exc.resp, "status", 0) or 0)
        detail = (getattr(exc, "content", b"") or b"").decode("utf-8", errors="replace").lower()
        if status_code == 403 and (
            "insufficient authentication scopes" in detail
            or "insufficientpermissions" in detail
        ):
            raise RuntimeError(
                "Google OAuth token is valid but lacks the Google Drive scope required "
                "to read the Queue folder. Generate a NEW refresh token using "
                "generate_refresh_token.py with the exact scopes listed there, then "
                "replace the GOOGLE_REFRESH_TOKEN GitHub Actions secret. Do not change "
                "the Queue folder ID or retry this same token; code changes cannot add "
                "OAuth permissions to an existing refresh token."
            ) from exc
        raise
    LOG.info("Found %d queued drop folder(s)", len(drops))
    failures = 0
    for drop in drops:
        try:
            process_drop(drive, youtube, drop, queue_id, done_id)
        except Exception:
            failures += 1
            LOG.exception("Failed processing drop: %s", drop["name"])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
