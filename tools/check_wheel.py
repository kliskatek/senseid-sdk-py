"""Check a built wheel before publishing: the five definitions are in, and nothing that should not be.

    python -m build && python tools/check_wheel.py dist/senseid-*.whl

A clone without --recursive has no definitions (they are a git submodule) and would build a wheel without them.
"""
import sys
import zipfile

DEFINITIONS = {'senseid_rain.yaml', 'senseid_senseread.yaml', 'senseid_farsens.yaml', 'senseid_ble.yaml',
               'senseid_nfc.yaml'}
FORBIDDEN = ('/.git', '.vscode/', '.idea/', '__pycache__/', 'tests/', 'examples/')


def check(path: str) -> list:
    names = zipfile.ZipFile(path).namelist()
    problems = []
    found = {n.rsplit('/', 1)[-1] for n in names if n.startswith('senseid/definitions/') and n.endswith('.yaml')}
    if found != DEFINITIONS:
        problems.append(f'definitions: missing {sorted(DEFINITIONS - found)}, unexpected {sorted(found - DEFINITIONS)}')
    for name in names:
        if any(f in name for f in FORBIDDEN):
            problems.append(f'should not be in the wheel: {name}')
    return problems


if __name__ == '__main__':
    wheels = sys.argv[1:]
    if not wheels:
        sys.exit(__doc__)
    failed = False
    for wheel in wheels:
        problems = check(wheel)
        print(f'{wheel}: {"ok" if not problems else "FAILED"}')
        for p in problems:
            print('  ' + p)
        failed |= bool(problems)
    sys.exit(1 if failed else 0)
