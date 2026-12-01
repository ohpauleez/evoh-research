"""Frozen implementation-lane obligations; invariant synthesis is a separately reviewed task lane."""
import re


def surface(source):
    blocks = re.findall(r'/\*@.*?@\*/', source, re.S)
    semantic = []
    for block in blocks:
        content = re.sub(r'^/\*@|@\*/$', '', block).replace('@', '').strip()
        support = re.match(r'(?:loop_invariant|loop_writes|loop_assignable|maintaining|decreases|decreasing|assert)\b', content)
        if support:
            if re.search(r'\b(?:requires|ensures|assignable|signals|diverges|helper|assume|skipesc|axiom)\b', content):
                raise ValueError('changed frozen semantic domain inside proof support')
        else:
            semantic.append(re.sub(r'\s+', '', block))
    if re.search(r'(?m)//\s*@', source):
        raise ValueError('line JML is outside this frozen block-annotation task lane')
    java = re.sub(r'/\*.*?\*/|//[^\n]*', '', source, flags=re.S)
    if re.search(r'@\w', java):
        raise ValueError('changed frozen semantic Java annotation boundary')
    normalize = lambda values: [re.sub(r'\s+', '', value) for value in values]
    fields = normalize(re.findall(r'(?m)^\s*private[^;{}()]*;', java))
    methods = normalize(re.findall(r'\b(?:public|private|protected)\b[^;{}=]*\([^{};]*\)\s*\{', java))
    types = normalize(re.findall(r'\bclass\s+\w+[^{}]*\{', java))
    return dict(contracts=semantic, fields=fields, methods=methods, types=types)


def check_surface(baseline, candidate):
    if surface(baseline) != surface(candidate):
        raise ValueError('changed frozen semantic contract/invariant/field boundary')


def expected_rejection(record, text, definition):
    """An expected semantic failure must not mask timeout, vacuity or checker/tool failure."""
    if record['exit_code'] != 6:
        return False
    for category in ('Timeout', 'Error', 'Infeasible', 'Skipped'):
        counts = re.findall(category+r':\s+(\d+)\b', text)
        if not counts or any(int(count) != 0 for count in counts):
            return False
    diagnostics = '\n'.join(line for line in text.splitlines()
                            if not re.match(r'^\s*(?:Valid|Invalid|Infeasible|Timeout|Error|Skipped):\s*\d+\s*$', line))
    if re.search(r'error:|not implemented|not supported|^\s*UNKNOWN\s*$|(?:status|result|answer)\s*(?:is|:|=)\s*unknown\b', diagnostics, re.I | re.M):
        return False
    return any('verify:' in line and 'in method '+definition['method'] in line
        and any('('+obligation in line for obligation in definition['obligations'])
        for line in text.splitlines())
