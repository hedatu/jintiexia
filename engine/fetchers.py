#!/usr/bin/env python3
"""剪贴侠 fetcher 门面（兼容层）。

原 1226 行单文件已按平台域拆成：

    fetchers/fetchers_shared.py   常量 + 代理 + OCR + 音频 + 浏览器脚本壳
    fetchers/overseas.py          X / YouTube / TED / Vimeo / 播客
    fetchers/domestic.py          B站 / 抖音 / 小红书 / 微信 / 快手 / 得到
    fetchers/generic.py           通用网页 / 本地文件 / 图片
    fetchers/registry.py          REGISTRY + fetch() 统一入口

外部代码继续 `import fetchers` 即可，接口完全不变。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ENGINE = Path(__file__).resolve().parent
_PKG = _ENGINE / "fetchers"
for _p in (str(_ENGINE), str(_PKG)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fetchers_shared import *          # noqa: F401,F403
from overseas import *                # noqa: F401,F403
from domestic import *                # noqa: F401,F403
from generic import *                 # noqa: F401,F403
from registry import REGISTRY, fetch  # noqa: F401


# 显式再导出（import * 不会带出下划线名字）
from fetchers_shared import (  # noqa: F401
    _proxy, _proxy_alive, _empty, _ocr, _ts, _to_mp3, _extract_mp3, _download_media,
    _download_m3u8, _looks_like_block_page, _is_douyin_note, _json_from_dom, _walk_douyin,
    _resolve_douyin, _douyin_note_title, _wechat_images, _x_article_via_ego,
    _douyin_via_ego, _douyin_note_via_ego, _subtitles, _title_from_cues, _alive_cache,
    BLOCK_MARKERS, OVERSEAS,
)
from domestic import (  # noqa: F401
    _bilibili_subtitles, _parse_xhs, _xhs_images, _xhs_video, _parse_wechat,
    _dedao_title, _dedao_body, _chrome_dom,
)
from overseas import _download_yt_captions  # noqa: F401
