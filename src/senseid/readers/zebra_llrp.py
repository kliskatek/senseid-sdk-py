"""Zebra FX7500 / FX9600 over LLRP (package `zebra-llrp`, on sllurp).

The reader takes power, antennas and the embedded read only when an inventory starts (the driver opens a new LLRP
session per start/stop), so the base class restarts the inventory to apply them while running.
"""
import logging
import time
from typing import List

from zebra_llrp import FX7500RfMode, FX9600RfMode, ZebraLlrp, ZebraLlrpTagReport

from ..parsers.uhf import senseread_read_plan
from .base import SenseidReader
from .model import SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)


class SenseidZebraLlrp(SenseidReader):
    supported_modes = (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD)
    restart_to_apply = True
    CAPABILITIES_TIMEOUT = 4.0  # s; the FX9600 can take ~3 s to report its capabilities

    def __init__(self):
        super().__init__()
        self.driver = ZebraLlrp()

    def _connect(self, connection_string: str):
        if not self.driver.connect(ip=connection_string):
            raise ConnectionError(f'Cannot open LLRP on {connection_string}')
        self.driver.set_notification_callback(self._on_report)
        if hasattr(self.driver, 'set_connection_lost_callback'):   # zebra-llrp >= 0.7.1
            self.driver.set_connection_lost_callback(self._on_connection_lost)
        deadline = time.monotonic() + self.CAPABILITIES_TIMEOUT
        info = self.driver.get_reader_info()
        while not (info and info.firmware_version) and time.monotonic() < deadline:
            time.sleep(0.1)
            info = self.driver.get_reader_info()
        self.driver.set_tx_power(0)            # index 0 = max power
        self.driver.set_antenna_config([1])
        # SenseID-compatible RF mode (M4, BLF 256 kHz, Tari 25 us, PIE 1.5): the numeric id differs per model.
        model = info.model if info and info.model else ''
        self.driver.set_rf_mode(FX7500RfMode.M4_BLF256_T25_P15 if 'FX7500' in model
                                else FX9600RfMode.M4_BLF256_T25_P15)
        # Session S1 (the flag reverts after ~500 ms) with dual target (Motorola EnableABFlip), so the same tag is
        # singulated again and again.
        self.driver.set_session(1)
        self.driver.set_dual_target(True)
        # TRext: the FX firmware needs it to read SenseID tags (zebra-llrp restores sllurp's encoder on disconnect).
        self.driver.set_trext(True)

    def _disconnect(self):
        self.driver.disconnect()

    def _read_details(self) -> SenseidReaderDetails:
        info = self.driver.get_reader_info()
        if info is None:
            return None
        return SenseidReaderDetails(
            model_name=info.model,
            region=info.region,
            firmware_version=info.firmware_version,
            antenna_count=info.antenna_count,
            min_tx_power=info.min_tx_power_dbm,
            max_tx_power=info.max_tx_power_dbm,
        )

    def _get_tx_power(self) -> float:
        return self.driver.get_tx_power_dbm()

    def _set_tx_power(self, dbm: float):
        d = self.details
        if d is not None and d.max_tx_power is not None and dbm >= d.max_tx_power:
            self.driver.set_tx_power(0)        # index 0 = max (the dBm table has no exact max entry)
        else:
            self.driver.set_tx_power_dbm(dbm=dbm)

    def _get_antenna_config(self) -> List[bool]:
        count = self.details.antenna_count if self.details and self.details.antenna_count else 4
        active = set(self.driver.get_antenna_config())
        return [port in active for port in range(1, count + 1)]

    def _set_antenna_config(self, config: List[bool]):
        self.driver.set_antenna_config([i + 1 for i, on in enumerate(config) if on])

    def _apply_mode(self, mode: SenseidReaderMode):
        if mode == SenseidReaderMode.SENSEREAD:
            plan = senseread_read_plan()
            self.driver.set_tag_memory_reads([{'memoryBank': plan['memory_bank'], 'wordOffset': plan['word_offset'],
                                               'wordCount': plan['word_count']}])
        else:
            self.driver.set_tag_memory_reads(None)

    def _start(self):
        if not self.driver.start():
            raise RuntimeError('The reader did not start the inventory')

    def _stop(self):
        if not self.driver.stop():
            raise RuntimeError('The reader did not stop the inventory')

    def _on_report(self, report: ZebraLlrpTagReport):
        self._deliver_rain(report.epc, report.user_mem)

    def _on_connection_lost(self, message: str):
        self._report_error(SenseidReaderError(SenseidReaderError.CONNECTION_LOST, message))
