# 剪贴侠 · Jintiexia

> 复制一个链接 → 屏幕上的月亮被地影慢慢吃掉 → 全食的那一刻转成血月 → 复圆时「叮咚」一声，笔记已经躺进你的 Obsidian。

一个 **macOS 剪贴板监听工具**：检测到你复制了视频/文章/图片链接，用一颗几乎不可见的悬浮徽标提示你；点一下，
它自动抓字幕或正文、调 DeepSeek 总结、写进本地 Obsidian 库。

不依赖任何笔记服务的云端，全部数据留在你自己的机器和库里。

![月全食进度](docs/eclipse-progress.png)

---

## 为什么做这个

「得到笔记」这类工具能一键把链接变成笔记，但有两个问题：

1. **抓不到 X（Twitter）的视频**——它只抽网页正文，X 的视频挂在 HLS 上，正文里没有可抽取的文字
2. **必须打开 App**——你得主动切过去粘贴

剪贴侠补上这两点：**常驻剪贴板监听**（复制即触发）+ **X 视频走字幕直取**（不走云端转写）。

## 特性

| 特性 | 说明 |
|---|---|
| **剪贴板即触发** | 复制链接后 0.3 秒内识别，悬浮徽标亮起 |
| **月全食进度** | 处理进度可视化：满月 → 地影侵蚀 → 血月 → 复圆（见上图） |
| **结算反馈** | 完成时播放双音 chime + 光环扩散 + 白色对勾 |
| **字幕优先** | 优先拿平台自带字幕（VTT/SRT/ASS/JSON），**不下载视频**；无字幕才转写 |
| **本地转写兜底** | faster-whisper，CPU int8，分块转写并上报进度 |
| **SQLite 去重** | 同一条链接第二次直接返回（0.2 秒），短链与完整链接算同一条 |
| **写入 Obsidian** | 带 YAML frontmatter、AI 自动标签、同源笔记双链 |
| **双模式** | 手动（点确认）/ 无人值守（复制即自动保存） |
| **手机入口** | HTTP POST + iCloud 投递箱两种通路 |
| **无云端依赖** | 除 DeepSeek API 外，其余全在本机 |

## 支持的平台

| 平台 | 抓取方式 | 实测 |
|---|---|---|
| **X / Twitter** | 解析 HLS master playlist 取自动字幕 | ✅ 13s / 107 段 / 22,610 字 |
| **YouTube** | yt-dlp 原生字幕（中→英→自动） | ✅ 11s / 15 段 |
| **B 站** | 官方 CC 字幕 API → 无字幕走本地转写 | ✅ 100s / 279 段 / 6,478 字 |
| **微信公众号** | 手机 UA 直取 `js_content`；正文短时补配图 OCR | ✅ 10s / 16,444 字 |
| **小红书** | 无头 Chrome → Ego 登录态兜底 | ✅ 70s / 529 字 |
| **抖音（视频）** | Ego 渲染取 `<title>` + `<video src>` | ✅ 22s |
| **抖音（图文）** | 点「展开」拿长文，按话题标签切掉推荐流 | ✅ 20s / 2,579 字 |
| **快手** | yt-dlp 已失效 → Ego 渲染兜底 | ✅ 19s |
| **得到直播回放** | Ego 渲染取标题/简介/主讲人 | ✅ 14s |
| **通用网页** | trafilatura → 无头 Chrome → Ego 三级兜底 | ✅ 10s |

