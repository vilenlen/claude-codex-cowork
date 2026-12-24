#!/usr/bin/env bash
# Self-check for available backends: opens raw-tty panes (no model calls) and asserts byte fidelity, capture and guards.
set -euo pipefail
S=$(cd "$(dirname "$0")" && pwd)
expect_dispatch_error() {
  local status=0
  COWORK_WORKER= COWORK_ALLOW_NESTED= bash "$S/dispatch.sh" selfcheck "$S" -m selfcheck "$@" >/dev/null 2>&1 || status=$?
  [[ $status -eq 2 ]] || { echo "FAIL: dispatch accepted invalid arguments or failed outside validation: $* (exit $status)" >&2; exit 1; }
}
expect_dispatch_error --resume invalid-uuid
expect_dispatch_error --resume
expect_dispatch_error --unknown
python3 -I "$S/test_workers.py"

D=$(mktemp -d); P=; ts="cw-selfcheck-$$"
# Route the close to the pane's own backend: iterm.sh speaks AppleScript and would launch
# iTerm2 itself just to fail on a non-iTerm pane id.
trap 'if [[ -n $P ]]; then case $P in term_[-0-9A-Fa-f]*) "$S/orca.sh" close "$P" >/dev/null 2>&1 ;; ttys[0-9]*) "$S/terminal.sh" close "$P" >/dev/null 2>&1 ;; *) "$S/iterm.sh" close "$P" >/dev/null 2>&1 ;; esac; fi; tmux kill-session -t "$ts" 2>/dev/null || true; rm -rf "$D"' EXIT
python3 -I - "$D/p.txt" <<'PY'
import sys
open(sys.argv[1], 'w', encoding='utf-8').write(''.join('行%05d "q" `bt` $(x) \\n | & ;\n' % i for i in range(2000)))
PY
compare() { python3 -I - "$D/p.txt" "$1" <<'PY'
import sys
want, got = (open(f, 'rb').read() for f in sys.argv[1:3])
assert got.endswith(b'\r'), 'Enter missing'
# Terminal.app pairs the paste with its own do-script Return before the delayed Enter,
# so any number of trailing CRs may follow the paste before the payload itself.
got = got.rstrip(b'\r')
if got.startswith(b'\x1b[200~'): got = got[6:]
if got.endswith(b'\x1b[201~'): got = got[:-6]
assert got.replace(b'\r\n', b'\n').replace(b'\r', b'\n') == want, 'payload differs'
PY
}

python3 -I - "$S" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
from wait import scan
ev = lambda ts, t, turn, **k: json.dumps({"timestamp": ts, "type": "event_msg", "payload": {"type": t, "turn_id": turn, **k}})
ri = lambda ts, t, **k: json.dumps({"timestamp": ts, "type": "response_item", "payload": {"type": t, **k}})
ask = lambda ts, name, cid: ri(ts, "function_call", name=name, call_id=cid, arguments='{"questions":[{"question":"db?"}]}')
old = [ev("T1", "task_started", "a"), ev("T2", "task_complete", "a", last_agent_message="old")]
b = [ev("T3", "task_started", "b")]
assert scan(old, "T3") is None, "earlier turn must not count"
assert scan(old + b, "T3") is None, "running turn"
assert scan(old + b + [ev("T4", "task_complete", "b", last_agent_message="new")], "T3") == ("completed", "new")
assert scan(old + b + [ev("T4", "turn_aborted", "b")], "T3") == ("aborted", "")
assert scan(old + b + ['{"partial'], "T3") is None, "partial line"
# Mid-turn answer: the marker moves past the turn start, the turn's end must still count.
assert scan(b + [ev("T6", "task_complete", "b", last_agent_message="x")], "T5") == ("completed", "x")
st = scan(b + [ask("T4", "request_user_input", "c1")], "T3")
assert st[0] == "needs_input" and json.loads(st[1])["kind"] == "blocking", st
assert scan(b + [ask("T4", "request_user_input", "c1")], "T3", {"c1"}) is None, "already reported"
assert scan(b + [ask("T4", "request_user_input", "c1"), ri("T5", "function_call_output", call_id="c1", output="{}")], "T3") is None, "answered"
assert json.loads(scan(b + [ask("T4", "request_user_input_async", "c2")], "T3")[1])["kind"] == "async"
assert scan(b + [ask("T4", "request_user_input_async", "c2"), ri("T5", "function_call_output", call_id="c2", output="ok"), ri("T6", "message", role="user")], "T3") is None, "async answered by message"
assert scan(b + [ask("T4", "request_user_input", "c3"), ri("T5", "message", role="user")], "T3")[0] == "needs_input", "message does not answer a menu"
assert scan(b + [ask("T4", "send_message_to_user_async", "c4"), ev("T5", "task_complete", "b", last_agent_message="done")], "T3") == ("completed", "done")
PY

wait_for_file() {
  local path=$1
  # A newly split pane's interactive shell can finish loading .zshrc seconds later.
  for _ in $(seq 40); do
    if [[ -e $path ]]; then return 0; fi
    sleep 0.5
  done
  echo "FAIL: worker command never started ($path)" >&2
  return 1
}

