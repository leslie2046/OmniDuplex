# 2.0 技术规划与项目入口

开发计划、进度及人工验收请查看 GitHub Project [OmniDuplex Development](https://github.com/users/leslie2046/projects/1) 和关联 Issues。访问受阻时按 [协作规则](../AGENTS.md) 报告。

[全部开发计划](https://github.com/users/leslie2046/projects/1/views/1) · [开发进度看板](https://github.com/users/leslie2046/projects/1/views/6) · [人工验收看板](https://github.com/users/leslie2046/projects/1/views/7) · [2.0 Roadmap](https://github.com/users/leslie2046/projects/1/views/4) · [冻结任务](https://github.com/users/leslie2046/projects/1/views/5)

Project 为私有项目。公开的 [仓库 Issues](https://github.com/leslie2046/OmniDuplex/issues) 保留任务范围、依赖与验证证据。请分别读取「开发状态」与「验收状态」，不要根据默认 Status 或 Issue 是否关闭推断验收结果。

## 2.0 实施顺序

P0 源码审计与基线 → P1 原生生命周期 → P2 同一运行时全级联分流 → P3 并发隔离 → P4 异构实例与资源调度 → P5 协议职责迁移 → P6 Envoy 网关 → P7 控制面适配 → P8 部署迁移 → P9 验收与放量。

阶段编号不表示优先级。Python Relay 保留为迁移对照与回滚入口。共享流量须先通过 P3 实机隔离验证。网关灰度仅面向新连接，已升级会话不改派。双向流式 TTS 分别验证文本追加、音频流式输出和模型级增量推理。

## 技术文档

- [目标架构](ARCHITECTURE.md#20-目标架构与边界) · [源码审计](P0-AUDIT.md) · [部署与回退](DEPLOYMENT.md)
- [验证矩阵](VALIDATION.md#20-验证矩阵) · [P3 并发隔离](VALIDATION.md#p3-并发隔离) · [TTS 实机验收](API_TTS.md#实机验收)
- [控制台边界](CONSOLE.md) · [流式 ASR 实验](../REALTIME_ASR.md) · [文档索引](README.md)
