"""平台识别与注册表。

统一口径：一个 URL → platform 名字（bilibili / youtube / x / wechat / xiaohongshu /
douyin / kuaishou / dedao_live / weibo / zhihu / bilibili_audio / generic）
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

# 平台判定顺序很重要：越具体的放前面
RULES: list[tuple[str, re.Pattern]] = [
    # 视频 / 音频平台
    ("bilibili", re.compile(r"(bilibili\.com|b23\.tv|bili2233\.cn)")),
    ("youtube", re.compile(r"(youtube\.com|youtu\.be|youtube-nocookie\.com)")),
    ("vimeo", re.compile(r"vimeo\.com")),
    ("ted", re.compile(r"ted\.com/talks")),
    ("podcast", re.compile(r"(podcasts\.apple\.com|xiaoyuzhoufm\.com|overcast\.fm|castbox\.fm|spotify\.com)")),
    ("douyin", re.compile(r"(douyin\.com|iesdouyin\.com|v\.douyin\.com)")),
    ("xiaohongshu", re.compile(r"(xiaohongshu\.com|xhslink\.com|xhslink\.cn|xhs\.link|\bxhslink\.)")),
    ("kuaishou", re.compile(r"(kuaishou\.com|chenzhongtech\.com|v\.kuaishou\.com)")),
    ("weibo", re.compile(r"(weibo\.com|weibo\.cn|t\.cn)")),
    # 得到
    ("dedao_live", re.compile(r"(dedao\.cn|iget\.getnote\.com).*(live|直播)")),
    ("dedao", re.compile(r"(dedao\.cn|iget\.getnote\.com|dxy\.dedao)")),
    # X / 推特
    ("x", re.compile(r"(x\.com|twitter\.com)/[A-Za-z0-9_]{1,50}/status/[0-9]{6,}")),
    ("x", re.compile(r"(x\.com|twitter\.com)")),
    # 图文
    ("wechat", re.compile(r"mp\.weixin\.qq\.com")),
    ("zhihu", re.compile(r"zhihu\.com")),
    ("juejin", re.compile(r"juejin\.cn")),
    ("sspai", re.compile(r"sspai\.com")),
    ("medium", re.compile(r"medium\.com")),
    ("substack", re.compile(r"substack\.com")),
    ("notion", re.compile(r"notion\.so")),
    ("github", re.compile(r"github\.com")),
]

MEDIA_EXT = re.compile(r"\.(mp4|mov|mkv|webm|m4v|avi|mp3|m4a|wav|flac|m3u8)(\?|$|\s)", re.I)
IMAGE_EXT = re.compile(r"\.(png|jpg|jpeg|gif|webp|heic|bmp)(\?|$|\s)", re.I)


def host_of(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return ""


def platform_of(url: str) -> str:
    """返回平台名；识别不到返回 generic。"""
    if not url:
        return "none"
    if url.startswith("file://"):
        return "localmedia"
    if IMAGE_EXT.search(url):
        return "image"
    if MEDIA_EXT.search(url):
        return "localmedia" if url.startswith("file://") else "videofile"
    for name, pat in RULES:
        if pat.search(url):
            return name
    return "generic"


def is_video_platform(p: str) -> bool:
    return p in {"bilibili", "youtube", "vimeo", "ted", "podcast", "douyin",
                 "xiaohongshu", "kuaishou", "weibo", "x", "dedao_live", "videofile", "localmedia"}


def is_article_platform(p: str) -> bool:
    return p in {"wechat", "zhihu", "juejin", "sspai", "medium", "substack",
                 "notion", "github", "dedao", "generic"}
