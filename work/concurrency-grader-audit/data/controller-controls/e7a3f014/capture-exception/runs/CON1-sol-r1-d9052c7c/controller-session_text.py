"""Full public CLI text projection. Sanitized structural exports are not transcripts."""
import hashlib
import json
from pathlib import Path
import re


def project_cli(path, prompts=()):
    raw=Path(path).read_bytes();messages=[];events=0
    for line in raw.decode('utf-8').splitlines():
        if not line.strip():continue
        event=json.loads(line)
        if not isinstance(event,dict) or 'type' not in event:
            raise ValueError('not a native CLI event stream')
        events+=1;kind=event['type'];part=event.get('part',{})
        if kind=='text' and isinstance(part.get('text'),str):
            text=part['text']
            if re.fullmatch(r'\[redacted:text:[^\]]+\]',text.strip()):
                raise ValueError('sanitized export marker is not session text')
            messages.append({'role':'assistant','text':text,'message_id':part.get('messageID')})
        elif kind=='tool_use':
            state=part.get('state',{})
            messages.append({'role':'tool','tool':part.get('tool'),'input':state.get('input'),
                             'output':state.get('output'),'status':state.get('status')})
    if not events or not any(m['role']=='assistant' for m in messages):
        raise ValueError('CLI stream contains no eligible assistant text')
    return {'format':'public-cli-text-v1','source_sha256':hashlib.sha256(raw).hexdigest(),
        'prompts':list(prompts),'messages':messages,
        'coverage':'all retained CLI assistant text and public tool records; supplied prompts only; excludes hidden reasoning/provider state',
        'memory_eligible':False,'eligibility_note':'evidence projection; daily adapter must select eligible sessions and redact before packaging'}
