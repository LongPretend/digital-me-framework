# Digital Me Runtime Manifest

- Schema version: `2`
- Runtime contract version: `v{{VERSION}}`
- Digital Employee root: `{{ROOT}}`
- Project root: `{{PROJECT}}`
- Default recall backend: `local`
- OpenViking: optional

本文件是当前项目供 Codex、Claude 和 WorkBuddy 共同读取的运行契约。Agent adapter 只指向本文件，不复制完整 Persona、Master Context、Skill 正文或 private source。

## L1 / L2 / L3

- L1：读取 `{{ROOT}}/context/distilled/runtime-brief.md`、`{{ROOT}}/private/persona/runtime-core.md`；沟通任务追加 `communication-brief.md`。
- L2：按任务读取 `context/index.md`、项目 Context、Skill、resources、runs 和 proposals。
- L3：只有任务需要个人背景、长期判断、leadership review、persona / master context 或私有材料时，才读取 private 深层文件。

## Progressive Disclosure

- 唯一自动 Recall 入口为 `{{ROOT}}/scripts/context-pack-local.py --scope auto --hydrate`。
- 固定顺序为：L1 加载 → bounded L0 recall → hydration gate → 最多两份 canonical L2 相关段落。
- 默认使用 Local Index / FTS5 backend；候选、实际 hydration 和 section checksum 写入本地 audit。
- OpenViking 只有在 `config/runtime.json` 的 `openviking.enabled=true` 且 health 通过时才调用。
- OpenViking 结果是参考记忆；当前项目文件、正式 Source 和已确认 canonical Context 优先。
- OpenViking 不可用时立即回到 Local Index，不等待长 health timeout。

## Session Memory

- `.digital-me/session-memory.json` 独立控制 Capture；Core-only 首次接入默认关闭。
- 只有 Optional OpenViking 已显式启用和验证后，activation 才接受 `--session-memory on`。
- Capture 只允许清洗后的 user / assistant 文本；system、developer、tool、附件、raw chat/email/transcript、token 和 credential 整条丢弃。
- Recall 继续只走 context-pack，不从 Capture hook 触发第二次自动 Recall。

## End-of-Task Distillation

- 每个非简单 turn 在最终回复前调用 `{{ROOT}}/scripts/session-distill.py record`，绑定 exact `thread_id + turn_id`。
- Outcome 只使用 `no_change`、`candidate_created`、`candidate_updated`、`pending_created`、`pending_updated`、`implemented_artifact` 或 `deferred`。
- Codex 和 Claude lifecycle hooks 检查 receipt；WorkBuddy 当前按 runtime instruction 执行，不宣称 hook-enforced。
- 未确认信息只能进入 candidate / pending proposal，不得自动修改 Persona、Context 或 Skill canonical。

## Proposal Gate

- 新稳定信息、重复模式、Persona / Context / Skill 变化先写入 `proposals/candidates/` 或 `proposals/pending/`。
- 只有用户确认后才进入 `implemented` 或更新核心 Context。
- 不自动修改核心 Persona、Master Context 或 runtime Skill。

## 安全边界

- 不保存 raw chat、完整邮件正文、未脱敏 transcript、附件正文、credential、token 或 API key。
- private 内容只保留在本机，不复制到 Agent 项目、Team GitLab 或 Team OpenViking。
- Team GitLab、Team OpenViking、外部写入、发布和删除均需明确确认。

## 质量要求

- 关键结论保留 source、owner、时间范围、版本和 caveat。
- 输出默认中文为主，使用直接、肯定、可执行的语气。
- 外部写入后必须 readback；工具成功不等于交付完成。
- 主 Agent 默认端到端负责 context、授权、执行与验收；optional bounded worker 只在 scope 清晰且可独立验收时使用。
