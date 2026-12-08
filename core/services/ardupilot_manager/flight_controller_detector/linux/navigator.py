import platform
import re
import struct
from typing import Any, ClassVar, List

from commonwealth.utils.commands import HostFileError, load_file
from commonwealth.utils.general import CpuType, get_cpu_type
from elftools.elf.elffile import ELFFile
from smbus2 import SMBus, i2c_msg

from flight_controller_detector.linux.linux_boards import LinuxFlightController
from typedefs import Platform, Serial

HAT_EEPROM_BUS = 0
HAT_EEPROM_ADDRESS = 0x50
HAT_EEPROM_CAPACITY = 4096
HAT_HEADER_SIZE = 12
HAT_READ_SIZE = 128
HAT_VENDOR_INFO_ATOM = 0x0001
VARO_PART_NUMBER_PATTERN = re.compile(r"(?<![A-Za-z0-9._/-])POD 4001444(?=\s|$)")


def _hat_crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _hat_product_name(vendor_info: bytes) -> str:
    if len(vendor_info) < 22:
        raise ValueError("Incomplete HAT vendor information")
    vendor_length, product_length = vendor_info[20], vendor_info[21]
    product_start = 22 + vendor_length
    if product_start + product_length != len(vendor_info):
        raise ValueError("Invalid HAT vendor string lengths")
    return vendor_info[product_start:].decode("utf-8")


def _hat_product_matches(eeprom: bytes) -> bool:
    if len(eeprom) < HAT_HEADER_SIZE:
        return False

    signature, version, reserved, atom_count, eeprom_size = struct.unpack_from("<4sBBHI", eeprom)
    if (
        signature != b"R-Pi"
        or version != 1
        or reserved != 0
        or not HAT_HEADER_SIZE <= eeprom_size <= HAT_EEPROM_CAPACITY
        or len(eeprom) < eeprom_size
    ):
        return False

    offset = HAT_HEADER_SIZE
    product_matches = False
    for _ in range(atom_count):
        if offset + 10 > eeprom_size:
            return False
        atom_type, _index, data_length = struct.unpack_from("<HHI", eeprom, offset)
        data_start = offset + 8
        atom_end = data_start + data_length
        if (
            data_length < 2
            or atom_end > eeprom_size
            or _hat_crc16(eeprom[offset : atom_end - 2]) != struct.unpack_from("<H", eeprom, atom_end - 2)[0]
        ):
            return False

        if atom_type == HAT_VENDOR_INFO_ATOM:
            try:
                product = _hat_product_name(eeprom[data_start : atom_end - 2])
            except ValueError:
                return False
            product_matches |= VARO_PART_NUMBER_PATTERN.search(product) is not None
        offset = atom_end

    return offset == eeprom_size and product_matches


def _read_hat_eeprom() -> bytes:
    with SMBus(HAT_EEPROM_BUS) as bus:
        header_pointer = i2c_msg.write(HAT_EEPROM_ADDRESS, [0x00, 0x00])
        header_read = i2c_msg.read(HAT_EEPROM_ADDRESS, HAT_HEADER_SIZE)
        bus.i2c_rdwr(header_pointer, header_read)
        header = bytes(header_read)
        if len(header) != HAT_HEADER_SIZE:
            return b""
        signature, version, reserved, _, eeprom_size = struct.unpack("<4sBBHI", header)
        if (
            signature != b"R-Pi"
            or version != 1
            or reserved != 0
            or not HAT_HEADER_SIZE <= eeprom_size <= HAT_EEPROM_CAPACITY
        ):
            return b""
        eeprom = bytearray(header)
        for offset in range(HAT_HEADER_SIZE, eeprom_size, HAT_READ_SIZE):
            pointer = i2c_msg.write(HAT_EEPROM_ADDRESS, [offset >> 8, offset & 0xFF])
            eeprom_read = i2c_msg.read(HAT_EEPROM_ADDRESS, min(HAT_READ_SIZE, eeprom_size - offset))
            bus.i2c_rdwr(pointer, eeprom_read)
            eeprom.extend(bytes(eeprom_read))
        return bytes(eeprom)


class Navigator(LinuxFlightController):
    manufacturer = "Blue Robotics"

    def __init__(self, **data: Any) -> None:
        name = "Navigator"
        plat = Platform.Navigator
        if platform.machine() == "aarch64":
            # edge case for 64-bit kernel on 32-bit userland...
            # let's check the arch for /usr/bin/ls
            with open("/usr/bin/ls", "rb") as f:
                elf_file = ELFFile(f)
                firm_arch = elf_file.get_machine_arch()
                # from https://github.com/eliben/pyelftools/blob/main/elftools/elf/elffile.py#L513
                if firm_arch == "AArch64":
                    name = "Navigator64"
                    plat = Platform.Navigator64
        super().__init__(**data, name=name, platform=plat)

    def detect(self) -> bool:
        return False

    def get_serials(self) -> List[Serial]:
        raise NotImplementedError


