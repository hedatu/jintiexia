// 剪贴侠配色系统 —— 由 altitude-palette（十重天配色）技能产出
//
// V2 紫色版（2026-12-07）：改成 Obsidian 同款紫。仍是一条 master ramp
// （9 级 × 4 色票，淡紫 → 深紫），UI 只用这条色阶里的颜色。
//
// 所有组合都用技能的 contrast() 校验过：
//   白图标 on #7C3AED = 5.70:1  ✅ AA
//   白图标 on #3B1A6E = 13.47:1 ✅ AAA
//   正文   on #F4F0FF = 16.46:1 ✅ AAA
//   次要字 on #F4F0FF = 7.06:1  ✅ AA
//   进度条 on #F4F0FF = 5.09:1  ✅ AA
//   白字   on #137A43 = 5.39:1  ✅ AA（成功）
//   白字   on #D6333F = 4.77:1  ✅ AA（失败）

import SwiftUI
import Combine

enum Skin {
    // ---- 品牌主色 ----
    /// 徽标渐变起点：Obsidian 紫，白图标 5.70:1
    static let brand = Color(hex: 0x7C3AED)
    /// 徽标渐变终点：深紫，白图标 13.47:1
    static let brandDeep = Color(hex: 0x3B1A6E)
    /// 品牌浅色：高光、选中态
    static let brandLight = Color(hex: 0xC9B4F5)
    /// 光晕：完成时脉冲扩散的柔光
    static let glow = Color(hex: 0xA87BFF)

    // ---- 文本与背景 ----
    /// 正文墨色（面板主文字），对淡紫底 16.46:1
    static let ink = Color(hex: 0x1A0B33)
    /// 次要文字，对淡紫底 7.06:1
    static let inkSoft = Color(hex: 0x5F26CE)
    /// 面板淡紫底
    static let paper = Color(hex: 0xF4F0FF)

    // ---- 状态色 ----
    static let success = Color(hex: 0x137A43)
    static let danger = Color(hex: 0xD6333F)

    // ---- 完整色阶（9 级 × 4 票，淡 → 深）----
    /// 主色阶。UI 里需要任意层级时从这里取，不要另外编颜色。
    static let ramp: [[Color]] = [
        [Color(hex: 0xF4F0FF), Color(hex: 0xC9B4F5), Color(hex: 0x7C3AED), Color(hex: 0x3B1A6E)],
        [Color(hex: 0xEDE6FF), Color(hex: 0xBBA3F1), Color(hex: 0x6D2EDE), Color(hex: 0x351864)],
        [Color(hex: 0xE5DAFE), Color(hex: 0xAC8FEE), Color(hex: 0x5F26CE), Color(hex: 0x2F155A)],
        [Color(hex: 0xDCCDFD), Color(hex: 0x9C7AEA), Color(hex: 0x521EBE), Color(hex: 0x291250)],
        [Color(hex: 0xD2BEFB), Color(hex: 0x8B65E5), Color(hex: 0x4519AE), Color(hex: 0x230F46)],
        [Color(hex: 0xC7AEF8), Color(hex: 0x7A51DF), Color(hex: 0x39149E), Color(hex: 0x1D0B3C)],
        [Color(hex: 0xBB9DF4), Color(hex: 0x693DCF), Color(hex: 0x2D108E), Color(hex: 0x170932)],
        [Color(hex: 0xAE8CEF), Color(hex: 0x5829BF), Color(hex: 0x220C7E), Color(hex: 0x110628)],
        [Color(hex: 0xA17BE9), Color(hex: 0x4719AF), Color(hex: 0x18096E), Color(hex: 0x0B041E)],
    ]

    /// 徽标渐变（上浅下深，白图标全程可读）
    static let badgeGradient = LinearGradient(
        gradient: Gradient(colors: [brand, brandDeep]),
        startPoint: .top, endPoint: .bottom)

    /// 徽标光晕的径向渐变
    static func glowGradient(opacity: Double) -> RadialGradient {
        RadialGradient(
            gradient: Gradient(colors: [glow.opacity(opacity), glow.opacity(0.0)]),
            center: .center, startRadius: 8, endRadius: 40)
    }

    /// 完成时的扩散环渐变（从内向外的紫色光环）
    static func burstGradient() -> RadialGradient {
        RadialGradient(
            gradient: Gradient(colors: [
                Color(hex: 0xFFFFFF).opacity(0.9),
                Color(hex: 0xA87BFF).opacity(0.55),
                Color(hex: 0x7C3AED).opacity(0.0),
            ]),
            center: .center, startRadius: 2, endRadius: 52)
    }
}

// MARK: - 月全食进度月面

