# Runtime Routing Reference

本文件是 runtime manifest 的按需操作细则，不是默认 L1。每次 delegation 判断或 UI 连续操作 gate 前必须完整读取本文件。它补充 manifest 的 bounded execution gate，不改变 gate 或授权范围。

## Active parent identity and Luna resolution

1. 每次 delegation 判断前运行 `python3 scripts/resolve-codex-luna-model.py`。解析器只从当前 `CODEX_SESSION_ID` 对应的 main-agent rollout 文件最新 `turn_context.payload.model` 读取完整 active model ID；`session_meta` provenance 和 child session 不参与 routing。用户在同一 parent session 手动切换模型后仍重新运行解析器。
2. 仅 GPT-5.6 Sol、GPT-6 Sol、GPT-6.1 Sol 与 GPT-6 Astra 是受支持的非 Luna parent。current main identity 或 live registry 无法确认、解析失败、或 parent 是未知非 Luna model 时 fail closed。
3. 先处理 Luna parent 的 `DIRECT_EXECUTION: <完整 parent model ID>` 分支，再做 executor target lookup。GPT-5.6 Luna 或 GPT-6 Luna parent 直接执行符合 gate 的工作；不得把 `DIRECT_EXECUTION` 传给 `spawn_agent`，也不因 self-delegation 标记 blocker。
4. 将 parent 的完整 ID 与 live registry entry 精确核对。无 `--` 的 native slug 只接受 registry 中完全相同的 native slug；带 `--` 的 qualified ID 保留完整 profile，只解析相同 profile 的 Luna。两种 namespace 不交叉 fallback，也不按 family 名猜测未列出的 model ID。
5. 优先选同一 namespace 的 `gpt-6-luna`；只有同 namespace entry 缺失时才回退至 `gpt-5.6-luna`。同一 namespace 两个 target 都缺失时停止。用 `codex debug models` 核验 parent/target entry 和所选 target 的 `max` 支持；target 不支持 `max` 时停止，不降低 effort。
6. 只将解析器 stdout 返回的完整 resolved model ID 显式传给 native `spawn_agent` 的 `model`；同时显式传 `reasoning_effort = "max"` 与 `fork_context = false`。禁止静默继承默认 effort、降级 effort、手写具体账号或跨 namespace fallback。

## Delegation execution and receipt

- 当前四类受支持 Sol/Astra parent 命中 manifest bounded execution gate 时必须交给一个 `luna_executor`，除非用户明确禁用 subagent。Gate 要求 scope/target/constraints/expected outcome 清楚，关键方案已由 parent 完成，Luna 不需要解释用户意图或作实质不同方案选择，工作低风险、可逆且可独立验收。
- 纯问答、解释、review、diagnosis、planning、简单翻译、时间查询或无需工具的格式调整由 parent 完成。需求澄清、架构/产品/数据口径等关键选择、多原因 root-cause、冲突、阻塞主流程、强耦合、同资产并发写、高风险或不可逆操作及失败后 replanning 不自动委派。
- 其他自动委派须有明确收益：至少两项独立并行工作、大量中间输出隔离、成熟 skill 批量处理，或独立交叉验证。用户要求使用 subagent 不扩大 source、write、权限、资产或外部影响。
- Execution brief 可按需包含 `Target`、`Changes`、`Constraints`、`Validation`。每 turn 最多一个 `luna_executor`。Luna 只执行 brief 和直接相关验证；主 Agent保留授权、source/write/readback 和最终验收。
- 每次路由前输出 `Routing receipt`，至少记录 `decision`、`reason`、parent model、agent role、resolved model 和 effort。resolver/spawn 失败时记为 `blocked` 并停止，不静默改由 parent 执行。未命中而由 parent 保留时，receipt 用 `decision=retain` 并写明原因。
- 若发现 brief 尚未确定的 material architecture、product、data definition 或其他高影响决策，停止相关部分并回报 ambiguity/blocker；不猜测、不替 parent 选方案，也不扩大 source、write、权限、资产或外部影响。
- 完成后固定回报 `changed files`、`changes made`、`tests/command result`、`git diff summary`、`validation status`、`unresolved issues`，并附直接相关的 readback/验证证据；Main Agent 负责 source/write/readback 和最终业务验收。

## UI and context handling

- 用户已锁定名称、权限、范围和授权后，预计超过约 10 步的固定浏览器/UI 或重复工具操作触发同一 bounded execution gate，并遵守所有排除项。审批拦截、待定 ambiguity、高风险或不可逆写入仍留在 parent；保留时记录 `decision=retain`。
- 不把完整 DOM/AX snapshot 或大段工具输出直接放入主上下文。先落盘，再读取摘要或过滤片段。上下文超过约 15 万 token 且无不可中断步骤时，先 compact 再继续。
