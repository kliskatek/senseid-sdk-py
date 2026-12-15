"""Each reader wrapper on top of a fake of its driver package: what the wrapper does with the driver, not the radio
(that is tools/bench_reader.py, on the bench)."""
import threading
import time
from types import SimpleNamespace

import pytest

from senseid.parsers import SenseidTechnologies
from senseid.readers import ReaderState, SenseidReaderError, SenseidReaderMode
from vectors import SREAD, _ndef

SID_AT = '000000F1D3010100A1B2D204'
SREAD_TYPE = next(iter(SREAD['types']))
SREAD_EPC = (bytes(SREAD['pen_header']) + bytes([SREAD_TYPE, SREAD['epc_family_marker']]) +
             bytes.fromhex('0000000001')).hex().upper()
SREAD_USER = bytes([SREAD['types'][SREAD_TYPE]['fw_versions'][0]]) + bytes.fromhex('D204') + bytes(9)


def wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class Sink:
    def __init__(self):
        self.tags, self.errors, self.threads = [], [], set()

    def on_tag(self, tag):
        self.tags.append(tag)
        self.threads.add(threading.current_thread().name)

    def on_error(self, error):
        self.errors.append(error)

    def names(self):
        return [t.name for t in self.tags]


class Recorder:
    """Records every call it does not implement."""

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)

        def call(*args, **kwargs):
            self.__dict__.setdefault('calls', []).append((name, args, kwargs))
        return call

    def called(self, name):
        return [c for c in self.__dict__.get('calls', []) if c[0] == name]


# ── LLRP (Zebra, Impinj) ────────────────────────────────

class FakeLlrp(Recorder):
    def __init__(self):
        self.connected = False
        self.cb = self.lost = None
        self.dbm, self.index, self.ports, self.reads = 20.0, None, [1], None
        self.connects = 0

    def connect(self, ip):
        self.connects += 1
        self.connected = ip != 'bad'
        return self.connected

    def disconnect(self):
        self.connected = False

    def set_notification_callback(self, cb):
        self.cb = cb

    def set_connection_lost_callback(self, cb):
        self.lost = cb

    def get_reader_info(self):
        return SimpleNamespace(firmware_version='3.32', model='FX9600', region='ETSI', antenna_count=8,
                               min_tx_power_dbm=10.0, max_tx_power_dbm=29.2)

    def set_tx_power(self, index):
        self.index, self.dbm = index, 29.2

    def set_tx_power_dbm(self, dbm):
        self.index, self.dbm = None, dbm

    def get_tx_power_dbm(self):
        return self.dbm

    def set_antenna_config(self, ports):
        self.ports = list(ports)

    def get_antenna_config(self):
        return self.ports

    def set_tag_memory_reads(self, reads):
        self.reads = reads

    def start(self):
        return True

    def stop(self):
        return True


@pytest.fixture(params=['zebra_llrp', 'impinj_llrp'])
def llrp(request, monkeypatch):
    if request.param == 'zebra_llrp':
        from senseid.readers import zebra_llrp as mod
        monkeypatch.setattr(mod, 'ZebraLlrp', FakeLlrp)
        reader = mod.SenseidZebraLlrp()
    else:
        from senseid.readers import impinj_llrp as mod
        monkeypatch.setattr(mod, 'ImpinjLlrp', FakeLlrp)
        reader = mod.SenseidImpinjLlrp()
    assert reader.connect('10.0.0.1')
    yield reader
    reader.disconnect()


def test_llrp_connect_details_and_settings(llrp):
    d = llrp.get_details()
    assert (d.model_name, d.max_tx_power, d.technology) == ('FX9600', 29.2, SenseidTechnologies.RAIN)
    llrp.set_tx_power(18)
    assert llrp.driver.dbm == 18
    llrp.set_antenna_config([False, True, True])
    assert llrp.driver.ports == [2, 3]
    assert llrp.get_antenna_config() == [False, True, True, False, False, False, False, False]


