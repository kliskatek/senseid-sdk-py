"""Serial (USB) readers: by USB vendor/product id and, where needed, the USB serial number.

pyserial lists the ports on every system. On Windows it drops USB serial numbers that are not alphanumeric
(`KL-SBLE-LCR-...` has hyphens), so the serial number of those ports is read from the registry
(`HKLM\\SYSTEM\\CurrentControlSet\\Enum\\USB\\VID_xxxx&PID_xxxx\\<serial>\\Device Parameters\\PortName`). That
replaces usb-monitor and its WMI queries.
"""
import importlib
import logging
import sys
from dataclasses import dataclass
from typing import Dict, Iterable, Optional

from ..model import SenseidReaderConnectionInfo, SupportedSenseidReader
from .source import DiscoverySource

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SerialRule:
    """A USB serial reader: its USB ids and, if the ids are generic, the start of its USB serial number."""
    driver: SupportedSenseidReader
    vid: int
    pid: int
    serial_prefix: Optional[str] = None     # compared without case

    def matches(self, vid: Optional[int], pid: Optional[int], serial_number: Optional[str]) -> bool:
        if vid != self.vid or pid != self.pid:
            return False
        if self.serial_prefix is None:
            return True
        return bool(serial_number) and serial_number.upper().startswith(self.serial_prefix.upper())


SERIAL_RULES = (
    SerialRule(SupportedSenseidReader.NURAPY, 0x04E6, 0x0112),                    # Nordic ID NUR (Stix, Sampo)
    SerialRule(SupportedSenseidReader.KLSBLELCR, 0x10C4, 0xEA60, 'KL-SBLE-LCR'),  # CP210x with our serial number
)
# REDRCP: not detected; its USB serial bridge is not known yet. Add its rule here (or pass serial_rules to the
# scanner) when it is.


def windows_usb_serial_number(port: str, vid: int, pid: int) -> Optional[str]:
    """The USB serial number of a COM port, from the registry (Windows only)."""
    import winreg
    path = rf'SYSTEM\CurrentControlSet\Enum\USB\VID_{vid:04X}&PID_{pid:04X}'
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as device:
            index = 0
            while True:
                try:
                    instance = winreg.EnumKey(device, index)
                except OSError:
                    return None
                index += 1
                try:
                    with winreg.OpenKey(device, instance + r'\Device Parameters') as params:
                        port_name = winreg.QueryValueEx(params, 'PortName')[0]
                except OSError:
                    continue
                if str(port_name).upper() == port.upper():
                    return instance
    except OSError:
        return None


class SerialPortScanner(DiscoverySource):
    NAME = 'serial'
    INSTALL_HINT = 'pip install "senseid[discovery]" (pyserial)'

    def __init__(self, notification_callback=None, removal_callback=None, autostart: bool = False,
                 rules: Iterable[SerialRule] = SERIAL_RULES):
        self.rules = tuple(rules)
        self._serial_cache: Dict[str, Optional[str]] = {}     # Windows: port -> USB serial number
        super().__init__(notification_callback, removal_callback, autostart)

    def _open(self):
        importlib.import_module('serial.tools.list_ports')      # ImportError: the source is off

    def _serial_number(self, port) -> Optional[str]:
        if port.serial_number or sys.platform != 'win32' or port.vid is None or port.pid is None:
            return port.serial_number
        if port.device not in self._serial_cache:
            self._serial_cache[port.device] = windows_usb_serial_number(port.device, port.vid, port.pid)
        return self._serial_cache[port.device]

    def _scan(self) -> Dict[str, SenseidReaderConnectionInfo]:
        import serial.tools.list_ports
        found = {}
        ports = serial.tools.list_ports.comports()
        present = {p.device for p in ports}
        for gone in set(self._serial_cache) - present:
            del self._serial_cache[gone]
        for port in ports:
            if port.vid is None:
                continue
            candidates = [r for r in self.rules if r.vid == port.vid and r.pid == port.pid]
            if not candidates:
                continue
            serial_number = self._serial_number(port) if any(r.serial_prefix for r in candidates) else None
            for rule in candidates:
                if rule.matches(port.vid, port.pid, serial_number):
                    # port.device: COM5 on Windows, /dev/ttyACM0 on Linux (port.name would drop the /dev/).
                    found[port.device] = SenseidReaderConnectionInfo(driver=rule.driver,
                                                                     connection_string=port.device)
                    break
        return found
