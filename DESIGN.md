# Drover v2 — Design System Specification

## 1. Design Benchmark & Philosophy

Drover v2 follows a disciplined, modern pro-tool design system combining:
- **Linear**: High information density, crisp list/table architecture, restrained neutral chrome, and keyboard-first workflows (`Ctrl/⌘ K`, `j`/`k`/`Enter`/`Esc`).
- **Stripe & Vercel Geist**: Clean light-mode neutral gray foundation (90%+ neutral white/gray surface area), 1px hairline dividers, tight radii (`6px–10px`), zero frosted glass bloat, custom popover menus (zero browser-native `<select>`).
- **Weights & Biases / Datadog**: Tabular monospace numerals (`tabular-nums`), right-aligned metric columns, `nowrap` delta/seed badges, semantic utilization thresholds for GPU telemetry, and compact `dot + label` status pills.
- **RoboParty Brand Restraint**: Official RoboParty Blue (`#0A3C96` / `#1E5BC6`) is used **sparingly** as a disciplined functional accent (brand mark, primary CTA, 2.5px left selection rail, focus ring) — never washing full table rows or long prose in blue, and zero purple/indigo (`#4F46E5`) anywhere.

---

## 2. Color & Surface Tokens

### Light Mode (Default — 90%+ Neutral)
- Canvas: `#FAFAFA`
- Sidebar: `#F7F7F8` (solid neutral, `1px` right hairline `#E4E4E7`, zero backdrop blur)
- Surface / Content Panels: `#FFFFFF`
- Subtle Hover: `#F4F4F5`
- Selected Row / Item Fill: `#F4F6FA` with `inset 2.5px 0 0 #0A3C96` left accent rail (body text ALWAYS stays `#18181B`)
- Hairline Borders: `--line: #E4E4E7`, `--line-strong: #D4D4D8`
- Typography Ink: `--text: #18181B`, `--secondary: #52525B`, `--muted: #71717A`
- Brand Accent (Restrained): `--rp-blue: #0A3C96`, `--accent: #1E5BC6`, `--wash: #EFF4FC`
- Shadows (Minimal Neutral): `--shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.04)`, `--shadow-pop: 0 8px 24px rgba(0, 0, 0, 0.08), 0 1px 2px rgba(0, 0, 0, 0.04)`

### Dark Mode (`data-theme="dark"`)
- Canvas: `#09090B`, Sidebar: `#0F1014`, Surface: `#14151A`, Hover: `#1C1E26`
- Borders: `--line: #27272A`, `--line-strong: #3F3F46`
- Ink: `--text: #F4F4F5`, `--secondary: #A1A1AA`, `--muted: #71717A`
- Accent: `--rp-blue: #60A5FA`, `--accent: #3B82F6`, `--wash: rgba(59, 130, 246, 0.14)`

### Semantic Status & Load Thresholds
- Positive / Healthy / Done: `#15803D` (bg `#F0FDF4`, dot `#16A34A`)
- Running / Active: `#1D4ED8` (bg `#EFF6FF`, dot `#2563EB`)
- Warning / Waiting Me / GPU 80–94%: `#B45309` (bg `#FFFBEB`, dot `#D97706`)
- Critical / Failed / GPU ≥95%: `#B91C1C` (bg `#FEF2F2`, dot `#DC2626`)

---

## 3. Hard Component & Interaction Rules

1. **Zero Native `<select>`**: All selectors (toolbar filters, composer provider/model/host/permission, modals, forms) use the custom `SelectMenu` combobox/popover component with `ArrowUp`/`ArrowDown`/`Enter`/`Escape` support.
2. **Zero Whole-Row Blue Selection**: Selected rows use a subtle neutral-cool fill + left `2.5px` `#0A3C96` rail while keeping all cell text dark neutral (`#18181B`).
3. **Strict Table Geometry**:
   - Dates, status badges, priority badges, Δ deltas, seed ratios, and counts MUST have `white-space: nowrap` and `font-mono tabular-nums`.
   - Numeric columns are right-aligned.
   - Long Chinese prose columns (`最新关键结论`, `唯一改动点`, `核心卡点`) use controlled 2-line clamping (`.clamp2`) with full text in tooltip / detail drawer.
4. **Compact Single-Row Composer**: High-frequency controls (`Provider`, `Model`, `@协作`, `/命令`, `语音`, `发送`) live on one sleek bar; secondary session settings (`Host`, `Permission`, `Send Mode`) live in a compact `配置` popover.
5. **Keyboard-First Lists**: `Inbox`, `Tasks`, `Board`, and `Research` support `j`/`k` navigation, `Enter` to open/focus, `Esc` to close drawers, and global `Ctrl/⌘ K` command palette.
6. **Human-Readable Time Formatting**: Never render raw ISO strings (`2026-11-28T00:00:00Z`) in visible UI; format cleanly as `今天 00:15` / `11-27 09:39` / `2 小时 15 分钟后` with full ISO preserved in `title`.
7. **Zero `<iframe>` Embeds**: All 6 views render natively within one unified React SPA.
