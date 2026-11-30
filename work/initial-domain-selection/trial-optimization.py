#!/usr/bin/env python3
"""Run external development drivers against compiled pinned code and a vector UTF-8 seed."""
import json
import shutil
from revision2_support import DATA, JAVA, ROOT, TOOLS, run, write_json


def main():
    folder = TOOLS / 'revision2/optimization-drivers'
    folder.mkdir(parents=True, exist_ok=False)
    output = folder / 'classes'
    output.mkdir()
    rows = []
    for source, cp, main in [
        ('InRepoNumberTrial.java', TOOLS / 'revision2/original-G01/gson/target/classes', 'com.google.gson.stream.InRepoNumberTrial'),
        ('InRepoBase64Trial.java', TOOLS / 'revision2/original-J02/target/classes', 'InRepoBase64Trial'),
        ('Utf8VectorTrial.java', None, 'Utf8VectorTrial')]:
        file = folder / source
        shutil.copyfile(DATA / 'optimization' / source, file)
        flags = ['--add-modules', 'jdk.incubator.vector'] if cp is None else ['-cp', str(cp)]
        compiled = run('optimization-' + source + '-compile', [str(JAVA / 'bin/javac'), *flags, '-d', str(output), str(file)],
                       folder, timeout=300, offline=True, extra_env={'JAVA_TOOL_OPTIONS': '-Xmx2g'})
        rows.append(compiled)
        if compiled['exit_code'] == 0:
            classpath = str(output) + (':' + str(cp) if cp else '')
            flags = ['--add-modules', 'jdk.incubator.vector'] if cp is None else []
            rows.append(run('optimization-' + source + '-run', [str(JAVA / 'bin/java'), '-ea', '-Xmx2g', *flags,
                           '-cp', classpath, main], folder, timeout=300, offline=True,
                           extra_env={'JAVA_TOOL_OPTIONS': '-Xmx2g'}))
    # Full checker calibration, retaining revision-1 command records unchanged.
    files = [ROOT / 'work/initial-domain-selection/data/smoke' / name for name in ('PilotKernels.java', 'PilotSmoke.java')]
    rows.append(run('kernel-r2-compile', [str(JAVA / 'bin/javac'), '-Xlint:all', '-Werror', '-d', str(output), *map(str, files)],
                    folder, timeout=300, offline=True, extra_env={'JAVA_TOOL_OPTIONS': '-Xmx2g'}))
    if rows[-1]['exit_code'] == 0:
        rows.append(run('kernel-r2-check', [str(JAVA / 'bin/java'), '-ea', '-Xmx2g', '-cp', str(output), 'evoh.pilot.PilotSmoke'],
                        folder, timeout=300, offline=True, extra_env={'JAVA_TOOL_OPTIONS': '-Xmx2g'}))
    write_json(DATA / 'optimization-trial.json', rows)
    negative = []
    text = (ROOT / rows[-1]['log']).read_text()
    for line in text.splitlines():
        if line.startswith('{'):
            value = json.loads(line)
            if 'negative_control' in value:
                negative.append(value)
    write_json(DATA / 'kernel-controls.json', negative)


if __name__ == '__main__':
    main()
