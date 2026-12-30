import base64
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import csyf  # noqa: E402


class CsYfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_config = csyf.CONFIG_PATH
        csyf.CONFIG_PATH = os.path.join(self.tmp.name, "config.json")
        self.addCleanup(lambda: setattr(csyf, "CONFIG_PATH", self.old_config))

    def test_recommend_channel_matches_by_name_and_prefers_pro(self):
        channels = [
            {"id": 1, "name": "线路3-全能生图-2.1", "options": {"category": "image"}},
            {"id": 2, "name": "wan3.0", "options": {"category": "video"}},
            {"id": 3, "name": "omni-1.2-flash", "options": {"category": "video"}},
            {"id": 4, "name": "happywan", "options": {"category": "video"}},
            {"id": 5, "name": "视频去字幕v3", "options": {"category": "video", "uiOptions": [
                {"name": "quality", "values": ["medium", "pro"], "default": "medium"},
            ]}},
        ]
        self.assertEqual(csyf.recommend_channel(channels, "image-default")["channel_id"], 1)
        self.assertEqual(csyf.recommend_channel(channels, "video-default")["channel_id"], 2)
        self.assertEqual(csyf.recommend_channel(channels, "image-to-video")["channel_id"], 3)
        self.assertEqual(csyf.recommend_channel(channels, "video-edit")["channel_id"], 4)
        sub = csyf.recommend_channel(channels, "subtitle-remove")
        self.assertEqual(sub["channel_id"], 5)
        self.assertEqual(sub["suggested_options"], {"quality": "pro"})
        with self.assertRaises(csyf.CsYfError):
            csyf.recommend_channel(channels, "nope")

    def test_recommend_production_channel_names_and_duration_limits(self):
        channels = [
            {"id": 58, "name": "全能生图-2.1", "options": {"category": "image"}},
            {"id": 117, "name": "Wan 3.0", "options": {"category": "video"}},
            {"id": 693, "name": "Gemini Omni 1.2 Flash", "options": {"category": "video"}},
            {"id": 709, "name": "happywan", "options": {"category": "video"}},
            {"id": 701, "name": "视频去字幕v3", "options": {"category": "video", "uiOptions": [
                {"name": "quality", "values": ["high", "pro"], "default": "pro"},
            ]}},
            {"id": 700, "name": "模糊视频超清放大v3 ", "options": {"category": "video"}},
            {"id": 711, "name": "视频水印擦除1 |快-最多60s", "options": {"category": "video"}},
        ]
        self.assertEqual(csyf.recommend_channel(channels, "image-default")["channel_id"], 58)
        self.assertEqual(csyf.recommend_channel(channels, "video-default")["channel_id"], 117)
        self.assertEqual(csyf.recommend_channel(channels, "image-to-video")["channel_id"], 693)
        self.assertEqual(csyf.recommend_channel(channels, "video-edit")["channel_id"], 709)
        sub = csyf.recommend_channel(channels, "subtitle-remove")
        self.assertEqual(sub["channel_id"], 701)
        self.assertEqual(sub["max_duration_seconds"], 180)
        up = csyf.recommend_channel(channels, "video-upscale")
        self.assertEqual(up["channel_id"], 700)
        self.assertEqual(up["max_duration_seconds"], 180)
        wm = csyf.recommend_channel(channels, "watermark-remove")
        self.assertEqual(wm["channel_id"], 711)
        self.assertEqual(wm["max_duration_seconds"], 60)
        self.assertEqual(csyf.channel_max_duration("视频去字幕v3"), 180)
        self.assertEqual(csyf.channel_max_duration("模糊视频超清放大v3 "), 180)
        self.assertEqual(csyf.channel_max_duration("视频水印擦除1 |快-最多60s"), 60)
        self.assertEqual(csyf.channel_max_duration("clean-v2-video 去水印| 素材＜15s"), 15)

    def test_validate_local_video_durations(self):
        local = Path(self.tmp.name) / "clip.mp4"
        local.write_bytes(b"fake")
        sub = {"name": "视频去字幕v3"}
        with mock.patch.object(csyf, "video_meta", return_value={"duration": "180.0"}):
            csyf.validate_local_video_durations(sub, [str(local)])
        with mock.patch.object(csyf, "video_meta", return_value={"duration": "180.5"}):
            with self.assertRaisesRegex(csyf.CsYfError, "at most 180 seconds"):
                csyf.validate_local_video_durations(sub, [str(local)])
        wm = {"name": "视频水印擦除1 |快-最多60s"}
        with mock.patch.object(csyf, "video_meta", return_value={"duration": "61"}):
            with self.assertRaisesRegex(csyf.CsYfError, "at most 60 seconds"):
                csyf.validate_local_video_durations(wm, [str(local)])
        # 公网 URL 不拉取校验
        with mock.patch.object(csyf, "video_meta", side_effect=AssertionError("should not probe")):
            csyf.validate_local_video_durations(sub, ["https://cdn.test/v.mp4"])

    def test_resolve_base_defaults_to_production_domain(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CSYF_BASE_URL", None)
            self.assertEqual(csyf.resolve_base(None), "https://www.yaofeiai.com")
            self.assertEqual(csyf.resolve_base("https://other.example/"), "https://other.example")
        csyf.save_config({"base_url": "https://saved.example"})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CSYF_BASE_URL", None)
            self.assertEqual(csyf.resolve_base(None), "https://saved.example")

    def test_build_options_defaults_flags_and_validation(self):
        ch = {
            "name": "m",
            "options": {
                "uiOptions": [
                    {"name": "aspectRatio", "values": ["1:1", "16:9"], "default": "1:1"},
                    {"name": "resolution", "values": ["1k", "2k"], "default": "1k"},
                ]
            },
        }
        opts = csyf.build_options(ch, [], {"resolution": "2K", "ratio": "16:9"})
        self.assertEqual(opts, {"aspectRatio": "16:9", "resolution": "2k"})
        self.assertEqual(csyf.build_options(ch, ["resolution=2k"], {}), {"aspectRatio": "1:1", "resolution": "2k"})
        with self.assertRaises(csyf.CsYfError):
            csyf.build_options(ch, [], {"resolution": "4k"})
        with self.assertRaises(csyf.CsYfError):
            csyf.build_options(ch, ["nope=1"], {})
        # 渠道自带 default 不在 values 里时不拦（与前端 defaultOptionValues 行为一致）
        broken = {"name": "b", "options": {"uiOptions": [
            {"name": "voice_id", "values": ["A"], "default": "B"},
        ]}}
        self.assertEqual(csyf.build_options(broken, [], {}), {"voice_id": "B"})

    def test_pick_channel_uses_runtime_list_not_hardcoded_ids(self):
        channels = [
            {"id": 9001, "name": "Seedream-5.5", "options": {"category": "image"}},
            {"id": 9002, "name": "Seedream-5.5-Pro", "options": {"category": "image"}},
            {"id": 9003, "name": "wan3.0", "options": {"category": "video"}},
        ]
        with mock.patch.object(csyf, "fetch_channels", return_value=channels):
            self.assertEqual(csyf.pick_channel("http://x", "t", "9003", "video")["id"], 9003)
            self.assertEqual(csyf.pick_channel("http://x", "t", "Seedream-5.5", "image")["id"], 9001)
            with self.assertRaises(csyf.CsYfError):
                csyf.pick_channel("http://x", "t", "Seedream", "image")  # ambiguous
            with self.assertRaises(csyf.CsYfError):
                csyf.pick_channel("http://x", "t", "9003", "image")  # wrong category
            with self.assertRaises(csyf.CsYfError):
                csyf.pick_channel("http://x", "t", "missing", "image")

    def test_save_result_base64_and_url(self):
        res = {"base64": base64.b64encode(b"abc").decode(), "mimeType": "image/png"}
        out = csyf.save_result(res, "image", "task1", self.tmp.name)
        self.assertEqual(Path(out["file"]).read_bytes(), b"abc")

        downloaded = {}

        def fake_download(url, dest):
            downloaded["url"] = url
            Path(dest).write_bytes(b"xyz")

        out2 = csyf.save_result(
            {"videoUrl": "https://cdn.example/a.mp4"}, "video", "task2", self.tmp.name,
            download=fake_download,
        )
        self.assertEqual(out2["file"].replace("\\", "/").split("/")[-1], "task2.mp4")
        self.assertEqual(Path(out2["file"]).read_bytes(), b"xyz")
        self.assertEqual(downloaded["url"], "https://cdn.example/a.mp4")

    def test_login_saves_token_not_password(self):
        args = types.SimpleNamespace(
            base_url="http://site.test", username="alice", password="secret-pass", password_stdin=False
        )
        with mock.patch.object(csyf, "api", return_value={
            "token": "jwt-token", "user": {"username": "alice", "role": "user", "credits": 12}
        }) as api_mock:
            out = csyf.cmd_login(args)
        self.assertEqual(out["username"], "alice")
        self.assertEqual(api_mock.call_args[0][1], "POST")
        self.assertEqual(api_mock.call_args[0][2], "/api/auth/login")
        cfg = json.loads(Path(csyf.CONFIG_PATH).read_text(encoding="utf-8"))
        self.assertEqual(cfg["token"], "jwt-token")
        self.assertEqual(cfg["base_url"], "http://site.test")
        self.assertNotIn("password", cfg)
        self.assertNotIn("secret-pass", json.dumps(cfg))

    def test_ensure_session_refreshes_token(self):
        csyf.save_config({"base_url": "http://site.test", "token": "old"})
        with mock.patch.object(csyf, "api", return_value={"id": 1, "username": "alice", "token": "new"}):
            tok, me = csyf.ensure_session("http://site.test")
        self.assertEqual(tok, "new")
        self.assertEqual(me["username"], "alice")
        self.assertEqual(csyf.load_config()["token"], "new")

    def test_run_generation_generic_flow(self):
        csyf.save_config({"base_url": "http://site.test", "token": "tok"})
        channel = {
            "id": 9001, "name": "Seedream-5.5", "type": "async-poll",
            "options": {"category": "image", "uiOptions": [
                {"name": "aspectRatio", "values": ["1:1", "16:9"], "default": "1:1"},
                {"name": "resolution", "values": ["1k", "2k"], "default": "1k"},
            ]},
        }
        args = types.SimpleNamespace(
            base_url=None, channel="9001", prompt="a cat", option=[], resolution="2k", ratio="16:9",
            duration=None, quality=None, mode=None, image=[], video=[], audio=[],
            out=self.tmp.name, no_wait=False, no_download=False, timeout=10, name_seg=None,
        )
        calls = []

        def fake_api(base, method, path, token=None, body=None, timeout=60):
            calls.append((path, body))
            if path == "/api/generate/submit":
                return {"async": True, "taskId": "t1"}
            if path == "/api/generate/poll":
                return {"state": "success", "imageUrl": "https://cdn.example/x.png"}
            raise AssertionError(path)

        old_poll = csyf.POLL_INTERVAL
        csyf.POLL_INTERVAL = {"image": 0, "video": 0}
        self.addCleanup(lambda: setattr(csyf, "POLL_INTERVAL", old_poll))

        def fake_download(url, dest):
            Path(dest).write_bytes(b"png")

        with mock.patch.object(csyf, "ensure_session", return_value=("tok", {})), \
                mock.patch.object(csyf, "pick_channel", return_value=channel), \
                mock.patch.object(csyf, "api", side_effect=fake_api), \
                mock.patch.object(csyf, "download_file", side_effect=fake_download):
            out = csyf.run_generation(args, "image")
        self.assertEqual(out["task_id"], "t1")
        self.assertEqual(out["channel_id"], 9001)
        submit_body = calls[0][1]
        self.assertEqual(submit_body["channelId"], 9001)
        self.assertEqual(submit_body["prompt"], "a cat")
        self.assertEqual(submit_body["options"], {"aspectRatio": "16:9", "resolution": "2k"})
        self.assertEqual(calls[1][1], {"channelId": 9001, "taskId": "t1"})
        self.assertEqual(Path(out["file"]).read_bytes(), b"png")

    def test_poll_failed_raises(self):
        with mock.patch.object(csyf, "api", return_value={"state": "failed", "errorMsg": "bad prompt"}):
            with self.assertRaisesRegex(csyf.CsYfError, "bad prompt"):
                csyf.poll_task("http://x", "t", 1, "task", "image", timeout=10)


    def test_prepare_local_image_converts_to_720_jpeg(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        src = Path(self.tmp.name) / "tiny.png"
        Image.new("RGBA", (100, 100), (255, 0, 0, 128)).save(src)
        out = csyf.prepare_local(src, "images", Path(self.tmp.name) / "prep")
        self.assertEqual(out.suffix, ".jpg")
        with Image.open(out) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.size, (720, 720))

    def test_prepare_local_audio_unchanged(self):
        src = Path(self.tmp.name) / "a.mp3"
        src.write_bytes(b"ID3" + b"\x00" * 10)
        self.assertEqual(csyf.prepare_local(src, "audios", Path(self.tmp.name) / "x"), src)

    def test_validate_local_file_rejects_unsupported_or_mismatched(self):
        bad = Path(self.tmp.name) / "a.txt"
        bad.write_text("x", encoding="utf-8")
        with self.assertRaises(csyf.CsYfError):
            csyf.validate_local_file(bad, "images")
        fake = Path(self.tmp.name) / "fake.png"
        fake.write_bytes(b"not png")
        with self.assertRaisesRegex(csyf.CsYfError, "does not match"):
            csyf.validate_local_file(fake, "images")

    def test_upload_local_prepares_image_and_sends_prepared_size(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        src = Path(self.tmp.name) / "tiny.png"
        Image.new("RGB", (100, 100), (0, 0, 255)).save(src)
        captured = {}

        class FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout=0):
            captured["data"] = req.data
            captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return FakeResp()

        with mock.patch.object(csyf, "api", return_value={
            "uploadUrl": "https://r2.test/put", "publicUrl": "https://cdn.test/x.jpg",
        }) as api_mock, mock.patch.object(csyf.urllib.request, "urlopen", side_effect=fake_urlopen):
            url = csyf.upload_local("http://site.test", "tok", str(src), "images")
        self.assertEqual(url, "https://cdn.test/x.jpg")
        body = api_mock.call_args[0][4]
        self.assertEqual(body["filename"], "tiny.jpg")
        self.assertEqual(body["contentType"], "image/jpeg")
        self.assertEqual(body["size"], len(captured["data"]))
        self.assertEqual(int(captured["headers"]["content-length"]), len(captured["data"]))


if __name__ == "__main__":
    unittest.main()