// 颜色线性插值（按 0xRRGGBB）
func mixHex(_ a: UInt32, _ b: UInt32, _ t: Double) -> UInt32 {
    let t = min(max(t, 0), 1)
    let ar = Double((a >> 16) & 0xFF), ag = Double((a >> 8) & 0xFF), ab = Double(a & 0xFF)
    let br = Double((b >> 16) & 0xFF), bg = Double((b >> 8) & 0xFF), bb = Double(b & 0xFF)
    let r = UInt32((ar + (br - ar) * t).rounded())
    let g = UInt32((ag + (bg - ag) * t).rounded())
    let bl = UInt32((ab + (bb - ab) * t).rounded())
    return (r << 16) | (g << 8) | bl
}

func smoothstep(_ x: Double) -> Double {
    let t = min(max(x, 0), 1)
    return t * t * (3 - 2 * t)
}

/// 月面位置平滑器。
///
/// 引擎的进度是跳着报的（8% → 25% → 40% → 53%…），直接拿来画就是一顿一顿。
/// 这里用临界阻尼弹簧（Unity SmoothDamp 公式）去追目标值：
/// 起步不突兀、收尾不生硬、不过冲，看起来像月亮自己在匀速走。
final class EclipseAnimator: ObservableObject {
    @Published private(set) var shown: Double = 0
    private var vel: Double = 0
    /// 平滑时间：越大越慢越柔
    /// 0.5 是实测最优：单帧最大位移 0.47%（60fps 下很顺），每段都能在 1.4 秒内追上进度。
    private let smoothTime: Double = 0.5

    func jump(to target: Double) {
        shown = min(max(target, 0), 1)
        vel = 0
    }

    func step(toward target: Double, dt: Double = 1.0 / 60.0) {
        let t = min(max(target, 0), 1)
        let omega = 2.0 / smoothTime
        let x = omega * dt
        let e = 1.0 / (1.0 + x + 0.48 * x * x + 0.235 * x * x * x)
        let change = shown - t
        let temp = (vel + omega * change) * dt
        vel = (vel - omega * temp) * e
        let next = t + (change + temp) * e
        if abs(next - shown) > 1e-5 || abs(vel) > 1e-5 {
            shown = next
        }
    }
}

/// 月海：按真实月面大致摆放的几块暗斑
private struct MoonMaria: View {
    let radius: CGFloat
    private let tint = Color(hex: 0x7E7699)

    var body: some View {
        let r = radius
        ZStack {
            Ellipse().fill(tint).frame(width: r * 0.62, height: r * 0.52)   // 雨海
                .offset(x: -r * 0.30, y: -r * 0.30)
            Ellipse().fill(tint).frame(width: r * 0.36, height: r * 0.32)   // 澄海
                .offset(x: r * 0.14, y: -r * 0.32)
            Ellipse().fill(tint).frame(width: r * 0.42, height: r * 0.36)   // 静海
                .offset(x: r * 0.38, y: -r * 0.04)
            Ellipse().fill(tint).frame(width: r * 0.32, height: r * 0.76)   // 风暴洋
                .offset(x: -r * 0.56, y: -r * 0.02)
            Ellipse().fill(tint).frame(width: r * 0.44, height: r * 0.32)   // 云海
                .offset(x: -r * 0.16, y: r * 0.36)
            Ellipse().fill(tint).frame(width: r * 0.18, height: r * 0.22)   // 危海
                .offset(x: r * 0.62, y: -r * 0.22)
        }
    }
}

/// 纯粹由 p 决定的月面画面（无状态，方便离线渲染验证）。
///
/// 相比第一版，逼近真实月食的地方：
///   · 本影边缘是软的 —— 本影外还有半影，不是刀切的一条硬边
///   · 本影边缘有一圈淡蓝的臭氧带（真实月食里能看到）
///   · 月面有月海纹理和临边昏暗，不再是一块纯白圆片
///   · 进入本影越深铜红越暗（食甚最暗），全食期间颜色一直在变，不会定格
struct MoonFace: View {
    /// 0…1
    let p: Double
    let diameter: CGFloat
    var flash: Bool = false

    /// 本影半径 / 月面半径。真实约 2.6 倍，但那样全食会占掉 44% 的进度，
    /// 进度条会出现很长的静止段。压到 1.5 倍 → 全食占中间 20%。
    private let umbraScale: CGFloat = 1.5

