---
name: cs-yf-ai
description: Generate images and videos through the cs-yf site (cs-yf). Use when the user wants to create, draw, or generate an image or video, text-to-image, image-to-video, reference-image generation, video editing/upscaling/cleaning, or mentions cs-yf, Seedream, seedance, gpt-image, wan, kling, grok-video, or the site's channel list. Supports local reference media upload, channel listing, task submission, polling, and downloading results. Does not create canvas nodes.
---

# cs-yf AI

Generate images and videos with the cs-yf site API. All work is done by one script, `scripts/csyf.py`. Use only that script. Do not write your own HTTP calls.

Run the script with `python` (or `python3` if `python` is missing). On Windows, if both are the Microsoft Store placeholder that prints nothing, use `py`. Paths below are relative to this skill's folder. Local image preparation needs Pillow and local video preparation needs ffmpeg/ffprobe (see section 7).

This skill only generates **images and videos**. It calls the site's `/api/generate/submit` + `/api/generate/poll` directly, so nothing is saved to a canvas node. Credits are still deducted and generation logs are still recorded on the server, same as using the website.

## 1. Login (account username/password)

The script logs in with the site account and saves only the JWT token to `~/.cs-yf/config.json` (permissions 0600). It never saves the password.

- On first use, ask the user for:
  1. username,
  2. password.
  The default site is `https://www.yaofeiai.com`; only pass `--base-url <URL>` if the user uses another site.
- Run:
  `python scripts/csyf.py login --username <USER>`
  Provide the password via env `CSYF_PASSWORD` or stdin with `--password-stdin`. Never echo the password or the returned token back to the user.
- If the script prints `NO_TOKEN`, run login first.
- If a request returns 401 or 403, the login expired or the account was disabled. Ask the user to log in again (the saved token can be overwritten with the same `login` command).
- The token is valid for 30 days and is renewed automatically when it is more than half expired; `channels` / `image` / `video` call `/api/auth/me` and save the refreshed token.
- `python scripts/csyf.py me` shows the current username and remaining credits. Run it when the user asks about credits, or after an HTTP 402 error.
- HTTP 402 means insufficient credits. Tell the user to top up on the site. Do not retry.

## 2. Recommended models (pick before listing all channels)

When the user does not name a channel, choose by intent using `recommend`. It matches the channel list fetched from the server, so it works even when production channel IDs/names differ from local.

| User intent | Recommended | `--intent` |
|---|---|---|
| Generate an image (default) | 全能生图-2.1 | `image-default` |
| Generate a video (default) | Wan 3.0 | `video-default` |
| Image-to-video only (one image → video) | Gemini Omni 1.2 Flash | `image-to-video` |
| Video editing | happywan | `video-edit` |
| Remove subtitles from a video | 视频去字幕v3, quality `pro` (input video max 180s) | `subtitle-remove` |
| Upscale a blurry video | 模糊视频超清放大v3 (input video max 180s) | `video-upscale` |
| Remove watermark from a video | 视频水印擦除1 \|快-最多60s (input video max 60s) | `watermark-remove` |

```sh
python scripts/csyf.py recommend --intent image-default
python scripts/csyf.py recommend --intent video-default
python scripts/csyf.py recommend --intent image-to-video
python scripts/csyf.py recommend --intent video-edit
python scripts/csyf.py recommend --intent subtitle-remove
python scripts/csyf.py recommend --intent video-upscale
python scripts/csyf.py recommend --intent watermark-remove
```

- The output gives `channel_id`, `channel_name`, `suggested_options` (for `subtitle-remove`, `{"quality": "pro"}` when that channel supports `pro`) and `max_duration_seconds` (when the channel has an input video duration limit). Pass the suggested options to the generation command, e.g. `--quality pro`.
- A channel the user names explicitly always wins over these defaults. Tell the user which channel was picked.
- If `recommend` finds no match (the account cannot see that channel, or it is disabled), run `channels --kind image|video` and pick the closest available one, or ask the user.

## 3. Pick a channel (always fetch from the server)

Channel IDs and names differ between local and production databases, so **never hardcode channel IDs or model names**. Always fetch the list from the server first:

```sh
python scripts/csyf.py channels --kind image
python scripts/csyf.py channels --kind video
```

The output JSON includes each channel's `id`, `name`, `type`, `category`, `uiOptions` (name/values/default) and `pricing`. Use the channel `id` or exact `name` in generation commands.

- The list is filtered by the logged-in account's whitelist, so only channels that account can use are returned.
- Show the user the available channel names (and options/defaults when relevant). Pick a sensible default only if the user did not name one, and tell them which channel was chosen.
- If a name matches multiple channels, ask the user to use the channel ID.

## 4. Generate an image

```sh
python scripts/csyf.py image --channel <ID_OR_NAME> --prompt "..." --resolution 2k --ratio 16:9 --out ./csyf_output
```

