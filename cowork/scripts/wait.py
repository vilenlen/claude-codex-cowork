#!/usr/bin/env -S python3 -I
"""Block until the worker turn needs attention, then print ONE status line. Run in the background.

Usage: wait.py <pane-id> [timeout-seconds=3600]
Status: completed | aborted | needs_input | stalled | exited | timeout.
Details go to the file named by last=, never stdout: the final answer, the pending question (JSON) or the screen tail.
Signal: OpenCode sessions, Codex rollout logs or Claude/agy hook events; the pane is only peeked at (by this script, not the caller) once the log goes quiet.
"""
import json, os, re, subprocess, sys, tempfile, time
import importlib.util
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
POLL = 3
STALL = 120  # seconds of a silent log before peeking at the screen for an unlogged prompt
# Tools through which Codex asks the user mid-turn. Blocking ones show a menu (answer.sh); async ones take a message (send.sh).
ASK_TOOLS = {"request_user_input": "blocking", "request_user_input_async": "async", "send_message_to_user_async": "message"}


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def agy_is_busy(screen):
    """True while agy is actively generating or waiting on running background tasks/subagents."""
    return (
        "esc to cancel" in screen
        or bool(re.search(r"·\s*[1-9]\d*\s+task\(s\)\s*·\s*/tasks", screen))
        or bool(re.search(r"●\s*\[\d{2}:\d{2}:\d{2}\][^\n]*\brunning\b", screen))
    )


def pane_tty(pane):
    if re.fullmatch(r"%\d+", pane):
        return run("tmux", "display", "-p", "-t", pane, "#{pane_tty}") if pane in run("tmux", "list-panes", "-a", "-F", "#{pane_id}").split() else ""
    if re.fullmatch(r"term_[-0-9A-Fa-f]+", pane):
        return run(os.path.join(HERE, "orca.sh"), "tty", pane)
    if re.fullmatch(r"ttys\d+", pane):
        return run(os.path.join(HERE, "terminal.sh"), "tty", pane)
    return run(os.path.join(HERE, "iterm.sh"), "tty", pane)


def find_rollout(since, needle):
    """Codex opens its rollout log only while writing, so locate it by content: written after `since` and containing the prompt."""
    # ponytail: if two panes are sent an identical first line in the same second, the first match wins.
    root = os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "sessions")
    needle = json.dumps(needle, ensure_ascii=False)[1:-1]
    for d, _, files in os.walk(root):
        for f in files:
            path = os.path.join(d, f)
            if f.startswith("rollout-") and f.endswith(".jsonl") and os.path.getmtime(path) >= since:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if needle in fh.read():
                        return path


