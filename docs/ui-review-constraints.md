# SuperAgent UI 开发约束

本文件用于 `frontend` 的界面开发自查、AI 生成 UI、PR checklist 和人工 UI Review。设计 token 位于 `src/styles/tokens.css`，基础控件样式位于 `src/styles/ui.css`（`cv-*` class）。当前前端是 React 18 + Vite + TypeScript：`src/App.tsx` 负责外壳与视图切换，业务组件在 `src/components/`（`ChatWorkspace.tsx`、`TasksView.tsx`、`DeliverablesView.tsx`、`AutomationsView.tsx`、`ServiceStatus.tsx`）。

本文件优先于通用 UI/UX skill 或通用设计系统建议。通用 skill 只能作为不冲突的可访问性、交互质量补充，不能覆盖本项目的 token、控件样式和约束。

## 接入状态

截至本文件更新时：

- `tokens.css` 和 `ui.css` 已在 `main.tsx` 引入（先于 `workspace.css`），`cv-*` class 在页面上生效。`ui.css` 只含 class 选择器，不带元素级重置，不改变存量页面。
- `fonts.css` 依赖 `@fontsource/ibm-plex-sans`、`@fontsource/ibm-plex-mono`，`package.json` 未声明这两个依赖；引入 `fonts.css` 前必须先安装并声明，否则构建失败。在此之前 `--font-sans` / `--font-mono` 回退到系统字体。
- `.cv-mono` 原本只在规则里被引用而没有定义，已补在 `ui.css` 末尾（`--font-mono` + `tabular-nums`）。
- 工作台（`ChatWorkspace.tsx`）是新规则的第一处落地：横幅内的按钮用 `.cv-button`，会话状态用 `.cv-status`，数字用 `.cv-mono`。存量外壳（`.new-chat`、`.send`、`.thread`、气泡）继续使用 `workspace.css` 的黑白变量。
- 第 08 节任务与工作成果页（`TasksView.tsx`、`DeliverablesView.tsx`）同理：按钮/分段/状态/滚动条/等宽数字使用 `cv-*`，新增的任务样式写在 `app.css` 并只使用 `tokens.css` 变量；任务状态用 `.cv-status` 点彩，不用大面积彩色底。任务页用轮询读取状态，不新增 SSE；页面隐藏、切换、卸载或任务进入终态时停止轮询，请求失败保留上次内容。
- 第 09 节自动化页（`AutomationsView.tsx`）沿用同一套 `cv-*` 与 token 约束：模板选择用 `.cv-select` + `.cv-menu`，计划类型用 `.cv-segmented`，触发结果用 `.cv-status` 点彩，IDs/时间用 `.cv-mono`，滚动区域加 `cv-scrollbar-thin`。5 秒轮询在页面隐藏、切换或卸载时停止；失败保留上次内容。核查解除强调人工责任确认，不把勾选框画成系统自动清理。
- `fonts.css` 依赖 `@fontsource/ibm-plex-sans`、`@fontsource/ibm-plex-mono`，`package.json` 未声明这两个依赖；引入 `fonts.css` 前必须先安装并声明，否则构建失败。
- `subtitle-window.css` 是字幕浮窗样式，本仓库没有使用方，暂不引入。
- 没有 `src/components/ui`（无 React 封装组件），没有 `/dev/ui-kit`，没有 `check:ui-constraints` 和 `typecheck` 脚本。类型检查由 `npm run build` 中的 `tsc --noEmit` 完成。
- 已知问题：`ui.css` 中 `.cv-transcript-bilingual__quick-action:hover` 使用了未定义的 `--bg-hover`；该规则属于 ConVoice 业务样式，本仓库无使用方，暂不处理。
- `tokens.css` 与 `workspace.css` 是两套独立变量，互不重名：前者是紫色主色体系（`--primary`、`--text-head`、`--bg-card`、`--r-*`、`--sp-*`），后者是黑白工作台体系（`--ink`、`--paper`、`--line`、`--radius`）。