def test_llrp_zebra_max_power_is_index_0(monkeypatch):
    from senseid.readers import zebra_llrp as mod
    monkeypatch.setattr(mod, 'ZebraLlrp', FakeLlrp)
    r = mod.SenseidZebraLlrp()
    r.connect('10.0.0.1')
    assert r.driver.index == 0                   # connect leaves it at max power
    r.set_tx_power(20)
    r.set_tx_power(35)                           # clamped to 29.2, which is index 0
    assert r.driver.index == 0
    r.disconnect()


def test_llrp_bad_address(monkeypatch):
    from senseid.readers import zebra_llrp as mod
    monkeypatch.setattr(mod, 'ZebraLlrp', FakeLlrp)
    r = mod.SenseidZebraLlrp()
    assert r.connect('bad') is False
    assert 'bad' in r.last_error


def test_llrp_senseread_reads_user_memory(llrp):
    llrp.set_mode(SenseidReaderMode.SENSEREAD)
    assert llrp.driver.reads == [{'memoryBank': 'user', 'wordOffset': 0x100, 'wordCount': 6}]
    sink = Sink()
    llrp.start_inventory_async(sink.on_tag, sink.on_error)
    llrp.driver.cb(SimpleNamespace(epc=SREAD_EPC, user_mem=SREAD_USER.hex()))
    llrp.driver.cb(SimpleNamespace(epc=SID_AT, user_mem=None))
    assert wait_for(lambda: len(sink.tags) == 2)
    assert sink.tags[0].data is not None and sink.names()[1] == 'EVAL-SID-AT'
    llrp.set_mode(SenseidReaderMode.SENSEID)
    assert llrp.driver.reads is None


def test_llrp_connection_lost_and_resume(llrp):
    sink = Sink()
    llrp.start_inventory_async(sink.on_tag, sink.on_error)
    llrp.set_tx_power(15)
    llrp.driver.lost('Connection to 10.0.0.1:5084 lost')
    assert wait_for(lambda: sink.errors)
    assert sink.errors[0].error_type == SenseidReaderError.CONNECTION_LOST
    assert llrp.state == ReaderState.ERROR
    assert llrp.resume_from_error()
    assert llrp.state == ReaderState.RUNNING and llrp.driver.connects == 2
    assert llrp.driver.dbm == 15                 # the settings survive the reconnect


# ── NUR ─────────────────────────────────────────────────

class FakeNur(Recorder):
    def __init__(self):
        self.connected = False
        self.cb = None
        self.tx_level, self.mask = 0, 1
        self.streams = []
        self.ir = []

    def connect(self, connection_string):
        self.connected = connection_string != 'bad'
        return self.connected

    def is_connected(self):
        return self.connected

    def disconnect(self):
        self.connected = False
        return True

    def set_notification_callback(self, cb):
        self.cb = cb

    def get_reader_info(self):
        return SimpleNamespace(name='NUR2-1W', sw_version='7.6', num_antennas=1) if self.connected else None

    def get_device_capabilities(self):
        return SimpleNamespace(maxTxdBm=27, txSteps=20, txAttnStep=1)

    def get_module_setup(self, setup_flags):
        return SimpleNamespace(region_id=SimpleNamespace(name='EU'), tx_level=self.tx_level, antenna_mask=self.mask)

    def set_module_setup(self, setup_flags, module_setup):
        names = {f.name for f in setup_flags}
        if 'TXLEVEL' in names:
            self.tx_level = module_setup.tx_level
        if 'ANTMASK' in names:
            self.mask = module_setup.antenna_mask

    def set_inventory_read_config(self, active, **kwargs):
        self.ir.append(active)

    def start_inventory_stream(self):
        self.streams.append('start')
        return True

    def stop_inventory_stream(self):
        self.streams.append('stop')
        return True

    def notify(self, epcs, stopped=False, user_mem=None):
        self.cb(SimpleNamespace(stopped=stopped),
                [SimpleNamespace(epc=bytes.fromhex(e), user_mem=user_mem) for e in epcs])


