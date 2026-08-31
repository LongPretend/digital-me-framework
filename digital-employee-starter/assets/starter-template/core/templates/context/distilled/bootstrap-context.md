# Bootstrap Context

## Scope

Digital Employee 只管理本机可审计 workspace、Local Index、Proposal Gate 和可选 OpenViking reference memory。

## Context 路由

- `context/projects/`：项目事实和当前 workflow。
- `resources/`：脱敏材料和会议摘要。
- `skills/`：可复用能力和执行边界。
- `runs/`：脱敏运行记录。
- `proposals/`：候选、pending、deferred 和 implemented 生命周期。
- `private/`：本机私有内容，不能进入共享资产。

## Priority

用户提供的正式 Source > 当前项目文件 > 已确认 canonical Context > Local Index / OpenViking reference memory。
