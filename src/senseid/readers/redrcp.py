"""Phychips RED4S over USB serial (package `redrcp`).

The RED4S has no embedded read in its inventory, so SENSEREAD runs a loop of its own: a short inventory to learn the
EPCs in the field, then an explicit Read of USER 0x100 on each senseRead/Farsens tag, in turns.
"""
import logging
import threading
import time
from typing import List, Optional

from redrcp import NotificationTpeCuiii, NotificationTpeCuiiiRssi, NotificationTpeCuiiiTid, ParamMemory, RedRcp

from ..parsers.farsens.yaml import SENSEID_FARSENS_DEF
from ..parsers.senseread import is_senseid_senseread_epc
from ..parsers.uhf import senseread_read_plan
from .base import SenseidReader
from .model import SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)

SENSEREAD_OP_PERIOD_S = 0.1          # min interval between consecutive operations
SENSEREAD_INVENTORY_WINDOW_S = 0.08  # how long the inventory op holds the air
WATCH_PERIOD_S = 0.5                 # how often the SENSEID worker checks that the port is still there


def _needs_read(epc_hex: str) -> bool:
    try:
        epc = bytes.fromhex(epc_hex)
    except ValueError:
        return False
    return epc[:len(SENSEID_FARSENS_DEF.pen_header)] == bytes(SENSEID_FARSENS_DEF.pen_header) or \
        is_senseid_senseread_epc(epc)