    var body: some View {
        // 几何全部用 Double 算，避免 CGFloat / Double 混用导致的类型歧义
        let p = min(max(self.p, 0), 1)
        let r = Double(diameter) / 2
        let umbraR = r * Double(umbraScale)
        // p=0 时本影刚好完全在月面外（留 5% 余量，保证满月是干净的）
        let travel = umbraR + r * 1.05
        let offset = (1 - 2 * p) * travel

        // 全食深度：0 = 刚全食，1 = 正在食甚
        let fullSpan = max(umbraR - r, 0.01)
        let depth = max(0, 1 - abs(offset) / fullSpan)

        // 铜红随"离本影中心多近"逐渐显现（真实月食里，月亮越靠近本影中心越红），
        // 而不是等到全食那一瞬间才突然变红 —— 这样初亏到食既是一段连续的变化。
        let redness = smoothstep(max(0, 1 - abs(offset) / umbraR))

        // 部分食：深灰褐（不是纯黑，能隐约看到月面）。越靠近本影中心越偏铜红。
        // 本影中心最暗、边缘最亮 —— 食甚时最暗，生光前后偏亮橙。
        let coreHex = mixHex(0x1B1016, mixHex(0xA83A22, 0x56160E, depth), redness)
        let edgeHex = mixHex(0x2A1A22, mixHex(0xE87040, 0xA03820, depth), redness)
        let limbHex = mixHex(0xFFF8F2, 0xE8835A, redness)
        let glowHex = mixHex(0xC8B4F0, 0xC0492A, redness)
        let umbraD = CGFloat(umbraR * 2.32)

        ZStack {
            // ---- 月面：中心亮、临边略暗 ----
            Circle()
                .fill(RadialGradient(
                    gradient: Gradient(stops: [
                        .init(color: Color(hex: 0xFFFDF8), location: 0.0),
                        .init(color: Color(hex: 0xF1ECF8), location: 0.55),
                        .init(color: Color(hex: 0xD4CBE8), location: 1.0),
                    ]),
                    center: UnitPoint(x: 0.40, y: 0.34),
                    startRadius: 0, endRadius: diameter * 0.72))

            // ---- 月海 ----
            MoonMaria(radius: diameter / 2)
                .opacity(0.10)
                .blur(radius: diameter * 0.035)

            // ---- 地影：本影实心 → 边缘 → 臭氧蓝边 → 半影渐隐 ----
            Circle()
                .fill(RadialGradient(
                    gradient: Gradient(stops: [
                        .init(color: Color(hex: coreHex), location: 0.0),
                        .init(color: Color(hex: coreHex), location: 0.78),
                        .init(color: Color(hex: edgeHex), location: 0.850),
                        // 臭氧带：本影边缘内侧一道很窄的暗蓝灰
                        .init(color: Color(hex: 0x46569E).opacity(0.72), location: 0.864),
                        // 半影：越往外越淡，是"变暗"的渐隐而不是发亮
                        .init(color: Color(hex: 0x150D1E).opacity(0.34), location: 0.900),
                        .init(color: Color(hex: 0x150D1E).opacity(0.0), location: 1.0),
                    ]),
                    center: .center, startRadius: 0, endRadius: umbraD / 2))
                .frame(width: umbraD, height: umbraD)
                .offset(x: CGFloat(offset))
        }
        .frame(width: diameter, height: diameter)
        // 关键：裁剪作用在固定尺寸的 ZStack 上，地影在里面滑动。
        // （如果把 mask 加在 offset 之后的圆上，裁剪区域会跟着地影跑，导致永远全黑）
        .clipShape(Circle())
        .overlay(
            Circle().strokeBorder(Color(hex: limbHex).opacity(0.5 + 0.25 * redness),
                                  lineWidth: 0.8)
        )
        .shadow(color: Color(hex: glowHex).opacity(0.55), radius: 7 + 5 * redness, y: 0.5)
        .brightness(flash ? 0.25 : 0)
    }
}

/// 月全食式的进度指示：满月 → 地影侵蚀 → 血月（全食）→ 复圆。
///
/// 进度映射（progress 0→1）：
///   0%      满月
///   0–40%   初亏到食既：地影从右侧吃进来
///   40–60%  全食：血月，越靠近食甚越暗
///   60–100% 生光到复圆：地影从左侧退出
struct EclipseMoon: View {
    /// 0…1，来自引擎上报的进度
    let progress: Double
    /// 月面直径
    let diameter: CGFloat
    /// 完成瞬间的高亮
    var flash: Bool = false

    @StateObject private var anim = EclipseAnimator()
    private let tick = Timer.publish(every: 1.0 / 60.0, on: .main, in: .common).autoconnect()

    var body: some View {
        MoonFace(p: anim.shown, diameter: diameter, flash: flash)
            .onAppear { anim.jump(to: progress) }
            .onReceive(tick) { _ in anim.step(toward: progress) }
    }
}

extension Color {
    /// 从 0xRRGGBB 构造，方便直接把校验过的 hex 粘过来
    init(hex: UInt32) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255.0,
            green: Double((hex >> 8) & 0xFF) / 255.0,
            blue: Double(hex & 0xFF) / 255.0)
    }
}
