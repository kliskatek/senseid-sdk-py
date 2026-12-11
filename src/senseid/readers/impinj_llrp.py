"""Impinj Speedway (R120/R220/R420) and R700 in LLRP mode (package `impinj-llrp`, on sllurp).

Like the Zebra, the reader takes power, antennas and the embedded read only when an inventory starts, so the base
class restarts the inventory to apply them while running.
"""
import logging
from typing import List

from impinj_llrp import ImpinjLlrp, ImpinjLlrpTagReport

from ..parsers.senseread.yaml import SENSEID_SENSEREAD_DEF
from ..parsers.uhf import senseread_read_plan
from .base import SenseidReader
from .model import SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)


class SenseidImpinjLlrp(SenseidReader):
    supported_modes = (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD)
    restart_to_apply = True

    def __init__(self):
        super().__init__()
        self.driver = ImpinjLlrp()

    def _connect(self, connection_string: str):
        if not self.driver.connect(ip=connection_string):
            raise ConnectionError(f'Cannot open LLRP on {connection_string}')
        self.driver.set_notification_callback(self._on_report)
        if hasattr(self.driver, 'set_connection_lost_callback'):
            self.driver.set_connection_lost_callback(self._on_connection_lost)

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
        self.driver.set_tx_power_dbm(dbm)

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
            # Only the SenseID family (first EPC byte 0x00): with commercial tags (0xE2...) sharing the Speedway's
            # dual-target AISpec, the embedded USER read dropped to ~16/s and almost never hit a SenseRead tag.
            self.driver.set_tag_filter([f'{SENSEID_SENSEREAD_DEF.pen_header[0]:02X}'])
        else:
            self.driver.set_tag_memory_reads(None)
            self.driver.set_tag_filter(None)

    def _start(self):
        if self.driver.start() is False:
            raise RuntimeError('The reader did not start the inventory')

    def _stop(self):
        if self.driver.stop() is False:
            raise RuntimeError('The reader did not stop the inventory')

    def _on_report(self, report: ImpinjLlrpTagReport):
        self._deliver_rain(report.epc, report.user_mem)

    def _on_connection_lost(self, message: str):
        self._report_error(SenseidReaderError(SenseidReaderError.CONNECTION_LOST, message))
