# OmniDuplex 项目协作规则

## 管理控制台

- 设计、实现、修改或评审控制台页面、组件、原型、主题、交互及视觉测试时，必须先读取并使用 [.agents/skills/omniduplex-frontend-design/SKILL.md](.agents/skills/omniduplex-frontend-design/SKILL.md)。即使没有自动匹配到 Skill，也按该文件执行。只改语音客户端 webui/、推理服务或后端时不触发。
- 先核对 docs/CONSOLE.md 的角色和功能边界，再查设计档案中对应页面、状态及窄屏稿。新需求与存档不一致时遵循用户本次要求，更新相关规范。
- 控制台共享组件和主题入口位于 console/src/ui/。业务页面通过该入口使用组件，新增通用行为先补共享实现与示例。禁止在页面复刻组件、复制主题文件或硬编码配色与间距。
- 交付前在 console/ 执行 npm run verify。环境安装、截图基线和例外处理见 [console/README.md](console/README.md)。检查差异后才能更新基线，不能用批量覆盖截图掩盖失败。提交说明列出实际测试范围和未验证项。