def scan(lines, sent, seen=()):
    """State of the newest turn: (status, detail), or None while it runs with nothing to report.

    A turn that ended before `sent` is stale (we are waiting for the next one); one that ends after it counts even if it
    started earlier, which is the case when a mid-turn answer was sent. Questions whose call_id is in `seen` were already
    reported and are not reported again.
    """
    turn = end = None
    asks = {}
    for line in lines:
        try:
            o = json.loads(line)
        except ValueError:
            continue  # partially written line; picked up on the next poll
        p, ts = o.get("payload") or {}, o.get("timestamp", "")
        kind = p.get("type")
        if o.get("type") == "event_msg":
            if kind == "task_started":
                turn, end, asks = p.get("turn_id"), None, {}
            elif turn and p.get("turn_id") == turn and kind == "task_complete":
                end = ("completed", p.get("last_agent_message") or "", ts)
            elif turn and p.get("turn_id") == turn and kind == "turn_aborted":
                end = ("aborted", "", ts)
        elif o.get("type") == "response_item" and turn and not end:
            if kind == "function_call" and p.get("name") in ASK_TOOLS:
                try:
                    args = json.loads(p.get("arguments") or "{}")
                except ValueError:
                    args = p.get("arguments")
                asks[p.get("call_id")] = {"kind": ASK_TOOLS[p["name"]], "call_id": p.get("call_id"), **(args if isinstance(args, dict) else {"arguments": args})}
            elif kind == "function_call_output" and asks.get(p.get("call_id"), {}).get("kind") == "blocking":
                del asks[p["call_id"]]  # answered, or rejected (e.g. unavailable in this mode)
            elif kind == "message" and p.get("role") == "user":
                asks = {k: v for k, v in asks.items() if v["kind"] == "blocking"}  # a user message answers async asks
    if end:
        return end[:2] if end[2] >= sent else None
    pending = [a for a in asks.values() if a["call_id"] not in seen]
    return ("needs_input", json.dumps(pending[-1], ensure_ascii=False)) if turn and pending else None


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    pane, timeout = sys.argv[1], int(sys.argv[2]) if len(sys.argv) == 3 else 3600
    base = os.path.join(tempfile.gettempdir(), "cowork")
    with open(os.path.join(base, pane + ".sent"), encoding="utf-8") as f:
        sent, needle = (f.read().split("\n", 1) + [""])[:2]
    sent_at = datetime.fromisoformat(sent.replace("Z", "+00:00")).timestamp()
    cache, last, seen_file = (os.path.join(base, pane + ext) for ext in (".rollout", ".last.md", ".seen"))
    worker_file = os.path.join(base, pane + ".worker")
    worker, launch = open(worker_file).read().splitlines() if os.path.exists(worker_file) else ("codex", "")
    module = "opencode_session" if worker == "opencode" else "claude-events"
    spec = importlib.util.spec_from_file_location(module, os.path.join(HERE, module + ".py"))
    events = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(events)
    if worker == "opencode":
        with open(os.path.join(launch, "session")) as f:
            session = f.read().strip()
        sent_ms = round(sent_at * 1000)
        newest = None
    rollout = open(cache).read().strip() if os.path.exists(cache) else None
    if worker in ("claude", "agy"):
        rollout = os.path.join(launch, "events.jsonl")
    seen = set(open(seen_file).read().split()) if os.path.exists(seen_file) else set()
    t0, size, tick, quiet_since, misses = time.time(), -1, 0, time.time(), 0

    def done(status, msg=""):
        with open(last, "w") as f:
            f.write(msg)
        print(f"status={status} pane={pane} elapsed={int(time.time() - t0)}s chars={len(msg)} last={last}")
        sys.exit(0)

    while time.time() - t0 < timeout:
        # Size check keeps polling cheap; the liveness call is rarer because it spawns osascript/tmux.
        if worker == "codex" and not rollout and needle.strip():
            rollout = find_rollout(sent_at - 1, needle.strip())
            if rollout:
                with open(cache, "w") as f:
                    f.write(rollout)
        if worker == "opencode":
            try:
                messages = events.api("message.list", session, None, "order=desc", "limit=6")
                state = events.result(messages, sent_ms)
                if state:
                    done(*state)
                if messages and messages[0]["id"] != newest:
                    newest, quiet_since = messages[0]["id"], time.time()
                if time.time() - quiet_since > 12:
                    pending = events.api("permission.list", session)
                    if pending:
                        done("needs_input", json.dumps({"kind": "opencode_permission", "call_id": pending[0]["id"],
                                                       "action": pending[0]["action"]}))
                    if not messages or messages[0]["time"]["created"] < sent_ms:
                        if time.time() - quiet_since > STALL:
                            done("stalled", "OpenCode did not receive the prompt")
                    else:
                        quiet_since = time.time()
            except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
                if time.time() - quiet_since > STALL:
                    done("stalled", str(exc))
        elif rollout and os.path.exists(rollout) and os.path.getsize(rollout) != size:
            size, quiet_since = os.path.getsize(rollout), time.time()
            with open(rollout) as f:
                state = (events.scan_events if worker in ("claude", "agy") else scan)(f, sent, seen)
            if state and state[0] == "needs_input":
                with open(seen_file, "a") as f:
                    f.write(json.loads(state[1])["call_id"] + "\n")
            if state:
                done(*state)
        elif time.time() - quiet_since > STALL:
            # Log silent: either a long command (Codex draws "Working (") or a prompt it does not log.
            screen = run(os.path.join(HERE, "capture.sh"), pane, "25")
            # Claude logs nothing during a long tool call; its spinner line shows elapsed "(… · ↓" (↑ while uploading).
            # "Working (" is Codex-only: a Claude worker that literally reads that string (reviewing this
            # file, for instance) would otherwise look busy until the timeout.
            # agy's footer reads "esc to cancel" while a turn runs, and "· N task(s) · /tasks" / "● [HH:MM:SS] ... running" while awaiting background tasks.
            busy = (worker == "codex" and "Working (" in screen) or (worker == "claude" and re.search(r"\(\d+[hms][^)]*· [↑↓]", screen)) \
                or (worker == "agy" and agy_is_busy(screen))
            # An empty capture usually means the pane is gone (every backend fails closed there); then leave
            # the verdict to the three-miss liveness check below instead of reporting an empty stall.
            if not busy and (screen.strip() or pane_tty(pane)):
                done("stalled", screen + "\n")
            quiet_since = time.time()
        # One failed lookup can be an osascript hiccup; require three in a row.
        if tick % 3 == 0:
            misses = 0 if pane_tty(pane) else misses + 1
            if misses >= 3:
                done("exited")
        tick += 1
        time.sleep(POLL)
    done("timeout")


if __name__ == "__main__":
    main()
