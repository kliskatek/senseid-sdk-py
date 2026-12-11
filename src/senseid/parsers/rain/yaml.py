"""Kept for 1.x code: the definitions are loaded by `senseid.parsers.definitions`."""
from ..definitions import SenseidDataDef as SenseidRainDataDef
from ..definitions import SenseidDefinition as SenseidRainDef
from ..definitions import SenseidTransformType, SenseidTypeDef as SenseidRainTypeDef, SenseidValueType
from ..definitions import definition

SENSEID_RAIN_DEF: SenseidRainDef = definition('rain')

__all__ = ['SenseidRainDataDef', 'SenseidRainDef', 'SenseidTransformType', 'SenseidRainTypeDef', 'SenseidValueType', 'SENSEID_RAIN_DEF']
