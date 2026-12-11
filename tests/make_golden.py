"""Regenerate `golden_parsers.json` from the parsers as they are now.

Run it only when a change of the parsers' output is intended, and review the diff of the JSON before committing:
    python tests/make_golden.py
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

from vectors import golden_cases, parse, summary  # noqa: E402

OUT = pathlib.Path(__file__).parent / 'golden_parsers.json'


def main():
    golden = {}
    for case_id, family, args in golden_cases():
        try:
            golden[case_id] = summary(parse(family, args))
        except Exception as e:  # noqa: BLE001
            golden[case_id] = {'raises': type(e).__name__}
    OUT.write_text(json.dumps(golden, indent=1, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
    raising = [k for k, v in golden.items() if 'raises' in v]
    print(f'{len(golden)} cases written to {OUT.name}; {len(raising)} raise: {raising}')


if __name__ == '__main__':
    main()
