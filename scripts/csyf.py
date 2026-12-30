#!/usr/bin/env python3
"""cs-yf AI media CLI: login, list channels, submit image/video tasks, poll, and download results.

Python 3.8+. Local images are prepared with Pillow and local videos with
ffmpeg/ffprobe before upload (see prepare_local). Channels and their uiOptions
are fetched from the server at runtime, so no channel IDs are hardcoded.

Commands:
  login --username USER [--password PASS] [--base-url URL]
  me
  channels [--kind image|video]
  recommend --intent image-default|video-default|image-to-video|video-edit|subtitle-remove
  upload --image PATH_OR_URL [--video ...] [--audio ...]
  image  --channel ID_OR_NAME --prompt TEXT [options] [--image ...]
  video  --channel ID_OR_NAME --prompt TEXT [options] [--image/--video/--audio ...]
  status --channel ID_OR_NAME --task-id TASK_ID --kind image|video
  wait   --channel ID_OR_NAME --task-id TASK_ID --kind image|video [--out DIR]

All results are printed to stdout as one JSON object. Progress goes to stderr.
Auth token lookup: env CSYF_TOKEN, then ~/.cs-yf/config.json (set by login).
Base URL lookup: --base-url, env CSYF_BASE_URL, then ~/.cs-yf/config.json, then https://www.yaofeiai.com.
"""
import argparse
import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG_PATH = os.environ.get("CSYF_CONFIG") or os.path.join(
    os.path.expanduser("~"), ".cs-yf", "config.json"
)
DEFAULT_BASE_URL = "https://www.yaofeiai.com"
UA = "cs-yf-skill/1.0"
DEFAULT_TIMEOUT = 7200
POLL_INTERVAL = {"image": 4, "video": 10}
DEFAULT_OUT = "csyf_output"

MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
}
FALLBACK_EXT = {"images": ".png", "videos": ".mp4", "audios": ".mp3"}