if [[ -n ${ITERM_SESSION_ID:-} && -z ${TMUX:-} ]]; then
  lead=${ITERM_SESSION_ID#*:}
  rm -f "$D/r.bin"
  P=$("$S/iterm.sh" split "$lead" selfcheck "stty raw -echo; cat > $D/r.bin")
  wait_for_file "$D/r.bin"
  "$S/iterm.sh" send "$P" "$D/p.txt" >/dev/null
  sleep 3
  compare "$D/r.bin"
  [[ $("$S/iterm.sh" info "$P") == selfcheck\|* ]] || { echo "FAIL tag" >&2; exit 1; }
  # The lead-rejection checks need a lead that is not itself a cowork pane: a cowork-spawned
  # lead (selfcheck run from a worker window) is a real worker, and sending would type the
  # payload into that live agent and close would kill the lead window.
  if [[ -n $("$S/iterm.sh" info "$lead" | cut -d'|' -f1) ]]; then
    echo "note: lead is itself a cowork pane; skipping lead-rejection checks" >&2
  else
    if "$S/send.sh" "$lead" "$D/p.txt" >/dev/null 2>&1; then echo "FAIL: send accepted non-worker" >&2; exit 1; fi
    if "$S/iterm.sh" close "$lead" >/dev/null 2>&1; then echo "FAIL: close accepted non-worker" >&2; exit 1; fi
  fi
  "$S/capture.sh" "$P" 5 >/dev/null
  "$S/iterm.sh" close "$P" >/dev/null; P=
  echo "iterm2 ok"
fi

if [[ -z ${TMUX:-} && ${TERM_PROGRAM:-} == Apple_Terminal ]]; then
  rm -f "$D/r.bin"
  P=$("$S/terminal.sh" split selfcheck "stty raw -echo; cat > $D/r.bin")
  wait_for_file "$D/r.bin"
  [[ $("$S/terminal.sh" info "$P") == selfcheck\|* ]] || { echo "FAIL tag" >&2; exit 1; }
  "$S/send.sh" "$P" "$D/p.txt" >/dev/null 2>&1 && { echo "FAIL: send accepted non-codex job" >&2; exit 1; }
  "$S/terminal.sh" send "$P" "$D/p.txt" >/dev/null
  sleep 3
  compare "$D/r.bin"
  "$S/capture.sh" "$P" 5 >/dev/null
  tty=$(ps -o tty= -p $$ | tr -d ' ')
  # Same as the iTerm lead check: a cowork-spawned Terminal lead is a worker itself, so the
  # close-rejection check doesn't apply (a successful close would kill the lead).
  if [[ -n $tty && $tty != '??' && ! -f "$tags/$tty" ]] && "$S/terminal.sh" close "$tty" >/dev/null 2>&1; then echo "FAIL: close accepted non-worker" >&2; exit 1; fi
  "$S/terminal.sh" close "$P" >/dev/null; P=
  echo "terminal ok"
fi

if [[ -z ${TMUX:-} && ${TERM_PROGRAM:-} == Orca && -n ${ORCA_TERMINAL_HANDLE:-} ]]; then
  rm -f "$D/r.bin"
  P=$("$S/orca.sh" split "$ORCA_TERMINAL_HANDLE" selfcheck "stty raw -echo; cat > $D/r.bin")
  mkdir -p "${TMPDIR:-/tmp}/cowork"
  printf 'codex\n\n' > "${TMPDIR:-/tmp}/cowork/$P.worker"
  wait_for_file "$D/r.bin"
  [[ $("$S/orca.sh" info "$P") == codex\|* ]] || { echo "FAIL tag" >&2; exit 1; }
  "$S/orca.sh" send "$P" "$D/p.txt" >/dev/null
  sleep 3
  # An argv-payload backend drops the file's trailing newlines; Enter arrives as CR.
  python3 -I - "$D/p.txt" "$D/r.bin" <<'PY'
import sys
want, got = (open(f, 'rb').read() for f in sys.argv[1:3])
assert got.endswith(b'\r'), 'Enter missing'
got = got[:-1]
if got.startswith(b'\x1b[200~'): got = got[6:]
if got.endswith(b'\x1b[201~'): got = got[:-6]
norm = lambda b: b.replace(b'\r\n', b'\n').replace(b'\r', b'\n').rstrip(b'\n')
assert norm(got) == norm(want), 'payload differs'
PY
  # Same as the iTerm lead check: a cowork-spawned Orca lead has its own .worker record, so the
  # lead-rejection checks don't apply (sending would type the payload into that live agent).
  if [[ -f "${TMPDIR:-/tmp}/cowork/$ORCA_TERMINAL_HANDLE.worker" ]]; then
    echo "note: lead is itself a cowork pane; skipping lead-rejection checks" >&2
  else
    if "$S/send.sh" "$ORCA_TERMINAL_HANDLE" "$D/p.txt" >/dev/null 2>&1; then echo "FAIL: send accepted non-worker" >&2; exit 1; fi
    if "$S/orca.sh" close "$ORCA_TERMINAL_HANDLE" >/dev/null 2>&1; then echo "FAIL: close accepted non-worker" >&2; exit 1; fi
  fi
  "$S/capture.sh" "$P" 5 >/dev/null
  "$S/orca.sh" close "$P" >/dev/null; P=
  echo "orca ok"
fi

if command -v tmux >/dev/null; then
  T=$(tmux new-session -d -P -F '#{pane_id}' -s "$ts" "stty raw -echo; exec cat > $D/t.bin")
  sleep 1
  if "$S/send.sh" "$T" "$D/p.txt" >/dev/null 2>&1; then echo "FAIL: send accepted untagged tmux pane" >&2; exit 1; fi
  tmux set-option -p -t "$T" @cowork selfcheck
  "$S/send.sh" "$T" "$D/p.txt" >/dev/null
  sleep 2
  compare "$D/t.bin"
  "$S/capture.sh" "$T" 5 >/dev/null
  tmux kill-session -t "$ts"
  echo "tmux ok"
fi
echo "selfcheck ok"
