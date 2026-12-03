"""Byte-exact compact checkpoint replay, corruption/path controls and measured historical savings."""
import json
from pathlib import Path
import shutil
import tempfile
import uuid
from unittest.mock import patch
import os

from audit import f,DATA,PRIVATE
from snapshots import SnapshotStore,inventory,safe_name
import snapshots as codec
from episode_controller import ControllerStop


def main():
    root=DATA/'snapshot-controls'/uuid.uuid4().hex[:8];store=SnapshotStore(root/'store')
    source=f.ROOT/'work/pilot-runtime-qualification/data/runs'
    folders=sorted(source.glob('*/candidate'))+sorted(source.glob('*/cli/checkpoints/*'))
    rows=[];base=None;full_bytes=0;full_files=0
    for folder in folders:
        value=store.capture(folder,base)
        if base is None:base=value['snapshot_id']
        assert value['candidate_identity']==f.evidence.sha(folder),(str(folder),'byte identity')
        full_bytes+=sum((folder/name).stat().st_size for name in value['files']);full_files+=len(value['files'])
        with tempfile.TemporaryDirectory(prefix='restore-',dir=PRIVATE) as temp:
            restored=Path(temp)/'source';store.restore(value['snapshot_id'],restored)
            assert f.evidence.sha(restored)==f.evidence.sha(folder)
        rows.append({'source':str(folder.relative_to(f.ROOT)),**value})
    checks=[]
    for name in ['../outside','/absolute','a/../../b','a\\b','a//b','./a']:
        try:safe_name(name)
        except ValueError:checks.append(name)
        else:raise AssertionError('unsafe path accepted')
    with tempfile.TemporaryDirectory(prefix='delta-',dir=PRIVATE) as temp:
        work=Path(temp)/'source';work.mkdir();(work/'delete').write_bytes(b'old\r\n');(work/'keep').write_bytes(b'\x00\xff')
        initial=store.capture(work);(work/'delete').unlink();(work/'new').write_bytes(b'new\r\n')
        delta=store.capture(work,initial['snapshot_id']);restored=Path(temp)/'restored';store.restore(delta['snapshot_id'],restored)
        assert inventory(restored)==inventory(work)
        (work/'symlink').symlink_to('/etc/passwd')
        try:store.capture(work)
        except ValueError:checks.append('source-symlink')
        else:raise AssertionError('symlink accepted')
        try:store.restore(delta['snapshot_id'],restored)
        except ValueError:checks.append('nonempty-restore')
        else:raise AssertionError('existing files overwritten')
    # Corruption control uses its own copy so measurement/replay store remains valid.
    with tempfile.TemporaryDirectory(prefix='tamper-store-',dir=PRIVATE) as temp:
        altered=Path(temp)/'store';shutil.copytree(store.path,altered)
        blob=next((altered/'blobs').iterdir());blob.write_bytes(blob.read_bytes()+b'changed')
        rejected=False
        for row in rows:
            try:SnapshotStore(altered).verify(row['snapshot_id'])
            except ValueError:rejected=True;break
        assert rejected;checks.append('changed-blob')
    # Fault injection never exposes a partial final digest name; identical retries must succeed.
    for category in ['blobs','records']:
        for stage in ['create','write','installed']:
            with tempfile.TemporaryDirectory(prefix='atomic-cas-',dir=PRIVATE) as temp:
                test=SnapshotStore(Path(temp)/'store');raw=b'{"complete":"object"}'
                key=codec.digest(raw);real_create=codec.tempfile.mkstemp;real_open=codec.os.fdopen;real_link=codec.os.link
                def interrupted_create(*args,**kwargs):
                    fd,name=real_create(*args,**kwargs);os.close(fd);raise ControllerStop('create interruption')
                class InterruptedWrite:
                    def __init__(self,stream):self.stream=stream
                    def __enter__(self):return self
                    def __exit__(self,*args):self.stream.close()
                    def write(self,value):self.stream.write(value[:1]);raise ControllerStop('write interruption')
                def interrupted_link(*args,**kwargs):real_link(*args,**kwargs);raise ControllerStop('post-install interruption')
                target=(codec.tempfile,'mkstemp',interrupted_create) if stage=='create' else (
                    (codec.os,'fdopen',lambda *a,**k:InterruptedWrite(real_open(*a,**k))) if stage=='write' else (codec.os,'link',interrupted_link))
                with patch.object(*target):
                    try:test._put(category,raw)
                    except ControllerStop:pass
                    else:raise AssertionError('interruption not injected')
                final=test.path/category/key
                assert (final.exists() and final.read_bytes()==raw) if stage=='installed' else not final.exists()
                assert test._put(category,raw)==key and test._read(category,key)==raw
                checks.append('atomic-'+category+'-'+stage+'-retry')
    files=[p for p in store.path.rglob('*') if p.is_file()]
    result={'pass':True,'snapshots':len(rows),'full_tree_file_copies':full_files,'full_tree_bytes':full_bytes,
        'compact_store_files':len(files),'compact_store_bytes':sum(p.stat().st_size for p in files),
        'checks':checks,'records':rows,'store':str(store.path.relative_to(f.ROOT)),
        'scope':'exact historical-tree replay demonstration; no historical tree migrated/deleted, no new experimental results'}
    f.write(DATA/'snapshot-controls.json',result)
    print('SNAPSHOT_CONTROLS_PASS',len(rows),'trees;',full_files,'file copies ->',len(files),'objects',flush=True)


if __name__=='__main__':main()
