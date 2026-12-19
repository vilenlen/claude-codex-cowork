"""Bind an OpenCode 2 TUI to one session on the local OpenCode service."""
import json, os, re, subprocess, sys


def api(operation, session='', body=None, *params, cwd=None):
    cmd = ['opencode', 'api', 'session.' + operation]
    if session:
        cmd.extend(['--param', 'sessionID=' + session])
    for param in params:
        cmd.extend(['--param', param])
    if body is not None:
        cmd.extend(['--data', json.dumps(body)])
    output = subprocess.check_output(cmd, cwd=cwd, text=True, timeout=15)
    return json.loads(output)['data'] if output.strip() else None


def prepare(directory, session, model):
    directory = os.path.realpath(directory)
    options = {}
    if model:
        ref, _, variant = model.partition('#')
        provider, _, name = ref.partition('/')
        if not provider or not name:
            sys.exit('OpenCode expects -m provider/model[#variant]')
        options['model'] = {'providerID': provider, 'id': name}
        if variant:
            options['model']['variant'] = variant
    if session:
        info = api('get', session, cwd=directory)
        if os.path.realpath(info['location']['directory']) != directory:
            sys.exit('OpenCode session belongs to another directory')
        if options:
            api('switchModel', session, options, cwd=directory)
    else:
        options['location'] = {'directory': directory}
        session = api('create', body=options, cwd=directory)['id']
    if not re.fullmatch(r'ses_[a-zA-Z0-9_-]+', session):
        sys.exit('Invalid OpenCode session ID')
    return session


def result(messages, sent_ms):
    # Newest first. An idle marker ends a turn, including one that failed before generating text.
    if not messages or messages[0]['type'] != 'idle' or messages[0]['time']['created'] < sent_ms:
        return None
    idle = messages[0]
    if idle['outcome'] != 'succeeded':
        return 'aborted', idle.get('error', {}).get('message', idle['outcome'])
    for message in messages[1:]:
        if message['type'] in ('idle', 'user'):
            break
        if message['type'] == 'assistant':
            return 'completed', '\n'.join(p['text'] for p in message['content'] if p['type'] == 'text')
    return 'completed', ''


if __name__ == '__main__':
    print(prepare(*sys.argv[1:]))
