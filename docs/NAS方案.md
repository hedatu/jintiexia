# NAS 方案：让极空间 / 飞牛变成 剪贴侠 的采集与存储后端

> 现状：剪贴侠 完全跑在 Mac 上（监听剪贴板 + 抓内容 + 写 Obsidian）。
> 目标：把「重活」挪到常开的 NAS 上，Mac 只负责弹徽标；家里任何设备（手机/平板/电视）都能提交采集任务。

---

## 1. 先回答一个关键问题：谁在跑什么

| 环节 | 放哪 | 原因 |
|---|---|---|
| 剪贴板监听 + 悬浮徽标 | **必须 Mac** | 只有 macOS 能拿到剪贴板、画全局浮层 |
| 链接解析 / 下载 / 转写 / OCR | **NAS 最适合** | 7×24 常开，转写 17 分钟视频要 5 分钟，放 NAS 不占 Mac |
| AI 总结（DeepSeek） | 都可以，**放 NAS** | 只是 HTTP 调用，放 NAS 后 Mac 睡眠也能跑 |
| 笔记落库 | **NAS 存原始 + iCloud/Obsidian 同步 Markdown** | Obsidian 库本体建议仍在 Mac/iCloud；NAS 做冷备 |

一句话：**NAS 当"引擎"，Mac 当"遥控器"。**

---

## 2. 极空间（ZSpace）怎么用

极空间是闭源系统，**没有公网 Docker 权限，但支持「Docker 容器」**（新 ZOS 版本在「应用中心 → Docker」里可以拉起镜像）。三条路，按可行性排序：

### 路线 A：极空间装 Docker 版 剪贴侠 引擎（推荐）

极空间 Docker 支持自定义镜像 + 端口映射 + 卷挂载，把这套镜像拉起来即可：

```bash
# 在极空间 Docker 里创建容器（或用 SSH 里的 docker compose）
docker run -d --name jintiexia \
  -p 8765:8765 \
  -v /极空间存储/Obsidian/剪贴侠-Inbox:/vault/00-Inbox \
  -v /极空间存储/jintiexia-cache:/root/.cache \
  -e DEEPSEEK_API_KEY=<你的key> \
  -e VAULT_DIR=/vault \
  ghcr.io/<你的账号>/jintiexia:latest
```

要点：
- **不需要 GPU**：转写走 CPU faster-whisper small 就够（NAS 的 N5105/N100 跑 10 分钟音频约 2-3 分钟）
- 极空间的「文件服务」把 `/极空间存储` 挂出来，Mac 用 SMB 挂载，Obsidian 直接开这个目录 → **笔记瞬间同步**
- 极空间自带内网穿透（"极空间远程访问"），手机在外面也能 POST 到引擎

### 路线 B：极空间只当存储（最省事，今天就能用）

极空间开 SMB → Mac 挂载 → 把 `00-Inbox` 直接指到极空间目录：

```json
// engine/config.json
"vault_dir": "/Volumes/极空间/Obsidian"
```

这样 Obsidian 打开的是 NAS 上的库，手机、Mac、iPad 三端看到的都是同一份。**不用装 Docker，不用改任何代码。**

### 路线 C：极空间跑「下载器 + 定时任务」

极空间应用中心有 qBittorrent/Aria2。让它负责"把长视频先下到 NAS"，剪贴侠 只负责解析和总结——适合你想批量囤视频再慢慢消化的场景。

---

## 3. 飞牛 NAS（fnOS）怎么用

飞牛是**开源友好的 Debian 底子**，Docker 完整支持，甚至能直接跑 Python。比极空间更适合跑引擎。

### 3.1 最快路径：Docker Compose

```yaml
# fnOS 上：/vol1/docker/jintiexia/docker-compose.yml
services:
  jintiexia:
    image: python:3.11-slim
    container_name: jintiexia
    restart: unless-stopped
    working_dir: /app
    command: >
      sh -c "apt-get update && apt-get install -y --no-install-recommends ffmpeg curl
      && pip install --no-cache-dir faster-whisper trafilatura html2text
      && python /app/engine/jintiexia.py --serve 8765"
    ports: ["8765:8765"]
    volumes:
      - /vol1/1000/Obsidian:/vault
      - ./app:/app
      - jintiexia-cache:/root/.cache
    environment:
      - DEEPSEEK_API_KEY=${DEEPSEEK_API_KEY}
      - VAULT_DIR=/vault
volumes:
  jintiexia-cache:
```

把本仓库的 `engine/`、`bin/ocr`（Linux 版需重新编译或用 tesseract）挂进去即可。

### 3.2 手机上怎么提交

飞牛自带 **Tailscale/ZeroTier 插件**（应用中心可装），装完手机在任何网络下都能访问：

```
POST http://<飞牛-tailscale-ip>:8765/ingest
Body: {"text":"https://x.com/..."}
```

