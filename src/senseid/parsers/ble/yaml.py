"""Kept for 1.x code: the definitions are loaded by `senseid.parsers.definitions`."""
from ..definitions import SenseidDataDef as SenseidBleDataDef
from ..definitions import SenseidDefinition as SenseidBleDef
from ..definitions import SenseidTransformType, SenseidTypeDef as SenseidBleTypeDef, SenseidValueType
from ..definitions import definition

SENSEID_BLE_DEF: SenseidBleDef = definition('ble')

__all__ = ['SenseidBleDataDef', 'SenseidBleDef', 'SenseidTransformType', 'SenseidBleTypeDef', 'SenseidValueType', 'SENSEID_BLE_DEF']
