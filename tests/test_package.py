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
