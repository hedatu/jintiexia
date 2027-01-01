// 剪贴侠 —— 剪贴板监听 + 常驻悬浮徽标（macOS 12+，Intel 原生）
//
// 交互规则（按用户要求）：
//   · 平时：徽标窗口**完全隐藏**（不是半透明，是根本不显示），后台一直在监听
//   · 检测到「适配的链接」(视频/文章/图片/长文)：徽标亮起 + 连续闪烁几次，提示可以点了
//   · 点完/灯灭后：重新隐藏
//   · 徽标可任意拖动，松手记住位置（badge_position.json）
//
// 编译：./build.sh

import AppKit
import SwiftUI
import Foundation
import Carbon.HIToolbox

// MARK: - 路径

enum Cfg {
    static var projectRoot: URL {
        if let env = ProcessInfo.processInfo.environment["JINTIEXIA_ROOT"], !env.isEmpty {
            return URL(fileURLWithPath: env)
        }
        let exe = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        let dir = exe.deletingLastPathComponent()          // 剪贴侠.app/Contents/MacOS
        let bundle = dir.deletingLastPathComponent().deletingLastPathComponent()  // .app
        if let s = try? String(contentsOf: bundle.appendingPathComponent("Contents/Resources/project_root.txt"), encoding: .utf8) {
            let p = s.trimmingCharacters(in: .whitespacesAndNewlines)
            if !p.isEmpty { return URL(fileURLWithPath: p) }
        }
        if FileManager.default.fileExists(atPath: dir.appendingPathComponent("engine/jintiexia.py").path) { return dir }
        return URL(fileURLWithPath: "/Users/macos/Desktop/剪贴侠")
    }
    static var engine: URL { projectRoot.appendingPathComponent("engine/jintiexia.py") }
    static var logFile: URL { projectRoot.appendingPathComponent("app.log") }
    static var modeFile: URL { projectRoot.appendingPathComponent("mode.json") }
    static var autoLastFile: URL { projectRoot.appendingPathComponent("auto_last.txt") }
}

/// 写日志。
///
/// 格式：`2026-12-07 16:25:12.345 [UI] [main.AppDelegate] 消息`
/// 带日期+毫秒+级别+调用位置，出问题时能直接定位到代码。
/// 日志超过 5MB 自动轮转（保留 3 份），见 rotateLogIfNeeded。
func logLine(_ msg: String, level: String = "UI", site: String = "") {
    let f = DateFormatter()
    f.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
    let where_ = site.isEmpty ? "" : " [\(site)]"
    let line = "\(f.string(from: Date())) [\(level)]\(where_) \(msg)\n"
    NSLog("%@", line)
    rotateLogIfNeeded()
    if let h = try? FileHandle(forWritingTo: Cfg.logFile) {
        h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); try? h.close()
    } else {
        try? line.data(using: .utf8)?.write(to: Cfg.logFile)
    }
}

/// 日志轮转：超过 5MB 就 app.log → app.log.1 → .2 → .3，只留 3 份
func rotateLogIfNeeded() {
    let maxBytes = 5 * 1024 * 1024
    let fm = FileManager.default
    guard let attrs = try? fm.attributesOfItem(atPath: Cfg.logFile.path),
          let size = attrs[.size] as? Int, size > maxBytes else { return }
    for i in stride(from: 3, through: 1, by: -1) {
        let old = Cfg.logFile.appendingPathExtension("\(i)")
        let new = Cfg.logFile.appendingPathExtension("\(i + 1)")
        try? fm.removeItem(at: new)
        if fm.fileExists(atPath: old.path) { try? fm.moveItem(at: old, to: new) }
    }
    try? fm.moveItem(at: Cfg.logFile, to: Cfg.logFile.appendingPathExtension("1"))
}

extension Cfg {
    /// 读取工作模式（默认 manual）
    static func loadMode() -> Model.Mode {
        guard let d = try? Data(contentsOf: modeFile),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let s = j["mode"] as? String,
              let m = Model.Mode(rawValue: s) else { return .manual }
        return m
    }

    static func saveMode(_ m: Model.Mode) {
        let data = try? JSONSerialization.data(withJSONObject: ["mode": m.rawValue], options: [.prettyPrinted])
        try? data?.write(to: modeFile)
    }
}

// MARK: - 平台识别（与 engine/platforms.py 对齐）

enum Platform: String {
    case x, bilibili, youtube, douyin, xiaohongshu, kuaishou, wechat, weibo,
         podcast, vimeo, ted, dedao, dedaoLive, zhihu, github, article, video,
         image, text, none

    var lit: Bool { self != .text && self != .none }

    var label: String {
        switch self {
        case .x: return "X 帖子"
        case .bilibili: return "B 站视频"
        case .youtube: return "YouTube"
        case .douyin: return "抖音"
        case .xiaohongshu: return "小红书"
        case .kuaishou: return "快手"
        case .wechat: return "公众号"
        case .weibo: return "微博"
        case .podcast: return "播客"
        case .vimeo: return "Vimeo"
        case .ted: return "TED"
        case .dedao, .dedaoLive: return "得到"
        case .zhihu: return "知乎"
        case .github: return "GitHub"
        case .article: return "文章"
        case .video: return "视频文件"
        case .image: return "图片"
        case .text: return "长文本"
        case .none: return "普通文本"
        }
    }

    var icon: String {
        switch self {
        case .x: return "bird.fill"
        case .bilibili: return "play.tv.fill"
        case .youtube: return "play.rectangle.fill"
        case .douyin, .kuaishou: return "music.note.tv"
        case .xiaohongshu: return "heart.text.square.fill"
        case .wechat: return "message.fill"
        case .weibo: return "at"
        case .podcast: return "waveform"
        case .dedao, .dedaoLive: return "graduationcap.fill"
        case .zhihu, .github, .article: return "doc.text.fill"
        case .video: return "film.fill"
        case .image: return "photo.fill"
        default: return "doc.on.clipboard"
        }
    }
}

struct Detected {
    var url: String?
    var platform: Platform
}

