import logging
import threading
import time
from typing import List, Optional

from nurapy import InventoryStreamNotification, ModuleSetup, ModuleSetupFlags, NurAPY, NurDeviceCaps, NurTagDataMeta
from nurapy.protocol.command.inv_read_config import IrBank, IrType
from nurapy.protocol.command.module_setup import (ModuleSetupLinkFreq,
                                                  ModuleSetupRxDec,
                                                  ModuleSetupInvTarget,
                                                  ModuleSetupPowerSave)

from ..parsers.uhf import senseread_read_plan
from .base import SenseidReader
from .model import SenseidReaderDetails, SenseidReaderError, SenseidReaderMode

logger = logging.getLogger(__name__)

# Sessions used by the inventory stream.
#
# Plain inventory (SENSEID mode, and the plain phase of SENSEREAD): session 0.
# SenseID tags reset their flag on every measurement and passive ID tags on
# every power loss, so S0 reads both as fast as they can answer.
#
# Embedded-read phase of SENSEREAD: session 1. senseRead tags stay powered, so
# their S0 flag never goes back to A: in S0 they are read once and then go
# silent. The dual target (AB) does not save them on the STIX, because the
# module only switches to B after a round with no tags and a SenseID tag in
# the field answers every round. S1 brings them back to A after ~0.5 s.
# Each session has its own flag, so the S0 phase does not spend the S1 one.
SESSION_PLAIN = 0
SESSION_IR = 1

# SENSEREAD alternates two phases, because a STIX inventory with embedded read
# only reports the tags that answer the read: SenseID tags (inventory only) and
# ID tags without User memory at 0x100 drop out of it. The carrier stays on
# through the switch (~50 ms), so SenseID tags keep harvesting during the
# embedded-read phase. The embedded-read phase has to outlast the S1
# persistence (~0.56 s measured) to catch each senseRead tag at least once.
SENSEREAD_IR_PHASE_S = 1.6
SENSEREAD_PLAIN_PHASE_S = 0.6


# How often the worker thread checks that the USB port is still there.
WATCH_PERIOD_S = 0.5