# 本地参考素材支持的扩展名（与参考 skill yaofei-ai 一致）
MEDIA = {
    "images": {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
               "webp": "image/webp", "gif": "image/gif"},
    "videos": {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"},
    "audios": {"wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4",
               "flac": "audio/flac", "ogg": "audio/ogg", "aac": "audio/aac"},
}
# 与服务端 /api/upload 的上限一致（100MB）
UPLOAD_LIMIT = 100 * 1024 * 1024


class CsYfError(Exception):
    pass


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    directory = os.path.dirname(os.path.abspath(CONFIG_PATH))
    os.makedirs(directory, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, CONFIG_PATH)


def resolve_base(arg=None):
    value = (
        arg
        or os.environ.get("CSYF_BASE_URL")
        or load_config().get("base_url")
        or DEFAULT_BASE_URL
    ).strip()
    return value.rstrip("/")


def get_token():
    token = (os.environ.get("CSYF_TOKEN") or load_config().get("token") or "").strip()
    if not token:
        raise CsYfError("NO_TOKEN: run `login --username ...` first")
    return token


def http_json(method, url, token=None, body=None, timeout=60):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    req.add_header("User-Agent", UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")[:800]
        hint = ""
        if e.code in (401, 403):
            hint = " (login expired or permission denied)"
        elif e.code == 402:
            hint = " (insufficient credits)"
        elif e.code == 429:
            hint = " (rate limited, retry later)"
        raise CsYfError("HTTP %d%s: %s" % (e.code, hint, text))
    except urllib.error.URLError as e:
        raise CsYfError(
            "NETWORK: cannot reach %s (%s). If running in a sandbox, allow network access."
            % (url, e.reason)
        )
    except ValueError:
        raise CsYfError("server returned non-JSON response")


def api(base, method, path, token=None, body=None, timeout=60):
    return http_json(method, base.rstrip("/") + path, token, body, timeout)


def ensure_session(base):
    cfg = load_config()
    token = (os.environ.get("CSYF_TOKEN") or cfg.get("token") or "").strip()
    if not token:
        raise CsYfError("NO_TOKEN: run `login --username ...` first")
    me = api(base, "GET", "/api/auth/me", token)
    if isinstance(me, dict) and me.get("token"):
        cfg["token"] = me["token"]
        save_config(cfg)
        token = me["token"]
    return token, me


def cmd_login(args):
    base = resolve_base(args.base_url)
    username = (args.username or os.environ.get("CSYF_USERNAME") or "").strip()
    if not username:
        raise CsYfError("username required")
    password = ""
    if getattr(args, "password_stdin", False):
        password = sys.stdin.readline().rstrip("\r\n")
    if not password:
        password = args.password or os.environ.get("CSYF_PASSWORD") or ""
    if not password and sys.stdin.isatty():
        import getpass
        password = getpass.getpass("Password: ")
    if not password:
        raise CsYfError("password required")
    res = api(base, "POST", "/api/auth/login", body={"username": username, "password": password})
    token = res.get("token")
    if not token:
        raise CsYfError("login response has no token")
    user = res.get("user") or {}
    cfg = load_config()
    cfg.update({
        "base_url": base,
        "token": token,
        "username": user.get("username", username),
    })
    save_config(cfg)
    return {
        "logged_in": True,
        "base_url": base,
        "username": user.get("username", username),
        "role": user.get("role"),
        "credits": user.get("credits"),
        "config": CONFIG_PATH,
    }


def cmd_me(args):
    base = resolve_base(args.base_url)
    _, me = ensure_session(base)
    return {
        "id": me.get("id"),
        "username": me.get("username"),
        "role": me.get("role"),
        "credits": me.get("credits"),
    }


def fetch_channels(base, token):
    data = api(base, "GET", "/api/provider/list", token)
    return data if isinstance(data, list) else []


def cmd_channels(args):
    base = resolve_base(args.base_url)
    token, me = ensure_session(base)
    channels = fetch_channels(base, token)
    out = []
    for ch in channels:
        opts = ch.get("options") or {}
        category = opts.get("category") or "other"
        if args.kind and category != args.kind:
            continue
        ui_options = []
        for o in opts.get("uiOptions") or []:
            if not isinstance(o, dict):
                continue
            ui_options.append({
                "name": o.get("name"),
                "label": o.get("label"),
                "values": o.get("values"),
                "default": o.get("default"),
            })
        out.append({
            "id": ch.get("id"),
            "name": ch.get("name"),
            "type": ch.get("type"),
            "category": category,
            "uiOptions": ui_options,
            "pricing": opts.get("pricing"),
        })
    return {"username": me.get("username"), "credits": me.get("credits"), "channels": out}


# 推荐模型：按用户意图在服务器返回的渠道列表里按名称关键字匹配（不写死 ID）。
# 名称含空格/大小写/连接符差异时统一归一化后比较。
RECOMMEND_RULES = {
    "image-default": {
        "kind": "image",
        "aliases": ["全能生图-2.1", "全能生图2.1", "全能生图_2.1", "全能生图 2.1", "全能生图"],
    },
    "video-default": {
        "kind": "video",
        "aliases": ["wan3.0", "wan 3.0", "wan3", "wan"],
    },
    "image-to-video": {
        "kind": "video",
        "aliases": ["gemini omni 1.2 flash", "omni-1.2-flash", "omni-1.2", "omni 1.2", "omni1.2", "omni"],
    },
    "video-edit": {
        "kind": "video",
        "aliases": ["happywan", "happy wan", "happy"],
    },
    "subtitle-remove": {
        "kind": "video",
        "aliases": ["视频去字幕v3", "去字幕v3", "去字幕", "video-clean-v3", "clean-v3", "clean"],
        "prefer_quality": "pro",
        "max_duration_seconds": 180,
    },
    "video-upscale": {
        "kind": "video",
        "aliases": ["模糊视频超清放大v3", "超清放大v3", "超清放大", "视频放大v3", "upscale-v3", "upscale"],
        "max_duration_seconds": 180,
    },
    "watermark-remove": {
        "kind": "video",
        "aliases": ["视频水印擦除1", "视频水印擦除", "水印擦除", "去水印", "watermark"],
        "max_duration_seconds": 60,
    },
}


def normalize_name(name):
    return re.sub(r"[\s\-_.]+", "", str(name or "").lower())


def channel_max_duration(name):
    """渠道名里能识别的输入视频最长时长（秒）。线上：去字幕v3 / 超清放大v3 为 180s，
    视频水印擦除1 |快-最多60s 为 60s；名称里写了「最多60s」「＜15s」之类优先按名称解析。"""
    raw = str(name or "")
    m = re.search(r"(?:最多|＜|<|≤|小于)\s*(\d+)\s*s", raw) or re.search(r"(\d+)\s*s\s*内", raw)
    if m:
        return int(m.group(1))
    low = raw.lower()
    if "去字幕" in raw or "video-clean" in low or "clean-v3" in low:
        return 180
    if "超清放大" in raw or "模糊视频" in raw or "放大v3" in raw or "upscale" in low:
        return 180
    if "水印" in raw:
        return 60
    return None


def recommend_channel(channels, intent):
    rule = RECOMMEND_RULES.get(intent)
    if not rule:
        raise CsYfError(
            "Unknown intent %r. Use one of: %s" % (intent, ", ".join(RECOMMEND_RULES))
        )
    kind = rule["kind"]
    candidates = [
        c for c in channels
        if ((c.get("options") or {}).get("category") or "") == kind
    ]
    match = None
    for alias in rule["aliases"]:
        needle = normalize_name(alias)
        match = next(
            (c for c in candidates if needle in normalize_name(c.get("name"))),
            None,
        )
        if match:
            break
    if not match:
        names = ", ".join(str(c.get("name")) for c in candidates) or "none"
        raise CsYfError(
            "No channel matching recommendation %s (kind=%s). Available: %s"
            % (intent, kind, names)
        )
    suggested = {}
    prefer_quality = rule.get("prefer_quality")
    if prefer_quality:
        q_meta = next(
            (o for o in ((match.get("options") or {}).get("uiOptions") or [])
             if isinstance(o, dict) and o.get("name") == "quality"),
            None,
        )
        allowed = (q_meta or {}).get("values")
        if isinstance(allowed, list) and any(
            str(v).lower() == prefer_quality.lower() for v in allowed
        ):
            suggested["quality"] = prefer_quality
    return {
        "intent": intent,
        "kind": kind,
        "channel_id": match.get("id"),
        "channel_name": match.get("name"),
        "suggested_options": suggested,
        "max_duration_seconds": rule.get("max_duration_seconds") or channel_max_duration(match.get("name")),
    }


def cmd_recommend(args):
    base = resolve_base(args.base_url)
    token, _ = ensure_session(base)
    channels = fetch_channels(base, token)
    return recommend_channel(channels, args.intent)


def pick_channel(base, token, ref, kind=None):
    channels = fetch_channels(base, token)
    ref_s = str(ref).strip()
    match = None
    if ref_s.isdigit():
        match = next((c for c in channels if str(c.get("id")) == ref_s), None)
    if not match:
        match = next((c for c in channels if str(c.get("name")) == ref_s), None)
    if not match:
        low = ref_s.lower()
        candidates = [c for c in channels if low in str(c.get("name") or "").lower()]
        if len(candidates) == 1:
            match = candidates[0]
        elif len(candidates) > 1:
            names = ", ".join("%s:%s" % (c.get("id"), c.get("name")) for c in candidates[:10])
            raise CsYfError("Channel name is ambiguous: %s" % names)
    if not match:
        raise CsYfError("Channel not found: %s. Run `channels` to list." % ref_s)
    if kind:
        category = (match.get("options") or {}).get("category")
        if category and category != kind:
            raise CsYfError(
                "Channel %s (%s) is %s, not %s"
                % (match.get("id"), match.get("name"), category, kind)
            )
    return match


def build_options(channel, option_pairs=None, flags=None):
    meta_list = (channel.get("options") or {}).get("uiOptions") or []
    by_name = {
        o.get("name"): o
        for o in meta_list
        if isinstance(o, dict) and o.get("name")
    }
    values = {}
    explicit = set()
    for name, meta in by_name.items():
        if meta.get("default") is not None:
            values[name] = meta["default"]

    flags = flags or {}
    flag_map = [
        ("resolution", ["resolution"]),
        ("ratio", ["ratio", "aspectRatio"]),
        ("duration", ["duration"]),
        ("quality", ["quality"]),
        ("mode", ["mode"]),
    ]
    for flag, candidates in flag_map:
        value = flags.get(flag)
        if value is None:
            continue
        target = next((n for n in candidates if n in by_name), None)
        if not target:
            available = ", ".join(by_name) or "none"
            raise CsYfError(
                "Channel %s has no option %s (available: %s)"
                % (channel.get("name"), "/".join(candidates), available)
            )
        values[target] = value
        explicit.add(target)

    for pair in option_pairs or []:
        if "=" not in pair:
            raise CsYfError("--option must be key=value: %s" % pair)
        key, value = pair.split("=", 1)
        key = key.strip()
        if key not in by_name:
            available = ", ".join(by_name) or "none"
            raise CsYfError(
                "Unknown option %s for channel %s. Available: %s"
                % (key, channel.get("name"), available)
            )
        values[key] = value
        explicit.add(key)

    for key, value in list(values.items()):
        meta = by_name.get(key) or {}
        allowed = meta.get("values")
        if isinstance(allowed, list) and allowed:
            match = next(
                (a for a in allowed if str(a).lower() == str(value).lower()), None
            )
            if match is None:
                # 只拦用户显式传入的非法值；渠道自带的 default 不在 values 里时原样透传（与前端一致）
                if key in explicit:
                    raise CsYfError(
                        "Invalid value for %s: %r. Allowed: %s"
                        % (key, value, ", ".join(str(a) for a in allowed))
                    )
                continue
            values[key] = match
    return values


def guess_content_type(path, kind):
    content_type, _ = mimetypes.guess_type(str(path))
    if content_type:
        return content_type
    return {"images": "image/png", "videos": "video/mp4", "audios": "audio/mpeg"}.get(
        kind, "application/octet-stream"
    )


def media_signature(ext, data):
    if ext in ("mp4", "mov", "m4a"):
        return data[4:8] == b"ftyp"
    if ext in ("webp", "wav"):
        return data[:4] == b"RIFF" and data[8:12] == (b"WEBP" if ext == "webp" else b"WAVE")
    if ext in ("mp3", "aac"):
        return data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 255 and data[1] & 224 == 224)
    return data.startswith({"jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff",
                            "png": b"\x89PNG\r\n\x1a\n", "gif": (b"GIF87a", b"GIF89a"),
                            "webm": b"\x1aE\xdf\xa3", "flac": b"fLaC", "ogg": b"OggS"}[ext])


def validate_local_file(path, kind):
    ext = path.suffix[1:].lower()
    if ext not in MEDIA.get(kind, {}):
        raise CsYfError("Unsupported local %s format. Allowed: %s" % (kind, ", ".join(MEDIA[kind])))
    try:
        with path.open("rb") as f:
            head = f.read(32)
    except OSError as exc:
        raise CsYfError("Cannot read local %s file: %s" % (kind, str(exc)[:200]))
    if not media_signature(ext, head):
        raise CsYfError("Local file does not match its media type: " + path.name)


def prepare_jpeg(source, dest):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise CsYfError("Local images require Pillow. Install with: python -m pip install Pillow (Windows: py -m pip install Pillow).")
    try:
        with Image.open(source) as image:
            if getattr(image, "is_animated", False):
                log("[prepare] animated image: using the first frame for JPEG")
            image.seek(0)
            original = ImageOps.exif_transpose(image)
            transparent = "A" in original.getbands() or "transparency" in original.info
            picture = original.convert("RGBA" if transparent else "RGB")
            lanczos = getattr(Image, "Resampling", Image).LANCZOS
            longest = max(picture.size)
            if longest < 720:
                size = tuple(max(1, round(n * 720 / longest)) for n in picture.size)
                picture = picture.resize(size, lanczos)
            elif longest > 2560:
                picture.thumbnail((2560, 2560), lanczos)
            if transparent:
                canvas = Image.new("RGB", picture.size, "white")
                canvas.paste(picture, mask=picture.getchannel("A"))
                picture = canvas
            picture.info.clear()
            picture.save(dest, format="JPEG", quality=90, optimize=True, subsampling=0)
            log("[prepare] JPEG Q90 %dx%d" % picture.size)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise CsYfError("JPEG preparation failed: %s" % exc)
    return dest


def media_tool(argv):
    try:
        return subprocess.run(argv, check=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
    except FileNotFoundError:
        raise CsYfError("Local video preparation requires ffmpeg and ffprobe in PATH.")
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf8", "replace")[-500:]
        raise CsYfError("%s failed: %s" % (argv[0], detail))


def video_meta(path):
    data = media_tool(["ffprobe", "-v", "error", "-select_streams", "V:0",
                       "-show_entries", "stream=width,height,nb_frames,duration",
                       "-of", "json", str(path)])
    try:
        stream = json.loads(data)["streams"][0]
        if min(int(stream["width"]), int(stream["height"])) < 1:
            raise ValueError
        return stream
    except (KeyError, IndexError, TypeError, ValueError):
        raise CsYfError("Cannot determine video dimensions.")


def prepare_video(source, dest):
    info = video_meta(source)
    width, height = info["width"], info["height"]
    upscale = max(width, height) < 720
    if upscale:
        # FFmpeg auto-rotates before scaling. -2 keeps the other side even for 4:2:0.
        scale = "scale=w='if(gte(iw,ih),720,-2)':h='if(gte(iw,ih),-2,720)':flags=lanczos"
    elif min(width, height) > 720:
        scale = "scale=w='if(gte(iw,ih),-2,720)':h='if(gte(iw,ih),720,-2)':flags=lanczos"
    else:
        log("[prepare] video within size range, keeping original")
        return source
    media_tool(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n", "-i", str(source),
                "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1",
                "-vf", scale, "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "24",
                "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(dest)])
    if not upscale and dest.stat().st_size > source.stat().st_size:
        log("[prepare] 720p CRF 24 output is larger than the source")
    out = video_meta(dest)
    check_edge = max if upscale else min
    if check_edge(out["width"], out["height"]) != 720:
        raise CsYfError("Unexpected video dimensions after resizing.")
    if str(info.get("nb_frames", "")).isdigit() and info["nb_frames"] != out.get("nb_frames"):
        raise CsYfError("Video frame count changed during resizing.")
    log("[prepare] H.264 CRF 24 MP4 %dx%d" % (out["width"], out["height"]))
    return dest


def prepare_local(source, kind, prefix):
    try:
        if kind == "images":
            result = prepare_jpeg(source, prefix.with_suffix(".jpg"))
        elif kind == "videos":
            result = prepare_video(source, prefix.with_suffix(".mp4"))
        else:
            result = source
        if not 0 < result.stat().st_size <= UPLOAD_LIMIT:
            raise CsYfError("Prepared file must be non-empty and at most %d bytes." % UPLOAD_LIMIT)
        return result
    except OSError as exc:
        raise CsYfError("Cannot prepare media: %s" % exc)


def upload_local(base, token, path_str, kind):
    path = Path(path_str).expanduser().resolve()
    if not path.is_file():
        raise CsYfError("File not found: %s" % path_str)
    if path.stat().st_size <= 0:
        raise CsYfError("Empty file: %s" % path_str)
    validate_local_file(path, kind)
    with tempfile.TemporaryDirectory(prefix="csyf-media-") as tmp:
        prepared = prepare_local(path, kind, Path(tmp) / path.stem)
        size = prepared.stat().st_size
        content_type = guess_content_type(prepared, kind)
        res = api(base, "POST", "/api/upload", token, {
            "filename": prepared.name,
            "contentType": content_type,
            "folder": "7day",
            "size": size,
        })
        upload_url = res.get("uploadUrl")
        public_url = res.get("publicUrl")
        if not upload_url or not public_url:
            raise CsYfError("upload presign response missing uploadUrl/publicUrl")
        data = prepared.read_bytes()
        req = urllib.request.Request(upload_url, data=data, method="PUT")
        req.add_header("Content-Type", content_type)
        req.add_header("Content-Length", str(len(data)))
        req.add_header("User-Agent", UA)
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                if resp.status not in (200, 201, 204):
                    raise CsYfError("R2 upload failed: HTTP %d" % resp.status)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            raise CsYfError("R2 upload failed: HTTP %d %s" % (e.code, detail))
        except urllib.error.URLError as e:
            raise CsYfError("R2 upload network error: %s" % e.reason)
        return public_url


def resolve_refs(base, token, values, kind):
    out = []
    for value in values or []:
        value = str(value)
        if value.lower().startswith("data:"):
            raise CsYfError("Base64/data URLs are not supported for references; use a local file or HTTP(S) URL.")
        if re.match(r"^https?://", value, re.I):
            out.append(value)
        else:
            log("[upload] %s -> R2" % value)
            out.append(upload_local(base, token, value, kind))
    return out


def poll_task(base, token, channel_id, task_id, kind, timeout=None, interval=None):
    deadline = time.time() + (timeout or DEFAULT_TIMEOUT)
    interval = POLL_INTERVAL.get(kind, 4) if interval is None else interval
    last = None
    while True:
        try:
            res = api(base, "POST", "/api/generate/poll", token, {
                "channelId": channel_id,
                "taskId": task_id,
            })
        except CsYfError as e:
            msg = str(e)
            if (msg.startswith("HTTP 5") or msg.startswith("NETWORK")) and time.time() < deadline:
                time.sleep(interval)
                continue
            raise
        state = res.get("state")
        stage = res.get("stage")
        if (state, stage) != last:
            log("[%s] state=%s%s" % (task_id, state, (" stage=" + stage) if stage else ""))
            last = (state, stage)
        if state == "success":
            return res
        if state == "failed":
            raise CsYfError("TASK_FAILED: " + (res.get("errorMsg") or "generation failed"))
        if time.time() > deadline:
            raise CsYfError(
                "TIMEOUT: task %s still '%s'. Resume with: wait %s --channel %s --kind %s"
                % (task_id, state, task_id, channel_id, kind)
            )
        time.sleep(interval)


def ext_from_url(url, kind):
    path = urllib.parse.urlparse(url).path
    ext = os.path.splitext(path)[1]
    if ext and len(ext) <= 6:
        return ext
    return ".mp4" if kind == "video" else ".png"


def download_file(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
    except (urllib.error.URLError, OSError) as e:
        raise CsYfError("DOWNLOAD_FAILED: %s. The result URL may still be valid: %s" % (e, url))


def safe_task_name(task_id):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(task_id))


def save_result(res, kind, task_id, out_dir, no_download=False, download=None):
    download = download or download_file
    url = res.get("imageUrl") or res.get("videoUrl") or res.get("url")
    b64 = res.get("base64")
    mime = res.get("mimeType") or ""
    out = {"task_id": task_id, "kind": kind, "status": "success"}
    if url:
        out["url"] = url
        if not no_download:
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.abspath(
                os.path.join(out_dir, safe_task_name(task_id) + ext_from_url(url, kind))
            )
            download(url, path)
            out["file"] = path
        return out
    if b64:
        if no_download:
            out["base64"] = True
            return out
        os.makedirs(out_dir, exist_ok=True)
        mime_type = mime.split(";")[0].strip().lower()
        ext = MIME_EXT.get(mime_type, ".mp4" if kind == "video" else ".png")
        path = os.path.abspath(os.path.join(out_dir, safe_task_name(task_id) + ext))
        with open(path, "wb") as f:
            f.write(base64.b64decode(b64))
        out["file"] = path
        out["mimeType"] = mime
        return out
    raise CsYfError("TASK_SUCCESS_NO_RESULT: server returned no url or base64")


def validate_local_video_durations(channel, values):
    """本地参考视频超过渠道时长上限时提前报错（公网 URL 交给服务端校验）。
    线上限制：视频去字幕v3 / 模糊视频超清放大v3 最长 180s，视频水印擦除1 |快-最多60s 最长 60s。"""
    limit = channel_max_duration(channel.get("name"))
    if not limit:
        return
    for value in values or []:
        value = str(value)
        if value.lower().startswith("data:") or re.match(r"^https?://", value, re.I):
            continue
        path = Path(value).expanduser().resolve()
        if not path.is_file():
            continue  # upload_local 会给出文件不存在错误
        info = video_meta(path)
        try:
            duration = float(info.get("duration"))
        except (TypeError, ValueError):
            duration = 0.0
        if duration > limit + 1e-6:
            raise CsYfError(
                "Reference video for %s must be at most %d seconds (%.2f seconds supplied)."
                % (channel.get("name"), limit, duration)
            )


def run_generation(args, kind):
    base = resolve_base(args.base_url)
    token, _ = ensure_session(base)
    channel = pick_channel(base, token, args.channel, kind)
    channel_id = channel["id"]
    options = build_options(channel, getattr(args, "option", None), {
        "resolution": getattr(args, "resolution", None),
        "ratio": getattr(args, "ratio", None),
        "duration": getattr(args, "duration", None),
        "quality": getattr(args, "quality", None),
        "mode": getattr(args, "mode", None),
    })
    validate_local_video_durations(channel, getattr(args, "video", None))
    image_urls = resolve_refs(base, token, getattr(args, "image", None), "images")
    video_urls = resolve_refs(base, token, getattr(args, "video", None), "videos")
    audio_urls = resolve_refs(base, token, getattr(args, "audio", None), "audios")

    body = {
        "channelId": channel_id,
        "prompt": getattr(args, "prompt", "") or "",
        "options": options,
    }
    if image_urls:
        body["imageUrls"] = image_urls
    if video_urls:
        body["videoUrls"] = video_urls
    if audio_urls:
        body["audioUrls"] = audio_urls
    if getattr(args, "name_seg", None):
        body["nameSeg"] = args.name_seg

    res = api(base, "POST", "/api/generate/submit", token, body, timeout=120)
    task_id = res.get("taskId")
    if not task_id:
        direct = res.get("videoUrl") or res.get("imageUrl")
        if direct:
            key = "videoUrl" if kind == "video" else "imageUrl"
            out = save_result({key: direct}, kind, "direct-" + str(int(time.time())), args.out, args.no_download)
            out.update({"channel_id": channel_id, "channel_name": channel.get("name")})
            return out
        raise CsYfError("no task_id in response: %s" % json.dumps(res, ensure_ascii=False)[:500])
    log("[%s] submitted channel=%s (%s)" % (task_id, channel.get("name"), channel_id))
    if args.no_wait:
        return {
            "task_id": task_id,
            "channel_id": channel_id,
            "channel_name": channel.get("name"),
            "kind": kind,
            "status": "queued",
        }
    result = poll_task(base, token, channel_id, task_id, kind, args.timeout)
    out = save_result(result, kind, task_id, args.out, args.no_download)
    out.update({"channel_id": channel_id, "channel_name": channel.get("name")})
    return out


def cmd_upload(args):
    base = resolve_base(args.base_url)
    token, _ = ensure_session(base)
    out = {}
    for field, kind in (("image", "images"), ("video", "videos"), ("audio", "audios")):
        values = getattr(args, field, None)
        if values:
            out[kind] = resolve_refs(base, token, values, kind)
    if not out:
        raise CsYfError("Specify --image, --video or --audio.")
    return out


def cmd_status(args):
    base = resolve_base(args.base_url)
    token, _ = ensure_session(base)
    channel = pick_channel(base, token, args.channel, args.kind)
    res = api(base, "POST", "/api/generate/poll", token, {
        "channelId": channel["id"],
        "taskId": args.task_id,
    })
    out = dict(res) if isinstance(res, dict) else {"result": res}
    if out.get("base64"):
        out["base64"] = "[%d chars]" % len(out["base64"])
    out.update({"channel_id": channel["id"], "task_id": args.task_id})
    return out


def cmd_wait(args):
    base = resolve_base(args.base_url)
    token, _ = ensure_session(base)
    channel = pick_channel(base, token, args.channel, args.kind)
    result = poll_task(base, token, channel["id"], args.task_id, args.kind, args.timeout)
    out = save_result(result, args.kind, args.task_id, args.out, args.no_download)
    out.update({"channel_id": channel["id"], "channel_name": channel.get("name")})
    return out


def add_base(p):
    p.add_argument("--base-url", default=None, help="site base URL (saved by login; env CSYF_BASE_URL)")


def add_out(p):
    p.add_argument("--out", default=DEFAULT_OUT, help="download directory (default: %s)" % DEFAULT_OUT)
    p.add_argument("--no-wait", action="store_true", help="submit only, print task_id and exit")
    p.add_argument("--no-download", action="store_true", help="do not download the result file")
    p.add_argument("--timeout", type=int, default=0, help="max wait seconds (default: 7200)")


def add_options(p):
    p.add_argument("--option", action="append", default=[], help="uiOptions key=value, repeatable")
    p.add_argument("--resolution", default=None, help="shortcut for uiOptions resolution")
    p.add_argument("--ratio", default=None, help="shortcut for uiOptions ratio/aspectRatio")
    p.add_argument("--duration", default=None, help="shortcut for uiOptions duration")
    p.add_argument("--quality", default=None, help="shortcut for uiOptions quality")
    p.add_argument("--mode", default=None, help="shortcut for uiOptions mode")
    p.add_argument("--name-seg", default=None, help="optional filename segment for R2 results")


def build_parser():
    ap = argparse.ArgumentParser(description="cs-yf image/video generation CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login", help="log in with account username/password and save token")
    add_base(p)
    p.add_argument("--username", default=None)
    p.add_argument("--password", default=None, help="password (or use env CSYF_PASSWORD / stdin)")
    p.add_argument("--password-stdin", action="store_true", help="read password from stdin")

    p = sub.add_parser("me", help="show current account and credits")
    add_base(p)

    p = sub.add_parser("channels", help="list available channels (fetched from the server)")
    add_base(p)
    p.add_argument("--kind", choices=["image", "video"], default=None)

    p = sub.add_parser("recommend", help="recommend a channel for an intent from the server list")
    add_base(p)
    p.add_argument(
        "--intent", required=True,
        choices=[
            "image-default", "video-default", "image-to-video", "video-edit",
            "subtitle-remove", "video-upscale", "watermark-remove",
        ],
    )

    p = sub.add_parser("upload", help="upload local reference media and print URLs")
    add_base(p)
    p.add_argument("--image", action="append", default=[])
    p.add_argument("--video", action="append", default=[])
    p.add_argument("--audio", action="append", default=[])

    p = sub.add_parser("image", help="generate an image")
    add_base(p)
    p.add_argument("--channel", required=True, help="channel id or name (from `channels --kind image`)")
    p.add_argument("--prompt", required=True)
    p.add_argument("--image", action="append", default=[], help="reference image URL or local path")
    add_options(p)
    add_out(p)

    p = sub.add_parser("video", help="generate a video")
    add_base(p)
    p.add_argument("--channel", required=True, help="channel id or name (from `channels --kind video`)")
    p.add_argument("--prompt", default="")
    p.add_argument("--image", action="append", default=[], help="reference image URL or local path")
    p.add_argument("--video", action="append", default=[], help="reference video URL or local path")
    p.add_argument("--audio", action="append", default=[], help="reference audio URL or local path")
    add_options(p)
    add_out(p)

    p = sub.add_parser("status", help="query a task once without downloading")
    add_base(p)
    p.add_argument("--channel", required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--kind", required=True, choices=["image", "video"])

    p = sub.add_parser("wait", help="poll a task until finished and download")
    add_base(p)
    p.add_argument("--channel", required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--kind", required=True, choices=["image", "video"])
    add_out(p)

    return ap


def run(args):
    if args.cmd == "login":
        return cmd_login(args)
    if args.cmd == "me":
        return cmd_me(args)
    if args.cmd == "channels":
        return cmd_channels(args)
    if args.cmd == "recommend":
        return cmd_recommend(args)
    if args.cmd == "upload":
        return cmd_upload(args)
    if args.cmd == "image":
        return run_generation(args, "image")
    if args.cmd == "video":
        return run_generation(args, "video")
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "wait":
        return cmd_wait(args)
    raise CsYfError("unknown command: %s" % args.cmd)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        out, code = run(args), 0
    except CsYfError as e:
        out, code = {"status": "error", "error": str(e)}, 2
    except KeyboardInterrupt:
        out, code = {"status": "error", "error": "interrupted"}, 130
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(code)


if __name__ == "__main__":
    main()
