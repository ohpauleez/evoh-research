"""Content-addressed canonical starts and deltas for future source checkpoints."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

IGNORED = {'target', '__pycache__', '.git', 'out'}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def safe_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or '..' in path.parts or '\\' in name or str(path) != name or '\0' in name:
        raise ValueError('unsafe snapshot path: '+repr(name))
    return name


def inventory(folder):
    folder = Path(folder)
    result = {}
    for path in sorted(folder.rglob('*')):
        if path.is_symlink():
            raise ValueError('snapshot symlink: '+str(path))
        if path.is_file() and not IGNORED.intersection(path.relative_to(folder).parts):
            result[safe_name(path.relative_to(folder).as_posix())] = digest(path.read_bytes())
    return result


def identity(files):
    # Match the existing provenance.sha directory ordering (Path components, not raw strings).
    return digest(json.dumps(sorted(files.items(),key=lambda pair:PurePosixPath(pair[0]))).encode())


class SnapshotStore:
    """Immutable JSON descriptors and byte blobs; restore only into an empty private directory."""
    def __init__(self, path):
        self.path = Path(path)

    def _put(self, category, raw):
        key = digest(raw)
        path = self.path/category/key
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() != raw:
                raise ValueError('snapshot object collision/corruption')
        else:
            temporary=None
            try:
                fd,name=tempfile.mkstemp(prefix='.pending-',dir=path.parent);temporary=Path(name)
                with os.fdopen(fd,'wb') as stream:
                    stream.write(raw);stream.flush();os.fsync(stream.fileno())
                # Atomic, exclusive installation: an interruption exposes no partial final name.
                try:os.link(temporary,path)
                except FileExistsError:
                    if path.read_bytes()!=raw:raise ValueError('snapshot object collision')
            finally:
                if temporary is not None:temporary.unlink(missing_ok=True)
        return key

    def _read(self, category, key):
        if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('invalid object identity')
        raw = (self.path/category/key).read_bytes()
        if digest(raw) != key:raise ValueError('snapshot object changed')
        return raw

    def capture(self, folder, base=None):
        files = inventory(folder)
        start = self.verify(base)['files'] if base else {}
        changed = {n:h for n,h in files.items() if start.get(n) != h}
        for name,value in changed.items():
            raw = (Path(folder)/name).read_bytes()
            if digest(raw) != value:raise ValueError('source changed during snapshot')
            self._put('blobs', raw)
        if files != inventory(folder):raise ValueError('source changed during snapshot')
        record = {'format':'canonical-delta-v1','base':base,'changed':changed,
                  'deleted':sorted(set(start)-set(files)),'tree_sha256':identity(files)}
        key = self._put('records',json.dumps(record,sort_keys=True).encode())
        return {'snapshot_id':key,'files':files,'candidate_identity':record['tree_sha256']}

    def verify(self, key):
        return self._verify(key,set())

    def _verify(self,key,seen):
        if key in seen:raise ValueError('snapshot base cycle')
        seen = seen | {key}
        record = json.loads(self._read('records',key))
        if record['format'] != 'canonical-delta-v1':raise ValueError('unsupported snapshot format')
        files = dict(self._verify(record['base'],seen)['files']) if record['base'] else {}
        for name in record['deleted']:
            safe_name(name)
            if name not in files:raise ValueError('deletion absent from base')
            del files[name]
        for name,value in record['changed'].items():
            safe_name(name);self._read('blobs',value);files[name]=value
        if identity(files) != record['tree_sha256']:raise ValueError('snapshot tree identity differs')
        return {'files':dict(sorted(files.items())),'candidate_identity':record['tree_sha256']}

    def restore(self,key,destination):
        record=self.verify(key)
        destination=Path(destination)
        if destination.is_symlink() or destination.exists() and any(destination.iterdir()):
            raise ValueError('restore destination must be empty and not a symlink')
        destination.mkdir(parents=True,exist_ok=True)
        for name,value in record['files'].items():
            path=destination/safe_name(name);path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(self._read('blobs',value))
        if inventory(destination)!=record['files']:raise ValueError('restored snapshot differs')
        return record
