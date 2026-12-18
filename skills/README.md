# 更夫标准 Skill 包

三个面向 AI Agent（Claude Code / Cursor / ZCode / 通用 Agent）的更夫（Gengfu）
操作技能，与 `gengfu_mcp/` MCP Server 配套使用（Skill 提供"怎么做"，MCP 提供"能做啥"）。

| Skill | 用途 | 触发场景 |
| --- | --- | --- |
| `gengfu-onboard` | 10 分钟接入：告警源 + IM 渠道 + 通知工作流 + 测试告警 | "接入更夫 / 配置告警通知 / 首次使用" |
| `gengfu-triage` | 值班故障排查 SOP（告警→Incident→现场→值班/MTTA→四段式结论） | "告警了 / 出故障了 / 值班应急" |
| `gengfu-workflow-author` | 工作流 YAML 与 CEL 专家规范（渠道差异/oncall 函数/升级模板/SSRF） | "写/改告警工作流、排查工作流报错" |

## 安装到各客户端

### Claude Code

```bash
# 项目级（推荐，随仓库走）
mkdir -p .claude/skills
cp -r skills/gengfu-onboard skills/gengfu-triage skills/gengfu-workflow-author .claude/skills/
# 或个人全局：~/ .claude/skills/ 同样复制三个目录
```

### Cursor

把三个目录复制到项目 `.cursor/skills/`（或 `~/.cursor/skills/` 全局），
Cursor 会读取各 `SKILL.md` 的 frontmatter `name`/`description` 自动挂载。

### ZCode

```bash
# 项目级
mkdir -p .zcode/skills && cp -r skills/gengfu-* .zcode/skills/
# 个人全局
mkdir -p ~/.zcode/skills && cp -r skills/gengfu-* ~/.zcode/skills/
```

### 通用 Agent / Dify / 自研编排

`SKILL.md` 是带 YAML frontmatter 的标准 Markdown（Anthropic Skill 规范）：
读取文件内容注入系统提示词即可，frontmatter 中的 `description` 用于意图路由。
无需任何运行时。

## 与 MCP Server 搭配

Skill 文中引用的工具名（`gengfu_query_alerts`、`gengfu_create_notification_workflow`
等 13 个）由 `gengfu_mcp/` 提供，配置见 `gengfu_mcp/README.md`：

```json
{
  "mcpServers": {
    "gengfu": {
      "command": "python",
      "args": ["-m", "gengfu_mcp"],
      "cwd": "/path/to/keep",
      "env": { "GENGFU_API_URL": "http://localhost:8080", "GENGFU_API_KEY": "..." }
    }
  }
}
```

只装 Skill 不装 MCP 也能用：Agent 会按 SOP 直接调更夫 REST API（文中已给端点与参数）。
