"""Scanner tests without hardware nor network: fake sources and fake OS listings."""
import logging
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from senseid.readers.model import SenseidReaderConnectionInfo, SupportedSenseidReader as D
from senseid.readers.scanner import (SERIAL_RULES, ScannerEvent, SenseidReaderScanner, SerialPortScanner,
                                     SerialRule)
from senseid.readers.scanner import multicast_dns_service_discovery as mdns
from senseid.readers.scanner import serialport
from senseid.readers.scanner.pcsc import PcscScanner
from senseid.readers.scanner.source import DiscoverySource
from senseid.readers.scanner.ws_discovery import WsDiscoveryScanner, is_zebra_reader


def info(driver, cs):
    return SenseidReaderConnectionInfo(driver=driver, connection_string=cs)


def wait_until(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class FakeSource(DiscoverySource):
    """A polling source whose readers the test sets."""
    NAME = 'fake'
    PERIOD_S = 0.01

    def __init__(self, *args, stop_delay=0.0, **kwargs):
        self.snapshot = {}
        self.stop_delay = stop_delay
        self.scans = 0
        super().__init__(*args, **kwargs)

    def _scan(self):
        self.scans += 1
        return dict(self.snapshot)

    def _close(self):
        time.sleep(self.stop_delay)


class Recorder:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def added(self, i):
        with self.lock:
            self.events.append(('added', i.driver.value, i.connection_string))

    def removed(self, i):
        with self.lock:
            self.events.append(('removed', i.driver.value, i.connection_string))


# ── A source ──

def test_source_reports_additions_and_removals():
    r = Recorder()
    s = FakeSource(r.added, r.removed)
    s.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
    s.start()
    assert wait_until(lambda: r.events == [('added', 'NURAPY', 'COM5')])
    s.snapshot = {}
    assert wait_until(lambda: r.events[-1] == ('removed', 'NURAPY', 'COM5'))
    s.stop()
    assert not s.running


def test_source_reports_a_reader_seen_twice_once():
    r = Recorder()
    s = FakeSource(r.added, r.removed)
    s._put('service-a', info(D.IMPINJ_IOT, '10.0.0.5'))
    s._put('service-b', info(D.IMPINJ_IOT, '10.0.0.5'))
    s._drop('service-a')
    assert r.events == [('added', 'IMPINJ_IOT', '10.0.0.5')]
    s._drop('service-b')
    assert r.events[-1] == ('removed', 'IMPINJ_IOT', '10.0.0.5')


def test_source_change_is_removal_then_addition():
    r = Recorder()
    s = FakeSource(r.added, r.removed)
    s._put('r700', info(D.IMPINJ_IOT, '10.0.0.5'))
    s._put('r700', info(D.IMPINJ_LLRP, '10.0.0.5'))
    assert r.events == [('added', 'IMPINJ_IOT', '10.0.0.5'), ('removed', 'IMPINJ_IOT', '10.0.0.5'),
                        ('added', 'IMPINJ_LLRP', '10.0.0.5')]


def test_source_survives_a_failing_callback_and_a_failing_scan(caplog):
    r = Recorder()

    def bad(_):
        raise RuntimeError('app bug')

    s = FakeSource(bad, r.removed)
    calls = {'n': 0}
    original = s._scan

    def flaky():
        calls['n'] += 1
        if calls['n'] in (2, 3):
            raise OSError('WMI went away')
        return original()

    s._scan = flaky
    s.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
    with caplog.at_level(logging.WARNING):
        s.start()
        assert wait_until(lambda: calls['n'] > 6)
        s.snapshot = {}
        assert wait_until(lambda: ('removed', 'NURAPY', 'COM5') in r.events)
        s.stop()
    # The same error twice is logged once as a warning.
    assert len([x for x in caplog.records if 'WMI went away' in x.getMessage()]) == 1


def test_source_start_stop_are_idempotent():
    s = FakeSource()
    s.stop()                     # before start: nothing
    assert s.start() and s.start()
    threads = [t for t in threading.enumerate() if t.name == 'senseid-scanner-fake']
    assert len(threads) == 1
    s.stop()
    s.stop()
    assert s.start()             # again after stop
    s.stop()


def test_source_reset_reports_again():
    r = Recorder()
    s = FakeSource(r.added, r.removed)
    s.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
    s.start()
    assert wait_until(lambda: len(r.events) == 1)
    s.start(reset=True)
    assert wait_until(lambda: len(r.events) == 2)
    assert r.events == [('added', 'NURAPY', 'COM5')] * 2
    s.stop()


def test_source_without_its_dependency(caplog):
    class Missing(FakeSource):
        NAME = 'missing'
        INSTALL_HINT = 'pip install something'

        def _open(self):
            raise ImportError('No module named something')

    s = Missing()
    with caplog.at_level(logging.INFO):
        assert s.start() is False
        assert s.start() is False
    assert not s.available and not s.running
    assert len([x for x in caplog.records if 'pip install something' in x.getMessage()]) == 1


# ── The scanner ──

def make_scanner(**kwargs):
    r = Recorder()
    events = []
    scanner = SenseidReaderScanner(event_callback=lambda e, i: events.append((e, i.connection_string)),
                                   notification_callback=lambda i: r.added(i), sources=(), **kwargs)
    a, b = FakeSource(), FakeSource()
    a.NAME, b.NAME = 'fake-a', 'fake-b'
    scanner._attach('a', a)
    scanner._attach('b', b)
    return scanner, a, b, events, r


def test_scanner_events_and_list():
    scanner, a, b, events, r = make_scanner()
    scanner.start()
    a.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
    b.snapshot = {'10.0.0.5': info(D.ZEBRA_LLRP, '10.0.0.5')}
    assert wait_until(lambda: len(events) == 2)
    assert {e for e, _ in events} == {ScannerEvent.ADDED}
    assert {i.connection_string for i in scanner.get_readers()} == {'COM5', '10.0.0.5'}
    assert scanner.readers == scanner.get_readers()
    a.snapshot = {}
    assert wait_until(lambda: (ScannerEvent.REMOVED, 'COM5') in events)
    assert [i.connection_string for i in scanner.get_readers()] == ['10.0.0.5']
    assert len(r.events) == 3                   # the 1.x callback hears every event
    scanner.stop()


def test_scanner_reader_from_two_sources_counts_once():
    scanner, a, b, events, _ = make_scanner()
    scanner.start()
    a.snapshot = b.snapshot = {'k': info(D.ZEBRA_LLRP, '10.0.0.5')}
    assert wait_until(lambda: a.readers() and b.readers())
    a.snapshot = {}
    assert wait_until(lambda: not a.readers())
    time.sleep(0.05)
    assert events == [(ScannerEvent.ADDED, '10.0.0.5')] and len(scanner.get_readers()) == 1
    scanner.stop()


def test_scanner_stops_every_source_at_once():
    scanner, a, b, *_ = make_scanner()
    a.stop_delay = b.stop_delay = 0.4
    scanner.start()
    time.sleep(0.05)
    t0 = time.monotonic()
    scanner.stop()
    assert time.monotonic() - t0 < 0.7          # one after the other would be 0.8 s
    assert not a.running and not b.running


def test_no_event_after_stop():
    got = []
    slow = threading.Event()

    def callback(event, i):
        got.append(i.connection_string)
        slow.wait(0.3)

    scanner = SenseidReaderScanner(event_callback=callback, sources=())
    a = FakeSource()
    scanner._attach('a', a)
    scanner.start()
    a.snapshot = {f'COM{n}': info(D.NURAPY, f'COM{n}') for n in range(10)}
    assert wait_until(lambda: got)
    scanner.stop()
    seen = len(got)
    time.sleep(0.5)
    assert len(got) == seen < 10


def test_stop_from_a_callback_does_not_hang():
    done = threading.Event()
    scanner = SenseidReaderScanner(sources=())

    def callback(event, i):
        scanner.stop()
        done.set()

    scanner.event_callback = callback
    a = FakeSource()
    scanner._attach('a', a)
    scanner.start()
    a.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
    assert done.wait(2)
    assert wait_until(lambda: not a.running)


def test_wait_for_reader_of_type():
    scanner, a, *_ = make_scanner()
    scanner.start()
    threading.Timer(0.2, lambda: a.snapshot.update({'COM5': info(D.NURAPY, 'COM5')})).start()
    t0 = time.monotonic()
    found = scanner.wait_for_reader_of_type(D.NURAPY, timeout_s=2)
    assert found.connection_string == 'COM5' and time.monotonic() - t0 < 1
    assert scanner.wait_for_reader_of_type(D.ACR1552, timeout_s=0.2) is None
    scanner.stop()


def test_scanner_restart_and_reset():
    scanner, a, b, events, _ = make_scanner()
    a.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
    scanner.stop()                              # before start
    scanner.start()
    scanner.start()                             # twice: no second thread
    assert len([t for t in threading.enumerate() if t.name == 'senseid-scanner-events']) == 1
    assert wait_until(lambda: len(events) == 1)
    scanner.start(reset=True)
    assert wait_until(lambda: len(events) == 2)
    scanner.stop()
    scanner.start()                             # again after stop
    assert scanner.wait_for_reader_of_type(D.NURAPY, timeout_s=1)
    scanner.stop()


def test_scanner_context_manager():
    with SenseidReaderScanner(sources=()) as scanner:
        a = FakeSource()
        scanner._attach('a', a)
        a.start()
        a.snapshot = {'COM5': info(D.NURAPY, 'COM5')}
        assert scanner.wait_for_reader_of_type(D.NURAPY, timeout_s=1)
    assert not a.running


def test_unknown_source_name():
    with pytest.raises(ValueError):
        SenseidReaderScanner(sources=('serial', 'bluetooth'))


# ── Serial ──

def port(device, vid=None, pid=None, serial_number=None):
    return SimpleNamespace(device=device, name=device.rsplit('/', 1)[-1], vid=vid, pid=pid,
                           serial_number=serial_number, hwid='')


@pytest.fixture
def ports(monkeypatch):
    listed = []
    import serial.tools.list_ports
    monkeypatch.setattr(serial.tools.list_ports, 'comports', lambda: list(listed))
    return listed


def test_serial_rules(ports, monkeypatch):
    monkeypatch.setattr(serialport.sys, 'platform', 'linux')
    ports.extend([port('/dev/ttyACM0', 0x04E6, 0x0112), port('/dev/ttyUSB0', 0x10C4, 0xEA60, 'KL-SBLE-LCR-0007'),
                  port('/dev/ttyUSB1', 0x10C4, 0xEA60, 'other-cp2102'), port('/dev/ttyUSB2', 0x1A86, 0x7523),
                  port('/dev/ttyS0')])
    found = SerialPortScanner()._scan()
    assert {k: v.driver for k, v in found.items()} == {'/dev/ttyACM0': D.NURAPY, '/dev/ttyUSB0': D.KLSBLELCR}


def test_serial_number_from_the_windows_registry(ports, monkeypatch):
    monkeypatch.setattr(serialport.sys, 'platform', 'win32')
    lookups = []

    def registry(device, vid, pid):
        lookups.append(device)
        return {'COM7': 'KL-SBLE-LCR-0001', 'COM8': '6&2B8F1E2&0&2'}.get(device)

    monkeypatch.setattr(serialport, 'windows_usb_serial_number', registry)
    ports.extend([port('COM7', 0x10C4, 0xEA60, ''), port('COM8', 0x10C4, 0xEA60, ''), port('COM3', 0x04E6, 0x0112)])
    s = SerialPortScanner()
    assert {k: v.driver for k, v in s._scan().items()} == {'COM7': D.KLSBLELCR, 'COM3': D.NURAPY}
    s._scan()
    assert lookups == ['COM7', 'COM8']           # cached while the port is there; the NUR needs no lookup
    ports[:] = ports[2:]
    s._scan()
    ports.append(port('COM7', 0x10C4, 0xEA60, ''))
    s._scan()
    assert lookups == ['COM7', 'COM8', 'COM7']   # looked up again after it was unplugged


def test_extra_serial_rules():
    rule = SerialRule(D.REDRCP, 0x1A86, 0x7523)
    scanner = SenseidReaderScanner(serial_rules=[rule], sources=('serial',))
    assert scanner.serial_port_scanner.rules == SERIAL_RULES + (rule,)
    assert rule.matches(0x1A86, 0x7523, None) and not rule.matches(0x1A86, 0x7522, None)
    assert SERIAL_RULES[1].matches(0x10C4, 0xEA60, 'kl-sble-lcr-1') and not SERIAL_RULES[1].matches(0x10C4, 0xEA60, '')


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows registry')
def test_windows_registry_lookup_does_not_raise():
    assert serialport.windows_usb_serial_number('COM999', 0xFFFF, 0xFFFF) is None


# ── PC/SC ──

def test_pcsc(monkeypatch):
    pytest.importorskip('smartcard')
    import smartcard.System
    names = ['ACS ACR1552 1S CL Reader PICC 0', 'ACS ACR1552 1S CL Reader SAM 0', 'Windows Hello for Business 1']
    monkeypatch.setattr(smartcard.System, 'readers', lambda: names)
    assert list(PcscScanner()._scan()) == ['ACS ACR1552 1S CL Reader PICC 0']


@pytest.mark.parametrize('error', ['CardServiceStoppedException', 'CardServiceNotFoundException'])
def test_pcsc_service_stopped_means_no_readers(monkeypatch, error):
    pytest.importorskip('smartcard')
    import smartcard.Exceptions
    import smartcard.System

    def raise_it():
        raise getattr(smartcard.Exceptions, error)(hresult=0)

    monkeypatch.setattr(smartcard.System, 'readers', raise_it)
    assert PcscScanner()._scan() == {}


# ── WS-Discovery ──

@pytest.mark.parametrize('answer,reader', [
    ('<d:Types>rdmp:RdmpDevice</d:Types> <Scopes>urn:ISO24791-3</Scopes>', True),
    ('<Scopes>http://zebra.com/FX9600</Scopes>', True),
    ('<Scopes>Zebra Technologies</Scopes>', True),
    ('<d:Types>wprt:PrintDeviceType</d:Types> Zebra ZT410', False),
    ('<d:Types>dn:NetworkVideoTransmitter</d:Types>', False),
])
def test_is_zebra_reader(answer, reader):
    assert is_zebra_reader(answer) is reader


def test_ws_discovery_removes_a_reader_that_stops_answering(monkeypatch):
    r = Recorder()
    s = WsDiscoveryScanner(r.added, r.removed)
    answering = {'10.0.0.9'}

    def probe():
        for ip in answering:
            s._parse_response_ip(ip)
        return set(answering)

    monkeypatch.setattr(s, '_probe', probe)
    s._sync(s._scan())
    assert r.events == [('added', 'ZEBRA_LLRP', '10.0.0.9')]
    answering.clear()
    for _ in range(WsDiscoveryScanner.MISSES_TO_REMOVE - 1):
        s._sync(s._scan())
    assert len(r.events) == 1                       # a missed round or two is not a removal
    s._sync(s._scan())
    assert r.events[-1] == ('removed', 'ZEBRA_LLRP', '10.0.0.9')


def test_ws_discovery_1x_api():
    found = []
    s = WsDiscoveryScanner(notification_callback=lambda c: found.append(c.connection_string))
    s._parse_response('<Scopes>urn:ISO24791-3</Scopes>', '10.0.0.9')
    s._parse_response('<Scopes>urn:ISO24791-3</Scopes>', '10.0.0.9')
    assert found == ['10.0.0.9']


# ── mDNS ──

@pytest.fixture
def mdns_source(monkeypatch):
    zeroconf = pytest.importorskip('zeroconf')
    r = Recorder()
    s = mdns.MulticastDnsServiceDiscoveryScanner(r.added, r.removed)
    ips = {}
    monkeypatch.setattr(s, '_resolve_ip', lambda service_type, name: ips.get(name))
    iot = {'value': True}
    monkeypatch.setattr(mdns, '_is_iot_mode', lambda ip: iot['value'])
    return s, r, ips, iot, zeroconf.ServiceStateChange


def test_reader_kind():
    assert mdns.reader_kind('SpeedwayR-11-22-33._http._tcp.local.') == 'speedway'
    assert mdns.reader_kind('impinj-14-12-34._http._tcp.local.') == 'r700'
    assert mdns.reader_kind('ThingMagic Mercury 6 (m6-21a0fc)._http._tcp.local.') == 'mercury'
    assert mdns.reader_kind('My printer._http._tcp.local.') is None


def test_mdns_add_update_remove(mdns_source):
    s, r, ips, iot, change = mdns_source
    name, t = 'impinj-14-12-34._http._tcp.local.', '_http._tcp.local.'
    ips[name] = '10.0.0.5'
    s._handle(t, name, change.Added)
    assert r.events == [('added', 'IMPINJ_IOT', '10.0.0.5')]
    s._handle(t, name, change.Updated)              # same IP: a record refresh, nothing to tell
    assert len(r.events) == 1
    ips[name] = '10.0.0.6'
    s._handle(t, name, change.Updated)              # new IP
    assert r.events[1:] == [('removed', 'IMPINJ_IOT', '10.0.0.5'), ('added', 'IMPINJ_IOT', '10.0.0.6')]
    del ips[name]                                   # the address record has expired...
    s._handle(t, name, change.Removed)              # ...the removal is still found, by name
    assert r.events[-1] == ('removed', 'IMPINJ_IOT', '10.0.0.6') and s.readers() == []


def test_mdns_drivers(mdns_source):
    s, r, ips, iot, change = mdns_source
    t = '_http._tcp.local.'
    ips.update({'SpeedwayR-1._http._tcp.local.': '10.0.0.1', 'ThingMagic Mercury 6 (m6-1)._http._tcp.local.': '10.0.0.2',
                'impinj-2._http._tcp.local.': '10.0.0.3'})
    iot['value'] = False
    for name in ips:
        s._handle(t, name, change.Added)
    assert {i.connection_string: i.driver for i in s.readers()} == {
        '10.0.0.1': D.IMPINJ_LLRP, '10.0.0.2': D.THINGMAGIC_LLRP, '10.0.0.3': D.IMPINJ_LLRP}


def test_mdns_queue_ignores_other_services(mdns_source):
    s, r, ips, iot, change = mdns_source
    s._on_service_state_change(None, '_http._tcp.local.', 'Printer._http._tcp.local.', change.Added)
    s._on_service_state_change(None, '_http._tcp.local.', 'impinj-1._http._tcp.local.', change.Added)
    assert s._queue.qsize() == 1
