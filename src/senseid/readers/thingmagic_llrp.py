"""ThingMagic fixed readers (Mercury6 / M6) over LLRP.

A small LLRP client of its own, without sllurp: the M6 is configured almost entirely through SET_READER_CONFIG
(session, RF mode and power per antenna, plus ThingMagic custom parameters), and the messages below are the ones the
ThingMagic Mercury API (.NET 1.29) sends to an M6 on firmware 4.19.4.3, captured on the wire (9 Dec 2026).

M6 specifics handled here:
- Antenna detection (ThingMagicAntennaDetection, custom subtype 15). The M6 does not detect every antenna, and with
  detection on it silently transmits on no port at all: 0 tags and no error. The driver turns detection off while
  connected and back on when it disconnects, so it transmits on the configured ports whether or not an antenna is
  detected there. Configure only ports that have an antenna.
- Target strategy (ThingMagicTargetStrategy, subtype 19, inside ProtocolConfiguration > Gen2CustomParameters):
  A, B, AB or BA. With continuous carrier and target A a strong tag is read once and then stays in B; AB keeps it
  answering.
- RF modes (EU3, fw 4.19.4.3): 1 = M4 250 kHz, 2 = FM0 250 kHz, 3 = M2 250 kHz, 4 = M8 250 kHz, 5 = FM0 640 kHz,
  6 = FM0 320 kHz. Power: table index 1..107 = 5.00..31.50 dBm in 0.25 dB steps.

The reader-wide settings the driver changes (antenna configuration, target strategy, antenna detection) are read
on connect and put back on disconnect.
"""
import logging
import queue
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Callable, Dict, List, Optional

from . import SenseidReader, SenseidReaderDetails, SenseidReaderError, SenseidReaderMode
from ..parsers import SenseidTag
from ..parsers.farsens import SenseidFarsensTag
from ..parsers.farsens.yaml import SENSEID_FARSENS_DEF
from ..parsers.rain import SenseidRainTag
from ..parsers.senseread import SenseidSenseReadTag, is_senseid_senseread_epc
from ..parsers.senseread.yaml import SENSEID_SENSEREAD_DEF

logger = logging.getLogger(__name__)

LLRP_PORT = 5084
TM_VENDOR = 26554  # ThingMagic IANA PEN (0x67BA)

# LLRP message types
_GET_READER_CAPABILITIES = 1
_GET_READER_CONFIG = 2
_SET_READER_CONFIG = 3
_CLOSE_CONNECTION_RESPONSE = 4
_CLOSE_CONNECTION = 14
_ADD_ROSPEC = 20
_DELETE_ROSPEC = 21
_START_ROSPEC = 22
_STOP_ROSPEC = 23
_ENABLE_ROSPEC = 24
_ADD_ACCESSSPEC = 40
_DELETE_ACCESSSPEC = 41
_ENABLE_ACCESSSPEC = 42
_RO_ACCESS_REPORT = 61
_KEEPALIVE = 62
_READER_EVENT_NOTIFICATION = 63
_ENABLE_EVENTS_AND_REPORTS = 64
_KEEPALIVE_ACK = 72
_ERROR_MESSAGE = 100

# LLRP TV parameter lengths (type -> value bytes)
_TV_LEN = {1: 2, 2: 8, 3: 8, 4: 8, 5: 8, 6: 1, 7: 2, 8: 2, 9: 4, 10: 2, 11: 2, 12: 2, 13: 12, 14: 2, 15: 2, 16: 4,
           17: 2, 18: 4, 19: 2, 20: 2}

_COMM_STANDARDS = {0: 'Unspecified', 1: 'US_FCC_Part_15', 2: 'ETSI_302_208', 3: 'ETSI_300_220',
                   4: 'Australia_LIPD_1W', 5: 'Australia_LIPD_4W', 6: 'Japan_ARIB_STD_T89',
                   7: 'Japan_ARIB_STD_T82', 8: 'China_920_925MHz', 9: 'China_840_845MHz', 10: 'Korea_KCC',
                   11: 'Brazil_ANATEL'}
_TM_MODELS = {6: 'Mercury6'}
_MILLER = {0: 'FM0', 1: 'M2', 2: 'M4', 3: 'M8'}
_MEMORY_BANKS = {'reserved': 0, 'epc': 1, 'tid': 2, 'user': 3}

