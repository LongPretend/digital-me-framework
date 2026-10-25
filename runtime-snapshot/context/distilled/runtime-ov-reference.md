# Runtime and OpenViking Reference

本文件按需读取，不进入默认 L1。手动 canonical hydration、OpenViking 诊断或配置、Session Memory 与 receipt/hook 维护前，读取相关章节。OpenViking 始终是参考记忆；当前正式 source 与已确认本地 context 优先。

## L0 recall and canonical hydration

- 简单任务判断 → 固定 L1 → OpenViking L0 Recall（最多 3 个候选）→ hydration gate → 按需读取最多 2 份相关 canonical 本地 L2 → 需要时核验正式 source。
- L2 触发条件：项目现状/进度/风险/owner；指标口径、业务规则或日期边界；历史决策、会议结论或方案变化；具体 workflow/skill；需要引用、证据或来源；用户要求结合此前记录。个人背景、管理判断、沟通取舍走 L3。简单翻译、格式转换、时间查询及不依赖背景的改写跳过 Recall。
- 只读取 L0 已返回的候选；优先 canonical 本地 L2；每份只提取相关段落。参考预算：L0 摘要约 400 字符、每份 L2 约 1,600 字符、总注入约 2,000 字符；L3 Persona 另约 800 字符。
- top-2 L2 候选分数接近、找不到唯一候选、材料冲突或证据不足时报告候选与缺口，不猜测或自行选定。
- 稳定事实回到正式 source 或 canonical 文件核验。Session Memory 只提供线索；Recall 内容不得写成已核实事实。
- OpenViking 不可用时在 12 秒内回退固定 L1 并继续本次任务；L2 hydration 只读。

## Shared Session Memory and capture

- Codex、Claude Code 与 OpenCode 由 OpenViking 官方 lifecycle plugin 自动 recall/capture，共用 `account=default`、`user=default`、`plugin.peerSource=none`、`recallPeerScope=all`，读写同一 user-level self/peer memory，不按 Git repository 或 cwd 分区。
- 官方插件允许本机捕获 user、assistant、tool call 与 tool result；tool output 外置、截断与访问由 OpenViking server 的 `tool_output_externalization` 决定。此项目不增加本地 tool-content filter 或第二套 recall/capture pipeline。
- WorkBuddy capture 由官方 ingest watch 完成，保留来源 peer attribution，并启用 self/peer capture；WorkBuddy 没有自动 prompt-recall plugin。需要 session memory 时通过官方 MCP 显式 recall，不保证自动注入。
- `.digital-me/session-memory.json` 记录互操作状态、WorkBuddy official-ingest adapter、回填边界和 canonical promotion 边界；它不配置或关闭 host-level plugin 或 ingest watch。
- Codex/Claude receipt hooks 只记录 Digital Me turn outcome，不做 prompt-time recall/reminder，也不参与 OpenViking capture。

## Team routing, audit, and maintenance

- 个人工作背景走本机 Digital Me OpenViking。Team 业务知识显式使用 `openviking-business-kb-retrieval` 并返回 Team L2 原文证据包；连接诊断或未配置走 `openviking-team-client.sh`。Team KB 不进每次对话默认 Recall。
- 每次 Recall audit 记录 L0 候选 URI/分数、是否 hydration 与原因、实际 L2 URI、段落 checksum、source 核验标记、fallback/错误和耗时；不记录完整敏感正文。当前 audit 使用 recall-audit DB schema v6 的 `hydrations` 表。
- 需要 canonical hydration 或正式 source 核验时，按任务调用 `scripts/digital-me-context-pack.sh --scope auto --hydrate`；不要逐任务重复执行，也不要叠加另一个自动 recall。
- OpenViking long-term extractor 通过 `scripts/configure-openviking-session-memory.py --check` 验证。VLM 经本机代理使用公司 LLM Gateway（thinking disabled），embedding 与 query planner 留在本机；原生记忆提取保持开启。Gateway 额度不足时暂停蒸馏，恢复后补齐。必要回退用 `Rollback OV VLM Local.command` 切到本机 `qwen3.5:4b`，保留数据。
- scratch、临时测试和 throwaway session 默认 bypass；commit 失败保留 cursor/state，由 SessionStart orphan recovery 重试。

## End-of-turn receipt and hook lifecycle

- 每个非简单 turn 最终回复前运行 `scripts/digital-me-session-distill.py record`，绑定 exact `thread_id + turn_id`，仅记录本轮实际 outcome。可用结果为 `no_change`、`candidate_created`、`candidate_updated`、`pending_created`、`pending_updated`、`implemented_artifact`、`deferred`。简单翻译、时间查询和纯格式转换可跳过。
- 未确认信息只进入 candidate/pending；不得自动修改 Persona、Context 或 Skill canonical。最终状态行按实际 receipt 映射到 `无新增 / candidate / pending / implemented / deferred`。
- Codex/Claude 的 Stop 对 exact `thread_id + turn_id` 查 receipt；缺失时自动、幂等写 `deferred / missed_distillation` fallback，exit 0、空 stdout，不阻塞任务。之后写入的真实 receipt 以较新的 `created_at` 为准；SessionEnd 关闭 session。
- 审计库不可用时仅写简短诊断到 stderr，exit 0；不输出补录命令，也不伪造 receipt。WorkBuddy 仍由 runtime 指引 Agent 记录真实结果，不宣称有相同 Stop fallback。
