"""Zebra readers (FX9600, FX7500) by WS-Discovery: a Probe to 239.255.255.250:3702 every few seconds.

A reader is one whose answer says RDMP (ISO 24791-3, the RFID Reader Management Profile) or an FX model, or that
says Zebra and is not a printer. A reader that stops answering is removed after MISSES_TO_REMOVE rounds.
Standard library only.
"""
import logging
import select
import socket
import time
import uuid
from typing import Dict, List

from ..model import SenseidReaderConnectionInfo, SupportedSenseidReader
from .source import DiscoverySource

logger = logging.getLogger(__name__)

WS_DISCOVERY_MULTICAST = '239.255.255.250'
WS_DISCOVERY_PORT = 3702

PROBE_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"
               xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing"
               xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery">
  <soap:Header>
    <wsa:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>
    <wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</wsa:Action>
    <wsa:MessageID>urn:uuid:{message_id}</wsa:MessageID>
  </soap:Header>
  <soap:Body>
    <wsd:Probe/>
  </soap:Body>
</soap:Envelope>"""

_READER_MARKERS = ('iso24791-3', 'iso/24791', 'rdmpdev', 'fx9600', 'fx7500')
_PRINTER_MARKERS = ('print', 'wprt')


def is_zebra_reader(response: str) -> bool:
    """Whether a WS-Discovery answer comes from a Zebra RFID reader (not from a Zebra printer)."""
    text = response.lower()
    if any(m in text for m in _READER_MARKERS):
        return True
    return 'zebra' in text and not any(m in text for m in _PRINTER_MARKERS)


class WsDiscoveryScanner(DiscoverySource):
    NAME = 'ws-discovery'
    PERIOD_S = 3.0              # pause between probe rounds (each round listens PROBE_TIMEOUT_S)
    PROBE_TIMEOUT_S = 2.0
    MISSES_TO_REMOVE = 3        # rounds without an answer before a reader is removed (~15 s)

    def __init__(self, notification_callback=None, removal_callback=None, autostart: bool = False):
        self._misses: Dict[str, int] = {}
        super().__init__(notification_callback, removal_callback, autostart)

    @staticmethod
    def _get_local_ips() -> List[str]:
        """Local IPv4 addresses (the probe goes out of each interface)."""
        ips = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ip not in ips and not ip.startswith('127.'):
                    ips.append(ip)
        except OSError:
            pass
        return ips or ['0.0.0.0']

    def _scan(self) -> Dict[str, SenseidReaderConnectionInfo]:
        seen = self._probe()
        found = {}
        with self._lock:
            for ip in set(self._known) | seen:
                self._misses[ip] = 0 if ip in seen else self._misses.get(ip, 0) + 1
                if self._misses[ip] < self.MISSES_TO_REMOVE:
                    found[ip] = SenseidReaderConnectionInfo(driver=SupportedSenseidReader.ZEBRA_LLRP,
                                                            connection_string=ip)
                else:
                    self._misses.pop(ip, None)
        return found

    def _probe(self) -> set:
        """One probe round: the IPs of the Zebra readers that answered."""
        probe = PROBE_TEMPLATE.format(message_id=uuid.uuid4()).encode('utf-8')
        sockets = []
        for local_ip in self._get_local_ips():
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            except OSError as e:
                logger.debug('WS-Discovery: no socket: %s', e)
                continue
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
                sock.setblocking(False)
                sock.sendto(probe, (WS_DISCOVERY_MULTICAST, WS_DISCOVERY_PORT))
                sockets.append(sock)
            except OSError as e:
                sock.close()
                logger.debug('WS-Discovery: could not send via %s: %s', local_ip, e)
        seen = set()
        if not sockets:
            return seen
        deadline = time.monotonic() + self.PROBE_TIMEOUT_S
        try:
            while not self._stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                readable, _, _ = select.select(sockets, [], [], min(remaining, 0.1))
                for sock in readable:
                    try:
                        data, addr = sock.recvfrom(65535)
                    except OSError:
                        continue
                    ip = addr[0]
                    if ip not in seen and is_zebra_reader(data.decode('utf-8', errors='ignore')):
                        seen.add(ip)
                        self._parse_response_ip(ip)      # reported as soon as it answers, not at the end
        finally:
            for sock in sockets:
                sock.close()
        return seen

    def _parse_response_ip(self, ip: str):
        with self._lock:
            self._misses[ip] = 0
        self._put(ip, SenseidReaderConnectionInfo(driver=SupportedSenseidReader.ZEBRA_LLRP, connection_string=ip))

    def _parse_response(self, response: str, ip: str):
        """1.x API: add the reader of one answer."""
        if is_zebra_reader(response):
            self._parse_response_ip(ip)