_ROSPEC_ID = 1
_ACCESSSPEC_ID = 1


class ThingMagicTarget(IntEnum):
    A = 0
    B = 1
    AB = 2
    BA = 3


class ThingMagicLlrpError(Exception):
    pass


@dataclass
class ThingMagicTagReport:
    epc: str
    antenna_port: int = 0
    peak_rssi_dbm: int = 0
    tag_seen_count: int = 1
    user_mem: Optional[str] = None      # hex of the embedded C1G2Read, when it succeeded
    read_result: Optional[int] = None   # C1G2ReadOpSpecResult.Result (0 = success), None without embedded read


@dataclass
class ThingMagicRfMode:
    mode_id: int
    miller: str
    blf_hz: int
    pie: int
    min_tari_ns: int
    max_tari_ns: int


@dataclass
class ThingMagicReaderInfo:
    manufacturer: int = 0
    model: str = ''
    firmware_version: str = ''
    region: str = ''
    antenna_count: int = 0
    power_table: Dict[int, float] = field(default_factory=dict)   # index -> dBm
    rf_modes: List[ThingMagicRfMode] = field(default_factory=list)


@dataclass
class _AntennaSettings:
    hop_table_id: int = 1
    channel_index: int = 1
    power_index: int = 0
    mode_id: int = 1
    tari_ns: int = 12500
    session: int = 1


def _param(ptype: int, body: bytes = b'') -> bytes:
    return struct.pack('>HH', ptype, 4 + len(body)) + body


def _custom(subtype: int, body: bytes = b'') -> bytes:
    return _param(1023, struct.pack('>II', TM_VENDOR, subtype) + body)


def _params(buf: bytes):
    """Yields (type, value) for each parameter in buf; TV parameters come back with their type number too."""
    i = 0
    while i < len(buf):
        if buf[i] & 0x80:
            t = buf[i] & 0x7F
            n = _TV_LEN.get(t)
            if n is None:
                return
            yield t, buf[i + 1:i + 1 + n]
            i += 1 + n
        else:
            if len(buf) - i < 4:
                return
            t, ln = struct.unpack('>HH', buf[i:i + 4])
            if ln < 4:
                return
            yield t & 0x3FF, buf[i + 4:i + ln]
            i += ln


def _status(body: bytes):
    """Returns (code, description) of the LLRPStatus parameter in a response body."""
    for t, v in _params(body):
        if t == 287:
            code, dlen = struct.unpack('>HH', v[:4])
            return code, v[4:4 + dlen].decode('utf-8', 'replace')
    return None, ''