@pytest.fixture
def nur(monkeypatch):
    from senseid.readers import nurapy as mod
    monkeypatch.setattr(mod, 'NurAPY', FakeNur)
    monkeypatch.setattr(mod, 'WATCH_PERIOD_S', 0.05)
    r = mod.SenseidNurapy()
    assert r.connect('COM9')
    yield r
    r.disconnect()


def test_nur_connect_and_settings(nur):
    d = nur.get_details()
    assert (d.max_tx_power, d.min_tx_power, d.antenna_count) == (27, 8, 1)
    assert nur.get_tx_power() == 27               # connect leaves it at max power
    nur.set_tx_power(20)
    assert nur.get_tx_power() == 20


def test_nur_without_module(monkeypatch):
    from senseid.readers import nurapy as mod

    class Mute(FakeNur):
        def get_reader_info(self):
            return None
    monkeypatch.setattr(mod, 'NurAPY', Mute)
    r = mod.SenseidNurapy()
    assert r.connect('COM9') is False
    assert r.driver.connected is False            # the port was closed again


def test_nur_notifications(nur):
    sink = Sink()
    nur.start_inventory_async(sink.on_tag, sink.on_error)
    nur.driver.notify([SID_AT, SID_AT])
    nur.driver.notify([], stopped=True)          # the module stops the stream every ~20 s: restart it
    assert nur.driver.streams == ['start', 'start']
    assert nur.driver.called('clear_notified_tags')
    nur.driver.cb(None, None)                    # garbage: logged, not raised into nurapy's CallbackThread
    assert wait_for(lambda: len(sink.tags) == 2)
    nur.stop_inventory_async()
    nur.driver.notify([], stopped=True)          # our stop: no restart
    assert nur.driver.streams == ['start', 'start', 'stop']


def test_nur_usb_unplugged(nur):
    sink = Sink()
    nur.start_inventory_async(sink.on_tag, sink.on_error)
    nur.driver.connected = False
    assert wait_for(lambda: sink.errors)
    assert sink.errors[0].error_type == SenseidReaderError.CONNECTION_LOST
    assert nur.state == ReaderState.ERROR
    nur.disconnect()
    assert nur.state == ReaderState.DISCONNECTED


def test_nur_senseread_alternates_phases(nur, monkeypatch):
    from senseid.readers import nurapy as mod
    monkeypatch.setattr(mod, 'SENSEREAD_IR_PHASE_S', 0.1)
    monkeypatch.setattr(mod, 'SENSEREAD_PLAIN_PHASE_S', 0.1)
    nur.set_mode('SENSEREAD')
    nur.driver.ir.clear()
    nur.start_inventory_async(Sink().on_tag)
    assert wait_for(lambda: len(nur.driver.ir) >= 4)
    nur.stop_inventory_async()
    assert nur.driver.ir[:4] == [True, False, True, False]
    assert nur.driver.ir[-1] is False             # stop leaves the embedded read off


# ── RED4S ───────────────────────────────────────────────

class FakeRed(Recorder):
    made = 0

    def __init__(self):
        FakeRed.made += 1
        self.connected = False
        self.cb = None
        self.field = [SID_AT, SREAD_EPC]
        self.RX_thread_run = True
        self.reads = 0

    def connect(self, connection_string):
        self.connected = True
        return True

    def is_connected(self):
        return self.connected

    def disconnect(self):
        self.connected = False
        return True

    def set_notification_callback(self, cb):
        self.cb = cb

    def get_info_model(self):
        return 'RED4S'

    def get_info_fw_version(self):
        return '2.2.1'

    def get_info_detail(self):
        return SimpleNamespace(region=SimpleNamespace(name='EU'), min_tx_power=0.0, max_tx_power=24.0)

    def start_auto_read2(self):
        if not self.connected:
            return None
        for epc in self.field:
            self.cb(SimpleNamespace(epc=bytes.fromhex(epc)))
        return True

    def stop_auto_read2(self):
        return True

    def read(self, epc, memory, pointer, count):
        self.reads += 1
        return SREAD_USER[:count * 2] if self.connected else None