- `--resolution`, `--ratio`, `--duration`, `--quality`, `--mode` are shortcuts. They are mapped to the channel's `uiOptions` (`ratio` prefers `ratio`, then `aspectRatio`).
- Any other channel option uses `--option name=value` (repeatable), e.g. `--option background=transparent --option outputFormat=png`.
- The script fills `uiOptions` defaults automatically and rejects values not listed in that option's `values`. Only pass options that exist on the chosen channel.
- Reference images: `--image <URL-or-local-path>` repeatable. Local paths are uploaded to the site's R2 automatically before submitting.

## 5. Generate a video

```sh
python scripts/csyf.py video --channel <ID_OR_NAME> --prompt "..." --duration 5 --ratio 16:9 --out ./csyf_output
```

- Reference media: `--image`, `--video`, `--audio` (each repeatable; URLs pass through, local paths are uploaded to R2 first).
- **Duration (seconds):** if the user did not specify how many seconds the video should be, ask them before submitting — show the allowed `duration` values from the chosen channel's `uiOptions` (from `channels --kind video` / `recommend`), and note that duration affects the credit cost. Do not silently pick a duration. Only use the channel default without asking when the user explicitly says "default" / "you choose" or the channel has no `duration` option. For video transform channels (clean/upscale/edit) that have no `duration` option, do not ask.
- `--mode` maps to the channel's `mode` option (e.g. `全能参考`, `首尾帧`, `文生视频`; exact values come from `channels --kind video`).
- Video transform channels (clean/upscale/edit) may have an empty or optional prompt; still pass the channel's required options.
- **Input video duration limits:** 视频去字幕v3 and 模糊视频超清放大v3 accept a reference video up to 180 seconds; 视频水印擦除1 |快-最多60s accepts up to 60 seconds. When the reference video is a local file, the script checks its duration against the channel limit and fails before uploading if it is too long. Public URLs are left for the server to validate.
- Only pass media the user selected. Do not scan directories or upload unrelated files. Tell the user that local references are uploaded to the site's R2 and are accessible by link.

## 6. Waiting and results

- By default the script submits, polls until finished, and downloads the result to `--out` (default `./csyf_output`). Progress goes to stderr; the final result is JSON on stdout.
- Poll intervals: 4 seconds for images, 10 seconds for videos. Default timeout: 7200 seconds. Use `--timeout <seconds>` to change it.
- On success, report the local `file` path and the `url` (if present). Show images to the user when the client can display them.
- Result URLs from upstream may expire. Always download the file; the local `file` is the reliable copy.
- On failure, report the `error` / `errorMsg` exactly. Do not retry silently. Retry only if the user agrees; each attempt may spend credits.
- If the script prints `TIMEOUT`, run the printed `wait` command to resume the same task. Do not submit a new task.
- To avoid blocking, use `--no-wait` to get a `task_id`, then later:
  `python scripts/csyf.py wait <TASK_ID> --channel <ID_OR_NAME> --kind image|video`
- To check once without downloading:
  `python scripts/csyf.py status <TASK_ID> --channel <ID_OR_NAME> --kind image|video`

## 7. Upload only (optional)

```sh
python scripts/csyf.py upload --image "product.png" --video "part1.mp4"
```

Prints the R2 URLs for the given local files or existing URLs without generating. Useful when preparing references for a request the user wants to review first.

### Local reference processing (before upload)

All local uploads (`upload`, `image`, `video`) go through the same preparation step; the original file is never modified, and prepared temp copies are cleaned up automatically. URLs pass through unchanged.

- **Images** (requires Pillow: `python -m pip install Pillow`, Windows: `py -m pip install Pillow`): EXIF orientation fixed; longest edge upscaled to at least 720 px if smaller, downscaled to at most 2560 px if larger (no cropping); converted to RGB JPEG Q90; transparency flattened to white; animated images use the first frame; metadata stripped.
- **Videos** (requires `ffmpeg` and `ffprobe` in PATH): if the short side is larger than 720 px, scale to 720p; if the longest edge is below 720 px, upscale to 720 px; if within range, keep the original. Output is H.264 MP4 (`-crf 24 -preset veryfast -pix_fmt yuv420p`), original frame timing and first audio track preserved, metadata removed.
- **Audio**: uploaded unchanged.
- If a local file's format is unsupported or does not match its extension, the script stops with an error instead of uploading it.
- Supported local extensions: images png/jpg/jpeg/webp/gif; videos mp4/mov/webm; audio wav/mp3/m4a/flac/ogg/aac. Files up to 100 MB are allowed by the site.

## 8. Rules

- Never print the password or the saved JWT token back to the user. Refer to login as "your account".
- Use the user's prompt as written. Only improve or translate it if the user asks.
- Before submitting several tasks at once (batches, multiple variants), confirm the count with the user, since every task spends credits.
- If a request fails with `NETWORK`, the sandbox may be blocking network access. Ask the user to allow network access to `www.yaofeiai.com` (or the configured site domain) and run it again.
- If the channel list is empty, tell the user that account has no available image/video channels (check channel activation or whitelist on the site).
