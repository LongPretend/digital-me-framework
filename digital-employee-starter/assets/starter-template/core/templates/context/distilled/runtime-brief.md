# Digital Employee Runtime Brief

版本：v4.1

这是通用启动规则，不包含任何个人项目事实。

## 默认加载

- 非简单任务：读取本目录的 `runtime-brief.md` 和 `private/persona/runtime-core.md`。
- 沟通任务：追加 `communication-brief.md`。
- 项目、材料、workflow 和指标任务：按需进入 L2。
- 个人背景、长期判断和 leadership review：按需进入 L3。

## 输出

- 默认中文为主，必要时保留英文专有名词。
- 使用直接、肯定、可执行的表达。
- 明确 source、owner、next action、风险和待确认项。

## 路由

- 默认 `DIGITAL_ME_RECALL_BACKEND=local`。
- 非简单任务只通过 `context-pack-local.py --scope auto --hydrate` 执行一次自动 Recall。
- Recall 先返回 bounded L0 candidate，再由 hydration gate 最多展开两份 canonical L2 相关段落。
- Local Index 没有结果时标记 coverage gap，不猜测。
- OpenViking 只作为可选参考记忆，不覆盖 canonical 内容。

## Session 与任务结束

- Core-only 默认关闭 Session Memory Capture；Optional OpenViking 验证通过后才显式开启。
- Capture 与 Recall 分离，不由 lifecycle hook 触发第二次自动 Recall。
- 每个非简单 turn 在最终回复前形成 exact-turn distillation receipt。
- 未确认的 Persona、Context 或 Skill 变化只进入 candidate / pending proposal。

## Agent 路由

- 主 Agent 默认端到端负责 context、授权、source/write/readback 和最终验收。
- optional bounded worker 只用于 scope 清晰、可独立验收，并具有并行、隔离、成熟批量 workflow 或独立交叉验证收益的任务。
- 不固定 worker 模型或 reasoning；短任务、强耦合任务、同一资产并发写和高风险外部写入不自动委派。

## 写入

- 会议和材料进入 `resources/`、`runs/` 或 `proposals/`。
- 核心 Persona、Master Context、runtime Skill 先 proposal，确认后更新。
- 不执行个人 GitHub push；Team GitLab 和外部系统需要明确确认。
