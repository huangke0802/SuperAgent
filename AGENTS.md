# SuperAgent Frontend Agent Rules

本文件是 `frontend` 的本地 AI 编码规则入口。

## UI 改动需要先读的文件

涉及 React 页面、组件、样式、状态展示、表单控件、布局或视觉行为时，先阅读并遵循：

- `docs/ui-review-constraints.md`
- `frontend/src/styles/tokens.css`：设计 token（颜色、字体、圆角、间距、阴影）
- `frontend/src/styles/ui.css`：`cv-*` 基础控件样式（按钮、下拉、分段、状态、弹窗、表格等）
- `frontend/src/styles/workspace.css`：存量页面样式及其旧变量（`--ink`、`--paper`、`--line`、`--radius`）
- `frontend/src/styles/app.css`：服务状态、输入禁用等补充样式
- `frontend/src/App.tsx`、`frontend/src/components/ServiceStatus.tsx`：现有页面与组件

## 动手前确认的现状

- 没有 `src/components/ui`，也没有 React 封装的 `Button` / `IconButton` / `Select` / `SegmentedControl` / `StatusIndicator`。基础控件是 `ui.css` 里的 `cv-*` class，直接写在 JSX 上，交互逻辑由使用方实现。
- 没有 `/dev/ui-kit`，没有 `check:ui-constraints` 或 `typecheck` 脚本。
- `tokens.css` 和 `ui.css` 已在 `main.tsx` 引入（先于 `workspace.css`），`cv-*` class 在运行时生效，可以且应当直接使用。`fonts.css`、`subtitle-window.css` 仍未引入；存量页面样式来自 `workspace.css`、`demo-overrides.css`、`app.css`。
- 工作台页面在 `frontend/src/components/ChatWorkspace.tsx`（对话、消息、横幅），请求与 SSE 解析在 `frontend/src/api/chat.ts`。第 08 节新增 `TasksView.tsx`（任务列表/创建/详情）、`DeliverablesView.tsx`（交付文件）和 `frontend/src/api/tasks.ts`；`App.tsx` 负责视图切换和 Chat 到任务的预填跳转。任务页用 3 秒轮询读取服务端状态，不新增任务 SSE。
- 第 09 节新增 `AutomationsView.tsx`（配置/预览/启停/历史/中断核查）和 `frontend/src/api/automations.ts`；`App.tsx` 负责自动化视图与“打开关联 Task”跳转复用。自动化页用 5 秒轮询，页面隐藏、卸载或切换视图时停止，不新增 SSE。
- `frontend/src/api/tasks.ts` 和 `frontend/src/api/automations.ts` 从 `./chat.ts` 导入错误类型时带 `.ts` 扩展名，因为 Node 原生测试运行器直接执行这些文件；Vite 和 `tsc --noEmit`（`allowImportingTsExtensions`）都接受。
- 存量外壳（`.thread`、`.new-chat`、`.send`、`.bubble`）使用 `workspace.css` 的黑白变量，不必迁移；新控件（横幅按钮、状态、等宽数字）使用 `cv-*`。两套变量不要在同一个控件内混用。
- 新增的错误提示没有红色可用：`workspace.css` 没有错误色变量，新样式需要错误色时用 `tokens.css` 的 `--color-danger`，并在整个控件上统一使用 `tokens.css` 变量。
- `fonts.css` 引用 `@fontsource/ibm-plex-sans` 和 `@fontsource/ibm-plex-mono`，这两个包没有在 `package.json` 声明；直接引入会导致构建失败。
- `subtitle-window.css` 是字幕浮窗样式，本仓库目前没有使用方。

本文件规则优先于通用 UI/UX skill；通用 skill 只能用于不冲突的可访问性与交互质量补充。

## 必须遵守的 UI 规则

- 业务 `.tsx` 不直接写 hex / rgba 颜色值。新增颜色用 `tokens.css` 的变量；修改 `workspace.css` 存量样式时沿用其 `:root` 变量。两套变量不要在同一控件内混用。
- 按钮使用 `.cv-button` 加变体（`--primary` / `--secondary` / `--ghost` / `--danger`），图标按钮使用 `.cv-icon-button` 并写明 `aria-label` / `title`。不新增无样式的原生 `<button>`。
- 下拉使用 `.cv-select`（触发器）+ `.cv-menu`（面板）+ `.cv-menu-item--selected`（选中项）。不新增原生 `<select>` / `<option>`。
- 选项不超过 4 个时优先使用 `.cv-segmented`，不用下拉。
- 状态展示使用 `.cv-status` + `.cv-status__dot`（`--info` / `--success` / `--warning` / `--danger`），不使用大面积彩色状态底。
- 一个区域只保留一个 `.cv-button--primary`。
- 可滚动区域添加 `cv-scrollbar-thin`。
- 数字、时长、ID、请求标识使用 `cv-mono`。
- `App.tsx` 中的 `.btn`、`.new-chat`、`.send`、`.attach-btn` 和 `ServiceStatus` 的自有圆点属于演示态存量，修改时不必强制迁移，但不要复制出新的同类内联控件。

## 验证

UI 改动完成后，在 `frontend` 目录运行 `npm run build`。该命令先执行 `tsc --noEmit`，再执行 `vite build`；类型检查已包含在构建中。请求层改动再运行 `npm test`（Node 内置测试运行器）。新增任务与自动化相关样式写在 `app.css`，只使用 `tokens.css` 变量，不与 `workspace.css` 的旧变量混用。