iOS 快捷指令里配一条「共享表单 → 获取 URL → POST 到该地址」，复制链接后下拉通知栏点一下就进库。

### 3.3 飞牛还能顺手做的事

- **相册备份 → 图片笔记**：飞牛相册的 AI 识别可以接 OCR，把截图丢进指定相册即自动转成笔记
- **定时批量**：飞牛支持 Cron 任务，`0 3 * * * python3 /app/engine/jintiexia.py <收藏夹清单>` 每晚批量处理
- **Obsidian 库直接放飞牛**：飞牛支持 SMB/WebDAV，Mac 挂载后 Obsidian 直接开

---

## 4. 两个 NAS + Mac 的推荐拓扑

```
手机（快捷指令 / 分享菜单）
        │  POST /ingest（Tailscale 内网）
        ▼
┌─────────────────────────────────────┐
│ 飞牛 NAS（引擎）                     │
│  · Docker: jintiexia --serve 8765   │
│  · faster-whisper 转写              │
│  · DeepSeek 总结                    │
│  · 写 Markdown → /vol1/Obsidian     │
└──────────────┬──────────────────────┘
               │ SMB / WebDAV
               ▼
┌─────────────────────────────────────┐
│ 极空间 NAS（冷备 / 图床 / 视频仓）    │
│  · 存原始视频、截图                  │
│  · 每晚 rsync 一份 Markdown          │
└─────────────────────────────────────┘
               │
               ▼
        Mac（遥控器）
        · 剪贴板监听 + 悬浮徽标
        · Obsidian 打开 /vol1/Obsidian
```

**为什么两个都要**：飞牛跑引擎（能装 Docker、能跑 Python），极空间做存储（盘位多、内网穿透稳）。单台也能跑，但分工更稳。

---

## 4.5 部署完先跑自检

镜像/容器起来后，第一件事：

```bash
docker exec jintiexia python /app/engine/health.py
```

它会检查：ffmpeg / yt-dlp / curl、trafilatura / html2text / faster-whisper、
Obsidian 库路径可写、DeepSeek key 是否真的能调通、OCR 二进制、网络可达性。
全绿再往下走，比事后翻日志快得多。

本机已经跑过一遍（这是同一份代码）：

```
✅ ffmpeg  ✅ yt-dlp  ✅ curl  ✅ python3
✅ trafilatura  ✅ html2text  ✅ faster-whisper
✅ Obsidian 库路径  ✅ Inbox 可写
✅ DeepSeek key 有效  调用成功
✅ OCR 二进制
✅ 全部通过，可以跑
```

---

## 5. 落地清单（按顺序做，每步都能独立验证）

| 步骤 | 做什么 | 验证方式 |
|---|---|---|
| 1 | 极空间开 SMB，Mac 挂载 | Finder 里能看到目录 |
| 2 | `config.json` 的 `vault_dir` 指到 NAS 目录 | 采一条链接，NAS 上出现 .md |
| 3 | 飞牛装 Docker，拉起 `jintiexia --serve` | `curl http://<ip>:8765/health` 返回 ok |
| 4 | 飞牛装 Tailscale | 手机 4G 下能 curl 通 |
| 5 | iOS 快捷指令接 POST | 复制链接 → 下拉 → 笔记出现在库 |
| 6 | 飞牛 Cron 每晚 rsync 到极空间 | 两边文件一致 |

---

## 6. 我没有替你做的事（需要你确认）

1. **极空间的具体型号与 ZOS 版本**：Docker 入口位置、是否允许自定义镜像，各型号差异很大（Z4S / Z2Pro / 新 Z4Pro 都不一样）。给我型号我可以写对应的截图级步骤。
2. **飞牛的存储路径**：`/vol1/1000/...` 是常见默认，但你的实际卷名要确认。
3. **是否要我把引擎打成 Docker 镜像**：现在仓库里还没有 Dockerfile。要的话我补一个（含 ffmpeg + faster-whisper + 模型预下载，镜像约 1.2GB）。

## 7. 哪些已经验证、哪些没有

| 项 | 状态 |
|---|---|
| 引擎本身能在 Linux/Docker 里跑 | ⏳ 未验证（这台 Mac 没有 Docker/Podman） |
| 引擎依赖清单（Dockerfile 里 pip 的那些） | ✅ 已在本机 macOS 上逐项跑通 |
| `health.py` 自检脚本 | ✅ 已在本机跑通，全绿 |
| Obsidian 库指向外部挂载目录 | ✅ 已验证（把 `vault_dir` 换成任意路径都能工作） |
| HTTP 入口 + 异步任务 | ✅ 已实测（POST → 20s 后笔记落库） |
| 极空间型号/挂载路径 | ⏳ 需要你提供 |

> 说明：以上命令我没有在真实极空间/飞牛上跑过（这台 Mac 上没有 Docker，也没有连到你的 NAS）。路线 B（极空间只做存储）可以立刻在你的环境里验证——只要告诉我极空间的挂载路径。
