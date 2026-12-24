#!/usr/bin/env python3
"""剪贴侠 单元测试。纯函数为主，不联网、不调 AI。

    python3 tests/test_unit.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

import dedupe          # noqa: E402
import platforms as P  # noqa: E402
import subtitles as S  # noqa: E402
import jintiexia as J  # noqa: E402


class TestPrivateURL(unittest.TestCase):
    """本机/局域网地址不该被识别成内容（用户复制 http://192.168.0.53 被误抓）。"""

    def test_private_ips(self):
        import platforms as P
        for u in ["http://192.168.0.53", "http://192.168.1.1:8080",
                  "http://10.0.0.5", "https://172.16.3.4", "http://127.0.0.1",
                  "http://localhost:8765/ingest", "http://myhome.local",
                  "http://169.254.1.1"]:
            self.assertTrue(P.is_private_url(u), u)
            self.assertEqual(P.platform_of(u), "private", u)

    def test_public_still_ok(self):
        import platforms as P
        for u in ["https://x.com/a/status/123456",
                  "https://mp.weixin.qq.com/s/x",
                  "https://www.bilibili.com/video/BV1xx",
                  "https://sspai.com/post/1"]:
            self.assertFalse(P.is_private_url(u), u)

    def test_local_file_is_not_private(self):
        import platforms as P
        self.assertFalse(P.is_private_url("file:///tmp/shot.png"))
        self.assertEqual(P.platform_of("file:///tmp/shot.png"), "localmedia")

    def test_non_http_scheme(self):
        import platforms as P
        for u in ["javascript:void(0)", "data:text/html,x", "mailto:a@b.c"]:
            self.assertTrue(P.is_private_url(u), u)


class TestPlatform(unittest.TestCase):
    def test_each_platform(self):
        cases = [
            ("https://x.com/u/status/123456789", "x"),
            ("https://twitter.com/u/status/123456789", "x"),
            ("https://www.bilibili.com/video/BV1xx", "bilibili"),
            ("https://b23.tv/abc", "bilibili"),
            ("https://www.youtube.com/watch?v=abc", "youtube"),
            ("https://youtu.be/abc", "youtube"),
            ("https://v.douyin.com/abc/", "douyin"),
            ("https://www.douyin.com/note/123", "douyin"),
            ("https://www.xiaohongshu.com/explore/abc", "xiaohongshu"),
            ("https://xhslink.com/abc", "xiaohongshu"),
            ("https://xhslink.cn/o/abc", "xiaohongshu"),
            ("https://www.xiaohongshu.com/discovery/item/abc", "xiaohongshu"),
            ("https://www.kuaishou.com/short-video/abc", "kuaishou"),
            ("https://mp.weixin.qq.com/s/abc", "wechat"),
            ("https://www.dedao.cn/live/detail?id=x", "dedao_live"),
            ("https://example.com/a.png", "image"),
            ("https://example.com/page", "generic"),
        ]
        for url, want in cases:
            self.assertEqual(P.platform_of(url), want, f"{url} → 期望 {want}")

    def test_empty(self):
        self.assertEqual(P.platform_of(""), "none")

    def test_video_platform_flag(self):
        self.assertTrue(P.is_video_platform("youtube"))
        self.assertFalse(P.is_video_platform("wechat"))


class TestDedupe(unittest.TestCase):
    def test_strip_tracking(self):
        a = dedupe.normalize("https://x.com/u/status/123?a=xx&s=20&utm_source=t")
        b = dedupe.normalize("https://x.com/u/status/123")
        self.assertEqual(a, b)

    def test_keep_xsec_token(self):
        n = dedupe.normalize("https://www.xiaohongshu.com/explore/abc?xsec_token=T&xsec_source=pc")
        self.assertIn("xsec_token=T", n)

    def test_trailing_slash(self):
        self.assertEqual(dedupe.normalize("https://example.com/a/"),
                         dedupe.normalize("https://example.com/a"))

    def test_key_stable(self):
        self.assertEqual(dedupe.key_for("https://x.com/u/status/1?a=1"),
                         dedupe.key_for("https://x.com/u/status/1?s=2"))

    def test_different_urls_differ(self):
        self.assertNotEqual(dedupe.key_for("https://x.com/u/status/1"),
                            dedupe.key_for("https://x.com/u/status/2"))