> 「Ego」指 [Ego Lite](https://github.com/) 浏览器——用你本机已登录的浏览器去渲染反爬页面。
> 抖音/快手/小红书/公众号这些平台没有登录态就会失败，这是反爬的必然代价。

## 快速开始（macOS 12+）

### 依赖

```bash
# 必需
brew install ffmpeg yt-dlp
pip3 install --user faster-whisper trafilatura html2text

# 可选：社交平台抓取依赖本机浏览器登录态
# 可选：Ego Lite（用于反爬页面渲染）
```

### 安装

```bash
git clone https://github.com/<你的账号>/jintiexia.git
cd jintiexia

cp engine/config.example.json engine/config.json
# 编辑 engine/config.json：至少改 vault_dir 和 deepseek_key_file

./build.sh      # 编译 App + OCR 小工具
./install.sh    # 注册开机自启（App / 队列 / iCloud 同步 三个守护）
```

### 配置 API Key

```bash
mkdir -p ~/.config/jintiexia
echo "sk-你的 DeepSeek Key" > ~/.config/jintiexia/deepseek.key
chmod 600 ~/.config/jintiexia/deepseek.key
```

或改 `engine/config.json` 里的 `deepseek_key_file` 指向任意文件。

## 怎么用

| 入口 | 操作 |
|---|---|
| **菜单栏 ✂️** | 点开 → 「剪贴侠 · 点击查看设置」/ 切换模式 |
| **⌃⌥⌘S** | 打开设置面板（菜单栏图标被挡住时的救命键） |
| **⌥⌘V** | 强制处理当前剪贴板 |
| **双击 App** | 同样打开设置面板 |

**两种模式**：

- **手动**（默认）：徽标闪烁 10 秒 → 点它 → 看预览 → 点「开始处理」
- **无人值守**：复制即自动保存，完成后只发通知

右键点徽标也能切换模式。

> 无人值守**只自动处理自媒体平台链接**（X / B站 / YouTube / 抖音 / 小红书 / 快手 / 公众号 / 微博 / 知乎等）。
> 复制图片、普通网页、长文本都**不会**自动触发，也不会去 OCR 或下载图片——要处理图片，请切到手动模式再点徽标。

## 架构

```
剪贴侠.app                     SwiftUI GUI（菜单栏 + 悬浮徽标 + 结算动画）
└─ 剪贴板轮询 → 平台识别 → 入队

engine/
├─ jintiexia.py                主引擎：命令行 + HTTP 两种入口
├─ fetchers/                   按平台分组的抓取器
│   ├─ fetchers_shared.py      代理 / OCR / 音频 / 浏览器脚本壳
│   ├─ overseas.py             X / YouTube / TED / Vimeo / 播客
│   ├─ domestic.py             B站 / 抖音 / 小红书 / 微信 / 快手 / 得到
│   ├─ generic.py              通用网页 / 本地文件 / 图片
│   └─ registry.py             REGISTRY + fetch() 入口
├─ subtitles.py                4 种字幕格式解析 + 平台探测
├─ queue_runner.py             串行队列 + 进度上报 + 重试
├─ dedupe.py                   SQLite 去重（URL 归一化 + 短链别名）
├─ xnotes.py                   本地 faster-whisper 转写
└─ ego_scripts.py              Ego 浏览器脚本加载器

scripts/*.js                   反爬页面渲染脚本（可单独调试）
bin/ocr.swift                  macOS Vision OCR 源码
assets/*.wav                   结算音效
```

## 配置文件

`engine/config.json`（从 `config.example.json` 复制）：

| 字段 | 说明 |
|---|---|
| `vault_dir` | Obsidian 库根目录 |
| `deepseek_key_file` | DeepSeek Key 文件路径 |
| `subtitle_first` | **true** = 优先拿字幕不下载视频 |
| `proxy` | 海外平台代理，如 `socks5h://127.0.0.1:10808`；留空则直连 |
| `asr_model` | faster-whisper 档位：tiny / base / small / medium / large-v3 |
| `asr_url` | 可选：局域网 SenseVoice 等 OpenAI 兼容 ASR |
| `dedupe` | 是否启用去重 |
| `backlinks` | 是否生成「相关笔记」双链 |
| `template` | 笔记模板：video / article / image / paper / chat（留空自动判断） |

## 命令行

```bash
./run.sh "https://x.com/user/status/123"        # 单条
./run.sh --classify "<一段剪贴板内容>"            # 只看识别结果
./run.sh --batch links.txt                       # 批量导入
./run.sh --later "<url>"                         # 存入稍后读
./run.sh --drain-later                           # 处理稍后读
python3 engine/jintiexia.py --serve 8765         # 手机 HTTP 入口
python3 tests/test_unit.py                       # 单元测试（22 项）
python3 tests/platform_test.py                   # 逐平台实测
```

## 手机端

详见 [docs/手机同步.md](docs/手机同步.md)。两条通路：

1. **同 Wi-Fi POST**：iOS 快捷指令 → `http://<Mac IP>:8765/ingest`
2. **iCloud 投递箱**：手机存文本到 iCloud → Mac 守护进程自动搬运

> iOS 不允许第三方 App 常驻监听剪贴板 + 全局悬浮窗，所以手机上做不到「复制即亮灯」。

## NAS 部署

详见 [docs/NAS方案.md](docs/NAS方案.md)。附 `Dockerfile` 与 `docker-compose.yml`，
可在极空间 / 飞牛等 NAS 上跑引擎（`--serve`），Mac 只做遥控器。

## 已知限制

1. **没有字幕就没有捷径**——纯口播视频只能 CPU 转写（17 分钟约 100 秒）
2. **反爬平台依赖登录态**——抖音/快手/小红书/公众号退出登录就会失败
3. **公众号需要手机 UA**，PC UA 会被拦成「参数错误」
4. **iOS 无法做悬浮窗**（系统限制）
5. **Docker 镜像未在真机验证**（作者本机无 Docker）

## 免责声明

本项目仅供**个人学习与资料整理**使用。抓取内容归原作者所有，请遵守各平台服务条款与版权法规。
请勿用于批量搬运、商业转载或其他侵权用途。使用者须自行承担合规责任。

## License

[MIT](LICENSE)
