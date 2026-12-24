#!/usr/bin/env bash
# Start an interactive worker split/window (auto-detected: tmux, else Orca, else iTerm2, else Terminal.app, else a detached tmux session); send the task separately after checking readiness.
# Usage: dispatch.sh <task-name> <project-dir> [-m <model>] [--effort <low|medium|high|xhigh>] [--worker cla|claa|codex|claude|claude-glink|claude-glink-claa|agy|opencode] [--search] [--resume <session-ID>]
set -euo pipefail
[[ $# -ge 2 ]] || { echo "usage: $0 <task-name> <project-dir> [-m <model>] [--worker cla|claa|codex|claude|claude-glink|claude-glink-claa|agy|opencode] [--search] [--resume <session-ID>]" >&2; exit 2; }
name=$1 dir=$2; shift 2
[[ $name =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad task name: $name" >&2; exit 2; }
[[ -d $dir ]] || { echo "missing project dir" >&2; exit 2; }
model= search= resume= effort= worker=cla
here=$(cd "$(dirname "$0")" && pwd)
while [[ $# -gt 0 ]]; do
  case $1 in
    -m)
      [[ $# -ge 2 && -n $2 && $2 != -* ]] || { echo "-m requires a model" >&2; exit 2; }
      model=$2; shift 2 ;;
    --worker)
      [[ $# -ge 2 && $2 =~ ^(cla|claa|codex|claude|claude-glink|claude-glink-claa|agy|opencode)$ ]] || { echo "--worker requires cla|claa|codex|claude|claude-glink|claude-glink-claa|agy|opencode" >&2; exit 2; }
      worker=$2; shift 2 ;;
    --search) search=1; shift ;;
    --effort)
      [[ $# -ge 2 && $2 =~ ^(minimal|low|medium|high|xhigh)$ ]] || { echo "--effort requires minimal|low|medium|high|xhigh" >&2; exit 2; }
      effort=$2; shift 2 ;;
    --resume)
      [[ $# -ge 2 && -n $2 ]] || { echo "--resume requires a session ID" >&2; exit 2; }
      resume=$2; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
entry=$worker
if [[ $worker == opencode ]]; then
  [[ -z $resume || $resume =~ ^ses_[a-zA-Z0-9_-]+$ ]] || { echo "bad OpenCode session ID" >&2; exit 2; }
  [[ -z $search && -z $effort ]] || { echo "OpenCode supports -m provider/model[#variant] only" >&2; exit 2; }
elif [[ -n $resume ]]; then
  [[ $resume =~ ^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$ ]] || { echo "bad session UUID: $resume" >&2; exit 2; }
fi
[[ $worker == codex || $worker == agy || $worker == opencode ]] || worker=claude
if [[ $worker == codex ]]; then
  [[ -n $model ]] || { echo "explicit -m <model> is required for codex" >&2; exit 2; }
elif [[ $worker != opencode ]]; then
  # agy and claa without -m keep the model saved by their own config (/model).
  [[ $worker == agy || $entry == claa || $entry == claude-glink-claa ]] || model=${model:-opus}
  [[ -z $search ]] || { echo "--search is Codex-only; Claude and agy use their configured web tools" >&2; exit 2; }
  [[ $effort != minimal ]] || { echo "$worker does not support minimal effort" >&2; exit 2; }
fi
if [[ ${COWORK_WORKER:-} == 1 && ${COWORK_ALLOW_NESTED:-} != 1 ]]; then
  echo "refusing to dispatch from inside a cowork worker (COWORK_WORKER=1); set COWORK_ALLOW_NESTED=1 only when explicitly authorized" >&2
  exit 2
fi
command -v zsh >/dev/null || { echo "zsh not found" >&2; exit 1; }
# A fresh launch record avoids stale results when a terminal reuses a pane/tty ID.
base=${TMPDIR:-/tmp}/cowork
mkdir -p "$base"
launch=$(mktemp -d "$base/launch.XXXXXXXX")
if [[ $worker == codex ]]; then
  cmd='codex'
  [[ -z $resume ]] || cmd+=' resume'
  printf -v cmd '%s -a never -s danger-full-access -m %q' "$cmd" "$model"
  [[ -z $search ]] || cmd+=' --search'
  [[ -z $effort ]] || cmd+=" -c model_reasoning_effort=$effort"
  [[ -z $resume ]] || cmd+=" $resume"
elif [[ $worker == opencode ]]; then
  session_id=$(python3 -I "$here/opencode_session.py" "$dir" "$resume" "$model")
  printf '%s\n' "$session_id" > "$launch/session"
  printf -v cmd 'opencode --session %q' "$session_id"
  printf 'session=%s\n' "$session_id"
elif [[ $worker == agy ]]; then
  # agy loads .agents/hooks.json from every workspace dir, so --add-dir wires the turn events without touching user config.
  mkdir "$launch/.agents"
  python3 -I "$here/claude-events.py" agy-hooks "$launch" > "$launch/.agents/hooks.json"
  printf -v cmd 'agy --add-dir %q' "$launch"
  [[ -z $model ]] || printf -v cmd '%s --model %q' "$cmd" "$model"
  [[ -z $effort ]] || cmd+=" --effort $effort"
  [[ -z $resume ]] || cmd+=" --conversation $resume"
else
  python3 -I "$here/claude-events.py" settings "$launch" > "$launch/settings.json"
  # Disable interactive AskUserQuestion menus in worker panes so questions come back as normal text on Stop.
  printf -v cmd '%s' "$entry"
  [[ -z $model ]] || printf -v cmd '%s --model %q' "$cmd" "$model"
  printf -v cmd '%s --settings %q --disallowedTools AskUserQuestion' "$cmd" "$launch/settings.json"
  [[ -z $effort ]] || cmd+=" --effort $effort"
  [[ -z $resume ]] || cmd+=" --resume $resume"
fi
record() {
  rm -f "$base/$pane.sent" "$base/$pane.rollout" "$base/$pane.seen" "$base/$pane.last.md"
  printf '%s\n%s\n' "$worker" "$launch" > "$base/$pane.worker"
}
# Resolve aliases only after loading .zshrc in the worker shell.
printf -v shcmd 'exec zsh %q %s' "$here/worker-start.zsh" "$cmd"
hint='Check this pane with scripts/capture.sh <pane>, then use scripts/send.sh <pane> <prompt-file>.'

if [[ -z ${TMUX:-} && ${TERM_PROGRAM:-} == Orca && -n ${ORCA_TERMINAL_HANDLE:-} ]]; then
  printf -v line 'cd %q && %s' "$dir" "$shcmd"
  pane=$("$(dirname "$0")/orca.sh" split "$ORCA_TERMINAL_HANDLE" "$name" "$line")
  record
  printf 'pane=%s\n%s\n' "$pane" "$hint"
  exit 0
fi
if [[ -z ${TMUX:-} && -n ${ITERM_SESSION_ID:-} ]]; then
  printf -v line 'cd %q && %s' "$dir" "$shcmd"
  pane=$("$(dirname "$0")/iterm.sh" split "${ITERM_SESSION_ID#*:}" "$name" "$line")
  record
  printf 'pane=%s\n%s\n' "$pane" "$hint"
  exit 0
fi
if [[ -z ${TMUX:-} && ${TERM_PROGRAM:-} == Apple_Terminal ]]; then
  printf -v line 'cd %q && %s' "$dir" "$shcmd"
  pane=$("$(dirname "$0")/terminal.sh" split "$name" "$line")
  record
  printf 'pane=%s\n%s\n' "$pane" "$hint"
  exit 0
fi
command -v tmux >/dev/null || { echo "requires tmux, iTerm2, Terminal.app or an Orca terminal handle" >&2; exit 1; }
if [[ -n ${TMUX:-} ]]; then
  lead=${TMUX_PANE:?}
  win=$(tmux display -p -t "$lead" '#{window_id}')
  if [[ $(tmux list-panes -t "$win" | wc -l) -eq 1 ]]; then
    pane=$(tmux split-window -h -d -P -F '#{pane_id}' -t "$lead" -c "$dir" "$shcmd")
  else
    last=$(tmux list-panes -t "$win" -F '#{pane_id}' | tail -1)
    pane=$(tmux split-window -v -d -P -F '#{pane_id}' -t "$last" -c "$dir" "$shcmd")
  fi
  tmux set -w -t "$win" main-pane-width 50% \; select-layout -t "$win" main-vertical >/dev/null
else
  session="$worker-$name"
  pane=$(tmux new-session -d -P -F '#{pane_id}' -s "$session" -c "$dir" "$shcmd")
  printf 'attach: tmux attach-session -t %q\n' "$session"
fi
tmux select-pane -t "$pane" -T "$worker:$name"
tmux set-option -p -t "$pane" @cowork "$name"
[[ -z ${ANTIGRAVITY_CONVERSATION_ID:-} ]] || tmux set-option -p -t "$pane" @cowork_owner "$ANTIGRAVITY_CONVERSATION_ID"
record
printf 'pane=%s\n%s\n' "$pane" "$hint"