## 工程约束

这些规则适合通过脚本或 CI 检查；当前没有检查脚本，依靠 Review 和构建保证。

- 禁止在业务代码（`.tsx`）里直接写 hex / rgba 颜色值，例如 `#2563eb`、`rgba(0, 0, 0, .08)`。颜色必须来自 `src/styles/tokens.css`；修改 `workspace.css` 存量样式时可继续使用其 `:root` 变量。
- 禁止新增无样式的原生 `<button>`。按钮使用 `.cv-button` 加变体 class：`cv-button--primary`、`cv-button--secondary`、`cv-button--ghost`、`cv-button--danger`；尺寸用 `cv-button--sm` / `cv-button--lg`。
- 禁止新增原生 `<select>` / `<option>`。必须使用 `.cv-select` 触发器、`.cv-menu` 面板、`.cv-menu-item--selected` 选中项；`ui.css` 只提供样式，combobox / listbox 的键盘与 ARIA 行为由使用方实现。
- 禁止新增彩色状态底。业务状态必须使用 `.cv-status` + `.cv-status__dot`（`cv-status--info` / `--success` / `--warning` / `--danger`，进行中加 `cv-status--processing`）。
- 项目未使用 Tailwind，样式写在现有 CSS 文件中，通过 `cv-*` class 或 token 变量复用。
- `ui.css` 中大量 `cv-transcript-*`、`cv-ai-*`、`cv-ai-model-*`、`cv-ai-rewrite-*`、`overview-*`、`cv-translation-*` 规则是 ConVoice 业务样式，本仓库无使用方，不要在新页面里引用。

## AI/UI Review 软约束

- 一个区域原则上只保留一个主按钮，主按钮使用 `cv-button--primary`。
- 状态表达只用点彩或小图标，不使用大面积彩色状态标签。
- 选项数量小于等于 4 时，优先使用 `.cv-segmented`（`cv-segmented__item` + `cv-segmented__item--active`），不要使用下拉。
- `.cv-segmented__item` 三档字重锁定为 500 / 600 / 700，不可压缩：常态 500，hover 封顶 600，必须严格低于选中态 700，避免 hover 与选中态混淆。
- 常见操作使用 `.cv-icon-button`，并提供清晰的 `aria-label` / `title`。
- 简单字段和快速切换尽量就地完成，不滥用弹窗。
- 弹窗用于影响范围大、不可逆、需要额外上下文或字段数量较多的操作，使用 `.cv-dialog`（`__overlay` / `__header` / `__body` / `__footer`）。
- 后台视图避免线框卡片堆叠，优先通过留白、弱分隔和紧凑密度组织信息。
- 使用毛玻璃卡片时使用 `.cv-card--glass`，不要另行手写 backdrop blur。
- 所有可见滚动条必须使用公共滚动条样式，新增可滚动区域时同步添加 `cv-scrollbar-thin`；弹窗 body、下拉菜单、列表、表格外层和侧栏树都适用。
- 数字、时长、ID 使用 `cv-mono`（`--font-mono` + `tabular-nums`）。
- `App.tsx` 中现有的 `.btn`、`.new-chat`、`.send`、`.attach-btn`、原生 `<select>`，以及 `ServiceStatus` 的自有圆点，属于演示态存量代码：修改时不必强制迁移，但不要复制出新的同类内联控件。

## 推荐开发流程

1. 新界面先查 `src/styles/ui.css`，确认是否已有对应的 `cv-*` 控件和状态样式。
2. 优先使用 `cv-*` class 和 `tokens.css` 变量，不在业务页面重复拼控件样式。
3. 新增任何 `overflow-*` 滚动区域时，先确认是否已添加 `cv-scrollbar-thin`，不要复制粘贴局部滚动条 class 或 CSS。
4. 在 `frontend` 目录运行 `npm run build`，确认类型检查和打包通过。
5. PR 描述里说明是否遵守本文件的软约束；如有例外，说明原因。
