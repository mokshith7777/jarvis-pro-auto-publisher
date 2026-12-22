# JARVIS PRO Auto Publisher

A GitHub Actions worker that checks a Google Drive queue every two hours and publishes each drop to YouTube and Instagram Reels. It uses direct Google and Meta APIs; Metricool is not part of this workflow.

## 1. Queue structure

Create two folders in Google Drive: **Queue** and **Done**. Copy each folder ID from its Drive URL.

Put each publishing job in its own subfolder inside Queue:

```text
Queue/
  2026-12-22-topic-name/
    video.mp4
    thumbnail.jpg        # optional; .png also accepted
    metadata.json
    status.json          # created automatically
Done/
```

Use `metadata.example.json` as the template. YouTube and Instagram can be enabled independently. A platform marked as published is skipped on later runs. The drop folder is moved to Done only after every enabled platform reports success.

## 2. Google Cloud setup

1. Create or select a Google Cloud project.
2. Enable **Google Drive API** and **YouTube Data API v3**.
3. Configure the OAuth consent screen and add your Google account as a test user if the app is in Testing.
4. Create an OAuth Client ID of type **Desktop app** and download its JSON as `client_secret.json` in this repository's local working directory.
5. Install dependencies and run the token helper:

   ```bash
   python -m pip install -r requirements.txt
   python generate_refresh_token.py
   ```

6. Complete the browser consent flow. Copy the printed client ID, client secret and refresh token into GitHub repository Actions secrets.

The OAuth account must have access to both Drive folders and permission to upload to the target YouTube channel. Keep `client_secret.json` and refresh tokens private. Never commit them.

## 3. Instagram setup

Use an Instagram professional account (Creator or Business) and an app configured for the Instagram API with Instagram Login. Generate an access token with the permissions required by the current Meta app setup to publish content (including `instagram_business_basic` and `instagram_business_content_publish`, where applicable). Set the Instagram professional account's numeric user ID and a valid, unexpired access token as repository secrets.

Meta API access, account eligibility, app review, token lifetime and publishing limits are controlled by Meta. Verify the current requirements in Meta's official Instagram Platform documentation before going live.

## 4. GitHub repository secrets

Open **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret | Value |
|---|---|
| `GOOGLE_CLIENT_ID` | OAuth Desktop app client ID |
| `GOOGLE_CLIENT_SECRET` | OAuth Desktop app client secret |
| `GOOGLE_REFRESH_TOKEN` | Refresh token from the helper |
| `DRIVE_QUEUE_FOLDER_ID` | Google Drive Queue folder ID |
| `DRIVE_DONE_FOLDER_ID` | Google Drive Done folder ID |
| `IG_USER_ID` | Instagram professional account ID |
| `IG_ACCESS_TOKEN` | Instagram publishing access token |

Optional repository variable: `YOUTUBE_DEFAULT_PRIVACY` = `private`, `unlisted` or `public`. If omitted, the workflow defaults to `public`; use `private` while testing.

## 5. Metadata reference

### YouTube

- `enabled`: set false to skip YouTube.
- `title`: required, maximum 100 characters.
- `description`: maximum 5,000 characters.
- `tags`: array of tags.
- `category_id`: YouTube category ID; 24 is Entertainment.
- `default_language`, `default_audio_language`: optional language codes such as `te` or `en`.
- `privacy_status`: `private`, `unlisted` or `public`.
- `publish_at`: optional RFC 3339 timestamp. Scheduled publication requires the video to remain private until the scheduled time.
- `made_for_kids`: boolean.
- `playlist_id`: optional playlist ID.
- `first_comment`: optional top-level comment.

The worker uploads the thumbnail to YouTube after the video upload. YouTube thumbnail eligibility and API quota rules apply. The Data API does not provide a general endpoint to pin a comment.

### Instagram

- `enabled`: set false to skip Instagram.
- `caption`: maximum 2,200 characters.
- `share_to_feed`: boolean.
- `thumb_offset`: optional thumbnail frame offset in milliseconds.
- `cover_url`: optional publicly accessible cover image URL, if supported by the account/API version.
- `collaborators`: optional list of up to three usernames; Meta may restrict this feature.
- `audio_name`: optional; support depends on Meta API/account eligibility.
- `first_comment`: optional comment posted after the Reel publishes.

Instagram publishing requires the video to be accessible to the upload process and to meet Meta's current Reel media specifications. Optional Meta fields can be rejected if the app/account/version does not support them.

## 6. Run and monitor

- GitHub Actions runs on the schedule `0 */2 * * *` (UTC), and can also be started manually from **Actions → JARVIS PRO Auto Publisher → Run workflow**.
- Open the workflow run to inspect logs.
- Fix invalid metadata or account/API errors in the Drive drop and rerun.
- Successful platforms are recorded in Drive `status.json`; failed platforms are retried on the next run.
- The workflow serializes runs with GitHub Actions concurrency to reduce overlapping uploads.

## 7. Reliability and safety notes

This is retry-aware, not mathematically exactly-once. If a platform accepts a post but the runner crashes before its success state is written to Drive, a later run may create a duplicate. Check the platform account and the drop's status before manually retrying an ambiguous failure.

The YouTube upload is resumable within a single runner execution. A runner interruption may require a new upload. Instagram containers expire and must be recreated after an interrupted upload. Keep the Drive Queue and Done folders separate, and do not manually move a partially published drop until its platform states are verified.

The workflow never stores API credentials in the repository. Do not add tokens to `metadata.json`, source files, commit messages or logs.

## 8. First test

1. Set `YOUTUBE_DEFAULT_PRIVACY=private`.
2. Set `instagram.enabled=false` in one test drop.
3. Add a short test MP4 and valid metadata to a new Queue subfolder.
4. Run the workflow manually.
5. Confirm the private video exists and Drive `status.json` records the YouTube video ID.
6. Only then enable Instagram and test with a separate drop.

## Troubleshooting

- **Google invalid_scope:** the refresh token was minted with an incompatible or incomplete scope grant, or with a different OAuth client. Code cannot expand an existing refresh token's permissions.
- **Google 403 / insufficient authentication scopes (Drive Queue preflight):** this is the confirmed failure seen in run 51039944902. Generate a NEW refresh token by running `python generate_refresh_token.py` locally with the intended OAuth Desktop client. The helper requests these exact scopes:
  - `https://www.googleapis.com/auth/drive` (list/download Queue files, write status.json, move completed folders)
  - `https://www.googleapis.com/auth/youtube.upload` (upload videos)
  - `https://www.googleapis.com/auth/youtube.force-ssl` (YouTube channel/comment operations)
  Then replace the existing GitHub Actions secret named exactly `GOOGLE_REFRESH_TOKEN` with the newly generated value. Keep `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` paired with the same OAuth client used to generate it. Never paste credentials into chat or commit them. Re-run the workflow only after updating the secret.
- **Google invalid_grant:** refresh token may be revoked, expired, or generated with the wrong OAuth client. Generate a fresh token and update the secret.
- **YouTube quotaExceeded:** wait for quota reset or request more quota in Google Cloud.
- **Instagram OAuth errors:** verify token validity, account type, app permissions, user ID and app review status.
- **Instagram container ERROR/EXPIRED:** check media specifications and retry with a fresh run/container.
- **No drops found:** verify Queue folder ID and ensure each job is a subfolder, not loose files.

## License

Use and modify this project for your JARVIS PRO publishing workflow.