class SenseidReaderRedRcp(SenseidReader):
    """The driver object is made on every connect: redrcp starts its receive thread in the constructor and ends it on
    disconnect, so an object that was disconnected once never receives again."""

    supported_modes = (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD)

    def __init__(self):
        super().__init__()
        self.driver: Optional[RedRcp] = None
        self._worker: Optional[threading.Thread] = None
        self._worker_stop = threading.Event()
        self._seen_lock = threading.Lock()
        self._seen: set = set()
        self._collecting = False
        self._senseread_running = False   # the mode the running inventory started with (set_mode changes it first)

    # ── connection ──────────────────────────────────────

    def _connect(self, connection_string: str):
        self.driver = RedRcp()
        if not self.driver.connect(connection_string=connection_string):
            self._release_driver()
            raise ConnectionError(f'Cannot open {connection_string}')
        self.driver.set_notification_callback(self._on_notification)
        if not self.driver.get_info_model():
            raise ConnectionError(f'No RED4S answers on {connection_string}')
        # NOTE: set_anti_collision_mode / set_query_parameters here used to leave RED4S_v2.2.1_K firmware unable to
        # inventory afterwards. The values stored in the reader's NVM work fine, so we don't override them.

    def _disconnect(self):
        self._stop_worker()
        self._release_driver()

    def _release_driver(self):
        driver, self.driver = self.driver, None
        if driver is None:
            return
        driver.set_notification_callback(None)
        driver.disconnect()
        driver.RX_thread_run = False    # redrcp skips it when the port is already gone, and the thread spins on

    def _read_details(self) -> SenseidReaderDetails:
        detail = self.driver.get_info_detail()
        return SenseidReaderDetails(
            model_name=self.driver.get_info_model(),
            region=detail.region.name if detail else None,
            firmware_version=self.driver.get_info_fw_version(),
            antenna_count=1,
            min_tx_power=detail.min_tx_power if detail else None,
            max_tx_power=detail.max_tx_power if detail else None,
        )

    # ── settings ────────────────────────────────────────

    def _get_tx_power(self) -> float:
        return self.driver.get_tx_power()

    def _set_tx_power(self, dbm: float):
        self.driver.set_tx_power(dbm=dbm)

    def _get_antenna_config(self) -> List[bool]:
        return [True]

    def _set_antenna_config(self, config: List[bool]):
        pass   # one port

    def _apply_mode(self, mode: SenseidReaderMode):
        pass   # read by _start

    # ── inventory ───────────────────────────────────────

    def _start(self):
        self._worker_stop.clear()
        self._senseread_running = self.get_mode() == SenseidReaderMode.SENSEREAD
        if self._senseread_running:
            target = self._senseread_loop
        else:
            if not self.driver.start_auto_read2():
                raise RuntimeError('The reader did not start the inventory')
            target = self._watch
        self._worker = threading.Thread(target=target, daemon=True, name='senseid-SenseidReaderRedRcp-worker')
        self._worker.start()

    def _stop(self):
        self._stop_worker()
        if self.driver is not None and self.driver.is_connected():
            self.driver.stop_auto_read2()
            if self._senseread_running:
                self.driver.set_cw(False)
        self._senseread_running = False

    def _stop_worker(self):
        self._worker_stop.set()
        worker, self._worker = self._worker, None
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=5)   # a Read in flight waits up to the driver's 3 s timeout

    def _connection_lost(self) -> bool:
        if self.driver is not None and self.driver.is_connected():
            return False
        self._report_error(SenseidReaderError(SenseidReaderError.CONNECTION_LOST,
                                              f'{self._connection_string} is gone (USB unplugged?)'))
        return True

    def _watch(self):
        while not self._worker_stop.wait(WATCH_PERIOD_S):
            if self._connection_lost():
                return

    def _on_notification(self, notif: NotificationTpeCuiii | NotificationTpeCuiiiRssi | NotificationTpeCuiiiTid):
        # Runs on redrcp's RxThread, which dies with any exception: catch everything.
        try:
            epc_hex = bytes(notif.epc).hex().upper()
            if self._collecting:
                with self._seen_lock:
                    self._seen.add(epc_hex)
            else:
                self._deliver_rain(epc_hex)
        except Exception:  # noqa: BLE001
            logger.exception('RED4S notification')

    def _senseread_loop(self):
        """Rotating operations: [inventory, read sensor 1, read sensor 2, ...].

        The carrier stays on across consecutive Reads on the RED4S without a set_cw(True) between them (verified).
        The inventory slot refreshes the EPC list, so tags entering the field later are picked up. Tags that carry
        their data in the EPC (SenseID, plain ID) are reported from every inventory slot, and never read."""
        plan = senseread_read_plan()
        sensors: List[str] = []
        op_idx = 0
        while not self._worker_stop.is_set():
            op_start = time.monotonic()
            op = op_idx % (1 + len(sensors))
            op_idx += 1
            if op == 0:
                with self._seen_lock:
                    self._seen.clear()
                self._collecting = True
                try:
                    started = self.driver.start_auto_read2()
                    self._worker_stop.wait(SENSEREAD_INVENTORY_WINDOW_S)
                    self.driver.stop_auto_read2()
                finally:
                    self._collecting = False
                if not started and self._connection_lost():
                    return
                with self._seen_lock:
                    seen = set(self._seen)
                in_field = [e for e in seen if _needs_read(e)]
                # Keep a stable rotation order: newcomers at the end, tags that left dropped.
                sensors[:] = [e for e in sensors if e in in_field] + [e for e in in_field if e not in sensors]
                for epc in seen - set(sensors):
                    self._deliver_rain(epc)
            else:
                epc = sensors[op - 1]
                user_mem = None
                try:
                    data = self.driver.read(epc, ParamMemory.USER, plan['word_offset'], plan['word_count'])
                    if data:
                        user_mem = bytes(data).hex().upper()
                except Exception as e:  # noqa: BLE001
                    logger.debug('SENSEREAD read(%s) failed: %s', epc, e)
                if self._worker_stop.is_set():
                    return
                if user_mem is None and self._connection_lost():
                    return
                self._deliver_rain(epc, user_mem)
            remaining = SENSEREAD_OP_PERIOD_S - (time.monotonic() - op_start)
            if remaining > 0:
                self._worker_stop.wait(remaining)
