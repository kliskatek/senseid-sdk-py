"""Kept for 1.x code: the definitions are loaded by `senseid.parsers.definitions`."""
from ..definitions import SenseidDataDef as SenseidFarsensDataDef
from ..definitions import SenseidDefinition as SenseidFarsensDef
from ..definitions import SenseidMemoryBank
from ..definitions import SenseidTransformType, SenseidTypeDef as SenseidFarsensTypeDef, SenseidValueType
from ..definitions import definition

SENSEID_FARSENS_DEF: SenseidFarsensDef = definition('farsens')

__all__ = ['SenseidFarsensDataDef', 'SenseidFarsensDef', 'SenseidMemoryBank', 'SenseidTransformType', 'SenseidFarsensTypeDef', 'SenseidValueType', 'SENSEID_FARSENS_DEF']
