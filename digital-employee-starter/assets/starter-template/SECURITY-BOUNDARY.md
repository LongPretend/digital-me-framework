# Security Boundary

## Package 不包含

- 真实 Persona、Master Context、private source。
- SeaTalk 原文、邮件原文、transcript、录音和附件正文。
- API key、token、credential、OAuth client。
- 本机 OpenViking workspace、queue database、LOCK、state/cache。
- 本地 MCP 配置。
- 个人 GitHub remote、Team GitLab remote、Team OpenViking endpoint。

## 本地状态

状态目录默认是：

```text
~/Library/Application Support/Digital Me/state-v4/
```

SQLite 只保存：

- skill metadata 和 checksum。
- proposal 状态和 dedup key。
- run metadata。
- index metadata 和 FTS5 内容索引。
- session、turn、recall candidate 和 hydration checksum。
- exact-turn distillation receipt 和 proposal lifecycle。
- Session Memory 开启后经过整条敏感匹配过滤的 user / assistant 文本 buffer。
- source checksum 和 version。

Local Index 只索引脱敏 workspace 路径；默认排除 `private/raw-materials`、`private/transcripts`、`private/recordings`、`private/credentials`、`.git` 和临时目录。

Core-only 不写 Session Memory message。Capture 必须先启用并验证 Optional OpenViking；system、developer、tool、附件、raw chat/email/transcript、token 和 credential 整条丢弃。

## 外部写入

- Core 安装只写本地。
- OpenViking 安装只写本机 runtime。
- Team GitLab push、Merge Request、Team OpenViking ingest 和任何生产写入都需要用户明确确认。