@pytest.fixture
def red(monkeypatch):
    from senseid.readers import redrcp as mod
    monkeypatch.setattr(mod, 'RedRcp', FakeRed)
    monkeypatch.setattr(mod, 'SENSEREAD_OP_PERIOD_S', 0.02)
    monkeypatch.setattr(mod, 'SENSEREAD_INVENTORY_WINDOW_S', 0.01)
    monkeypatch.setattr(mod, 'WATCH_PERIOD_S', 0.05)
    r = mod.SenseidReaderRedRcp()
    assert r.connect('COM7')
    yield r
    r.disconnect()


def test_red_senseread_reports_every_tag_again_and_again(red):
    red.set_mode(SenseidReaderMode.SENSEREAD)
    sink = Sink()
    red.start_inventory_async(sink.on_tag, sink.on_error)
    assert wait_for(lambda: sink.names().count('EVAL-SID-AT') >= 3 and red.driver.reads >= 3)
    red.stop_inventory_async()
    assert any(t.data for t in sink.tags if t.name != 'EVAL-SID-AT')
    assert red.driver.called('set_cw')


def test_red_reconnect_makes_a_new_driver(red):
    first = red.driver
    red.disconnect()
    assert first.RX_thread_run is False and red.driver is None
    assert red.connect('COM7')
    assert red.driver is not first


def test_red_usb_unplugged(red):
    sink = Sink()
    red.start_inventory_async(sink.on_tag, sink.on_error)
    red.driver.connected = False
    assert wait_for(lambda: sink.errors)
    assert sink.errors[0].error_type == SenseidReaderError.CONNECTION_LOST


# ── ACR1552 ─────────────────────────────────────────────

class FakeAcr(Recorder):
    def __init__(self):
        self.tag = True
        self.pc = False
        self.mem = bytes(_ndef('kliskatek.com/t/1.html#2345,4500')).ljust(64, b'\x00')

    def connect(self, connection_string=None):
        self.pc = self.tag
        return True

    def is_pc_connected(self):
        return self.pc

    def disconnect(self):
        self.pc = False

    def get_uid(self):
        return [4, 0xAA, 0xBB, 0xCC, 0xDD] if self.tag else None

    def read_data(self, start, n):
        return list(self.mem[start * 4:(start + n) * 4])


@pytest.fixture
def acr(monkeypatch):
    from senseid.readers import acr1552 as mod
    monkeypatch.setattr(mod, 'Acr1552', FakeAcr)
    r = mod.SenseidAcr1552()
    r.MAX_CONSECUTIVE_FAILURES = 1
    assert r.connect('ACS ACR1552 1S CL Reader PICC 0')
    yield r
    r.disconnect()


def test_acr_ndef_tag_lost_and_resume(acr):
    assert acr.get_details().technology == SenseidTechnologies.NFC
    sink = Sink()
    acr.start_inventory_async(sink.on_tag, sink.on_error)
    assert wait_for(lambda: sink.tags)
    assert sink.tags[0].name == 'EVAL-SNFC-RHAT' and sink.tags[0].id == '04AABBCCDD'
    acr.driver.tag = False
    assert wait_for(lambda: sink.errors)
    assert sink.errors[-1].error_type == 'NFC_TAG_COMMS_ERROR' and acr.state == ReaderState.ERROR
    assert acr.resume_from_error() is False       # still no tag: the error comes again
    assert wait_for(lambda: len(sink.errors) == 2) and sink.errors[-1].error_type == 'NFC_TAG_COMMS_ERROR'
    acr.driver.tag = True
    n = len(sink.tags)
    assert acr.resume_from_error() is True
    assert wait_for(lambda: sink.errors[-1].error_type == 'NFC_RECOVERED')
    assert acr.state == ReaderState.RUNNING
    assert wait_for(lambda: len(sink.tags) > n)


