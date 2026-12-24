#!/usr/bin/env python3
"""Offline regression checks for dispatch, Claude events and wait result routing."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('events', HERE / 'claude-events.py')
events = importlib.util.module_from_spec(spec)
spec.loader.exec_module(events)


def event(ts, kind, **fields):
    return json.dumps(dict(timestamp=ts, hook_event_name=kind, **fields))


class Workers(unittest.TestCase):
    def test_events(self):
        old = [event('T1', 'Stop', last_assistant_message='old')]
        self.assertIsNone(events.scan_events(old, 'T2'))
        ask = event('T3', 'PreToolUse', tool_name='AskUserQuestion', tool_input={'questions': ['which?']})
        ask_perm = event('T3b', 'PermissionRequest', tool_name='AskUserQuestion', tool_input={'questions': ['which?']})
        ask_notif = event('T3c', 'Notification', notification_type='permission_prompt', message='Claude needs your permission')
        state = events.scan_events(old + [ask, '{partial'], 'T2')
        self.assertEqual(json.loads(state[1])['kind'], 'claude_menu')
        # Follow-up PermissionRequest / Notification must not clobber claude_menu, questions, or call_id.
        state = events.scan_events(old + [ask, ask_perm, ask_notif], 'T2')
        payload = json.loads(state[1])
        self.assertEqual(payload['kind'], 'claude_menu')
        self.assertEqual(payload['call_id'], 'T3')
        self.assertEqual(payload['questions'], ['which?'])
        self.assertIsNone(events.scan_events([ask, ask_perm, ask_notif], 'T2', {'T3'}))
        self.assertIsNone(events.scan_events([ask, ask_perm, ask_notif, event('T4', 'PostToolUse')], 'T2'))
        self.assertEqual(events.scan_events([event('T4', 'Stop', last_assistant_message='done'), event('T5', 'SessionEnd')], 'T2'), ('completed', 'done'))
        self.assertEqual(events.scan_events([event('T4', 'StopFailure', error='rate_limit')], 'T2'), ('aborted', 'rate_limit'))
        self.assertIsNone(events.scan_events([event('T4', 'Stop'), event('T5', 'UserPromptSubmit')], 'T2'))
        perm = event('T4', 'PermissionRequest', tool_name='Bash', tool_input={'command': 'rm -rf x'})
        perm_notif = event('T4b', 'Notification', notification_type='permission_prompt', message='Claude needs your permission')
        perm_state = events.scan_events([perm, perm_notif], 'T2')
        self.assertEqual(perm_state[0], 'needs_input')
        self.assertEqual(json.loads(perm_state[1])['call_id'], 'T4')
        self.assertEqual(json.loads(perm_state[1])['tool_name'], 'Bash')
        self.assertIsNone(events.scan_events([perm, perm_notif], 'T2', {'T4'}))

    def test_dispatch_and_wait(self):
        with tempfile.TemporaryDirectory(prefix='cowork test ') as temp:
            root = Path(temp)
            env = dict(os.environ, PATH=temp + ':' + os.environ['PATH'], TMPDIR=temp,
                       TMUX='', ITERM_SESSION_ID='', TERM_PROGRAM='', CLAUDECODE='lead', TEST_ROOT=temp, ZDOTDIR=temp,
                       COWORK_WORKER='', COWORK_ALLOW_NESTED='')
            (root / '.zshrc').write_text("alias cla='claude-glink --permission-mode bypassPermissions --add-dir \"alias dir\"'\n")
            cli = '''#!/usr/bin/env python3
import json, os, pathlib, sys
if any(flag in sys.argv for flag in ('--yolo', '--dangerously-bypass-approvals-and-sandbox')) and any(flag in sys.argv for flag in ('-a', '-s')):
 sys.exit('bypass conflicts with -a/-s')
pathlib.Path(os.environ['TEST_ROOT'], 'args.json').write_text(json.dumps([sys.argv[1:], os.getenv('CLAUDECODE'), os.getenv('COWORK_WORKER')]))
'''
            tmux = '''#!/usr/bin/env python3
import subprocess, sys
if sys.argv[1] == 'new-session':
 subprocess.run(['bash', '-c', sys.argv[-1]], check=True)
 print('%42')
'''
            for name, body in [('claude', cli), ('claude-glink', cli), ('claude-glink-claa', cli), ('cla', '#!/bin/sh\nexit 99\n'), ('claa', '#!/bin/sh\nexit 99\n'), ('codex', cli), ('tmux', tmux)]:
                (root / name).write_text(body)
                (root / name).chmod(0o755)
            uuid = '12345678-1234-1234-1234-123456789abc'
            def dispatch(*args, model='model with spaces'):
                model_args = [] if model is None else ['-m', model]
                return subprocess.run(['bash', str(HERE / 'dispatch.sh'), 'test', temp, *model_args, *args], cwd=temp, env=env, capture_output=True, text=True)
            for args in [('--worker', 'bad'), ('--worker',), ('--worker', 'codex'), ('-m',), ('-m', ''), ('-m', '--search'), ('--search',), ('--effort', 'minimal'), ('--worker', 'claude', '--search'), ('--worker', 'claude', '--effort', 'minimal')]:
                result = dispatch(*args, model=None)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((root / 'args.json').exists(), 'invalid arguments launched a worker')
            alias_args = ['--permission-mode', 'bypassPermissions', '--add-dir', 'alias dir']
            for options, model in [((), 'opus'), (('--worker', 'cla'), 'opus'), (('-m', 'sonnet'), 'sonnet'), (('--worker', 'cla', '-m', 'custom model'), 'custom model')]:
                result = dispatch(*options, model=None)
                self.assertEqual(result.returncode, 0, result.stderr)
                args, nested, worker = json.loads((root / 'args.json').read_text())
                self.assertEqual(args[:6], alias_args + ['--model', model])
                self.assertIsNone(nested)
                self.assertEqual(worker, '1')
                self.assertEqual((root / 'cowork' / '%42.worker').read_text().splitlines()[0], 'claude')
            for entry in ('claude', 'claude-glink'):
                result = dispatch('--worker', entry, model=None)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads((root / 'args.json').read_text())[0][:2], ['--model', 'opus'])
            result = dispatch('--resume', uuid, '--effort', 'high')
            self.assertEqual(result.returncode, 0, result.stderr)
            args, nested, worker = json.loads((root / 'args.json').read_text())
            self.assertIsNone(nested)
            self.assertEqual(worker, '1')
            self.assertEqual(args[:4], alias_args)
            args = args[4:]
            self.assertEqual(args[:2], ['--model', 'model with spaces'])
            self.assertEqual(args[4:6], ['--disallowedTools', 'AskUserQuestion'])
            self.assertEqual(args[-4:], ['--effort', 'high', '--resume', uuid])
            settings = json.loads(Path(args[3]).read_text())
            command = settings['hooks']['Stop'][0]['hooks'][0]['command']
            base = root / 'cowork'
            (base / '%42.sent').write_text('2000-01-01T00:00:00.000Z\n【CC指派】test\n')
            subprocess.run(['bash', '-c', command], input=json.dumps({'hook_event_name': 'Stop', 'last_assistant_message': '完成\n`literal` $(text)'}), text=True, check=True)
            result = subprocess.run(['python3', '-I', str(HERE / 'wait.py'), '%42', '2'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('status=completed', result.stdout)
            self.assertEqual((base / '%42.last.md').read_text(), '完成\n`literal` $(text)')
            result = dispatch('--worker', 'codex', '--search', '--resume', uuid)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((root / 'args.json').read_text())[0]
            self.assertEqual(args[:5], ['resume', '-a', 'never', '-s', 'danger-full-access'])
            self.assertEqual(args[5:7], ['-m', 'model with spaces'])
            self.assertIn('--search', args)
            self.assertEqual((base / '%42.worker').read_text().splitlines()[0], 'codex')
            self.assertFalse((base / '%42.sent').exists())
            self.assertFalse((base / '%42.last.md').exists())
            # Native commands may be absent or broken: aliases defined by .zshrc must win.
            with (root / '.zshrc').open('a') as rc:
                rc.write("alias claude='claude-glink --dangerously-skip-permissions'\n")
                rc.write("alias claa='claude-glink-claa --dangerously-skip-permissions'\n")
            result = dispatch('--worker', 'claude')
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((root / 'args.json').read_text())[0]
            self.assertEqual(args[:3], ['--dangerously-skip-permissions', '--model', 'model with spaces'])
            result = dispatch('--worker', 'claude-glink')
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((root / 'args.json').read_text())[0]
            self.assertEqual(args[:2], ['--model', 'model with spaces'])
            self.assertEqual((base / '%42.worker').read_text().splitlines()[0], 'claude')
            result = dispatch('--worker', 'claa', model=None)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((root / 'args.json').read_text())[0]
            self.assertEqual(args[:2], ['--dangerously-skip-permissions', '--settings'])
            self.assertNotIn('--model', args)
            self.assertEqual((base / '%42.worker').read_text().splitlines()[0], 'claude')
            result = dispatch('--worker', 'claa', model='codex/gpt-6.2-astra')
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((root / 'args.json').read_text())[0]
            self.assertEqual(args[:3], ['--dangerously-skip-permissions', '--model', 'codex/gpt-6.2-astra'])

            # Shell metacharacters must survive as literal argument text.
            literal = 'model "quotes" `backticks` $(touch SHOULD_NOT_EXIST); *'
            result = subprocess.run(['zsh', str(HERE / 'worker-start.zsh'), 'cla', '--model', literal], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads((root / 'args.json').read_text())[0][-1], literal)

            # Exercise the real dispatch/start boundary using only local CLI/tmux stubs.
            wrapped = root / 'codex current'
            wrapped.write_text(cli)
            wrapped.chmod(0o755)
            literal = 'model with spaces\n"quotes" \'single\' $(touch SHOULD_NOT_EXIST) `backticks`; *'
            defaults = ['-a', 'never', '-s', 'danger-full-access']
            for kind in ('command', 'alias', 'function'):
                for flag in ('', '--yolo', '--dangerously-bypass-approvals-and-sandbox'):
                    if kind == 'command' and flag:
                        continue
                    with self.subTest(kind=kind, flag=flag):
                        if kind == 'alias':
                            rc = f'alias codex=\'"$TEST_ROOT/codex current" {flag}\'\n'
                        elif kind == 'function':
                            rc = f'codex () {{ "$TEST_ROOT/codex current" {flag} "$@"; }}\n'
                        else:
                            rc = ''
                        (root / '.zshrc').write_text(rc)
                        (root / 'args.json').unlink(missing_ok=True)
                        result = dispatch('--worker', 'codex', '--search', '--effort', 'high', '--resume', uuid, model=literal)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        args = json.loads((root / 'args.json').read_text())[0]
                        expected = ([flag] if flag else []) + ['resume'] + ([] if flag else defaults)
                        self.assertEqual(args, expected + ['-m', literal, '--search', '-c', 'model_reasoning_effort=high', uuid])
                        self.assertFalse((root / 'SHOULD_NOT_EXIST').exists())


    def test_opencode(self):
        spec = importlib.util.spec_from_file_location('opencode_session', HERE / 'opencode_session.py')
        oc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(oc)
        idle = {'type': 'idle', 'outcome': 'succeeded', 'time': {'created': 105}}
        reply = {'type': 'assistant', 'content': [{'type': 'reasoning'}, {'type': 'text', 'text': 'ok'}]}
        self.assertIsNone(oc.result([idle, reply], 106))
        self.assertIsNone(oc.result([reply, idle], 104))
        self.assertEqual(oc.result([idle, reply], 104), ('completed', 'ok'))
        self.assertEqual(oc.result([idle, {'type': 'user'}, reply], 104), ('completed', ''))
        failed = dict(idle, outcome='failed', error={'message': 'unavailable'})
        self.assertEqual(oc.result([failed, reply], 104), ('aborted', 'unavailable'))
        calls = []
        def api(operation, session='', body=None, cwd=None):
            calls.append((operation, session, body))
            return {'id': 'ses_test', 'location': {'directory': str(HERE.resolve())}}
        oc.api = api
        self.assertEqual(oc.prepare(HERE, '', 'google/model#high'), 'ses_test')
        self.assertEqual(calls[0][2]['model'], {'providerID': 'google', 'id': 'model', 'variant': 'high'})
        self.assertEqual(oc.prepare(HERE, 'ses_test', ''), 'ses_test')
        with self.assertRaises(SystemExit):
            oc.prepare(HERE.parent, 'ses_test', 'google/model')
        self.assertEqual([c[0] for c in calls], ['create', 'get', 'get'])

    def test_agy(self):
        with tempfile.TemporaryDirectory(prefix='cowork agy ') as temp:
            root = Path(temp)
            env = dict(os.environ, PATH=temp + ':' + os.environ['PATH'], TMPDIR=temp,
                       TMUX='', ITERM_SESSION_ID='', TERM_PROGRAM='', TEST_ROOT=temp, ZDOTDIR=temp,
                       COWORK_WORKER='', COWORK_ALLOW_NESTED='')
            (root / 'agy').write_text('#!/usr/bin/env python3\nimport json, os, pathlib, sys\n'
                                      "pathlib.Path(os.environ['TEST_ROOT'], 'args.json').write_text(json.dumps(sys.argv[1:]))\n")
            (root / 'tmux').write_text("#!/usr/bin/env python3\nimport subprocess, sys\nif sys.argv[1] == 'new-session':\n subprocess.run(['bash', '-c', sys.argv[-1]], check=True)\n print('%42')\n")
            for name in ('agy', 'tmux'):
                (root / name).chmod(0o755)
            uuid = '12345678-1234-1234-1234-123456789abc'
            def dispatch(*args):
                return subprocess.run(['bash', str(HERE / 'dispatch.sh'), 'test', temp, '--worker', 'agy', *args], cwd=temp, env=env, capture_output=True, text=True)
            for args in [('--search',), ('--effort', 'minimal')]:
                self.assertEqual(dispatch(*args).returncode, 2)
            skip = '--dangerously-skip-permissions'
            # The flag is always present exactly once: added without a wrapper, kept (not duplicated) with one.
            for rc in ('', f"alias agy='\"$TEST_ROOT/agy\" {skip}'\n", f'agy () {{ "$TEST_ROOT/agy" {skip} "$@"; }}\n'):
                with self.subTest(rc=rc):
                    (root / '.zshrc').write_text(rc)
                    result = dispatch('-m', 'model x', '--effort', 'high', '--resume', uuid)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    args = json.loads((root / 'args.json').read_text())
                    self.assertEqual(args.count(skip), 1, args)
                    self.assertEqual(args[0], skip)
                    self.assertEqual(args[1], '--add-dir')
                    self.assertEqual(args[3:], ['--model', 'model x', '--effort', 'high', '--conversation', uuid])
            result = dispatch()
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((root / 'args.json').read_text())
            self.assertEqual(args[3:], [], 'agy without -m keeps its saved model')
            base = root / 'cowork'
            self.assertEqual((base / '%42.worker').read_text().splitlines()[0], 'agy')
            hooks = json.loads((Path(args[2]) / '.agents' / 'hooks.json').read_text())['cowork']
            command = hooks['Stop'][0]['command']
            self.assertEqual(hooks['PostToolUse'][0]['hooks'][0]['command'], command)
            transcript = root / 'transcript.jsonl'
            transcript.write_text(''.join(json.dumps(s) + '\n' for s in [
                {'type': 'USER_INPUT', 'content': 'task'},
                {'type': 'PLANNER_RESPONSE', 'content': 'old'},
                {'type': 'PLANNER_RESPONSE', 'content': '完成\n`literal` $(text)'}]))
            def hook(**payload):
                result = subprocess.run(['bash', '-c', command], input=json.dumps(dict(conversationId=uuid, transcriptPath=str(transcript), **payload)), text=True, capture_output=True, check=True)
                self.assertEqual(json.loads(result.stdout), {})
            def wait():
                result = subprocess.run(['python3', '-I', str(HERE / 'wait.py'), '%42', '2'], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            (base / '%42.sent').write_text('2000-01-01T00:00:00.000Z\n【CC指派】test\n')
            hook(hookEventName='SessionStart')
            hook(hookEventName='PreInvocation', invocationNum=0)
            hook(hookEventName='PostToolUse', toolCall={'name': 'run_command'})
            # Intermediate Stop while background tasks are still running must NOT complete wait.py.
            transcript.write_text(''.join(json.dumps(s) + '\n' for s in [
                {'type': 'USER_INPUT', 'content': 'task'},
                {'type': 'PLANNER_RESPONSE', 'content': 'waiting for background pytest'}]))
            hook(hookEventName='Stop', terminationReason='NO_TOOL_CALL', error='', fullyIdle=False)
            self.assertIsNone(events.scan_events((Path(args[2]) / 'events.jsonl').read_text().splitlines(), '2000-01-01T00:00:00.000Z'))
            self.assertIn('status=timeout', wait())
            # Once background tasks complete and agy fires Stop with fullyIdle=True, wait.py returns the real final answer.
            transcript.write_text(''.join(json.dumps(s) + '\n' for s in [
                {'type': 'USER_INPUT', 'content': 'task'},
                {'type': 'PLANNER_RESPONSE', 'content': 'waiting for background pytest'},
                {'type': 'PLANNER_RESPONSE', 'content': '完成\n`literal` $(text)'}]))
            hook(hookEventName='PreInvocation', invocationNum=0)
            hook(hookEventName='Stop', terminationReason='NO_TOOL_CALL', error='', fullyIdle=True)
            self.assertIn('status=completed', wait())
            self.assertEqual((base / '%42.last.md').read_text(), '完成\n`literal` $(text)')
            # Backward compatibility: Stop without fullyIdle key still completes.
            hook(hookEventName='PreInvocation', invocationNum=0)
            hook(hookEventName='Stop', terminationReason='NO_TOOL_CALL', error='')
            self.assertIn('status=completed', wait())
            # Error / cancellation still aborts immediately even when fullyIdle=False.
            hook(hookEventName='PreInvocation', invocationNum=0)
            hook(hookEventName='Stop', terminationReason='USER_CANCELED', error='', fullyIdle=False)
            self.assertIn('status=aborted', wait())
            self.assertEqual((base / '%42.last.md').read_text(), 'USER_CANCELED')

    def test_agy_is_busy_screen(self):
        wspec = importlib.util.spec_from_file_location('wait_mod', HERE / 'wait.py')
        wait_mod = importlib.util.module_from_spec(wspec)
        wspec.loader.exec_module(wait_mod)
        self.assertTrue(wait_mod.agy_is_busy('... esc to cancel ...'))
        self.assertTrue(wait_mod.agy_is_busy('? for shortcuts   auto · Gemini 4 Neon · xhigh · 2 task(s) · /tasks'))
        self.assertTrue(wait_mod.agy_is_busy('  ● [15:53:26] ./.venv/bin/pytest tests/foo.py running\n'))
        self.assertFalse(wait_mod.agy_is_busy('? for shortcuts                auto · Gemini 4 Neon · xhigh\n'))
        self.assertFalse(wait_mod.agy_is_busy('? for shortcuts   auto · Gemini 4 Neon · xhigh · 0 task(s) · /tasks'))

    def test_worker_does_not_become_lead(self):
        result = subprocess.run(['bash', str(HERE / 'session-start.sh')], env=dict(os.environ, COWORK_WORKER='1', TMUX='yes'), capture_output=True)
        self.assertEqual(result.stdout, b'')
        self.assertEqual(result.returncode, 0)

    def test_worker_nesting_blocked_by_default(self):
        with tempfile.TemporaryDirectory(prefix='cowork nest ') as temp:
            root = Path(temp)
            base_env = dict(os.environ, PATH=temp + ':' + os.environ['PATH'], TMPDIR=temp,
                            TMUX='', ITERM_SESSION_ID='', TERM_PROGRAM='', TEST_ROOT=temp, ZDOTDIR=temp,
                            COWORK_WORKER='1')
            base_env.pop('COWORK_ALLOW_NESTED', None)
            (root / '.zshrc').write_text("alias cla='claude'\n")
            cli = ('#!/usr/bin/env python3\nimport json, os, pathlib, sys\n'
                   "pathlib.Path(os.environ['TEST_ROOT'], 'env.json').write_text("
                   "json.dumps({'worker': os.getenv('COWORK_WORKER'), 'allow_nested': os.getenv('COWORK_ALLOW_NESTED')}))\n")
            tmux = ("#!/usr/bin/env python3\nimport subprocess, sys\nif sys.argv[1] == 'new-session':\n"
                    " subprocess.run(['bash', '-c', sys.argv[-1]], check=True)\n print('%42')\n")
            for name, body in [('claude', cli), ('codex', cli), ('agy', cli), ('tmux', tmux)]:
                (root / name).write_text(body)
                (root / name).chmod(0o755)
            for allow_val in (None, '', '0'):
                env = dict(base_env)
                if allow_val is not None:
                    env['COWORK_ALLOW_NESTED'] = allow_val
                for worker_args in [(), ('--worker', 'codex', '-m', 'm1'), ('--worker', 'agy')]:
                    with self.subTest(allow_val=allow_val, worker_args=worker_args):
                        result = subprocess.run(['bash', str(HERE / 'dispatch.sh'), 'sub', temp, *worker_args],
                                                cwd=temp, env=env, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 2, result.stderr)
                        self.assertIn('COWORK_WORKER=1', result.stderr)
                        self.assertIn('COWORK_ALLOW_NESTED=1', result.stderr)
                        self.assertFalse((root / 'env.json').exists(), 'nested worker should not launch')
                        self.assertEqual(list((root / 'cowork').glob('launch.*')) if (root / 'cowork').exists() else [], [])
            # Explicit opt-in allows this dispatch, while the spawned sub-worker does not inherit COWORK_ALLOW_NESTED.
            allow_env = dict(base_env, COWORK_ALLOW_NESTED='1')
            result = subprocess.run(['bash', str(HERE / 'dispatch.sh'), 'sub', temp],
                                    cwd=temp, env=allow_env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            child_env = json.loads((root / 'env.json').read_text())
            self.assertEqual(child_env['worker'], '1')
            self.assertIsNone(child_env['allow_nested'])

    def test_worker_isolates_outer_session_env(self):
        with tempfile.TemporaryDirectory(prefix='cowork env ') as temp:
            root = Path(temp)
            (root / '.zshrc').write_text(
                "alias cla='claude'\n"
                "alias claa='COWORK_TEST_PROXY=1 claude-glink-claa'\n"
            )
            cli = ('#!/usr/bin/env python3\nimport json, os, pathlib\n'
                   'keys = ("COWORK_PARENT_SESSION_REF", "COWORK_TEST_PROXY", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID", '
                   '"CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET", '
                   '"ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_ROOT_CONVERSATION_ID", '
                   '"ANTIGRAVITY_APP_DATA_DIR", "ANTIGRAVITY_EXECUTABLE_DATA_DIR")\n'
                   "pathlib.Path(os.environ['TEST_ROOT'], 'session-env.json').write_text("
                   "json.dumps({k: os.getenv(k) for k in keys}))\n")
            for name in ('claude', 'claude-glink-claa', 'codex', 'agy', 'opencode'):
                (root / name).write_text(cli)
                (root / name).chmod(0o755)
            lead_id = '5142dc1a-6b52-4e0c-b523-21c8283c9d3e'
            env = dict(
                os.environ,
                PATH=temp + ':' + os.environ['PATH'],
                TEST_ROOT=temp,
                ZDOTDIR=temp,
                ANTIGRAVITY_CONVERSATION_ID=lead_id,
                ANTIGRAVITY_ROOT_CONVERSATION_ID=lead_id,
                ANTIGRAVITY_APP_DATA_DIR='/tmp/agy',
            )
            env.pop('COWORK_PARENT_SESSION_REF', None)
            env.pop('CODEX_THREAD_ID', None)
            env.pop('CLAUDE_CODE_SESSION_ID', None)
            for target in ('cla', 'claa', 'codex', 'agy', 'opencode'):
                with self.subTest(target=target):
                    result = subprocess.run(
                        ['zsh', str(HERE / 'worker-start.zsh'), target],
                        env=env, capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    got = json.loads((root / 'session-env.json').read_text())
                    self.assertEqual(got['COWORK_PARENT_SESSION_REF'], f'agy:{lead_id}')
                    if target == 'claa':
                        self.assertEqual(got['COWORK_TEST_PROXY'], '1')
                    for cleared in (
                        'CODEX_THREAD_ID', 'CODEX_TOOL_CALL_ID',
                        'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_MESSAGING_SOCKET',
                        'ANTIGRAVITY_CONVERSATION_ID', 'ANTIGRAVITY_ROOT_CONVERSATION_ID',
                        'ANTIGRAVITY_APP_DATA_DIR', 'ANTIGRAVITY_EXECUTABLE_DATA_DIR',
                    ):
                        self.assertIsNone(got[cleared], f'{cleared} leaked into {target}')

    def test_send_accepts_agy_bin_and_unified_workers(self):
        with tempfile.TemporaryDirectory(prefix='cowork send ') as temp:
            root = Path(temp)
            scripts = root / 'scripts'
            scripts.mkdir()
            (scripts / 'send.sh').symlink_to(HERE / 'send.sh')
            prompt = root / 'prompt.txt'
            prompt.write_text('【CC指派】smoke\nbody\n', encoding='utf-8')
            stub = '''#!/usr/bin/env bash
set -euo pipefail
case $1 in
  info) printf '%s|%s\\n' "$STUB_WORKER" "$STUB_JOB" ;;
  send) printf 'sent_to=%s\\n' "$2" ;;
esac
'''
            for backend in ('iterm.sh', 'orca.sh', 'terminal.sh'):
                p = scripts / backend
                p.write_text(stub)
                p.chmod(0o755)
            base = root / 'cowork'
            base.mkdir()
            orca_pane = 'term_12345678-1234-1234-1234-123456789abc'
            (base / f'{orca_pane}.worker').write_text('agy\n/tmp/launch\n')
            cases = [
                ('12345678-1234-1234-1234-123456789abc', 'agy', 'agy-bin', 0),
                ('12345678-1234-1234-1234-123456789abc', 'agy', 'agy', 0),
                ('12345678-1234-1234-1234-123456789abc', 'claude', 'claude-glink-claa', 0),
                ('12345678-1234-1234-1234-123456789abc', 'opencode', 'opencode', 0),
                ('12345678-1234-1234-1234-123456789abc', 'agy', 'zsh', 1),
                ('12345678-1234-1234-1234-123456789abc', 'agy', 'node', 1),
                (orca_pane, 'agy', 'agy-bin', 0),
                (orca_pane, 'agy', 'antigravity', 0),
                (orca_pane, 'opencode', 'opencode', 0),
                (orca_pane, 'agy', 'zsh', 1),
                ('ttys099', 'agy', 'agy-bin', 0),
                ('ttys099', 'claude', 'claude-glink-claa', 0),
                ('ttys099', 'opencode', 'opencode', 0),
                ('ttys099', 'agy', 'zsh', 1),
            ]
            for pane, worker, job, code in cases:
                with self.subTest(pane=pane, worker=worker, job=job):
                    env = dict(os.environ, TMPDIR=temp, STUB_WORKER=worker, STUB_JOB=job)
                    res = subprocess.run(['bash', str(scripts / 'send.sh'), pane, str(prompt)],
                                         env=env, capture_output=True, text=True)
                    self.assertEqual(res.returncode, code, res.stderr)
                    if code == 0:
                        self.assertIn(f'sent_to={pane}', res.stdout)


if __name__ == '__main__':
    unittest.main()
