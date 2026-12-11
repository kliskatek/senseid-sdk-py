"""Kept for 1.x code: the definitions are loaded by `senseid.parsers.definitions`."""
from ..definitions import SenseidDataDef as SenseidSenseReadDataDef
from ..definitions import SenseidDefinition as SenseidSenseReadDef
from ..definitions import SenseidMemoryBank, SenseidSkipWhen as SenseidSenseReadSkipWhen
from ..definitions import SenseidTransformType, SenseidTypeDef as SenseidSenseReadTypeDef, SenseidValueType
from ..definitions import definition

SENSEID_SENSEREAD_DEF: SenseidSenseReadDef = definition('senseread')

__all__ = ['SenseidSenseReadDataDef', 'SenseidSenseReadDef', 'SenseidMemoryBank', 'SenseidSenseReadSkipWhen', 'SenseidTransformType', 'SenseidSenseReadTypeDef', 'SenseidValueType', 'SENSEID_SENSEREAD_DEF']
