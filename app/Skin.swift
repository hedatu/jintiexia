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

/// 月全食式的进度指示：满月 → 地影侵蚀 → 血月（全食）→ 复圆。
///
/// 映射关系（progress 0→1）：
///   0%   满月，右侧开始进影
///   25%  初亏，月面约四分之一被食
///   50%  食甚，全食，血月
///   75%  生光，影子退去四分之一
///   100% 复圆，满月
///
/// 地影用「与月亮同尺寸的圆」横向平移实现，offset = d - 2*d*p，
/// 于是 p=0.5 时正好完全覆盖 = 食甚。
struct EclipseMoon: View {
    /// 0…1，来自引擎上报的进度
    let progress: Double
    /// 月面直径
    let diameter: CGFloat
    /// 完成瞬间的高亮
    var flash: Bool = false

    /// 地影半径 / 月面半径。1.15 表示全食只占中间约 13% 的进度，
    /// 其余时间月面一直在变化（作为进度条才有意义）。
    private let shadowScale: CGFloat = 1.15

    var body: some View {
        let p = min(max(progress, 0), 1)
        let r = diameter / 2
        let shadowR = r * shadowScale
        let travel = shadowR + r          // p=0 时地影刚好完全在月面外
        let offset = (1 - 2 * p) * travel
        // 全食程度：0.5 附近最高，宽度 0.12 → 血月平滑渐入渐出
        let redness = pow(max(0, 1 - abs(p - 0.5) / 0.12), 1.5)

        ZStack {
            // ---- 满月：亮白中心 + 淡紫边缘 ----
            Circle()
                .fill(RadialGradient(
                    gradient: Gradient(colors: [
                        Color(hex: 0xFFFDF8),
                        Color(hex: 0xC8B4F0).opacity(0.92),
                    ]),
                    center: UnitPoint(x: 0.38, y: 0.32),
                    startRadius: 1, endRadius: diameter * 0.85))

            // ---- 地影：部分食近黑，全食转暗铜红 ----
            Circle()
                .fill(Color(
                    red:   0.043 + (0.42 - 0.043) * redness,
                    green: 0.016 + (0.13 - 0.016) * redness,
                    blue:  0.118 + (0.09 - 0.118) * redness))
                .frame(width: shadowR * 2, height: shadowR * 2)
                .offset(x: offset)

            // ---- 全食时中心铜红透光 ----
            if redness > 0.1 {
                Circle()
                    .fill(RadialGradient(
                        gradient: Gradient(colors: [
                            Color(hex: 0xC0492A).opacity(0.5 * redness),
                            Color(hex: 0x7A2318).opacity(0.0),
                        ]),
                        center: .center, startRadius: 1, endRadius: diameter * 0.5))
            }
        }
        .frame(width: diameter, height: diameter)
        // 关键：裁剪作用在固定的 ZStack 上，地影在里面滑动。
        // （如果把 mask 加在 offset 之后的圆上，裁剪区域会跟着地影跑，导致永远全黑）
        .clipShape(Circle())
        .overlay(
            // ---- 外缘：受光边缘 ----
            Circle()
                .strokeBorder(
                    LinearGradient(
                        gradient: Gradient(colors: [
                            Color(hex: 0xFFF8F2).opacity(0.75),
                            Color(hex: 0xC8B4F0).opacity(0.35),
                        ]),
                        startPoint: .topLeading, endPoint: .bottomTrailing),
                    lineWidth: 1.0)
                .opacity(0.45 + redness * 0.25)
        )
        .brightness(flash ? 0.25 : 0)
        .animation(.easeInOut(duration: 0.45), value: p)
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