class ThingMagicLlrp:
    """Low-level LLRP client for a ThingMagic M6. Not thread-safe: call it from one thread.

    Tags are handed to tag_callback from a thread of their own, never from the receive thread: a callback that
    blocks (OSIRIS pushing a tag to its window while that window's thread waits for stop() to return) would otherwise
    hold the reader's replies, and stop() would time out."""

    _TAG_QUEUE_SIZE = 10000

    def __init__(self):
        self._sock: Optional[socket.socket] = None
        self._rx: Optional[threading.Thread] = None
        self._tag_queue: queue.Queue = queue.Queue(maxsize=self._TAG_QUEUE_SIZE)
        self._tag_thread: Optional[threading.Thread] = None
        self._dropped_tags = 0
        self._send_lock = threading.Lock()
        self._msg_id = 1000
        self._pending: Dict[int, list] = {}
        self._pending_lock = threading.Lock()
        self._connected = False
        self._closing = False
        self._inventory_running = False
        self.info = ThingMagicReaderInfo()
        self._original_antennas: Dict[int, bytes] = {}     # raw AntennaConfiguration params, to restore
        self._antenna_settings: Dict[int, _AntennaSettings] = {}
        self.tag_callback: Optional[Callable[[ThingMagicTagReport], None]] = None
        self.error_callback: Optional[Callable[[str], None]] = None
        # configuration applied on start()
        self.antennas: List[int] = [1]
        self.power_index: Optional[int] = None   # None = keep the reader's
        self.mode_id: int = 1
        self.tari_ns: int = 12500
        self.session: int = 1
        self.target: ThingMagicTarget = ThingMagicTarget.AB
        self.memory_read: Optional[dict] = None   # {'memoryBank': 'user', 'wordOffset': 0x100, 'wordCount': 4}

    # ── connection ──────────────────────────────────────

    def connect(self, ip: str, port: int = LLRP_PORT, timeout: float = 5.0):
        self._sock = socket.create_connection((ip, port), timeout=timeout)
        self._sock.settimeout(timeout)
        mtype, _, body = self._recv_msg()
        if mtype != _READER_EVENT_NOTIFICATION:
            raise ThingMagicLlrpError(f'unexpected first message {mtype}')
        status = self._connection_attempt_status(body)
        if status not in (None, 0):
            self._sock.close()
            raise ThingMagicLlrpError(f'connection refused by the reader (ConnectionAttemptEvent {status}): '
                                      f'is another client connected?')
        self._sock.settimeout(None)
        self._closing = False
        self._connected = True
        self._rx = threading.Thread(target=self._rx_loop, name='thingmagic-llrp-rx', daemon=True)
        self._rx.start()
        self._tag_queue = queue.Queue(maxsize=self._TAG_QUEUE_SIZE)
        self._tag_thread = threading.Thread(target=self._tag_loop, name='thingmagic-llrp-tags', daemon=True)
        self._tag_thread.start()
        self._read_capabilities()
        self._read_antenna_configuration()
        # clean slate, keepalive every 5 s, carrier always on, then antenna detection off
        self._transact(_DELETE_ACCESSSPEC, struct.pack('>I', 0))
        self._transact(_DELETE_ROSPEC, struct.pack('>I', 0))
        self._set_config(_param(220, struct.pack('>BI', 1, 5000)))
        self._set_config(_custom(145, struct.pack('>I', 0)))
        self._set_config(_custom(15, b'\x00'))
        logger.info('Connected to %s %s fw %s (%s)', ip, self.info.model, self.info.firmware_version,
                    self.info.region)

    def disconnect(self):
        if not self._connected:
            return
        try:
            self.stop()
        except Exception as e:  # noqa: BLE001
            logger.warning('stop on disconnect failed: %s', e)
        try:
            restore = b''.join(self._original_antennas.values())
            if restore:
                self._set_config(restore)
            self._set_config(_custom(6, _custom(7, _custom(19, bytes([ThingMagicTarget.A])))))
            self._set_config(_custom(15, b'\x80'))
        except Exception as e:  # noqa: BLE001
            logger.warning('restoring the reader settings failed: %s', e)
        self._closing = True
        try:
            self._transact(_CLOSE_CONNECTION, b'', timeout=2)
        except Exception:  # noqa: BLE001
            pass
        self._close_socket()
        logger.info('Disconnected')

    def is_connected(self) -> bool:
        return self._connected

    # ── power and modes ─────────────────────────────────

    def power_index_for_dbm(self, dbm: float) -> int:
        table = self.info.power_table
        below = [i for i, p in table.items() if p <= dbm + 1e-6]
        return max(below, key=lambda i: table[i]) if below else min(table, key=lambda i: table[i])

    def current_power_dbm(self) -> Optional[float]:
        idx = self.power_index
        if idx is None:
            first = self._antenna_settings.get(self.antennas[0]) if self.antennas else None
            idx = first.power_index if first else None
        return self.info.power_table.get(idx) if idx is not None else None

    # ── inventory ───────────────────────────────────────

    def start(self):
        if self._inventory_running:
            self.stop()
        self._configure()
        self._send(_ENABLE_EVENTS_AND_REPORTS, b'')
        if self.memory_read:
            mb = _MEMORY_BANKS.get(str(self.memory_read.get('memoryBank', 'user')).lower(), 3)
            self._transact(_ADD_ACCESSSPEC, self._access_spec(mb, int(self.memory_read.get('wordOffset', 0)),
                                                              int(self.memory_read.get('wordCount', 1))))
            self._transact(_ENABLE_ACCESSSPEC, struct.pack('>I', _ACCESSSPEC_ID))
        self._transact(_ADD_ROSPEC, self._rospec(self.antennas))
        self._transact(_ENABLE_ROSPEC, struct.pack('>I', _ROSPEC_ID))
        self._transact(_START_ROSPEC, struct.pack('>I', _ROSPEC_ID))
        self._inventory_running = True
        logger.info('Inventory started: antennas %s, mode %d, tari %d ns, S%d, target %s, power %s dBm, read %s',
                    self.antennas, self.mode_id, self.tari_ns, self.session, self.target.name,
                    self.current_power_dbm(), self.memory_read)

    def stop(self):
        if not self._connected:
            return
        if self._inventory_running:
            try:
                self._transact(_STOP_ROSPEC, struct.pack('>I', _ROSPEC_ID))
            except ThingMagicLlrpError as e:
                logger.debug('STOP_ROSPEC: %s', e)
        self._transact(_DELETE_ROSPEC, struct.pack('>I', 0))
        self._transact(_DELETE_ACCESSSPEC, struct.pack('>I', 0))
        self._inventory_running = False

    # ── message building ────────────────────────────────

    def _configure(self):
        cfg = b''
        for ant in self.antennas:
            s = self._antenna_settings.get(ant, _AntennaSettings())
            power = self.power_index if self.power_index is not None else s.power_index
            rf_transmitter = _param(224, struct.pack('>HHH', s.hop_table_id, s.channel_index, power))
            rf_control = _param(335, struct.pack('>HH', self.mode_id, self.tari_ns))
            singulation = _param(336, struct.pack('>BHI', (self.session & 3) << 6, 0, 0))
            inventory = _param(330, b'\x00' + rf_control + singulation)
            cfg += _param(222, struct.pack('>H', ant) + rf_transmitter + inventory)
        self._set_config(cfg)
        self._set_config(_custom(6, _custom(7, _custom(19, bytes([int(self.target)])))))

    @staticmethod
    def _rospec(antennas: List[int]) -> bytes:
        boundary = _param(178, _param(179, b'\x00') + _param(182, struct.pack('>BI', 0, 0)))
        aispec = _param(183, struct.pack('>H', len(antennas)) + b''.join(struct.pack('>H', a) for a in antennas)
                        + _param(184, struct.pack('>BI', 0, 0))
                        + _param(186, struct.pack('>HB', 1, 1)))
        # report every tag as it is read; content: antenna, peak RSSI, seen count, access spec, ...
        selector = _param(238, struct.pack('>H', 0xFFC0) + _param(348, b'\xc0'))
        report = _param(237, struct.pack('>BH', 2, 1) + selector)
        return _param(177, struct.pack('>IBB', _ROSPEC_ID, 0, 0) + boundary + aispec + report)

    @staticmethod
    def _access_spec(mb: int, word_offset: int, word_count: int) -> bytes:
        stop = _param(208, struct.pack('>BH', 0, 0))
        # match-all target tag, as the Mercury API sends it
        target_tag = _param(339, b'\x00' + struct.pack('>HH', 0, 1) + b'\x00' + struct.pack('>H', 1) + b'\x00')
        read = _param(341, struct.pack('>HIBHH', 1, 0, (mb & 3) << 6, word_offset, word_count))
        command = _param(209, _param(338, target_tag) + read)
        return _param(207, struct.pack('>IHBBI', _ACCESSSPEC_ID, 0, 1, 0, _ROSPEC_ID) + stop + command)

    # ── reading the reader ──────────────────────────────

    def _read_capabilities(self):
        body = self._transact(_GET_READER_CAPABILITIES, b'\x00')
        info = ThingMagicReaderInfo()
        for t, v in _params(body):
            if t == 137:   # GeneralDeviceCapabilities
                max_ant, _, manuf, model, fw_len = struct.unpack('>HHIIH', v[:14])
                info.antenna_count = max_ant
                info.manufacturer = manuf
                info.model = _TM_MODELS.get(model, f'ThingMagic-{model}')
                info.firmware_version = v[14:14 + fw_len].decode('utf-8', 'replace')
            elif t == 143:  # RegulatoryCapabilities
                _, standard = struct.unpack('>HH', v[:4])
                info.region = _COMM_STANDARDS.get(standard, f'Region_{standard}')
                for t2, v2 in _params(v[4:]):
                    if t2 != 144:
                        continue
                    for t3, v3 in _params(v2):
                        if t3 == 145:
                            idx, cdbm = struct.unpack('>Hh', v3[:4])
                            info.power_table[idx] = cdbm / 100
                        elif t3 == 328:
                            for t4, v4 in _params(v3):
                                if t4 == 329:
                                    mid, _, mod, _, _, bdr, pie, mint, maxt, _ = struct.unpack('>IBBBBIIIII', v4[:28])
                                    info.rf_modes.append(ThingMagicRfMode(mid, _MILLER.get(mod, '?'), bdr, pie,
                                                                          mint, maxt))
        self.info = info

    def _read_antenna_configuration(self):
        body = self._transact(_GET_READER_CONFIG, struct.pack('>HBHH', 0, 3, 0, 0))
        for t, v in _params(body):
            if t != 222:
                continue
            ant = struct.unpack('>H', v[:2])[0]
            self._original_antennas[ant] = _param(222, v)
            s = _AntennaSettings()
            for t2, v2 in _params(v[2:]):
                if t2 == 224:
                    s.hop_table_id, s.channel_index, s.power_index = struct.unpack('>HHH', v2[:6])
                elif t2 == 330:
                    for t3, v3 in _params(v2[1:]):
                        if t3 == 335:
                            s.mode_id, s.tari_ns = struct.unpack('>HH', v3[:4])
                        elif t3 == 336:
                            s.session = v3[0] >> 6
            self._antenna_settings[ant] = s
        first = self._antenna_settings.get(1)
        if first:
            self.mode_id, self.tari_ns = first.mode_id, first.tari_ns

    # ── transport ───────────────────────────────────────

    def _set_config(self, params: bytes):
        self._transact(_SET_READER_CONFIG, b'\x00' + params)

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    def _send(self, mtype: int, body: bytes, mid: Optional[int] = None) -> int:
        mid = self._next_id() if mid is None else mid
        with self._send_lock:
            self._sock.sendall(struct.pack('>HII', (1 << 10) | mtype, 10 + len(body), mid) + body)
        return mid

    def _transact(self, mtype: int, body: bytes, timeout: float = 5.0) -> bytes:
        if not self._connected:
            raise ThingMagicLlrpError('not connected')
        mid = self._next_id()
        slot = [threading.Event(), None, None]
        with self._pending_lock:
            self._pending[mid] = slot
        try:
            self._send(mtype, body, mid)
            if not slot[0].wait(timeout):
                raise ThingMagicLlrpError(f'no response to message {mtype} within {timeout} s')
        finally:
            with self._pending_lock:
                self._pending.pop(mid, None)
        rtype, rbody = slot[1], slot[2]
        if rtype is None:
            raise ThingMagicLlrpError(f'connection lost while waiting for the response to message {mtype}')
        if rtype == _ERROR_MESSAGE:
            code, desc = _status(rbody)
            raise ThingMagicLlrpError(f'ERROR_MESSAGE for message {mtype}: {code} {desc}')
        code, desc = _status(rbody)
        if code not in (None, 0):
            raise ThingMagicLlrpError(f'message {mtype} failed: {code} {desc}')
        return rbody

    def _recv_exact(self, n: int) -> bytes:
        buf = b''
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError('connection closed by the reader')
            buf += chunk
        return buf

    def _recv_msg(self):
        vt, length, mid = struct.unpack('>HII', self._recv_exact(10))
        return vt & 0x3FF, mid, self._recv_exact(length - 10)

    def _dispatch(self, mtype: int, mid: int, body: bytes):
        if mtype == _RO_ACCESS_REPORT:
            self._handle_report(body)
        elif mtype == _KEEPALIVE:
            self._send(_KEEPALIVE_ACK, b'', mid)
        elif mtype == _READER_EVENT_NOTIFICATION:
            logger.debug('reader event: %s', body.hex())
        else:
            with self._pending_lock:
                slot = self._pending.get(mid)
            if slot is not None:
                slot[1], slot[2] = mtype, body
                slot[0].set()
            elif mtype == _ERROR_MESSAGE:
                logger.warning('ERROR_MESSAGE from the reader: %s', _status(body))

    def _rx_loop(self):
        try:
            while True:
                mtype, mid, body = self._recv_msg()
                try:
                    self._dispatch(mtype, mid, body)
                except Exception:  # noqa: BLE001
                    logger.exception('error handling LLRP message %d (id %d): %s', mtype, mid, body.hex())
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, (OSError, ConnectionError)) and not self._closing:
                logger.exception('LLRP receive thread crashed')
            if not self._closing:
                logger.error('LLRP connection lost: %s', e)
                self._connected = False
                self._inventory_running = False
                if self.error_callback:
                    try:
                        self.error_callback(str(e))
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            with self._pending_lock:
                for slot in self._pending.values():
                    slot[0].set()
            if not self._closing:   # connection lost: let the tag thread deliver what is queued and end
                try:
                    self._tag_queue.put_nowait(None)
                except queue.Full:
                    pass

    def _handle_report(self, body: bytes):
        if not self.tag_callback:
            return
        for t, v in _params(body):
            if t != 240:    # TagReportData
                continue
            epc = b''
            report = ThingMagicTagReport(epc='')
            for t2, v2 in _params(v):
                if t2 == 13:            # EPC-96 (TV)
                    epc = v2
                elif t2 == 241:         # EPCData
                    nbits = struct.unpack('>H', v2[:2])[0]
                    epc = v2[2:2 + (nbits + 7) // 8]
                elif t2 == 1:           # AntennaID
                    report.antenna_port = struct.unpack('>H', v2)[0]
                elif t2 == 6:           # PeakRSSI
                    report.peak_rssi_dbm = struct.unpack('>b', v2)[0]
                elif t2 == 8:           # TagSeenCount
                    report.tag_seen_count = struct.unpack('>H', v2)[0]
                elif t2 == 349:         # C1G2ReadOpSpecResult
                    result, _, nwords = struct.unpack('>BHH', v2[:5])
                    report.read_result = result
                    if result == 0 and nwords:
                        report.user_mem = v2[5:5 + 2 * nwords].hex().upper()
            report.epc = epc.hex().upper()
            try:
                self._tag_queue.put_nowait(report)
            except queue.Full:
                self._dropped_tags += 1
                if self._dropped_tags % 1000 == 1:
                    logger.warning('tag queue full (the tag callback is not keeping up): %d tags dropped',
                                   self._dropped_tags)

    def _tag_loop(self):
        while True:
            report = self._tag_queue.get()
            if report is None:
                return
            callback = self.tag_callback
            if callback is None:
                continue
            try:
                callback(report)
            except Exception as e:  # noqa: BLE001
                logger.error('tag callback error: %s', e)

    @staticmethod
    def _connection_attempt_status(body: bytes) -> Optional[int]:
        for t, v in _params(body):
            if t == 246:            # ReaderEventNotificationData
                for t2, v2 in _params(v):
                    if t2 == 256:   # ConnectionAttemptEvent
                        return struct.unpack('>H', v2[:2])[0]
        return None

    def _close_socket(self):
        self._connected = False
        self._inventory_running = False
        if self._sock:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._sock.close()
        if self._rx and self._rx is not threading.current_thread():
            self._rx.join(timeout=2)
        self._sock = None
        # stop the tag thread without waiting for it: it may be inside a callback that is blocked until we return
        while True:
            try:
                self._tag_queue.get_nowait()
            except queue.Empty:
                break
        self._tag_queue.put_nowait(None)


# SenseID tags are read only with Tari 25 us; 12.5 us hangs them until they lose power (see the class docstring)
SENSEID_TARI_NS = 25000


class SenseidThingMagicLlrp(SenseidReader):
    """SenseID reader for ThingMagic fixed readers (Mercury6) over LLRP.

    Defaults on connect: antenna 1, RF mode 1 (Miller 4, 250 kHz), Tari 25 us, the reader's power, session S1 with
    target AB. SENSEREAD mode adds the embedded C1G2Read of the senseRead datagram (USER 0x100).

    Tari 25 us is forced because the M6 reads SenseID tags (whose MSP430 builds the replies with its own fixed timing)
    only with it, and Tari 12.5 us leaves them hung until they lose power (tested 10-dic-2026, EVAL-SID-RHAT fw 2).
    SenseRead tags are read with either Tari."""

    def __init__(self):
        self.driver = ThingMagicLlrp()
        self.notification_callback = None
        self.error_callback = None
        self.details: Optional[SenseidReaderDetails] = None
        self._mode = SenseidReaderMode.SENSEID

    def connect(self, connection_string: str):
        host, _, port = connection_string.partition(':')
        try:
            self.driver.connect(host, int(port) if port else LLRP_PORT)
        except (OSError, ThingMagicLlrpError) as e:
            logger.error('ThingMagic connect to %s failed: %s', connection_string, e)
            return False
        self.driver.error_callback = self._driver_error
        self.driver.antennas = [1]
        self.driver.mode_id = 1
        self.driver.tari_ns = SENSEID_TARI_NS
        self.driver.session = 1
        self.driver.target = ThingMagicTarget.AB
        self.get_details()
        return True

    def disconnect(self):
        self.driver.disconnect()

    def get_details(self) -> SenseidReaderDetails:
        if self.details is None:
            info = self.driver.info
            powers = list(info.power_table.values())
            self.details = SenseidReaderDetails(
                model_name=info.model,
                region=info.region,
                firmware_version=info.firmware_version,
                antenna_count=info.antenna_count,
                min_tx_power=min(powers) if powers else None,
                max_tx_power=max(powers) if powers else None,
            )
        return self.details

    def get_tx_power(self) -> float:
        return self.driver.current_power_dbm()

    def set_tx_power(self, dbm: float):
        self.driver.power_index = self.driver.power_index_for_dbm(dbm)
        logger.info('TX power %.2f dBm (index %d)', self.driver.current_power_dbm(), self.driver.power_index)

    def get_antenna_config(self) -> List[bool]:
        n = self.driver.info.antenna_count or 4
        return [port in self.driver.antennas for port in range(1, n + 1)]

    def set_antenna_config(self, antenna_config_array: List[bool]):
        ports = [i + 1 for i, on in enumerate(antenna_config_array) if on]
        if not ports:
            ports = [1]
            logger.warning('At least one antenna needs to be active. Enabling antenna 1.')
        self.driver.antennas = ports

    def get_supported_modes(self) -> List[SenseidReaderMode]:
        return [SenseidReaderMode.SENSEID, SenseidReaderMode.SENSEREAD]

    def get_mode(self) -> SenseidReaderMode:
        return self._mode

    def set_mode(self, mode: SenseidReaderMode):
        super().set_mode(mode)
        self._mode = mode
        if mode == SenseidReaderMode.SENSEREAD:
            self.driver.memory_read = {
                'memoryBank': SENSEID_SENSEREAD_DEF.memory_bank.value,
                'wordOffset': SENSEID_SENSEREAD_DEF.word_offset,
                'wordCount': max(SENSEID_SENSEREAD_DEF.word_count, SENSEID_FARSENS_DEF.word_count),
            }
        else:
            self.driver.memory_read = None
        logger.info('Reader mode set to %s (memory read %s)', mode.value, self.driver.memory_read)

    def start_inventory_async(self, notification_callback: Callable[[SenseidTag], None],
                              error_callback: Optional[Callable[['SenseidReaderError'], None]] = None):
        self.notification_callback = notification_callback
        self.error_callback = error_callback
        self.driver.tag_callback = self._driver_tag
        try:
            self.driver.start()
            return True
        except (OSError, ThingMagicLlrpError) as e:
            logger.error('ThingMagic start failed: %s', e)
            return False

    def stop_inventory_async(self):
        try:
            self.driver.stop()
            return True
        except (OSError, ThingMagicLlrpError) as e:
            logger.error('ThingMagic stop failed: %s', e)
            return False

    def _driver_error(self, message: str):
        if self.error_callback:
            self.error_callback(SenseidReaderError('CONNECTION_LOST', message))

    def _driver_tag(self, report: ThingMagicTagReport):
        if self.notification_callback is None:
            return
        epc = report.epc
        try:
            epc_bytes = bytes.fromhex(epc)
        except ValueError:
            return
        farsens_pen = bytes(SENSEID_FARSENS_DEF.pen_header)
        if epc_bytes[:len(farsens_pen)] == farsens_pen:
            tag = SenseidFarsensTag(epc=epc, user_mem_hex=report.user_mem)
        elif is_senseid_senseread_epc(epc_bytes):
            tag = SenseidSenseReadTag(epc=epc, user_mem_hex=report.user_mem)
        else:
            tag = SenseidRainTag(epc=epc)
        self.notification_callback(tag)
