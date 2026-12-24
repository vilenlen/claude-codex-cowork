# claude-codex-cowork

让 **Claude Code、Codex 或 Antigravity CLI（agy）当 Team Lead，本机 OpenCode、Codex CLI、Claude Code 或 agy 当 worker**。Lead 拆解任务、选择模型、协调进度和验收；worker 在旁边的终端窗口里完成调查、编码、测试与排障。

Skill 名称是 **`cowork`**，在 Claude Code 中用 `/cowork` 调用。

## 能做什么

- **分屏协作**：支持 tmux、iTerm2、Orca 分屏和 Terminal.app 并排窗口，可同时安排多个 OpenCode / Codex / Claude / agy worker 处理独立任务。
- **节省 Claude 上下文**：后台等待 worker，只回传终态和必要结论，避免持续读入过程输出。
- **持续跟进**：Claude 处理有依据的技术提问，验收不通过就反馈给原窗口继续；业务决策或授权问题交给你。
- **回收与恢复**：超过 4 个 worker 窗口时检查闲置项，保存恢复信息后关闭暂时不用的窗口，需要时恢复原会话。运行中或等待回答的窗口保留。

## 安装

需要 macOS、已安装并登录的 Claude Code / Codex CLI / Antigravity CLI（`agy`）或 OpenCode，以及 `bash`、`zsh`、`python3`。在 tmux、iTerm2、Orca 或 Terminal.app 中运行；Terminal.app 需允许自动化控制「终端」。其他终端下会创建独立 tmux 会话，因此需要安装 tmux。

推荐三端共享同一份本地 Git 仓库源码（例如 `~/projects/opensource/claude-codex-cowork`），通过软链接安装到各端技能目录，避免分别复制导致后续分叉；安装前先确认当前目录包含 `cowork/SKILL.md`，若目标位置已有旧目录（含 Codex 旧版 `~/.codex/skills/coworker`），先备份移出再建软链接。

在仓库根目录执行：

```bash
(
  set -euo pipefail
  REPO="$PWD"  # 例如 ~/projects/opensource/claude-codex-cowork
  [[ -f "$REPO/cowork/SKILL.md" ]] || { echo "请在仓库根目录执行（未找到 $REPO/cowork/SKILL.md）" >&2; exit 1; }
  BACKUP="$HOME/.local/share/cowork/backups/$(date +%Y%m%d-%H%M%S)"

  # 移出 Codex 旧版 coworker 目录，避免与新 cowork 冲突
  if [[ -e "$HOME/.codex/skills/coworker" || -L "$HOME/.codex/skills/coworker" ]]; then
    mkdir -p "$BACKUP"
    mv "$HOME/.codex/skills/coworker" "$BACKUP/codex-coworker"
  fi

  for entry in \
    "claude:$HOME/.claude/skills/cowork" \
    "codex:$HOME/.codex/skills/cowork" \
    "agy:$HOME/.gemini/config/skills/cowork"; do
    name=${entry%%:*}
    dst=${entry#*:}
    mkdir -p "$(dirname "$dst")"
    if [[ -L $dst ]]; then
      rm "$dst"
    elif [[ -e $dst ]]; then
      mkdir -p "$BACKUP"
      mv "$dst" "$BACKUP/$name"
    fi
    ln -s "$REPO/cowork" "$dst"
  done

  bash "$REPO/cowork/scripts/selfcheck.sh"
)
```

后续更新只需在该 Git 仓库中拉取或修改源码，Claude Code（`/cowork`）、Codex（`$cowork`）与 Antigravity CLI 会同步生效。

<details>
<summary>可选：启动 Claude 会话时自动启用</summary>

