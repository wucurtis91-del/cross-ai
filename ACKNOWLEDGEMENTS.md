# 致谢 / Acknowledgements

cross-ai 的设计参考了下面几个项目的思路。**没有复制它们的代码或提示词原文**，全部按自己的需要重新写过。

- [openai/codex-plugin-cc](https://github.com/openai/codex-plugin-cc)（Apache-2.0）：
  审查结果的 JSON 结构（严重程度、文件、起止行号、把握、改法）、「改动小就贴原文，大了让对方自己读」、
  后台任务（status / result / cancel）、用 `codex app-server` 的 `externalAgentConfig/import` 把 Claude Code 对话导入 Codex、
  用假的命令行做测试。
- [trailofbits/skills](https://github.com/trailofbits/skills) 的 second-opinion 插件（CC BY-SA 4.0）：
  把补丁当成待审查的数据而不是指令、「没审完」不能当成「没问题」、几家意见一致也不等于正确、
  Antigravity 命令行的几个坑、「用官方命令行，不用各家的 MCP 服务器」的教训。
- [padak/claude-code-kit](https://github.com/padak/claude-code-kit) 的 second-opinion 插件：
  按会话 ID 接着追问、几家同时问。

cross-ai 与 OpenAI、Anthropic、Google 都没有关系，也没有得到它们的背书。
cross-ai is not affiliated with or endorsed by OpenAI, Anthropic or Google.
