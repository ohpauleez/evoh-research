"""Compact only this audit's superseded synthetic fixtures; retain exact bytes and access metadata."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import tarfile
import tempfile

from audit import f,HERE,DATA,PRIVATE,historical_integrity


def files(folder):
    result={}
    for path in sorted(folder.rglob('*')):
        if path.is_symlink():raise ValueError('unexpected fixture symlink')
        if path.is_file():result[path.relative_to(folder).as_posix()]=f.evidence.sha(path)
    return result


def verify_archive(path,record):
    assert f.evidence.sha(path)==record['archive_sha256']
    with tarfile.open(path,'r:gz') as archive:
        actual={}
        for member in archive.getmembers():
            assert member.isfile() and not member.name.startswith('/') and '..' not in Path(member.name).parts
            stream=archive.extractfile(member);actual[member.name]=hashlib.sha256(stream.read()).hexdigest()
    assert actual==record['files']


def compact():
    historical_integrity();catalog_path=DATA/'archives/catalog.json'
    catalog=f.load(catalog_path) if catalog_path.exists() else {'format':'audit-fixtures-v1','archives':[]}
    active={str((f.ROOT/f.load(DATA/'controller-controls.json')['root']).resolve()),
            str((f.ROOT/f.load(DATA/'snapshot-controls.json')['store']).parent.resolve())}
    for parent in [DATA/'controller-controls',DATA/'snapshot-controls']:
        for folder in sorted(parent.iterdir()):
            if not folder.is_dir() or not re.fullmatch('[a-f0-9]{8}',folder.name) or str(folder.resolve()) in active:continue
            source=files(folder);archive_id=parent.name+'-'+folder.name
            path=DATA/'archives'/(archive_id+'.tar.gz');path.parent.mkdir(exist_ok=True)
            record={'id':archive_id,'source_root':str(folder.relative_to(f.ROOT)),
                'source_tree_sha256':f.evidence.sha(folder),'files':source,'archive':str(path.relative_to(f.ROOT)),
                'scope':'superseded synthetic audit controls; original model/study evidence unchanged'}
            with tarfile.open(path,'w:gz') as archive:
                for name in source:archive.add(folder/name,arcname=name,recursive=False)
            record['archive_sha256']=f.evidence.sha(path);verify_archive(path,record)
            with tempfile.TemporaryDirectory(prefix='archive-roundtrip-',dir=PRIVATE) as temp:
                with tarfile.open(path,'r:gz') as archive:archive.extractall(temp,filter='data')
                assert f.evidence.sha(Path(temp))==record['source_tree_sha256']
            assert files(folder)==source
            catalog['archives'].append(record);f.write(catalog_path,catalog)
            shutil.rmtree(folder)
    verify();historical_integrity()
    print('AUDIT_FIXTURE_ARCHIVES_VERIFIED',len(catalog['archives']),sum(len(r['files']) for r in catalog['archives']),'file copies',flush=True)


def verify():
    catalog=f.load(DATA/'archives/catalog.json')
    for record in catalog['archives']:verify_archive(f.ROOT/record['archive'],record)
    return len(catalog['archives'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['compact','verify']);a=p.parse_args()
    if a.action=='compact':compact()
    else:print('Verified fixture archives:',verify())
