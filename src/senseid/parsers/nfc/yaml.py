"""Kept for 1.x code: the definitions are loaded by `senseid.parsers.definitions`."""
from ..definitions import SenseidDataDef as SenseidNfcDataDef
from ..definitions import SenseidDefinition as SenseidNfcDef
from ..definitions import SenseidTransformType, SenseidTypeDef as SenseidNfcTypeDef, SenseidValueType
from ..definitions import definition

SENSEID_NFC_DEF: SenseidNfcDef = definition('nfc')

__all__ = ['SenseidNfcDataDef', 'SenseidNfcDef', 'SenseidTransformType', 'SenseidNfcTypeDef', 'SenseidValueType', 'SENSEID_NFC_DEF']