class SenseidNurapy(SenseidReader):
    """Nordic ID NUR modules (STIX, Sampo) over USB serial (package `nurapy`).

    nurapy answers commands from its RxThread and hands inventory notifications to its CallbackThread, both through
    the same response queue: every driver command goes through `_io`, whichever thread sends it (public calls, the
    stream restart in the notification, the SENSEREAD phase switch). Nothing but `_deliver` runs under it, so a slow
    application never holds the module."""

    supported_modes = (SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD)

    def __init__(self):
        super().__init__()
        self.driver = NurAPY()
        self.device_caps: Optional[NurDeviceCaps] = None
        self._io = threading.RLock()
        self._streaming = False
        self._switching = False
        self._ir_active = False
        self._worker: Optional[threading.Thread] = None
        self._worker_stop = threading.Event()

    # ── connection ──────────────────────────────────────

    def _connect(self, connection_string: str):
        if not self.driver.connect(connection_string=connection_string):
            raise ConnectionError(f'Cannot open {connection_string}')
        self.driver.set_notification_callback(self._on_notification)
        with self._io:
            # STIX modules can come up still running a continuous inventory from the previous session (especially
            # after a USB re-enumerate). RfidDemo sends STOPALLCONT right after PING; without it our first commands
            # race with the module's stream and the radio looks half-broken.
            try:
                self.driver.stop_all_cont()
            except Exception as e:  # noqa: BLE001
                logger.debug('stop_all_cont on connect: %s', e)
            if self.driver.get_reader_info() is None:
                raise ConnectionError(f'No NUR module answers on {connection_string}')
            self.device_caps = self.driver.get_device_capabilities()
            # SenseID tags only answer at BLF ~256 kHz Miller 4 (measured on the STIX: nothing at 320 kHz M2 or
            # 160 kHz M4). AUTOPERIOD = NOT_IN_USE: with the auto power save on, the module duty-cycles the carrier
            # itself and halves the read rate (RfidDemo turns it off on every connect).
            setup = ModuleSetup()
            setup.link_freq = ModuleSetupLinkFreq.BLF_256
            setup.rx_decoding = ModuleSetupRxDec.MILLER_4
            setup.inventory_q = 2
            setup.inventory_session = SESSION_PLAIN
            setup.inventory_target = ModuleSetupInvTarget.AB
            setup.period_setup = ModuleSetupPowerSave.NOT_IN_USE
            self.driver.set_module_setup(setup_flags=[ModuleSetupFlags.LINKFREQ, ModuleSetupFlags.RXDEC,
                                                      ModuleSetupFlags.INVQ, ModuleSetupFlags.INVSESSION,
                                                      ModuleSetupFlags.INVTARGET, ModuleSetupFlags.AUTOPERIOD],
                                         module_setup=setup)
            self.driver.set_inventory_read_config(active=False)
        self._set_tx_power(self.device_caps.maxTxdBm)
        self._set_antenna_config([True])

    def _disconnect(self):
        self._stop_worker()
        self.driver.set_notification_callback(None)
        self.driver.disconnect()

    def _read_details(self) -> SenseidReaderDetails:
        with self._io:
            info = self.driver.get_reader_info()
            setup = self.driver.get_module_setup(setup_flags=[ModuleSetupFlags.REGION])
        caps = self.device_caps
        return SenseidReaderDetails(
            model_name=info.name if info else None,
            region=setup.region_id.name if setup else None,
            firmware_version=info.sw_version if info else None,
            antenna_count=info.num_antennas if info else None,
            min_tx_power=caps.maxTxdBm - (caps.txSteps - 1) * caps.txAttnStep if caps else None,
            max_tx_power=caps.maxTxdBm if caps else None,
        )

    # ── settings (same power on every antenna) ──────────

    def _get_tx_power(self) -> float:
        with self._io:
            setup = self.driver.get_module_setup(setup_flags=[ModuleSetupFlags.TXLEVEL])
        return self.device_caps.maxTxdBm - setup.tx_level / self.device_caps.txAttnStep

    def _set_tx_power(self, dbm: float):
        setup = ModuleSetup()
        setup.tx_level = int((self.device_caps.maxTxdBm - dbm) * self.device_caps.txAttnStep)
        with self._io:
            self.driver.set_module_setup(setup_flags=[ModuleSetupFlags.TXLEVEL], module_setup=setup)

    def _get_antenna_config(self) -> List[bool]:
        with self._io:
            setup = self.driver.get_module_setup(setup_flags=[ModuleSetupFlags.ANTMASK])
        count = self.details.antenna_count if self.details and self.details.antenna_count else 1
        return [bool((setup.antenna_mask >> i) & 1) for i in range(count)]

    def _set_antenna_config(self, config: List[bool]):
        setup = ModuleSetup()
        setup.antenna_mask = sum(1 << i for i, on in enumerate(config) if on)
        setup.selected_antenna = 255  # automatic selection
        with self._io:
            self.driver.set_module_setup(setup_flags=[ModuleSetupFlags.ANTMASK, ModuleSetupFlags.SELECTEDANT],
                                         module_setup=setup)

    def _apply_mode(self, mode: SenseidReaderMode):
        pass   # read by _start: the SENSEREAD phases need the stream stopped

    # ── inventory ───────────────────────────────────────

    def _configure_phase(self, ir: bool):
        """Session and embedded read for the next stream. Call with the stream stopped and `_io` held."""
        if ir:
            # Embedded User read on every inventoried tag (NUR_CMD_INVENTORYREAD, 0x41; INVREADCONFIG, 0x23, is
            # rejected as INVALID_COMMAND on this module class). 6 words: on the STIX, 4 words made the senseRead
            # RHAT return an all-zero datagram in ~40% of the reads, while 3 and 6 words came back clean.
            plan = senseread_read_plan()
            self.driver.set_inventory_read_config(active=True, bank=IrBank.USER, word_address=plan['word_offset'],
                                                  word_length=plan['word_count'], ir_type=IrType.EPC_AND_DATA)
        else:
            self.driver.set_inventory_read_config(active=False)
        setup = ModuleSetup()
        setup.inventory_session = SESSION_IR if ir else SESSION_PLAIN
        setup.inventory_target = ModuleSetupInvTarget.AB
        self.driver.set_module_setup(setup_flags=[ModuleSetupFlags.INVSESSION, ModuleSetupFlags.INVTARGET],
                                     module_setup=setup)
        self._ir_active = ir

    def _start(self):
        senseread = self.get_mode() == SenseidReaderMode.SENSEREAD
        with self._io:
            self._configure_phase(ir=senseread)
            self._streaming = True
            if not self.driver.start_inventory_stream():
                self._streaming = False
                raise RuntimeError('The module did not start the inventory stream')
        if senseread:
            logger.info('SENSEREAD: %.1f s with User-memory read (S%d) / %.1f s plain (S%d)',
                        SENSEREAD_IR_PHASE_S, SESSION_IR, SENSEREAD_PLAIN_PHASE_S, SESSION_PLAIN)
        self._worker_stop.clear()
        self._worker = threading.Thread(target=self._work, args=(senseread,), daemon=True,
                                        name='senseid-SenseidNurapy-worker')
        self._worker.start()

    def _stop(self):
        self._stop_worker()
        with self._io:
            was_streaming, self._streaming = self._streaming, False
            if was_streaming and self.driver.is_connected():
                self.driver.stop_inventory_stream()
                if self._ir_active:
                    self.driver.set_inventory_read_config(active=False)
                    self._ir_active = False

    def _stop_worker(self):
        self._worker_stop.set()
        worker, self._worker = self._worker, None
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=3)

    def _work(self, senseread: bool):
        """Watches the USB port and, in SENSEREAD, alternates the two phases."""
        ir = True
        next_switch = time.monotonic() + SENSEREAD_IR_PHASE_S
        while not self._worker_stop.wait(WATCH_PERIOD_S if not senseread else
                                         min(WATCH_PERIOD_S, max(0.0, next_switch - time.monotonic()))):
            if not self.driver.is_connected():
                self._streaming = False
                self._report_error(SenseidReaderError(SenseidReaderError.CONNECTION_LOST,
                                                      f'{self._connection_string} is gone (USB unplugged?)'))
                return
            if not senseread or time.monotonic() < next_switch:
                continue
            ir = not ir
            next_switch = time.monotonic() + (SENSEREAD_IR_PHASE_S if ir else SENSEREAD_PLAIN_PHASE_S)
            with self._io:
                if self._worker_stop.is_set():
                    return
                self._switching = True
                try:
                    self.driver.stop_inventory_stream()
                    self._configure_phase(ir)
                    self.driver.start_inventory_stream()
                except Exception as e:  # noqa: BLE001
                    logger.error('SENSEREAD phase switch failed: %s', e)
                finally:
                    self._switching = False

    def _on_notification(self, notification: InventoryStreamNotification, tags: List[NurTagDataMeta]):
        # Runs on nurapy's CallbackThread, which dies with any exception: catch everything.
        try:
            with self._io:
                # ACK first (the module asks for one on every notification), as the NUR micro API does, so it goes
                # on reading while the tags are handed over.
                self.driver.clear_notified_tags()
                # The module stops the stream on its own every ~20 s; restart it unless the stop is ours.
                if notification.stopped and self._streaming and not self._switching:
                    logger.info('Restarting inventory stream')
                    self.driver.start_inventory_stream()
            # In the plain phase of SENSEREAD, senseRead and Farsens tags come without User memory (data None, as a
            # stale datagram would): they still show up as alive.
            for tag in tags:
                epc = bytes(tag.epc).hex().upper() if tag.epc is not None else ''
                self._deliver_rain(epc, bytes(tag.user_mem).hex().upper() if tag.user_mem else None)
        except Exception:  # noqa: BLE001
            logger.exception('NUR notification')
