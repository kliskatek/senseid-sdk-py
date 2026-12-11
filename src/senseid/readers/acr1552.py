"""ACS ACR1552 NFC reader over PC/SC (package `driver-snfc-py-acr1552`), for SenseNFC tags (NTAG5).

NDEF: polls the tag and parses its NDEF URI. BULK: switches the tag firmware to bulk sampling and hands over every
sample of the 50-block buffer when its write index moves.

When the tag stops answering, the inventory ends with a fatal NFC_TAG_COMMS_ERROR. resume_from_error() then tries to
reach the tag again: on success it reports a non-fatal NFC_RECOVERED and goes on; without a tag on the reader it
reports NFC_TAG_COMMS_ERROR again, so the app can keep asking the user to put it back.
"""
import logging
import threading
from datetime import datetime, timedelta
from typing import List, Optional

from driver_snfc_py_acr1552.acr1552 import Acr1552

from ..parsers import SenseidTag, SenseidTechnologies
from ..parsers.nfc import Endianness, convert_to_uint, parse_nfc_bulk_sample, parse_nfc_ndef
from ..parsers.nfc.yaml import SENSEID_NFC_DEF
from .base import SenseidReader
from .model import ReaderState, SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)


class SenseidAcr1552(SenseidReader):
    technology = SenseidTechnologies.NFC
    supported_modes = (SenseidReaderMode.NDEF, SenseidReaderMode.BULK)
    RESUME_ERROR_TYPE = 'NFC_TAG_COMMS_ERROR'
    COMMS_ERROR = 'NFC_TAG_COMMS_ERROR'
    RECOVERED = 'NFC_RECOVERED'

    NTAG5_NDEF_BASE_BLOCK = 0
    NTAG5_NDEF_HEADER_NBLOCKS = 2
    NTAG5_IDX_BLOCK = 50
    NTAG5_IDX_NBLOCKS = 1
    NTAG5_DATA_BASE_BLOCK = 0
    NTAG5_DATA_NBLOCKS = 50
    BULK_SAMPLE_INTERVAL_MS = 10  # the tag firmware samples every 10 ms

    MAX_RECONNECT_ATTEMPTS = 3
    MAX_CONSECUTIVE_FAILURES = 5

    def __init__(self):
        super().__init__()
        self.driver = Acr1552()
        self._poll_thread: Optional[threading.Thread] = None
        self._poll_stop = threading.Event()
        self._detected_type_id: Optional[int] = None   # from the NDEF read, used by the BULK parser
        self._last_bulk_index: Optional[int] = None
        self._last_uid = None
        self._reader_name: Optional[str] = None

    # ── connection ──────────────────────────────────────

    def _connect(self, connection_string: str):
        if not self.driver.connect(connection_string=connection_string):
            raise ConnectionError('No PC/SC card reader found')
        self._reader_name = connection_string
        try:
            self.driver.set_power(True)
        except Exception:  # noqa: BLE001
            pass  # fails on Windows without a tag on the reader

    def _disconnect(self):
        self._stop_polling()
        try:
            self.driver.set_power(True)  # field on, so a later connect finds the tag
        except Exception:  # noqa: BLE001
            pass
        try:
            self.driver.disconnect()
        except Exception:  # noqa: BLE001
            logger.debug('ACR1552 disconnect', exc_info=True)

    def _read_details(self) -> SenseidReaderDetails:
        return SenseidReaderDetails(model_name='ACR1552', region=None, firmware_version=None, antenna_count=1,
                                    min_tx_power=None, max_tx_power=None)

    # ── settings: one fixed antenna, no power control ──

    def _get_tx_power(self) -> Optional[float]:
        return None

    def _set_tx_power(self, dbm: float):
        pass

    def _get_antenna_config(self) -> List[bool]:
        return [True]

    def _set_antenna_config(self, config: List[bool]):
        pass

    def _apply_mode(self, mode: SenseidReaderMode):
        self._last_bulk_index = None
        self._last_uid = None

    # ── inventory ───────────────────────────────────────

    def _start(self):
        self._poll_stop.clear()
        loop = self._bulk_loop if self.get_mode() == SenseidReaderMode.BULK else self._ndef_loop
        self._poll_thread = threading.Thread(target=loop, daemon=True, name='senseid-SenseidAcr1552-poll')
        self._poll_thread.start()

    def _stop(self):
        self._stop_polling()

    def _stop_polling(self):
        self._poll_stop.set()
        thread, self._poll_thread = self._poll_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)

    def _resume(self):
        self._delivery.pause(self.STOP_WAIT)
        self._stop_polling()
        for attempt in range(1, self.MAX_RECONNECT_ATTEMPTS + 1):
            try:
                self.driver.disconnect()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.driver.connect(connection_string=self._connection_string)
                if self.driver.is_pc_connected():
                    self.driver.set_power(True)
                    self._apply_mode(self._mode)
                    self._delivery.open(self.notification_callback, self.error_callback)
                    self._start()
                    self._state = ReaderState.RUNNING
                    self.last_error = None
                    logger.info('NFC reconnected on attempt %d', attempt)
                    self._report_error(SenseidReaderError(self.RECOVERED, 'NFC communication restored'), fatal=False)
                    return
            except Exception as e:  # noqa: BLE001
                logger.warning('NFC reconnect attempt %d: %s', attempt, e)
            logger.warning('NFC reconnect attempt %d/%d failed: tag not on the reader?', attempt,
                           self.MAX_RECONNECT_ATTEMPTS)
        raise ConnectionError('NFC tag not detected')

    def _comms_lost(self, why: str):
        logger.warning('NFC %s: %s', self.get_mode().value, why)
        try:
            self.driver.disconnect()
        except Exception:  # noqa: BLE001
            pass
        self._report_error(SenseidReaderError(self.COMMS_ERROR, 'NFC tag communication lost'))

    def _ndef_loop(self):
        had_tag = False
        failures = 0
        switched_to_ndef = False
        while not self._poll_stop.is_set():
            try:
                uid = self.driver.get_uid()
                if uid is not None:
                    had_tag = True
                    failures = 0
                    if not switched_to_ndef:   # the tag firmware may still be in BULK
                        self.driver.change_fw_mode(False)
                        switched_to_ndef = True
                        self._poll_stop.wait(0.2)
                        continue
                    self._deliver(self._read_and_parse_ndef(uid))
                elif had_tag:
                    failures += 1
                    if failures >= self.MAX_CONSECUTIVE_FAILURES:
                        self._comms_lost('tag gone')
                        return
            except Exception as e:  # noqa: BLE001
                self._comms_lost(f'poll error: {e}')
                return
            self._poll_stop.wait(0.5)

    def _bulk_loop(self):
        had_tag = False
        failures = 0
        while not self._poll_stop.is_set():
            try:
                uid = self.driver.get_uid()
                if uid is not None:
                    had_tag = True
                    failures = 0
                    if uid != self._last_uid:   # a new tag: switch it to bulk sampling
                        self._last_uid = uid
                        self.driver.change_fw_mode(True)
                        self._last_bulk_index = None
                        self._poll_stop.wait(0.2)
                        continue
                    index = self._read_tag_index()
                    if index is not None and index != self._last_bulk_index:
                        raw = self.driver.read_data(self.NTAG5_DATA_BASE_BLOCK, self.NTAG5_DATA_NBLOCKS)
                        if raw is not None:
                            if len(raw) >= 2 and raw[0] == 0xE1 and raw[1] == 0x40:   # still NDEF: switch again
                                self.driver.change_fw_mode(True)
                                self._poll_stop.wait(0.2)
                                continue
                            values = convert_to_uint(raw, 2, Endianness.LITTLE.value)
                            if values:
                                self._last_bulk_index = index
                                self._deliver_bulk_samples(values, uid)
                elif had_tag:
                    failures += 1
                    if failures >= self.MAX_CONSECUTIVE_FAILURES:
                        self._comms_lost('tag gone')
                        return
            except Exception as e:  # noqa: BLE001
                self._comms_lost(f'poll error: {e}')
                return
            self._poll_stop.wait(0.02)

    # ── tag data ────────────────────────────────────────

    def _read_and_parse_ndef(self, uid) -> Optional[SenseidTag]:
        header = self.driver.read_data(self.NTAG5_NDEF_BASE_BLOCK, self.NTAG5_NDEF_HEADER_NBLOCKS)
        if header is None or len(header) < 6:
            return None
        if header[0] != 0xE1 or header[1] != 0x40 or header[4] != 0x03:
            return None
        total_blocks = (4 + 1 + 1 + header[5] + 3) // 4
        data = self.driver.read_data(self.NTAG5_NDEF_BASE_BLOCK, total_blocks)
        if data is None:
            return None
        tag, type_id = parse_nfc_ndef(bytearray(data), uid=bytearray(uid).hex().upper() if uid else None)
        if type_id is not None:
            self._detected_type_id = type_id
        return tag

    def _read_tag_index(self) -> Optional[int]:
        data = self.driver.read_data(self.NTAG5_IDX_BLOCK, self.NTAG5_IDX_NBLOCKS)
        values = convert_to_uint(data, 4, Endianness.LITTLE.value)
        return values[0] if values else None

    def _deliver_bulk_samples(self, values: list, uid):
        """One tag per sample, grouped by the type's data_def size; the last sample is ~now, each one before 10 ms
        earlier."""
        type_id = self._detected_type_id or SENSEID_NFC_DEF.default_type
        type_def = SENSEID_NFC_DEF.types.get(type_id)
        if type_def is None:
            return
        size = len(type_def.data_def)
        uid_str = bytearray(uid).hex().upper() if uid else None
        total = len(values) // size
        now = datetime.now()
        for i in range(total):
            when = now - timedelta(milliseconds=self.BULK_SAMPLE_INTERVAL_MS * (total - 1 - i))
            self._deliver(parse_nfc_bulk_sample(values[i * size:(i + 1) * size], i, type_id, uid=uid_str,
                                                timestamp=when))
