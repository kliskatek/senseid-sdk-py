"""Package checks: version, definitions present (a clone without --recursive would build without them), imports."""
import importlib

import pytest
from importlib.resources import files

import senseid
from senseid.__about__ import __version__

DEFINITIONS = ['senseid_rain.yaml', 'senseid_senseread.yaml', 'senseid_farsens.yaml', 'senseid_ble.yaml',
               'senseid_nfc.yaml']


def test_version_exported():
    assert senseid.__version__ == __version__


@pytest.mark.parametrize('name', DEFINITIONS)
def test_definitions_present(name):
    text = files('senseid').joinpath('definitions').joinpath(name).read_text(encoding='utf-8')
    assert 'types' in text


@pytest.mark.parametrize('module', ['senseid.parsers.rain', 'senseid.parsers.senseread', 'senseid.parsers.farsens',
                                    'senseid.parsers.ble', 'senseid.parsers.nfc', 'senseid.readers'])
def test_imports(module):
    importlib.import_module(module)


def test_every_driver_has_a_plain_import():
    """PyInstaller (the OSIRIS installer) only finds modules named in import statements, not in importlib calls."""
    import ast
    import pathlib

    import senseid.readers as readers
    tree = ast.parse(pathlib.Path(readers.__file__).read_text(encoding='utf-8'))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level == 1}
    for driver, (load, extra) in readers._DRIVERS.items():
        assert load.__code__.co_names, driver
        assert any(name in imported for name in load.__code__.co_names), driver
    assert {'acr1552', 'impinj_iot', 'impinj_llrp', 'klsblelcr', 'nurapy', 'redrcp', 'thingmagic_llrp',
            'zebra_llrp'} <= imported


def test_missing_extra_says_what_to_install(monkeypatch):
    import senseid.readers as readers
    from senseid.readers import SupportedSenseidReader, create_SenseidReader

    def missing():
        raise ImportError('No module named nurapy')

    monkeypatch.setitem(readers._DRIVERS, SupportedSenseidReader.NURAPY, (missing, 'nur'))
    with pytest.raises(ImportError, match=r'senseid\[nur\]'):
        create_SenseidReader(SupportedSenseidReader.NURAPY)


def _pyproject():
    tomllib = pytest.importorskip('tomllib')        # Python 3.11+
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[1] / 'pyproject.toml'
    return tomllib.loads(path.read_text(encoding='utf-8'))['project']


def test_extras_named_in_the_code_exist():
    import re

    import senseid.readers as readers
    from senseid.readers.scanner import MulticastDnsServiceDiscoveryScanner, PcscScanner, SerialPortScanner
    extras = _pyproject()['optional-dependencies']
    named = {extra for _, extra in readers._DRIVERS.values()}
    for source in (MulticastDnsServiceDiscoveryScanner, PcscScanner, SerialPortScanner):
        named |= set(re.findall(r'senseid\[(\w+)\]', source.INSTALL_HINT))
    assert named <= set(extras), named - set(extras)


def test_all_is_every_extra():
    project = _pyproject()
    extras = project['optional-dependencies']
    union = {req for name, reqs in extras.items() if name not in ('all', 'dev') for req in reqs}
    assert set(extras['all']) == union
    assert project['dependencies'] == ['pyyaml', 'dataclasses_json']     # parsers only


EXAMPLES = __import__('pathlib').Path(__file__).resolve().parents[1] / 'examples'


def test_parse_example_runs(capsys):
    import runpy
    runpy.run_path(str(EXAMPLES / 'parse_tags.py'), run_name='__main__')
    out = capsys.readouterr().out
    assert 'EVAL-SREAD-RHAT' in out and 'status=stale' in out and 'EVAL-SNFC-RHAT' in out


@pytest.mark.parametrize('name', ['inventory.py', 'scan_readers.py', 'discover_mdns.py'])
def test_examples_compile(name):
    source = (EXAMPLES / name).read_text(encoding='utf-8')
    compile(source, name, 'exec')
    assert 'src.senseid' not in source