enum Detector {
    static func re(_ p: String) -> NSRegularExpression { try! NSRegularExpression(pattern: p, options: [.caseInsensitive]) }
    static let urlRE = re(#"https?://[\x21-\x7e]+"#)

    // 顺序即优先级，必须与 engine/platforms.py 一致
    static let rules: [(Platform, NSRegularExpression)] = [
        (.bilibili, re(#"bilibili\.com|b23\.tv|bili2233\.cn"#)),
        (.youtube, re(#"youtube\.com|youtu\.be|youtube-nocookie\.com"#)),
        (.vimeo, re(#"vimeo\.com"#)),
        (.ted, re(#"ted\.com/talks"#)),
        (.podcast, re(#"podcasts\.apple\.com|xiaoyuzhoufm\.com|overcast\.fm|castbox\.fm|spotify\.com"#)),
        (.douyin, re(#"douyin\.com|iesdouyin\.com|v\.douyin\.com"#)),
        (.xiaohongshu, re(#"xiaohongshu\.com|xhslink\.com|xhslink\.cn|xhs\.link|xhslink\."#)),
        (.kuaishou, re(#"kuaishou\.com|chenzhongtech\.com|v\.kuaishou\.com"#)),
        (.weibo, re(#"weibo\.com|weibo\.cn"#)),
        (.dedaoLive, re(#"(dedao\.cn|iget\.getnote\.com).*(live|直播)"#)),
        (.dedao, re(#"dedao\.cn|iget\.getnote\.com|dxy\.dedao"#)),
        (.x, re(#"(x\.com|twitter\.com)/[A-Za-z0-9_]{1,50}/status/[0-9]{6,}"#)),
        (.x, re(#"x\.com|twitter\.com"#)),
        (.wechat, re(#"mp\.weixin\.qq\.com"#)),
        (.zhihu, re(#"zhihu\.com"#)),
        (.github, re(#"github\.com"#)),
    ]
    static let imageRE = re(#"\.(png|jpg|jpeg|gif|webp|heic|bmp)(\?|$|\s)"#)
    static let videoFileRE = re(#"\.(mp4|mov|mkv|webm|m4v|avi|mp3|m4a|wav|flac)(\?|$|\s)"#)

    static func hit(_ r: NSRegularExpression, _ s: String) -> Bool {
        r.firstMatch(in: s, range: NSRange(location: 0, length: (s as NSString).length)) != nil
    }

    static func firstURL(_ s: String) -> String? {
        guard let m = urlRE.firstMatch(in: s, range: NSRange(location: 0, length: (s as NSString).length)) else { return nil }
        var u = (s as NSString).substring(with: m.range)
        // 抖音分享文案是 `...链接/ :4pm w@S.yG kCU:/ 04/29`，链接后面直接粘着杂字符
        if let sp = u.firstIndex(where: { $0 == " " || $0 == "\n" || $0 == "\t" }) {
            u = String(u[..<sp])
        }
        while let last = u.last, ".,;:)]}\"'，。；：）】」".contains(last) { u.removeLast() }
        return u.isEmpty ? nil : u
    }

    /// 无人值守自动跑的白名单：只有这些自媒体平台才无确认自动抓
    static func isSelfMedia(_ p: Platform) -> Bool {
        switch p {
        case .x, .bilibili, .youtube, .douyin, .xiaohongshu, .kuaishou,
             .wechat, .weibo, .podcast, .vimeo, .ted, .dedao, .dedaoLive, .zhihu:
            return true
        default:
            return false
        }
    }

    /// 本机 / 局域网地址：不该亮灯，也不该被当成"要收藏的内容"
    static func isPrivateURL(_ url: String) -> Bool {
        let low = url.lowercased()
        if low.hasPrefix("javascript:") || low.hasPrefix("data:")
            || low.hasPrefix("about:") || low.hasPrefix("chrome:") || low.hasPrefix("mailto:") {
            return true
        }
        // 本地文件（图片/视频）是支持的功能
        if low.hasPrefix("file://") { return false }
        guard low.hasPrefix("http://") || low.hasPrefix("https://") else { return false }
        guard let host = URL(string: url)?.host?.lowercased(), !host.isEmpty else { return true }
        if host == "localhost" || host == "::1" || host.hasPrefix("127.") || host == "0.0.0.0" {
            return true
        }
        if host.hasSuffix(".local") || host.hasSuffix(".lan") || host.hasSuffix(".home") {
            return true
        }
        let parts = host.split(separator: ".").compactMap { Int($0) }
        if parts.count == 4 {
            let a = parts[0], b = parts[1]
            if a == 10 || a == 127 || a == 0 { return true }
            if a == 192 && b == 168 { return true }
            if a == 172 && (16...31).contains(b) { return true }
            if a == 169 && b == 254 { return true }
        }
        return false
    }

    /// B站 URL 是否指向「一条内容」而不是首页/空间/搜索。
    static func isBilibiliContent(_ url: String) -> Bool {
        let low = url.lowercased()
        if low.contains("b23.tv") || low.contains("bili2233.cn") { return true }
        if hit(re(#"(BV[0-9A-Za-z]{10,}|av[0-9]+|/video/)"#), url) { return true }
        if low.contains("/opus/") || low.contains("/read/") || low.contains("/live/")
            || low.contains("t.bilibili.com") { return true }
        return false
    }

    static func classify(_ url: String) -> Platform {
        if isPrivateURL(url) { return .none }      // 局域网/本机：一律不认
        if hit(imageRE, url) { return .image }
        if hit(videoFileRE, url) { return .video }
        for (p, r) in rules where hit(r, url) {
            // B站只认真正的视频/专栏等 URL，首页/空间/搜索不算（否则无人值守必失败）
            if p == .bilibili && !isBilibiliContent(url) { return .article }
            return p
        }
        return .article
    }

    static func detect(text raw: String, hasImage: Bool, fileURL: String?) -> Detected {
        if let f = fileURL {
            let lower = f.lowercased()
            if [".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".bmp"].contains(where: { lower.hasSuffix($0) }) {
                return Detected(url: f, platform: .image)
            }
            return Detected(url: f, platform: .video)
        }
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if hasImage && t.isEmpty { return Detected(url: nil, platform: .image) }
        if let u = firstURL(t) { return Detected(url: u, platform: classify(u)) }
        if hasImage { return Detected(url: nil, platform: .image) }
        if t.count >= 200 { return Detected(url: nil, platform: .text) }
        return Detected(url: nil, platform: .none)
    }
}

// MARK: - 状态

enum Phase { case idle, running, done, failed }

final class Model: ObservableObject {
    static let shared = Model()
    @Published var detected = Detected(url: nil, platform: .none)
    @Published var phase: Phase = .idle
    @Published var lit = false          // 是否有"适配内容"待处理（供 ⌥⌘V / 菜单用）
    @Published var flashing = false     // 刚检测到，明亮闪烁提示
    @Published var badgeUntil: Date?    // 徽标可见截止时间；nil = 平时完全隐藏
    private var lastFingerprint: String = ""
    private var progressTimer: Timer?
    @Published var dragging = false
    @Published var progress: Double = 0
    @Published var phaseText: String = ""
    @Published var queuePending: Int = 0
    @Published var canRetry = false
    @Published var previewing = false
    /// 结算动画的阶段：false=扩散中, true=落定
    @Published var settlePhase = false

    /// 工作模式
    /// .manual    = 现在的行为：点徽标 → 预览 → 确认
    /// .unattended = 无人值守：检测到适配链接立刻入队，不需要任何点击/确认
    enum Mode: String { case manual, unattended }

    @Published var mode: Mode = Cfg.loadMode() {
        didSet { Cfg.saveMode(mode); logLine("工作模式: \(mode.rawValue)") }
    }
    private var pendingDetection: Detected?
    private var watchedURL: String?
    private var enqueuedAt: TimeInterval = 0
    @Published var showPanel = false
    @Published var panelTitle = ""
    @Published var panelBody = ""
    @Published var lastNotePath = ""
    var task: Process?

    func reevaluate() {
        let pb = NSPasteboard.general
        let text = pb.string(forType: .string) ?? ""
        // 只问「有没有图片类型」，不要用 pb.data(forType:) 真的把图片字节读出来。
        // 复制图片时剪贴板里可能是「延迟提供」的数据（网页/云盘/聊天软件），
        // 一读就会逼来源 App 去取图（看起来像剪贴侠在下载/识别）；而且截图
        // 的 TIFF 动辄 8MB，每次复制都白读一遍。真正要处理时再读（enqueue 里）。
        let hasImage = pb.availableType(from: [.png, .tiff]) != nil
        let fileURL = pb.string(forType: .fileURL)
        let d = Detector.detect(text: text, hasImage: hasImage, fileURL: fileURL)

        detected = d
        // 纯图片（无文字）不弹：截图太频繁，改用 ⌥⌘V
        let isBareImage = (d.platform == .image && text.isEmpty)
        // 图片不参与无人值守：亮灯只对链接/文本有意义，避免日志里出现「亮灯=true」
        // 让人误以为复制图片会触发 OCR/下载。
        let effectiveLit = d.platform.lit && !(mode == .unattended && d.platform == .image)
        lit = effectiveLit

        // 无人值守模式：检测到适配链接立刻自动处理，不需要任何点击
        if mode == .unattended && lit && !isBareImage && !autoRunning {
            autoRun(lastClip: text)
            return
        }

        // 关键：剪贴板真的变了（changeCount 变了）就要闪，哪怕内容跟上次相同
        // —— 用户重新复制同一条链接，是希望再被提示一次的
        if lit && !showPanel && !isBareImage {
            let fp = (d.url ?? "") + "|" + d.platform.rawValue
            lastFingerprint = fp
            flash()
        }
        if !lit { flashing = false; if !showPanel { badgeUntil = nil } }
    }

    /// 明亮闪烁一次，徽标在 5 秒内可见；之后自动消失（平时完全看不见）
    private var autoRunning = false
    private var autoModeActive = false
    /// 连续失败计数：防止同一条链接反复失败时无限重试
    private var failStreak = 0
    /// 持久化到 auto_last.json：重启后不会把同一条链接再跑一遍
    private var lastAutoClip: String {
        get { (try? String(contentsOf: Cfg.autoLastFile, encoding: .utf8)) ?? "" }
        set { try? newValue.write(to: Cfg.autoLastFile, atomically: true, encoding: .utf8) }
    }

    /// 清空「已处理」记录，让同一条链接可以重新处理
    func clearAutoLast() {
        lastAutoClip = ""
        failStreak = 0
    }

    /// 无人值守：直接把当前剪贴板入队，不弹预览、不等确认
    func autoRun(lastClip: String) {
        guard !autoRunning else { return }
        guard lastClip != lastAutoClip else { return }   // 同一条不重复跑
        autoRunning = true
        autoModeActive = true
        let d = detected
        // 只自动跑自媒体平台；普通网页/未知链接不自动抓（避免误触发）
        guard Detector.isSelfMedia(d.platform) else {
            autoRunning = false
            autoModeActive = false
            logLine("无人值守跳过 | 平台=\(d.platform.rawValue) 不属于自媒体平台 | 目标=\(d.url ?? "(无)")",
                    level: "AUTO", site: "autoRun")
            phase = .idle
            return
        }
        lastAutoClip = lastClip
        logLine("无人值守触发 | 平台=\(d.platform.rawValue) | 目标=\(d.url ?? "(图片)") | 无确认直接入队",
                level: "AUTO", site: "autoRun")
        // 进入 running：月全食进度会一直显示到处理完成
        phase = .running
        progress = 0.02
        phaseText = "开始处理"
        enqueue(d, silent: true)
    }

    /// 播放本地音效（assets/settle.wav 或 fail.wav）
    func playSound(_ name: String) {
        let f = Cfg.projectRoot.appendingPathComponent("assets/\(name).wav")
        guard FileManager.default.fileExists(atPath: f.path) else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/afplay")
        p.arguments = [f.path]
        try? p.run()
        logLine("音效: \(name).wav")
    }

    /// 无人值守的完成结算：音效 + 动画 + 徽标停留 4 秒 + 通知
    func settleNotify(path: String) {
        playSound("settle")
        runSettleAnimation()
        badgeUntil = Date().addingTimeInterval(4.0)
        let name = (path as NSString).lastPathComponent
        notify(title: "剪贴侠 · 已保存", body: name)
        logLine("无人值守结算 | 音效=settle.wav | 动画=扩散光环 | 通知=已弹出 | 文件=" + name,
                level: "AUTO", site: "settleNotify")
        // 4 秒后回到待命
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.2) {
            if self.phase == .done { self.phase = .idle }
            self.settlePhase = false
        }
    }

    /// 结算动画：光环扩散 → 落定 → 对勾定格
    func runSettleAnimation() {
        settlePhase = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.55) {
            withAnimation(.spring(response: 0.45, dampingFraction: 0.62)) {
                self.settlePhase = true
            }
        }
        logLine("结算动画播放")
    }

    /// 桌面通知（无人值守模式用）
    func notify(title: String, body: String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", "display notification \"\(body.replacingOccurrences(of: "\"", with: "'"))\" with title \"\(title)\""]
        try? p.run()
    }

    func flash() {
        flashing = true
        badgeUntil = Date().addingTimeInterval(10.0)
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.6) { [weak self] in
            self?.flashing = false
        }
        // 到期强制隐藏
        DispatchQueue.main.asyncAfter(deadline: .now() + 5.0) { [weak self] in
            guard let self else { return }
            if self.phase == .idle && !self.showPanel {
                self.badgeUntil = nil
            }
        }
    }

    /// 手动唤起徽标（⌥⌘V / 菜单栏"显示徽标"）
    func forceShowBadge(_ seconds: Double = 8) {
        badgeUntil = Date().addingTimeInterval(seconds)
    }

    /// 点击徽标 → 先给预览，用户确认后再处理（避免误触就花 AI 额度）
    func trigger() {
        guard !showPanel, detected.platform.lit else { return }
        if mode == .unattended { return }   // 无人值守模式下徽标不该可点（直接自动跑）
        let d = detected
        pendingDetection = d
        panelTitle = d.url?.description ?? d.platform.label
        phase = .idle
        progress = 0
        phaseText = ""
        panelBody = """
        准备处理：
        平台：\(d.platform.label)
        链接：\(d.url ?? "剪贴板图片")

        \(costHint(d))
        """
        showPanel = true
        badgeUntil = nil
        canRetry = false
        previewing = true
    }

    /// 预估说明（不承诺精确耗时，只给相对量级）
    private func costHint(_ d: Detected) -> String {
        switch d.platform {
        case .x, .youtube, .bilibili:
            return "优先抓平台字幕，有字幕就不下载视频（约 10-40 秒）"
        case .xiaohongshu, .douyin, .kuaishou, .dedaoLive:
            return "需要浏览器渲染（约 15-60 秒）"
        case .wechat, .article, .zhihu, .github:
            return "抓正文（约 5-20 秒）"
        case .image:
            return "本地 OCR + 视觉识别（约 5 秒）"
        default:
            return "视内容而定"
        }
    }

    /// 存到稍后读
    func saveForLater() {
        guard let d = pendingDetection, let url = d.url else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", Cfg.projectRoot.appendingPathComponent("engine/jintiexia.py").path,
                       "--later", url]
        try? p.run()
        previewing = false
        pendingDetection = nil
        phase = .done
        panelBody = "已加入「稍后读」：\n\(url)"
        logLine("稍后读: \(url)")
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) {
            self.showPanel = false
            self.phase = .idle
        }
    }

    /// 用户确认预览
    func confirmProcess() {
        guard let d = pendingDetection else { return }
        previewing = false
        pendingDetection = nil
        panelBody = "已提交到处理队列…"
        phaseText = "已加入队列"
        phase = .running
        enqueue(d)
    }

    /// 走队列而不是直接起进程：串行执行，避免连点堆任务
    private func enqueue(_ d: Detected, silent: Bool = false) {
        let pb = NSPasteboard.general
        var payload = ""
        if let u = d.url {
            payload = u
        } else if d.platform == .image, let png = pb.data(forType: .png) ?? pb.data(forType: .tiff) {
            let tmp = URL(fileURLWithPath: NSTemporaryDirectory())
                .appendingPathComponent("jiantiеxia-\(UUID().uuidString).png")
            try? png.write(to: tmp)
            payload = tmp.path
        } else {
            payload = pb.string(forType: .string) ?? ""
        }
        guard !payload.isEmpty else {
            if !silent { finish(false, "剪贴板为空") }
            autoRunning = false
            return
        }
        watchedURL = payload          // 记住正在盯的这条，供 pollProgress 比对
        enqueuedAt = Date().timeIntervalSince1970
        if silent { showPanel = false }

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", Cfg.projectRoot.appendingPathComponent("engine/queue_runner.py").path,
                       "--add", payload]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/Users/macos/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["JINTIEXIA_ROOT"] = Cfg.projectRoot.path
        p.environment = env
        let out = Pipe()
        p.standardOutput = out
        p.terminationHandler = { _ in
            let data = (try? out.fileHandleForReading.readToEnd()) ?? Data()
            let txt = (String(data: data, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            DispatchQueue.main.async {
                logLine("入队结果: \(txt.prefix(200)) | 目标=\(payload.prefix(80))",
                        level: "QUEUE", site: "enqueue")
                if txt.contains("already_queued") || txt.contains("already_running") {
                    self.phaseText = "已在队列中"
                }
                self.startProgressWatch()
                self.startQueueDaemonIfNeeded()
                if silent {
                    // 无人值守：完成后不再走 finish（不弹面板），只更新状态
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                        self.autoRunning = false
                    }
                }
            }
        }
        try? p.run()
    }

    /// 每秒读 queue_status.json 更新进度
    private func startProgressWatch() {
        progressTimer?.invalidate()
        // 注意：不要在这里清 watchedURL，它是 enqueue 时设的"要盯哪条"
        progressTimer = Timer.scheduledTimer(withTimeInterval: 0.6, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.pollProgress()
        }
    }

    /// 双保险：既读 queue_status.json，也查 queue.json 的 done/failed 列表。
    /// 后者是持久的，不会像 status 文件那样被下一轮的 idle 覆盖。
    private func pollProgress() {
        let statusURL = Cfg.projectRoot.appendingPathComponent("queue_status.json")
        let queueURL = Cfg.projectRoot.appendingPathComponent("queue.json")

        // ---- 1) 先查 queue.json 的完成/失败（最可靠） ----
        if let target = watchedURL,
           let d = try? Data(contentsOf: queueURL),
           let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
            let done = j["done"] as? [[String: Any]] ?? []
            let failed = j["failed"] as? [[String: Any]] ?? []
            // 只认「本次入队之后」的记录：用 enqueuedAt 时间戳过滤，避免匹配到历史同 URL
            let since = enqueuedAt
            for it in done.reversed().prefix(10) where (it["url"] as? String) == target {
                if ((it["at"] as? Double) ?? 0) >= since {
                    progressTimer?.invalidate()
                    progress = 1.0
                    phaseText = "完成"
                    let path = (it["path"] as? String) ?? ""
                    if self.autoModeActive {
                        // 无人值守：不弹面板，但**音效 + 动画 + 徽标停留**照给，否则用户不知道完成了
                        self.autoModeActive = false
                        self.autoRunning = false
                        DispatchQueue.main.async {
                            self.phase = .done
                            self.settleNotify(path: path)
                        }
                    } else {
                        DispatchQueue.main.async { self.finish(true, path) }
                    }
                    return
                }
            }
            for it in failed.reversed().prefix(3) {
                if ((it["at"] as? Double) ?? 0) >= since {
                    progressTimer?.invalidate()
                    canRetry = true
                    let err = (it["error"] as? String) ?? "处理失败"
                    if self.autoModeActive {
                        self.autoModeActive = false
                        self.autoRunning = false
                        DispatchQueue.main.async {
                            self.phase = .failed
                            self.playSound("fail")
                            self.badgeUntil = Date().addingTimeInterval(5.0)
                            // 关键：5 秒后把阶段复位成 idle。否则 phase 永远停在 .failed，
                            // sync() 的 visible 判定里 phase == .failed 一直为真 → 徽标常亮不消失。
                            DispatchQueue.main.asyncAfter(deadline: .now() + 6.0) {
                                if self.phase == .failed {
                                    self.phase = .idle
                                    self.progress = 0
                                    self.phaseText = ""
                                }
                            }
                        }
                        self.notify(title: "剪贴侠 · 失败", body: err)
                        logLine("无人值守失败: " + err)
                        // 失败不该记为「已处理」——否则重启后同一条链接永远被跳过。
                        // 清空后用户可以再复制一次重试；同一进程内靠 failStreak 防死循环。
                        self.clearAutoLast()
                        logLine("已清除 auto_last（允许重试）", level: "AUTO", site: "fail")
                    } else {
                        DispatchQueue.main.async { self.finish(false, err) }
                    }
                    return
                }
            }
        }

        // ---- 2) 再看 status 文件更新 UI 进度 ----
        guard let d = try? Data(contentsOf: statusURL),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return }
        let phase = (j["phase"] as? String) ?? ""
        let pct = (j["percent"] as? Double) ?? 0
        let detail = (j["detail"] as? String) ?? ""
        DispatchQueue.main.async {
            // 只更新进度，完成态交给 queue.json 判定（避免误判 idle 为完成）
            if pct > 0 { self.progress = pct / 100.0 }
            if !detail.isEmpty { self.phaseText = detail }
            if phase == "running" {
                self.panelBody = "正在处理…\n\n\(self.phaseText)\n\n进度: \(Int(pct))%"
            }
        }
    }

    /// 确保队列守护在跑
    private func startQueueDaemonIfNeeded() {
        let running = ProcessInfo.processInfo.environment["_"] ?? ""
        _ = running
        let check = Process()
        check.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep")
        check.arguments = ["-f", "queue_runner.py --serve"]
        check.standardOutput = Pipe()
        _ = check.standardOutput as! Pipe
        try? check.run()
        check.waitUntilExit()
        if check.terminationStatus != 0 {
            let d = Process()
            d.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            d.arguments = ["python3", Cfg.projectRoot.appendingPathComponent("engine/queue_runner.py").path, "--serve"]
            var env = ProcessInfo.processInfo.environment
            env["PATH"] = "/Users/macos/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
            d.environment = env
            try? d.run()
            logLine("已启动队列守护")
        }
    }

    /// 重试最近一条失败任务
    func retryLast() {
        canRetry = false
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", Cfg.projectRoot.appendingPathComponent("engine/queue_runner.py").path, "--retry"]
        try? p.run()
        phase = .running
        progress = 0
        phaseText = "重试中"
        panelBody = "正在重试…"
        startProgressWatch()
    }

    func finish(_ ok: Bool, _ msg: String) {
        phase = ok ? .done : .failed
        panelBody = ok ? "已写入 Obsidian：\n\(msg)" : "失败：\n\(msg)"
        logLine(ok ? "完成 | 路径=\(msg)" : "失败 | 原因=\(msg)", level: ok ? "OK" : "ERR", site: "finish")

        // ---- 结算反馈：音效 + 动画 + 徽标停留 ----
        if ok {
            playSound("settle")
            runSettleAnimation()
        } else {
            playSound("fail")
        }
        badgeUntil = Date().addingTimeInterval(ok ? 4.0 : 5.0)

        if ok, msg.hasSuffix(".md"), cfgAutoOpen { autoOpenNote(msg) }
        DispatchQueue.main.asyncAfter(deadline: .now() + (ok ? 3 : 9)) {
            self.showPanel = false
            self.phase = .idle
            self.reevaluate()
        }
    }

    /// 读配置：是否处理后自动在 Obsidian 打开
    private var cfgAutoOpen: Bool {
        guard let d = try? Data(contentsOf: Cfg.projectRoot.appendingPathComponent("engine/config.json")),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let v = j["auto_open_note"] as? Bool else { return false }
        return v
    }

    /// 用 obsidian:// 协议直接打开（需要 Obsidian 已安装）
    func autoOpenNote(_ path: String) {
        let notesDir = (path as NSString).lastPathComponent as NSString
        let name = notesDir.deletingPathExtension
        var vault = "Obsidian Vault"
        if let d = try? Data(contentsOf: Cfg.projectRoot.appendingPathComponent("engine/config.json")),
           let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
           let v = j["obsidian_vault_name"] as? String { vault = v }
        var comp = URLComponents()
        comp.scheme = "obsidian"
        comp.host = "open"
        comp.queryItems = [
            URLQueryItem(name: "vault", value: vault),
            URLQueryItem(name: "file", value: name),
        ]
        if let url = comp.url {
            NSWorkspace.shared.open(url)
            logLine("自动打开笔记: \(name)")
        }
    }

    func openNote() {
        guard !lastNotePath.isEmpty, FileManager.default.fileExists(atPath: lastNotePath) else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: lastNotePath))
    }

    func openVault() {
        var vault = "/Users/macos/Documents/Obsidian Vault"
        if let data = try? Data(contentsOf: Cfg.projectRoot.appendingPathComponent("engine/config.json")),
           let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let v = j["vault_dir"] as? String { vault = v }
        NSWorkspace.shared.open(URL(fileURLWithPath: vault))
    }
}

// MARK: - 悬浮徽标：平时完全不可见 → 检测到才明亮闪烁 → 可任意拖动

/// AppKit 原生拖拽层：直接移动窗口，不经过 SwiftUI 状态更新 → 丝滑无卡顿。
/// 短按（位移 < 4pt）仍然算点击。
final class DragHandle: NSView {
    var onClick: (() -> Void)?
    override var acceptsFirstResponder: Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? { self }
    private var startMouse: NSPoint = .zero
    private var startOrigin: NSPoint = .zero
    private var moved = false

    override func mouseDown(with event: NSEvent) {
        guard let w = window else { return }
        startMouse = NSEvent.mouseLocation
        startOrigin = w.frame.origin
        moved = false
        Model.shared.dragging = true          // 拖的时候别让窗口消失
    }

    override func mouseDragged(with event: NSEvent) {
        guard let w = window else { return }
        let cur = NSEvent.mouseLocation
        let dx = cur.x - startMouse.x
        let dy = cur.y - startMouse.y
        if abs(dx) > 3 || abs(dy) > 3 { moved = true }
        guard moved else { return }
        w.setFrameOrigin(NSPoint(x: startOrigin.x + dx, y: startOrigin.y + dy))
    }

    override func mouseUp(with event: NSEvent) {
        Model.shared.dragging = false
        if moved {
            if let w = window {
                BadgePos.save(w.frame.origin)
                logLine("徽标拖到 \(Int(w.frame.origin.x)),\(Int(w.frame.origin.y))")
            }
        } else {
            onClick?()
        }
    }
}

/// 拿到徽标所在窗口，供拖拽移动
struct WindowRef: NSViewRepresentable {
    let onWindow: (NSWindow?) -> Void
    func makeNSView(context: Context) -> NSView {
        let v = NSView()
        DispatchQueue.main.async { onWindow(v.window) }
        return v
    }
    func updateNSView(_ nsView: NSView, context: Context) {
        DispatchQueue.main.async { onWindow(nsView.window) }
    }
}

struct LogoButton: View {
    @ObservedObject var model = Model.shared
    @State private var hover = false
    @State private var blinkOn = false
    @State private var win: NSWindow?
    @State private var dragBase: NSPoint?
    @State private var dragStartPoint: CGPoint = .zero
    @State private var isDragging = false

    /// 平时完全不可见（0 = 真·看不见，不是半透明）
    private var idleOpacity: Double { 0.0 }
    /// 亮起
    private var litOpacity: Double { hover ? 1.0 : 0.95 }

    var body: some View {
        ZStack {
            // 外圈脉冲光晕：只在亮起时出现，闪烁时放大
            if model.lit {
                Circle()
                    .fill(Skin.glowGradient(opacity: model.flashing ? 0.85 : 0.45))
                    .frame(width: 80, height: 80)
                    .scaleEffect(model.flashing ? (blinkOn ? 1.20 : 0.95) : 1.0)
            }

            if model.phase == .running {
                // 呼吸光环：长任务（如 ASR）进度不变时，仍有"在工作"的视觉信号
                Circle()
                    .strokeBorder(Skin.brandLight.opacity(blinkOn ? 0.55 : 0.10), lineWidth: 2)
                    .frame(width: 58, height: 58)
                    .scaleEffect(blinkOn ? 1.04 : 0.96)
                    .animation(.easeInOut(duration: 1.6), value: blinkOn)
                // ---- 处理中：月全食进度（满月 → 地影侵蚀 → 血月 → 复圆）----
                EclipseMoon(progress: model.progress, diameter: 44)
                    .shadow(color: Color(hex: 0x7C3AED).opacity(0.55),
                            radius: 14, y: 1)
                    .overlay(
                        // 平台图标缩成小角标，不抢月面的戏
                        Image(systemName: iconNow)
                            .font(.system(size: 10, weight: .bold))
                            .foregroundColor(.white.opacity(0.85))
                            .padding(3)
                            .background(Circle().fill(Color(hex: 0x1A0B33).opacity(0.75)))
                            .offset(x: 19, y: 19)
                    )
                    .animation(.easeInOut(duration: 0.5), value: model.progress)
            } else {
                // ---- 待命/亮灯/完成/失败：品牌圆 ----
                Circle()
                    .fill(model.lit ? Skin.badgeGradient
                                    : LinearGradient(gradient: Gradient(colors: [.gray, .gray]),
                                                     startPoint: .topLeading, endPoint: .bottomTrailing))
                    .frame(width: 42, height: 42)
                    .overlay(Circle().strokeBorder(Color.white.opacity(0.45), lineWidth: 1.2))
                    .shadow(color: Skin.brand.opacity(model.lit ? 0.75 : 0.0),
                            radius: model.flashing ? (blinkOn ? 22 : 10) : 12)

                // 平台图标：完成/失败时隐藏，避免和中央状态图标重叠成白块
                if !(model.phase == .done || model.phase == .failed) {
                    Image(systemName: iconNow)
                        .font(.system(size: 18, weight: .semibold))
                        .foregroundColor(.white)
                        .transition(.opacity)
                }
            }

            // ---- 完成：扩散光环 + 大对勾冲击 ----
            if model.phase == .done {
                // 外扩光环（两圈错开，形成"波纹"）
                ZStack {
                    Circle()
                        .fill(Skin.burstGradient())
                        .frame(width: 80, height: 80)
                        .scaleEffect(model.settlePhase ? 1.45 : 0.55)
                        .opacity(model.settlePhase ? 0.0 : 0.95)
                    Circle()
                        .strokeBorder(Skin.brandLight.opacity(0.9), lineWidth: 2)
                        .frame(width: 46, height: 46)
                        .scaleEffect(model.settlePhase ? 2.2 : 0.8)
                        .opacity(model.settlePhase ? 0.0 : 0.85)
                }
                // 中央大对勾
                Image(systemName: "checkmark")
                    .font(.system(size: 22, weight: .bold))
                    .foregroundColor(.white)
                    .scaleEffect(model.settlePhase ? 1.0 : 0.35)
                    .opacity(model.settlePhase ? 1.0 : 0.0)
            }
            if model.phase == .failed {
                Circle().fill(Color.red).frame(width: 15, height: 15)
                    .overlay(Image(systemName: "exclamationmark")
                        .font(.system(size: 8, weight: .bold)).foregroundColor(.white))
                    .offset(x: 16, y: -16)
            }

        }
        .frame(width: 80, height: 80)

        .opacity(model.lit ? litOpacity : (model.phase == .done ? 1.0 : idleOpacity))
        .scaleEffect(model.lit ? (model.flashing ? 1.06 : 1.0)
                    : (model.phase == .done ? (model.settlePhase ? 1.22 : 1.10) : 1.0))
        .animation(.easeOut(duration: 0.16), value: model.lit)
        .animation(.easeOut(duration: 0.16), value: hover)
        .onHover { hover = $0 }
        .background(WindowRef { w in if win == nil { win = w } })
        .highPriorityGesture(
            DragGesture(minimumDistance: 0)
                .onChanged { g in
                    guard let w = win else { return }
                    if dragBase == nil {
                        dragBase = w.frame.origin
                        dragStartPoint = g.startLocation
                    }
                    // 位移超过 3pt 才算拖动（否则留给点击）
                    if hypot(g.translation.width, g.translation.height) > 3 {
                        isDragging = true
                        Model.shared.dragging = true
                        guard let base = dragBase else { return }
                        w.setFrameOrigin(NSPoint(x: base.x + g.translation.width,
                                                 y: base.y - g.translation.height))
                    }
                }
                .onEnded { _ in
                    if isDragging, let w = win {
                        BadgePos.save(w.frame.origin)
                        logLine("徽标拖到 \(Int(w.frame.origin.x)),\(Int(w.frame.origin.y))")
                    } else {
                        model.trigger()     // 没位移 = 点击
                    }
                    isDragging = false
                    dragBase = nil
                    Model.shared.dragging = false
                }
        )
        .onAppear { startBlink() }

        .help(model.lit ? "\(model.detected.platform.label) · 点击整理，可拖动" : "")
    }

    var iconNow: String {
        if case .running = model.phase { return "arrow.triangle.2.circlepath" }
        return model.detected.platform.icon
    }

    private func startBlink() {
        Timer.scheduledTimer(withTimeInterval: 0.42, repeats: true) { _ in
            DispatchQueue.main.async {
                withAnimation(.easeInOut(duration: 0.42)) { blinkOn.toggle() }
            }
        }
    }
}

/// 把 AppKit 拖拽层包进 SwiftUI
struct DragLayer: NSViewRepresentable {
    let onClick: () -> Void
    func makeNSView(context: Context) -> DragHandle {
        let v = DragHandle()
        v.onClick = onClick
        return v
    }
    func updateNSView(_ nsView: DragHandle, context: Context) {
        nsView.onClick = onClick
    }
}

/// 记住徽标位置
enum BadgePos {
    static var file: URL { Cfg.projectRoot.appendingPathComponent("badge_position.json") }

    static func load() -> NSPoint? {
        guard let d = try? Data(contentsOf: file),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Double],
              let x = j["x"], let y = j["y"] else { return nil }
        return NSPoint(x: x, y: y)
    }

    static func save(_ p: NSPoint) {
        let d = ["x": p.x, "y": p.y]
        if let data = try? JSONSerialization.data(withJSONObject: d) {
            try? data.write(to: file)
        }
    }
}

// MARK: - 结果面板

struct ResultPanel: View {
    @ObservedObject var model = Model.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: icon)
                    .foregroundColor(model.phase == .idle ? Skin.brand : color)
                Text(model.panelTitle)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(Skin.ink)
                    .lineLimit(1)
                Spacer()
                Button(action: { model.showPanel = false }) {
                    Image(systemName: "xmark").font(.system(size: 10))
                }.buttonStyle(.plain).foregroundColor(.secondary)
            }
            if model.phase == .running {
                VStack(alignment: .leading, spacing: 2) {
                    ProgressView(value: model.progress)
                        .progressViewStyle(.linear)
                        .tint(Skin.brand)
                    Text(model.phaseText.isEmpty ? "处理中…" : model.phaseText)
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                }
            }
            ScrollView {
                Text(model.panelBody)
                    .font(.system(size: 11.5, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(height: 170)
            HStack(spacing: 8) {
                if model.previewing {
                    Button("开始处理") { model.confirmProcess() }
                        .keyboardShortcut(.defaultAction)
                    Button("稍后读") { model.saveForLater() }
                }
                if model.phase == .done {
                    Button("打开笔记") { model.openNote() }
                    Button("打开库") { model.openVault() }
                }
                if model.canRetry {
                    Button("重试") { model.retryLast() }
                        .keyboardShortcut(.defaultAction)
                }
                Spacer()
                Button("收起") { model.showPanel = false }
            }
            .font(.system(size: 11))
        }
        .padding(14)
        .frame(width: 370)
        .background(
            ZStack {
                VisualEffect()
                Skin.paper.opacity(0.55)          // 淡蓝底，让品牌色有存在感
            })
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(Skin.brand.opacity(0.30), lineWidth: 1))
    }

    var icon: String {
        switch model.phase {
        case .running: return "hourglass"
        case .done: return "checkmark.seal.fill"
        case .failed: return "exclamationmark.triangle.fill"
        case .idle: return "sparkles"
        }
    }
    var color: Color {
        switch model.phase {
        case .running: return Skin.brand
        case .done: return Skin.success
        case .failed: return Skin.danger
        case .idle: return Skin.inkSoft
        }
    }
}

struct VisualEffect: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }
    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

// MARK: - 窗口

final class FloatingPanel: NSPanel {
    init(content: NSView, size: NSSize, clickThrough: Bool) {
        super.init(contentRect: NSRect(origin: .zero, size: size),
                   styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        isFloatingPanel = true
        level = .statusBar          // 比 .floating 更高，全屏应用上也可见
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        backgroundColor = .clear
        isOpaque = false
        hasShadow = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        contentView = content
        ignoresMouseEvents = clickThrough
        isMovableByWindowBackground = false   // 自己接管，才能区分「点击」和「拖动」
        animationBehavior = .none
        ignoresMouseEvents = clickThrough
    }

    // 位置保存由 AppDelegate 轮询完成（拖动结束后 0.4s 无变化即写入）
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    // 无边框非激活窗口默认吃不到右键菜单，这里手动弹
    override func rightMouseDown(with event: NSEvent) {
        guard let menu = contentView?.menu ?? contentView?.superview?.menu else {
            super.rightMouseDown(with: event)
            return
        }
        NSMenu.popUpContextMenu(menu, with: event, for: contentView ?? self.contentView!)
    }
}

// MARK: - AppDelegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    var statusItem: NSStatusItem!
    var logoPanel: FloatingPanel?
    var resultPanel: FloatingPanel?
    var poll: Timer?
    var lastChangeCount = NSPasteboard.general.changeCount
    var hotkeyRef: EventHotKeyRef?
    var hotkeyRefSettings: EventHotKeyRef?
    var positionSaveDebounce: DispatchWorkItem?
    var modeManualItem: NSMenuItem?
    var modeAutoItem: NSMenuItem?

    /// 用户双击 App 图标（或在访达里打开 App）时，弹一个状态+设置面板
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showSettingsPanel()
        return true
    }

    func applicationDidFinishLaunching(_ n: Notification) {
        NSApp.setActivationPolicy(.accessory)
        buildMenuBar()
        buildLogo()
        startPolling()
        registerHotkey()
        // 启动时先"认领"当前剪贴板，避免重启后把旧内容当成新的一起跑
        if let txt = NSPasteboard.general.string(forType: .string), !txt.isEmpty {
            try? txt.write(to: Cfg.autoLastFile, atomically: true, encoding: .utf8)
        }
        Model.shared.reevaluate()
        logLine("启动 v1.0 | 模式=\(Model.shared.mode.rawValue) | 根目录=\(Cfg.projectRoot.path)"
                + " | 库=\(vaultPath()) | 徽标位置=\(BadgePos.load().map { "\(Int($0.x)),\(Int($0.y))" } ?? "默认")",
                level: "UI", site: "AppDelegate.didFinishLaunching")
        logLine("依赖检查: 引擎=\(FileManager.default.fileExists(atPath: Cfg.engine.path) ? "OK" : "缺失")"
                + " | 音效=\(FileManager.default.fileExists(atPath: Cfg.projectRoot.appendingPathComponent("assets/settle.wav").path) ? "OK" : "缺失")"
                + " | 队列守护=\(queueDaemonRunning() ? "运行中" : "未启动")",
                level: "UI", site: "AppDelegate.didFinishLaunching")
    }

    /// 菜单栏图标：手动模式显示「剪刀」，无人值守显示「Z」（自动的意思），一眼能看出当前模式
    func updateStatusIcon() {
        let isAuto = Model.shared.mode == .unattended
        let sym = isAuto ? "bolt.badge.clock" : "scissors"
        let img = NSImage(systemSymbolName: sym, accessibilityDescription: "剪贴侠")
        statusItem.button?.image = img
        statusItem.button?.toolTip = isAuto ? "剪贴侠 · 无人值守（复制即自动保存）" : "剪贴侠 · 手动模式（点确认才处理）"
    }

    func buildMenuBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        updateStatusIcon()
        let m = NSMenu()
        func add(_ t: String, _ a: Selector, _ k: String = "") {
            let i = NSMenuItem(title: t, action: a, keyEquivalent: k)
            i.target = self; m.addItem(i)
        }
        let title = NSMenuItem(title: "剪贴侠 · 点击查看设置", action: #selector(settingsPanel), keyEquivalent: "")
        title.target = self
        m.addItem(title)
        m.addItem(.separator())

        // 模式切换（与右键菜单同步）
        let manual = NSMenuItem(title: "手动模式（点确认才处理）", action: #selector(setManualMode), keyEquivalent: "")
        manual.target = self
        manual.state = Model.shared.mode == .manual ? .on : .off
        let auto = NSMenuItem(title: "无人值守（自动保存）", action: #selector(setAutoMode), keyEquivalent: "")
        auto.target = self
        auto.state = Model.shared.mode == .unattended ? .on : .off
        modeManualItem = manual
        modeAutoItem = auto
        m.addItem(manual)
        m.addItem(auto)
        m.addItem(.separator())
        add("立即整理当前剪贴板", #selector(forceRun), "r")
        add("重新检测", #selector(redetect))
        add("显示徽标", #selector(showBadge), "b")
        add("重置徽标位置", #selector(resetBadgePosition))
        m.addItem(.separator())
        add("打开 Obsidian 库", #selector(openVault))
        add("打开日志", #selector(openLog))
        add("启动手机入口服务 (HTTP 8765)", #selector(startHTTP))
        m.addItem(.separator())
        add("退出", #selector(quit), "q")
        statusItem.menu = m
    }

    /// 右键菜单：切换手动/无人值守
    func buildModeMenu() -> NSMenu {
        let m = NSMenu()
        let manual = NSMenuItem(title: "手动模式（点确认才处理）", action: #selector(setManualMode), keyEquivalent: "")
        manual.target = self
        manual.state = Model.shared.mode == .manual ? .on : .off
        m.addItem(manual)
        let auto = NSMenuItem(title: "无人值守（自动保存）", action: #selector(setAutoMode), keyEquivalent: "")
        auto.target = self
        auto.state = Model.shared.mode == .unattended ? .on : .off
        m.addItem(auto)
        m.addItem(.separator())
        let open = NSMenuItem(title: "打开 Obsidian 库", action: #selector(openVault), keyEquivalent: "")
        open.target = self
        m.addItem(open)
        let log = NSMenuItem(title: "打开日志", action: #selector(openLog), keyEquivalent: "")
        log.target = self
        m.addItem(log)
        return m
    }

    @objc func setManualMode() {
        Model.shared.mode = .manual
        afterModeChange()
    }

    @objc func setAutoMode() {
        Model.shared.mode = .unattended
        afterModeChange()
    }

    func afterModeChange() {
        logoPanel?.contentView?.menu = buildModeMenu()
        let m = Model.shared.mode
        modeManualItem?.state = m == .manual ? .on : .off
        modeAutoItem?.state = m == .unattended ? .on : .off
        updateStatusIcon()
        logLine("模式切换为: " + (m == .manual ? "手动" : "无人值守"))
    }

    func buildLogo() {
        let host = NSHostingView(rootView: LogoButton())
        host.frame = NSRect(x: 0, y: 0, width: 80, height: 80)
        let p = FloatingPanel(content: host, size: NSSize(width: 80, height: 80), clickThrough: false)
        positionLogo(p)
        p.orderOut(nil)          // 平时完全不显示
        host.menu = buildModeMenu()
        p.contentView?.menu = buildModeMenu()
        logoPanel = p
    }

    func positionLogo(_ p: FloatingPanel) {
        if let saved = BadgePos.load() {
            p.setFrameOrigin(saved)
            return
        }
        guard let screen = NSScreen.main else { return }
        let f = screen.visibleFrame
        p.setFrameOrigin(NSPoint(x: f.maxX - 104, y: f.midY - 40))
    }

    func startPolling() {
        poll = Timer.scheduledTimer(withTimeInterval: 0.30, repeats: true) { [weak self] _ in
            self?.tick()
        }
        RunLoop.main.add(poll!, forMode: .common)
    }

    func tick() {
        let pb = NSPasteboard.general
        if pb.changeCount != lastChangeCount {
            lastChangeCount = pb.changeCount
            Model.shared.reevaluate()
            let d = Model.shared.detected
            let brief = d.url ?? "(无链接)"
            let mine = Model.shared.mode == .unattended ? "自动模式" : "手动模式"
            let clipLen = NSPasteboard.general.string(forType: .string)?.count ?? 0
            let note = d.platform == .image ? " | 图片：仅检测，不识别/不下载" : ""
            logLine("剪贴板变化 | 识别=\(d.platform.rawValue) | 亮灯=\(Model.shared.lit) | 模式=\(mine) | 文本长度=\(clipLen) | \(brief)\(note)",
                    level: "CLIP", site: "tick")
            sync()      // 立刻同步，别等下一轮
            return
        }
        sync()
    }

    private var lastLoggedOrigin: NSPoint = .zero

    /// 拖动结束检测：位置连续 0.4s 不变 → 存盘
    func watchBadgePosition() {
        guard let p = logoPanel, p.isVisible else { return }
        let o = p.frame.origin
        if o == lastLoggedOrigin { return }
        lastLoggedOrigin = o
        positionSaveDebounce?.cancel()
        let w = DispatchWorkItem { [weak self] in
            guard let self, let panel = self.logoPanel, panel.isVisible else { return }
            BadgePos.save(panel.frame.origin)
            logLine("徽标位置已记住 \(Int(panel.frame.origin.x)),\(Int(panel.frame.origin.y))")
        }
        positionSaveDebounce = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: w)
    }

    func sync() {
        DispatchQueue.main.async {
            let m = Model.shared
            if m.showPanel {
                self.logoPanel?.orderOut(nil)
                self.showResult()
                return
            }
            self.resultPanel?.orderOut(nil)
            // 可见条件：正在处理 / 处理完的短暂反馈 / 闪烁提示窗口期内。其余时间彻底隐形。
            let inPrompt = m.badgeUntil.map { Date() < $0 } ?? false
            let visible = m.dragging || m.phase == .running || m.phase == .done
                || m.phase == .failed || inPrompt || m.previewing
            if visible {
                self.logoPanel?.ignoresMouseEvents = false
                if self.logoPanel?.isVisible != true {
                    self.logoPanel?.orderFrontRegardless()
                }
            } else if self.logoPanel?.isVisible == true {
                self.logoPanel?.orderOut(nil)
            }
        }
    }

    func showResult() {
        let h: CGFloat = 310
        if resultPanel == nil {
            let host = NSHostingView(rootView: ResultPanel())
            host.frame = NSRect(x: 0, y: 0, width: 370, height: h)
            let p = FloatingPanel(content: host, size: NSSize(width: 370, height: h), clickThrough: false)
            if let screen = NSScreen.main {
                let f = screen.visibleFrame
                p.setFrameOrigin(NSPoint(x: f.maxX - 390, y: f.midY - 130))
            }
            resultPanel = p
        }
        resultPanel?.orderFrontRegardless()
    }

    func registerHotkey() {
        // ① ⌥⌘V：强制处理剪贴板
        var hkID = EventHotKeyID()
        hkID.signature = OSType(0x43504C54)
        hkID.id = 1
        RegisterEventHotKey(UInt32(kVK_ANSI_V), UInt32(optionKey | cmdKey), hkID,
                            GetApplicationEventTarget(), 0, &hotkeyRef)

        // ② ⌃⌥⌘S：打开设置面板（菜单栏图标被挡住时的救命入口）
        var hkID2 = EventHotKeyID()
        hkID2.signature = OSType(0x43504C54)
        hkID2.id = 2
        var ref2: EventHotKeyRef?
        RegisterEventHotKey(UInt32(kVK_ANSI_S), UInt32(controlKey | optionKey | cmdKey),
                            hkID2, GetApplicationEventTarget(), 0, &ref2)
        hotkeyRefSettings = ref2
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let ptr = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(GetApplicationEventTarget(), { _, event, userData -> OSStatus in
            guard let userData else { return noErr }
            let d = Unmanaged<AppDelegate>.fromOpaque(userData).takeUnretainedValue()
            var hk = EventHotKeyID()
            if let event {
                GetEventParameter(event, EventParamName(kEventParamDirectObject),
                                  EventParamType(typeEventHotKeyID), nil,
                                  MemoryLayout<EventHotKeyID>.size, nil, &hk)
            }
            DispatchQueue.main.async {
                if hk.id == 2 {
                    d.showSettingsPanel()
                } else {
                    d.forceRun()
                }
            }
            return noErr
        }, 1, &spec, ptr, nil)
    }

    @objc func forceRun() {
        Model.shared.reevaluate()
        DispatchQueue.main.async {
            if Model.shared.detected.platform.lit {
                Model.shared.trigger()
            } else {
                Model.shared.forceShowBadge()
            }
        }
    }

    /// 设置/状态面板：说明当前模式、怎么切换、怎么用
    /// 当前库路径（日志用）
    func vaultPath() -> String {
        guard let d = try? Data(contentsOf: Cfg.projectRoot.appendingPathComponent("engine/config.json")),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let v = j["vault_dir"] as? String else { return "?" }
        return v
    }

    /// 队列守护是否在跑
    func queueDaemonRunning() -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep")
        p.arguments = ["-f", "queue_runner.py --serve"]
        p.standardOutput = Pipe()
        try? p.run(); p.waitUntilExit()
        return p.terminationStatus == 0
    }

    func showSettingsPanel() {
        let m = Model.shared.mode
        let modeLine = m == .unattended ? "当前：无人值守（复制即自动保存）" : "当前：手动模式（点确认才处理）"
        Model.shared.panelTitle = "剪贴侠 · 设置"
        Model.shared.panelBody = """
        \(modeLine)

        ── 怎么切换模式 ──
        ① 点屏幕右上角【菜单栏的剪刀图标】
           → 选「手动模式」或「无人值守」
        ② 右键点【屏幕上闪烁的橙色徽标】
           → 同样两项
        ③ 快捷键 ⌥⌘V 可强制处理当前剪贴板

        ── 怎么手动唤起徽标 ──
        菜单栏 → 「显示徽标」（⌘B）

        ── 其他入口 ──
        ⌥⌘V        强制处理当前剪贴板
        双击 App    打开这个设置面板
        菜单栏 ⌘R   立即整理剪贴板

        ── 输出到哪 ──
        ~/Documents/Obsidian Vault/00-Inbox/
        （可在 engine/config.json 里改）

        ── 配置文件 ──
        ~/Desktop/剪贴侠/engine/config.json
        改完重启生效（菜单栏 → 退出 再重开）
        """
        Model.shared.phase = .idle
        Model.shared.previewing = false
        Model.shared.showPanel = true
        logLine("打开设置面板")
    }

    @objc func settingsPanel() { showSettingsPanel() }

    @objc func showBadge() {
        Model.shared.forceShowBadge(12)
        Model.shared.reevaluate()
        logLine("手动显示徽标")
    }

    @objc func resetBadgePosition() {
        try? FileManager.default.removeItem(at: BadgePos.file)
        if let p = logoPanel {
            positionLogo(p)
            if Model.shared.lit { p.orderFrontRegardless() }
        }
        logLine("徽标位置已重置")
    }

    @objc func redetect() {
        Model.shared.reevaluate()
        DispatchQueue.main.async {
            let d = Model.shared.detected
            Model.shared.panelTitle = "检测结果"
            Model.shared.panelBody = "平台：\(d.platform.label)\n链接：\(d.url ?? "（无）")\n灯：\(d.platform.lit ? "亮" : "灭")"
            Model.shared.showPanel = true
            Model.shared.phase = .idle
        }
    }

    @objc func startHTTP() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", Cfg.engine.path, "--serve", "8765"]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/Users/macos/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment = env
        try? p.run()
        logLine("手机 HTTP 入口已启动 :8765")
    }

    @objc func openVault() { Model.shared.openVault() }
    @objc func openLog() { NSWorkspace.shared.open(Cfg.logFile) }
    @objc func quit() { NSApp.terminate(nil) }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
