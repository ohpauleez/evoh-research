"""One active protocol and documented stock-OpenCode policy; no host configuration writes."""
PROTOCOL = 'pilot-v2'
SCHEMA_VERSION = 3
RECIPIENT = 'github-copilot/gpt-6.1-sol'
CONTINUATION_PROMPT = (
    'Re-verify your submitted candidate against the original task brief. Look for missed cases and '
    'regressions, run the supplied checks where useful, and revise if needed. Do not request private '
    'grader feedback or cross-task experience. Then submit your final candidate.'
)


def sandbox_config(primary_steps=256):
    if not isinstance(primary_steps, int) or isinstance(primary_steps, bool) or primary_steps <= 0:
        raise ValueError('primary steps must be a positive integer')
    permissions = [{'action': '*', 'resource': '*', 'effect': 'deny'}]
    for action in ['read', 'glob', 'grep', 'edit', 'shell']:
        permissions.append({'action': action, 'resource': '*', 'effect': 'allow'})
    permissions += [{'action': 'external_directory', 'resource': '*', 'effect': 'deny'}]
    for path in ['/inputs/*', '/cache/*', '/opt/jdk/*', '/opt/maven/*',
                 '/state/tool-output/*', '/state/shell/*', '/tmp/opencode/*']:
        permissions.append({'action': 'external_directory', 'resource': path, 'effect': 'allow'})
        if path.startswith(('/inputs/', '/cache/', '/opt/')):
            permissions.append({'action': 'edit', 'resource': path, 'effect': 'deny'})
    permissions += [
        {'action': 'read', 'resource': '*.env', 'effect': 'deny'},
        {'action': 'read', 'resource': '*.env.*', 'effect': 'deny'},
        {'action': 'question', 'resource': '*', 'effect': 'deny'},
        {'action': 'subagent', 'resource': '*', 'effect': 'deny'}]
    agents = {name: {'model': RECIPIENT} for name in
              ['build', 'title', 'summary', 'compaction', 'general', 'explore']}
    for name in agents:
        if name != 'build':
            agents[name]['permissions'] = [{'action': '*', 'resource': '*', 'effect': 'deny'}]
    agents['build'].update(steps=primary_steps, permissions=permissions)
    return {'$schema': 'https://opencode.ai/config.json', 'model': RECIPIENT,
            'default_agent': 'build', 'agents': agents}