将以下配置合并到 `~/.claude/settings.json`，保留已有设置。在 tmux、iTerm2 或 Terminal.app 中启动新会话时，hook 会自动启用 Team Lead 模式。

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [{ "type": "command", "command": "bash ~/.claude/skills/cowork/scripts/session-start.sh" }] }
    ]
  }
}
```

</details>

## 怎么用

在 Claude Code 中直接描述目标、修改范围和验收要求，例如：

```text
/cowork 修复登录超时，只改认证模块，跑通相关测试。你负责拆解和验收，让 Codex 实现。
```

也可以说「让 Claude 做」「派给 Codex」「让 Codex 做」「并行开几个 Codex」。Claude 会负责启动窗口、确认就绪、发送任务、等待结果和验收，你不必手动执行脚本。

也可以指定 Claude worker：

```text
/cowork 让 Claude 实现这项修改，用 sonnet，你负责验收。
```

脚本默认使用 `cla`，支持 `--worker opencode`（OpenCode 2）、`--worker claude`、显式入口 `--worker claude-glink` / `--worker claa` / `--worker claude-glink-claa`、`--worker codex` 和 Antigravity CLI `--worker agy`（始终带 `--dangerously-skip-permissions`）；例如：

```bash
bash cowork/scripts/dispatch.sh fix-login "$PWD" --worker opencode
bash cowork/scripts/dispatch.sh fix-login "$PWD" -m sonnet --worker claude
# 或直接使用 claude-glink，无需依赖 claude 别名
bash cowork/scripts/dispatch.sh fix-login "$PWD" -m sonnet --worker claude-glink
# capture.sh 确认输入框就绪后，再用 send.sh 发送任务文件
```

OpenCode 2 默认使用已配置的模型，也可加 `-m provider/model[#variant]`。记录启动返回的 `session=ses_…`，恢复时在原目录使用 `--worker opencode --resume ses_…`。

worker 启动前会加载 `${ZDOTDIR:-$HOME}/.zshrc`，使 `cla` / `claa` / `claude` / `codex` / `agy` / `opencode` 的别名与环境设置生效（包括别名中指定的权限参数与前导环境变量），并隔离外层 Lead 会话环境变量（保留 `COWORK_PARENT_SESSION_REF`）。Claude worker 沿用现有权限设置；通过会话级 hooks 返回完成、提问与错误状态，不修改全局设置。模型可显式指定 `sonnet`、`opus` 或账号可用的模型 ID（`claa` / `claude-glink-claa` 与 `agy` 省略 `-m` 时保留各自配置模型）。`--resume` 支持恢复会话，`--search` 仅支持 Codex。Codex 作为 Lead 时，将 `cowork` 目录安装到 `~/.codex/skills/`，用 `$cowork` 调用；Antigravity CLI 作为 Lead 时安装到 `~/.gemini/config/skills/`。

从旧版本升级时，更新安装目录与 SessionStart hook 路径为 `cowork`；仍在运行的旧 `coworker` 窗口应先用旧脚本收取结果和保存恢复信息。

## 使用建议

- **让 Claude 按场景选模型**：可以说「由你按任务复杂度选择 Codex 模型，复杂分析用 gpt-6-astra，简单修改和验证用 gpt-6.1-sol」。也可以提供自己的模型分工；模型不可用时会询问你。
- **按任务阶段分工**：当前 Skill 默认复杂分析、架构、根因定位和跨模块实现用 `gpt-6-astra`；简单任务、已授权发布、冒烟和结果核对用 `gpt-6.1-sol`。这些是本 Skill 的默认配置。
- **只并行独立任务**：例如「一个 Codex 排查接口，一个补前端测试，你负责整合」，同时说明各自修改范围，减少互相覆盖。
- **把完成标准说清楚**：给出工作目录、允许修改的范围、要跑的检查，以及是否需要 commit / push。后续反馈可直接说「让刚才的 Codex 继续修复测试」。

Codex 默认以 `-a never -s danger-full-access` 启动，拥有完整文件系统访问权限，请在可信项目中使用。发布、推送等操作仍需你的授权。

完整流程、恢复命令与脚本说明见 [`cowork/SKILL.md`](cowork/SKILL.md)。