def test_acr_disconnect_while_waiting_for_resume(acr):
    sink = Sink()
    acr.start_inventory_async(sink.on_tag, sink.on_error)
    acr.driver.tag = False
    assert wait_for(lambda: sink.errors)
    t0 = time.monotonic()
    acr.disconnect()                              # 1.x left the poll thread waiting for a resume forever
    assert time.monotonic() - t0 < 1
    assert not [t for t in threading.enumerate() if t.name.startswith('senseid-SenseidAcr1552')]


# ── ThingMagic M6 (its LLRP client is in the SDK) ───────

def test_thingmagic_failed_connect_leaves_nothing_open():
    """The M6 takes one client at a time: a connect that fails half way must close the socket."""
    import socket
    from senseid.readers.thingmagic_llrp import SenseidThingMagicLlrp
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(1)
    port = server.getsockname()[1]
    accepted = []

    def serve():
        conn, _ = server.accept()
        accepted.append(conn)
        conn.close()                              # like a reader that drops us at once
    threading.Thread(target=serve, daemon=True).start()
    r = SenseidThingMagicLlrp()
    assert r.connect(f'127.0.0.1:{port}') is False
    assert r.driver._sock is None and not r.driver.is_connected()
    assert not [t for t in threading.enumerate() if t.name.startswith('thingmagic-llrp') and t.is_alive()]
    server.close()


# ── Impinj R700 (IoT Device Interface) ──────────────────

class FakeIot(Recorder):
    def __init__(self):
        self.cb = None
        self.connects = 0
        self.dbm, self.ants, self.rf, self.reads, self.filter = 30.0, [True, False, False, False], None, None, None
        self.access_reads = self.access_selectors = None
        self._stream_running = False
        self.runs = []

    def connect(self, ip, user, password):
        self.connects += 1
        return ip != 'bad'

    def disconnect(self):
        self._stream_running = False

    def set_notification_callback(self, cb):
        self.cb = cb

    def get_reader_info(self):
        return SimpleNamespace(firmware_version='1.5', model='R700', region='ETSI', antenna_count=2,
                               min_tx_power_cdbm=1000, max_tx_power_cdbm=3000, serial_number='370-22-1234')

    def get_tx_power(self):
        return self.dbm

    def set_tx_power(self, dbm):
        self.dbm = dbm

    def get_antenna_config(self):
        return list(self.ants)

    def set_antenna_config(self, config):
        self.ants = list(config)

    def set_rf_mode(self, mode):
        self.rf = int(mode)

    def set_tag_memory_reads(self, reads):
        self.reads = reads

    def set_tag_access_reads(self, reads, tag_selectors=None):
        self.access_reads, self.access_selectors = reads, tag_selectors

    def set_tag_filter(self, f):
        self.filter = f

    def start(self):
        self._stream_running = True
        self.runs.append(('start', self.dbm))
        return True

    def stop(self):
        self._stream_running = False
        self.runs.append(('stop', self.dbm))
        return True


SCHEMA = {'properties': {'antennaConfigs': {'items': {'properties': {
    'antennaPort': {'type': 'integer', 'minimum': 1, 'maximum': 4},
    'transmitPowerCdbm': {'type': 'integer', 'minimum': 1000, 'maximum': 3300}}}}}}


