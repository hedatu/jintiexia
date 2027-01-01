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

# 需要处理的自媒体平台（白名单）。其余（如普通网页）默认不自动跑。
SELF_MEDIA = {
    "x", "youtube", "bilibili", "bilibili_audio", "wechat", "xiaohongshu",
    "douyin", "kuaishou", "dedao", "dedao_live", "vimeo", "ted", "podcast",
    "weibo", "zhihu",
}

# 本机 / 局域网地址：这类链接不该被当成"要收藏的内容"
_LOCAL_HOSTS = re.compile(r"^(localhost|127\.|0\.0\.0\.0|::1|\[::1\])", re.I)
_LOCAL_HOST_SUFFIX = re.compile(r"\.(local|lan|localdomain|home)$", re.I)


def is_private_url(url: str) -> bool:
    """判断是不是本机/局域网地址（不该抓、也不该亮灯）。

    覆盖：
      - file:// / javascript: / data: 这类非 http 协议
      - localhost / 127.* / ::1
      - 192.168.* / 10.* / 172.16–31.* / 169.254.*
      - *.local / *.lan 这类局域网域名
    用户 2026-07-08 反馈：复制了 http://192.168.0.53 被当成文章去抓，还失败了。
    """
    if not url:
        return True
    u = url.strip()
    low = u.lower()
    # 本地文件（图片/视频）是支持的功能，不算私有链接
    if low.startswith("file://"):
        return False
    if low.startswith(("javascript:", "data:", "about:", "chrome:", "mailto:")):
        return True
    if not low.startswith(("http://", "https://")):
        return False        # 其它协议不在判定范围（交给上层处理）
    try:
        host = (urlparse(u).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return True
    if _LOCAL_HOSTS.match(host):
        return True
    if _LOCAL_HOST_SUFFIX.search(host):
        return True
    # 私有 IPv4 段
    m = re.match(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$", host)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a == 10:
            return True                       # 10.0.0.0/8
        if a == 127:
            return True
        if a == 169 and b == 254:
            return True                       # 链路本地
        if a == 192 and b == 168:
            return True                       # 家用网段
        if a == 172 and 16 <= b <= 31:
            return True                       # Docker / 内网
        if a == 0:
            return True
    return False
IMAGE_EXT = re.compile(r"\.(png|jpg|jpeg|gif|webp|heic|bmp)(\?|$|\s)", re.I)


def host_of(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return ""


def _is_bilibili_content(url: str) -> bool:
    """B站 URL 是否指向「一条内容」（视频/动态/专栏/直播）而不是首页/空间/搜索。

    首页、个人空间、搜索页这些没有可抓内容，误判成 bilibili 会进无人值守队列然后必然失败。
    """
    low = url.lower()
    # 短链：b23.tv / bili2233.cn（后面解析 302 才知道有没有内容）
    if "b23.tv" in low or "bili2233.cn" in low or "bili2233.cn" in low:
        return True
    # 有 BV 号或 av 号 → 视频内容
    if re.search(r"(BV[0-9A-Za-z]{10,}|av[0-9]+|/video/)", url):
        return True
    # 动态 / 专栏 / 直播
    if "/opus/" in low or "/read/" in low or "/live/" in low or "t.bilibili.com" in low:
        return True
    return False


def platform_of(url: str) -> str:
    """返回平台名；识别不到返回 generic，本机/局域网地址返回 private。"""
    if not url:
        return "none"
    if is_private_url(url):
        return "private"
    if url.startswith("file://"):
        return "localmedia"
    if IMAGE_EXT.search(url):
        return "image"
    if MEDIA_EXT.search(url):
        return "localmedia" if url.startswith("file://") else "videofile"
    for name, pat in RULES:
        if pat.search(url):
            # B站只认真正的视频/专栏等 URL，首页/空间/搜索不算（否则无人值守必失败）
            if name == "bilibili" and not _is_bilibili_content(url):
                return "generic"
            return name
    return "generic"


def is_video_platform(p: str) -> bool:
    return p in {"bilibili", "youtube", "vimeo", "ted", "podcast", "douyin",
                 "xiaohongshu", "kuaishou", "weibo", "x", "dedao_live", "videofile", "localmedia"}


def is_article_platform(p: str) -> bool:
    return p in {"wechat", "zhihu", "juejin", "sspai", "medium", "substack",
                 "notion", "github", "dedao", "generic"}