class TestSubtitles(unittest.TestCase):
    def test_vtt(self):
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<X-word-ms>你好</X-word-ms>世界\n"
        cues = S.parse_any(vtt)
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0]["text"], "你好世界")

    def test_srt(self):
        srt = "1\n00:00:01,000 --> 00:00:03,000\n第一句\n\n2\n00:00:03,500 --> 00:00:05,000\n第二句\n"
        cues = S.parse_any(srt)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["text"], "第一句")

    def test_ass(self):
        ass = ("[Script Info]\n[Events]\n"
               "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\pos(1,2)}你好\n")
        cues = S.parse_any(ass)
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0]["text"], "你好")

    def test_empty(self):
        self.assertEqual(S.parse_any(""), [])

    def test_merge(self):
        cues = [{"start": "00:00:01", "end": "00:00:02", "text": "a"},
                {"start": "00:00:02", "end": "00:00:03", "text": "b"}]
        merged = S.merge(cues)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["text"], "a b")

    def test_merge_keeps_gap(self):
        cues = [{"start": "00:00:01", "end": "00:00:02", "text": "a"},
                {"start": "00:00:10", "end": "00:00:11", "text": "b"}]
        self.assertEqual(len(S.merge(cues)), 2)

    def test_find_subtitle_urls(self):
        html = '<script>{"subtitle_url":"https://a.com/x.vtt?k=1"}</script>'
        urls = S.find_subtitle_urls(html)
        self.assertEqual(len(urls), 1)
        self.assertTrue(urls[0].endswith("x.vtt?k=1"))


class TestBlockPage(unittest.TestCase):
    def test_block_page_detected(self):
        import fetchers as F
        samples = [
            "安全限制 当前网络存在风险，请切换可靠网络后重试 300012",
            "Just a moment... Enable JavaScript and cookies to continue",
            "参数错误 ： ， ， 视频 小程序",
        ]
        for t in samples:
            self.assertTrue(F._looks_like_block_page(t), t[:30])

    def test_normal_article_not_blocked(self):
        import fetchers as F
        self.assertFalse(F._looks_like_block_page("这是一篇正常文章，" * 100))


class TestNoteParsing(unittest.TestCase):
    def test_split_title(self):
        md = "TITLE: 测试标题\n\n## 一句话结论\n正文"
        body, title = J.split_title(md)
        self.assertEqual(title, "测试标题")
        self.assertNotIn("TITLE:", body)

    def test_split_tags(self):
        md = "TITLE: x\nTAGS: #职场 #外贸 #信息差\n\n正文"
        body, tags = J.split_tags(md)
        self.assertEqual(tags, ["职场", "外贸", "信息差"])
        self.assertNotIn("TAGS:", body)

    def test_no_title(self):
        body, title = J.split_title("## 一句话结论\n正文")
        self.assertEqual(title, "")
        self.assertEqual(body, "## 一句话结论\n正文")

    def test_default_template(self):
        self.assertEqual(J._default_template({"kind": "video"}), "video")
        self.assertEqual(J._default_template({"kind": "image"}), "image")
        self.assertEqual(J._default_template({"kind": "article"}), "article")

    def test_templates_exist(self):
        for name in ("video", "article", "image", "paper", "chat"):
            self.assertIn(name, J.TEMPLATES)


class TestContentQuality(unittest.TestCase):
    """内容质量门禁回归测试。

    背景（2026-12-24）：一篇讲 fxtwitter 接口的 X 推文被误判成死链页，
    因为正文里有一句「拉主页会 404」，旧逻辑只要前 2000 字出现 "404" 就整篇丢弃。
    """

    def test_x_post_mentioning_404_passes(self):
        """正文里正常提到 404 的技术分享不应被当成死链页。"""
        body = (
            "卧槽！终于可以实现 X 抓帖子自由了\n"
            "刚把开源免费的 fxtwitter API 12 个接口全实测了一遍\n"
            "不少人还以为它只能看单条推文，拉主页会 404\n"
            "其实 v2 接口早就全通了\n" + "正常技术内容，持续输出干货。" * 20
        )
        ok, why = J._content_quality(body, {})
        self.assertTrue(ok, f"被误判：{why}")

    def test_real_dead_page_caught(self):
        """短页 + 「页面不存在」应被拦下。"""
        body = (
            "[ ](/)\n\n[ __ 共创 ](/create)\n\n[ __ PRIME ](/prime)\n\n"
            + "导航" * 60
            + "\n\n抱歉，您要查看的页面不存在或已被删除。\n\n回到首页\n"
        )
        ok, why = J._content_quality(body, {})
        self.assertFalse(ok)
        self.assertIn("死链", why)

    def test_short_404_page_caught(self):
        body = "404 Not Found\n\n您访问的页面找不到\n回到首页"
        ok, why = J._content_quality(body, {})
        self.assertFalse(ok)
        self.assertIn("死链", why)

    def test_long_article_mentioning_404_passes(self):
        body = "如何排查网站 404 错误\n\n" + "本文介绍 404 状态码的成因与排查方法。" * 60
        ok, why = J._content_quality(body, {})
        self.assertTrue(ok, f"被误判：{why}")

    def test_empty_rejected(self):
        ok, why = J._content_quality("", {})
        self.assertFalse(ok)
        self.assertIn("为空", why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
