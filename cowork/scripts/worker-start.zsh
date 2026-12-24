#!/usr/bin/env zsh
# Load the same environment and aliases as the user's terminal before parsing the worker command.
unset COWORK_ALLOW_NESTED
if [[ -z ${COWORK_PARENT_SESSION_REF:-} ]]; then
  if [[ -n ${CODEX_THREAD_ID:-} ]]; then
    export COWORK_PARENT_SESSION_REF="codex:${CODEX_THREAD_ID}"
  elif [[ -n ${CLAUDE_CODE_SESSION_ID:-} ]]; then
    export COWORK_PARENT_SESSION_REF="claude:${CLAUDE_CODE_SESSION_ID}"
  elif [[ -n ${ANTIGRAVITY_CONVERSATION_ID:-} ]]; then
    export COWORK_PARENT_SESSION_REF="agy:${ANTIGRAVITY_CONVERSATION_ID}"
  fi
fi
# Isolate worker processes from inherited outer harness session identifiers.
unset CODEX_THREAD_ID CODEX_TOOL_CALL_ID \
  CLAUDE_CODE_SESSION_ID CLAUDE_CODE_MESSAGING_SOCKET \
  ANTIGRAVITY_CONVERSATION_ID ANTIGRAVITY_ROOT_CONVERSATION_ID \
  ANTIGRAVITY_APP_DATA_DIR ANTIGRAVITY_EXECUTABLE_DATA_DIR \
  ANTIGRAVITY_TRAJECTORY_ID ANTIGRAVITY_PROJECT_ID \
  ANTIGRAVITY_LS_ADDRESS ANTIGRAVITY_AGENT
export COWORK_WORKER=1
if [[ -f ${ZDOTDIR:-$HOME}/.zshrc ]]; then
  source "${ZDOTDIR:-$HOME}/.zshrc" || exit $?
fi
export COWORK_WORKER=1
case $1 in
  cla|claa|claude|claude-glink|claude-glink-claa) unset CLAUDECODE ;;
  codex|agy|opencode) ;;
  *) print -u2 'expected cla, claa, codex, claude, claude-glink, claude-glink-claa, agy or opencode'; exit 2 ;;
esac
cowork_worker=$1
shift
# shortcut: inspect literal flags in direct wrappers only; dynamic/conditional wrappers need explicit handling.
# Prefer the alias, matching invocation below; otherwise inspect the function without executing it.
if [[ $cowork_worker == codex && ${aliases[codex]:-${functions[codex]}} == *(--yolo|--dangerously-bypass-approvals-and-sandbox)* ]]; then
  cowork_args=()
  while (( $# )); do
    case $1 in
      -a|-s) shift 2 ;;
      *) cowork_args+=("$1"); shift ;;
    esac
  done
  set -- "${cowork_args[@]}"
fi
# agy always runs with --dangerously-skip-permissions: add it unless the user's wrapper already passes it.
if [[ $cowork_worker == agy && ${aliases[agy]:-${functions[agy]}} != *--dangerously-skip-permissions* ]]; then
  set -- --dangerously-skip-permissions "$@"
fi
# Resolve the trusted user alias explicitly: zsh suppresses alias expansion after exec.
# Arguments remain positional parameters, never shell source (even quotes or $()).
cowork_cmd=${aliases[$cowork_worker]:-$cowork_worker}
# exec cannot take leading VAR=value assignments (e.g. proxy env in an alias); route those through env.
[[ $cowork_cmd =~ '^[A-Za-z_][A-Za-z0-9_]*=' ]] && cowork_cmd="env $cowork_cmd"
eval "exec $cowork_cmd \"\$@\""