class NaviCube(LinuxFlightController):
    manufacturer = "Remora Robotics"
    board_name: ClassVar[str] = "NaviCube"
    board_name_64: ClassVar[str] = "NaviCube64"

    def __init__(self, **data: Any) -> None:
        name = self.board_name
        plat = Platform.Navigator
        if platform.machine() == "aarch64":
            # edge case for 64-bit kernel on 32-bit userland...
            # let's check the arch for /usr/bin/ls
            with open("/usr/bin/ls", "rb") as f:
                elf_file = ELFFile(f)
                firm_arch = elf_file.get_machine_arch()
                # from https://github.com/eliben/pyelftools/blob/main/elftools/elf/elffile.py#L513
                if firm_arch == "AArch64":
                    name = self.board_name_64
                    plat = Platform.Navigator64
        super().__init__(**data, name=name, platform=plat)

    def is_pi5(self) -> bool:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            return "Raspberry Pi 5" in f.read()

    def detect(self) -> bool:
        return False

    def get_serials(self) -> List[Serial]:
        return super().get_serials()


class VaroPod(NaviCube):
    board_name: ClassVar[str] = "VaroPod-v1"
    board_name_64: ClassVar[str] = "VaroPod-v164"

    def detect(self) -> bool:
        try:
            return _hat_product_matches(_read_hat_eeprom())
        except OSError:
            return False


class NavigatorPi5(Navigator):
    required_devices = {
        "ADS1115": (0x48, 1),
        "BME280": (0x76, 1),
        "PCA9685": (0x40, 3),
    }

    magnetometer_devices = {
        "AK09915": (0x0C, 1),
        "IIS2MDC_0x1E": (0x1E, 1),
    }

    def get_serials(self) -> List[Serial]:
        return [
            Serial(port="C", endpoint="/dev/ttyAMA0"),
            Serial(port="B", endpoint="/dev/ttyAMA2"),
            Serial(port="E", endpoint="/dev/ttyAMA3"),
            Serial(port="F", endpoint="/dev/ttyAMA4"),
        ]

    def detect(self) -> bool:
        if not get_cpu_type() == CpuType.PI5:
            return False
        required_ok = all(self.check_for_i2c_device(bus, address) for address, bus in self.required_devices.values())
        magnetometer_ok = any(
            self.check_for_i2c_device(bus, address) for address, bus in self.magnetometer_devices.values()
        )
        return required_ok and magnetometer_ok


class NavigatorPi4(Navigator):
    required_devices = {
        "ADS1115": (0x48, 1),
        "BME280": (0x76, 1),
        "PCA9685": (0x40, 4),
    }

    magnetometer_devices = {
        "AK09915": (0x0C, 1),
        "IIS2MDC_0x1E": (0x1E, 1),
    }

    def get_serials(self) -> List[Serial]:
        release = "Bullseye"
        try:
            os_release = load_file("/etc/os-release")
        except HostFileError:
            os_release = ""
        if "bookworm" in os_release.lower():
            release = "Bookworm"

        match release:
            case "Bullseye":
                return [
                    Serial(port="C", endpoint="/dev/ttyS0"),
                    Serial(port="B", endpoint="/dev/ttyAMA1"),
                    Serial(port="E", endpoint="/dev/ttyAMA2"),
                    Serial(port="F", endpoint="/dev/ttyAMA3"),
                ]
            case "Bookworm":
                return [
                    Serial(port="C", endpoint="/dev/ttyS0"),
                    Serial(port="B", endpoint="/dev/ttyAMA3"),
                    Serial(port="E", endpoint="/dev/ttyAMA4"),
                    Serial(port="F", endpoint="/dev/ttyAMA5"),
                ]
        raise RuntimeError("Unknown release, unable to map ports")

    def detect(self) -> bool:
        if not get_cpu_type() == CpuType.PI4:
            return False
        required_ok = all(self.check_for_i2c_device(bus, address) for address, bus in self.required_devices.values())
        magnetometer_ok = any(
            self.check_for_i2c_device(bus, address) for address, bus in self.magnetometer_devices.values()
        )
        return required_ok and magnetometer_ok


class NaviCubePi4(NaviCube):
    required_devices = {
        "ADS1115": (0x48, 1),
        "EEPROM": (0x58, 0),
    }

    magnetometer_devices = {
        "LIS3MDL": (0x1C, 1),
        "BMM350": (0x14, 1),
    }

    def get_serials(self) -> List[Serial]:
        release = "Bullseye"
        os_release = load_file("/etc/os-release")
        if "bookworm" in os_release:
            release = "Bookworm"

        match release:
            case "Bullseye":
                return [
                    Serial(port="C", endpoint="/dev/ttyAMA0"),
                    Serial(port="B", endpoint="/dev/ttyAMA1"),
                    Serial(port="E", endpoint="/dev/ttyAMA2"),
                    Serial(port="F", endpoint="/dev/ttyAMA3"),
                ]
            case "Bookworm":
                return [
                    Serial(port="C", endpoint="/dev/ttyAMA0"),
                    Serial(port="B", endpoint="/dev/ttyAMA3"),
                    Serial(port="E", endpoint="/dev/ttyAMA4"),
                    Serial(port="F", endpoint="/dev/ttyAMA5"),
                ]
        raise RuntimeError("Unknown release, unable to map ports")

    def detect(self) -> bool:
        if self.is_pi5():
            return False
        required_ok = all(self.check_for_i2c_device(bus, address) for address, bus in self.required_devices.values())
        magnetometer_ok = any(
            self.check_for_i2c_device(bus, address) for address, bus in self.magnetometer_devices.values()
        )
        return required_ok and magnetometer_ok