@pytest.fixture
def iot(monkeypatch):
    from senseid.readers import impinj_iot as mod
    monkeypatch.setattr(mod, 'ImpinjIot', FakeIot)
    api = {'/api/v1/system/image': {'primaryFirmware': '10.3.0+git.abc.build'},
           '/api/v1/profiles/inventory/presets-schema': SCHEMA}
    monkeypatch.setattr(mod.SenseidImpinjIot, '_api_get', lambda self, path, timeout=4.0: api.get(path))
    r = mod.SenseidImpinjIot(username='root', password='secret')
    r.WATCH_PERIOD_S = 0.05
    assert r.connect('10.0.0.2')
    yield r
    r.disconnect()


def test_iot_connect_takes_the_real_limits(iot):
    d = iot.get_details()
    assert (d.model_name, d.firmware_version, d.antenna_count) == ('R700', '10.3.0', 4)   # not the driver's 1.5 / 2
    assert (d.min_tx_power, d.max_tx_power, d.technology) == (10.0, 33.0, SenseidTechnologies.RAIN)
    assert d.serial_number == '370-22-1234'
    assert iot.driver.dbm == 33.0 and iot.driver.ants == [True, False, False, False] and iot.driver.rf == 246


def test_iot_senseread_reads_6_words_as_tag_accesses_and_filters(iot):
    iot.set_mode(SenseidReaderMode.SENSEREAD)
    # Not embedded: the R700 stops answering the embedded read of each senseRead tag after a few seconds.
    assert iot.driver.reads is None
    assert iot.driver.access_reads == [{'memoryBank': 'user', 'wordOffset': 0x100, 'wordCount': 6}]
    assert iot.driver.access_selectors == [{'action': 'include', 'tagMemoryBank': 'epc', 'bitOffset': 32,
                                            'mask': '00', 'maskLength': 8}]
    assert iot.driver.filter['selectFilters'][0]['mask']['maskHex'] == '00'
    iot.set_mode(SenseidReaderMode.SENSEID)
    assert iot.driver.reads is None and iot.driver.access_reads is None and iot.driver.filter is None


def test_iot_senseread_with_impinj_iot_before_0_6_keeps_the_embedded_read(iot, monkeypatch, caplog):
    monkeypatch.setattr(iot.driver, 'set_tag_access_reads', None)   # impinj-iot 0.4.0 / 0.5.x
    iot.set_mode(SenseidReaderMode.SENSEREAD)
    assert iot.driver.reads == [{'memoryBank': 'user', 'wordOffset': 0x100, 'wordCount': 6}]
    assert 'Update impinj-iot' in caplog.text
    iot.set_mode(SenseidReaderMode.SENSEID)
    assert iot.driver.reads is None and iot.driver.filter is None


def test_iot_settings_restart_the_inventory(iot):
    sink = Sink()
    iot.start_inventory_async(sink.on_tag, sink.on_error)
    iot.set_tx_power(20)
    assert iot.driver.runs[-2:] == [('stop', 33.0), ('start', 20.0)]
    iot.driver.cb(SimpleNamespace(epc=SID_AT, user_mem=None))
    assert wait_for(lambda: sink.names() == ['EVAL-SID-AT'])


def test_iot_stream_drop_is_reported_and_resumed(iot):
    sink = Sink()
    iot.start_inventory_async(sink.on_tag, sink.on_error)
    iot.set_tx_power(25)
    iot.driver._stream_running = False             # impinj-iot's stream thread ended on its own
    assert wait_for(lambda: sink.errors)
    assert sink.errors[0].error_type == SenseidReaderError.CONNECTION_LOST
    assert iot.state == ReaderState.ERROR
    assert iot.resume_from_error()
    assert iot.state == ReaderState.RUNNING and iot.driver.connects == 2
    assert iot.driver.dbm == 25                     # not back to max


def test_iot_bad_address(monkeypatch):
    from senseid.readers import impinj_iot as mod
    monkeypatch.setattr(mod, 'ImpinjIot', FakeIot)
    r = mod.SenseidImpinjIot()
    assert r.connect('bad') is False
    assert 'LLRP mode' in r.last_error
