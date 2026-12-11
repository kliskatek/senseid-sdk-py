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
