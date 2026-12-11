"""SenseID readers: one API for every supported reader.

    from senseid.readers import SenseidReaderConnectionInfo, SupportedSenseidReader, create_SenseidReader

    reader = create_SenseidReader(SenseidReaderConnectionInfo(SupportedSenseidReader.ZEBRA_LLRP, '192.168.1.10'))
    if reader.connect('192.168.1.10'):
        reader.start_inventory_async(print)
        ...
        reader.disconnect()

Callbacks are called from a thread of the SDK, never from the reader's own I/O thread; see `base.SenseidReader`.
"""
import importlib
from typing import Optional, Union

from .base import SenseidReader
from .model import (ReaderState, SenseidReaderConnectionInfo, SenseidReaderDetails, SenseidReaderError,
                    SenseidReaderMode, SupportedSenseidReader)

__all__ = ['SenseidReader', 'ReaderState', 'SenseidReaderConnectionInfo', 'SenseidReaderDetails',
           'SenseidReaderError', 'SenseidReaderMode', 'SupportedSenseidReader', 'create_SenseidReader',
           'get_supported_readers']

# driver -> (module, class, pip extra that installs its dependencies)
_DRIVERS = {
    SupportedSenseidReader.ACR1552: ('.acr1552', 'SenseidAcr1552', 'nfc'),
    SupportedSenseidReader.IMPINJ_IOT: ('.impinj_iot', 'SenseidImpinjIot', 'impinj'),
    SupportedSenseidReader.IMPINJ_LLRP: ('.impinj_llrp', 'SenseidImpinjLlrp', 'impinj'),
    SupportedSenseidReader.KLSBLELCR: ('.klsblelcr', 'SenseidKlSbleLcr', 'sble'),
    SupportedSenseidReader.NURAPY: ('.nurapy', 'SenseidNurapy', 'nur'),
    SupportedSenseidReader.REDRCP: ('.redrcp', 'SenseidReaderRedRcp', 'redrcp'),
    SupportedSenseidReader.THINGMAGIC_LLRP: ('.thingmagic_llrp', 'SenseidThingMagicLlrp', 'thingmagic'),
    SupportedSenseidReader.ZEBRA_LLRP: ('.zebra_llrp', 'SenseidZebraLlrp', 'zebra'),
}


def get_supported_readers():
    return [reader.value for reader in SupportedSenseidReader]


def create_SenseidReader(reader_info: Union[SenseidReaderConnectionInfo, SupportedSenseidReader, str],
                         notification_callback=None) -> SenseidReader:
    """Create the reader object for a driver (not connected yet).

    reader_info: a SenseidReaderConnectionInfo, or just the driver (enum or its name). notification_callback is
    accepted for compatibility and ignored: pass it to start_inventory_async()."""
    username: Optional[str] = None
    password: Optional[str] = None
    if isinstance(reader_info, SenseidReaderConnectionInfo):
        driver = reader_info.driver
        username, password = reader_info.username, reader_info.password
    else:
        driver = reader_info
    driver = SupportedSenseidReader(driver)
    module_name, class_name, extra = _DRIVERS[driver]
    try:
        module = importlib.import_module(module_name, __name__)
    except ImportError as e:
        raise ImportError(f'{driver.value} needs extra dependencies: pip install "senseid[{extra}]" ({e})') from e
    cls = getattr(module, class_name)
    if driver == SupportedSenseidReader.IMPINJ_IOT:
        return cls(username=username, password=password)
    return cls()
