import ctypes
import struct
from unittest.mock import patch

import pytest
from smbus2 import i2c_msg

from flight_controller_detector.linux.detector import LinuxFlightControllerDetector
from flight_controller_detector.linux.linux_boards import LinuxFlightController
from flight_controller_detector.linux.navigator import VaroPod
from typedefs import Platform

CAPTURED_HEADER = bytes.fromhex("522d506901000300b3000000")
CAPTURED_VENDOR_ATOM = bytes.fromhex(
    "010000003b00000008beeb9f85d7446e8f18e1281028e1ec000006001211"
    "52656d6f726120526f626f74696373204153504f44203430303134343420726576204674cb"
)


def test_varo_pod_detects_captured_hat_vendor_atom() -> None:
    trailing = (
        struct.pack("<HHI", 2, 1, 42)
        + bytes(40)
        + bytes.fromhex("fd63")
        + struct.pack("<HHI", 2, 2, 42)
        + bytes(40)
        + bytes.fromhex("4dd6")
    )
    eeprom = CAPTURED_HEADER + CAPTURED_VENDOR_ATOM + trailing
    assert len(eeprom) == 0xB3
    detected, bus = _detect_with_eeprom(eeprom)
    assert detected
    assert bus.messages == [
        (0x50, 0, b"\x00\x00", 0x50, 1, 12),
        (0x50, 0, b"\x00\x0c", 0x50, 1, 128),
        (0x50, 0, b"\x00\x8c", 0x50, 1, 39),
    ]


def test_captured_vendor_crc_is_valid_and_corruption_is_rejected() -> None:
    eeprom = struct.pack("<4sBBHI", b"R-Pi", 1, 0, 1, 12 + len(CAPTURED_VENDOR_ATOM)) + CAPTURED_VENDOR_ATOM
    assert _detect_with_eeprom(eeprom)[0]
    assert not _detect_with_eeprom(_corrupt(eeprom, len(eeprom) - 1))[0]


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _hat_eeprom(product: str = "POD 4001444 rev F", vendor: str = "Remora Robotics") -> bytes:
    vendor_bytes = vendor.encode()
    product_bytes = product.encode()
    vendor_info = bytes(20) + bytes((len(vendor_bytes), len(product_bytes))) + vendor_bytes + product_bytes
    atom_header = struct.pack("<HHI", 1, 0, len(vendor_info) + 2)
    atom = atom_header + vendor_info
    atom += struct.pack("<H", _crc16(atom))
    eeprom_size = 12 + len(atom)
    header = struct.pack("<4sBBHI", b"R-Pi", 1, 0, 1, eeprom_size)
    return header + atom


def _corrupt(data: bytes, offset: int) -> bytes:
    corrupted = bytearray(data)
    corrupted[offset] ^= 1
    return bytes(corrupted)


class _FakeSMBus:
    def __init__(self, eeprom: bytes) -> None:
        self.eeprom = eeprom
        self.messages: list[tuple[int, int, bytes, int, int, int]] = []

    def __enter__(self) -> "_FakeSMBus":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def i2c_rdwr(self, pointer: i2c_msg, read: i2c_msg) -> None:
        address = bytes(pointer)
        self.messages.append((pointer.addr, pointer.flags, address, read.addr, read.flags, read.len))
        offset = int.from_bytes(address, "big")
        data = self.eeprom[offset : offset + read.len]
        if len(data) != read.len:
            raise OSError("short EEPROM read")
        ctypes.memmove(read.buf, data, len(data))


def _detect_with_eeprom(eeprom: bytes) -> tuple[bool, _FakeSMBus]:
    bus = _FakeSMBus(eeprom)
    with (patch("flight_controller_detector.linux.navigator.SMBus", return_value=bus) as smbus,):
        detected = VaroPod().detect()
    smbus.assert_called_once_with(0)
    return detected, bus


def test_varo_pod_detects_valid_hat_eeprom_using_bus_zero_address_50() -> None:
    detected, bus = _detect_with_eeprom(_hat_eeprom())

    assert detected
    assert len(bus.messages) == 2
    assert bus.messages == [
        (0x50, 0, b"\x00\x00", 0x50, 1, 12),
        (0x50, 0, b"\x00\x0c", 0x50, 1, len(_hat_eeprom()) - 12),
    ]


@pytest.mark.parametrize(
    "eeprom",
    [
        _hat_eeprom()[:11],
        _corrupt(_hat_eeprom(), 4),
        _corrupt(_hat_eeprom(), 10),
        _corrupt(_hat_eeprom(), len(_hat_eeprom()) - 1),
        _corrupt(_hat_eeprom(), 16),
        _hat_eeprom(product="POD 40014440 rev F"),
        _hat_eeprom(product="pod 4001444 rev F"),
        _hat_eeprom(product="POD 4001444-x"),
        _hat_eeprom(product="POD 4001444_1"),
        _hat_eeprom(product="POD 4001444.1"),
        _hat_eeprom(product="POD 4001444/1"),
        _hat_eeprom(product="XPOD 4001444 rev F"),
        _hat_eeprom(product="X-POD 4001444 rev F"),
        _hat_eeprom(vendor="POD 4001444", product="Other product"),
    ],
)
def test_varo_pod_rejects_malformed_or_nonmatching_eeprom(eeprom: bytes) -> None:
    detected, _ = _detect_with_eeprom(eeprom)

    assert not detected


@pytest.mark.parametrize("vendor", ["Other Robotics", "", "x" * 100])
@pytest.mark.parametrize("product", ["POD 4001444", "prefix POD 4001444 rev F", "prefix:POD 4001444 rev F"])
def test_varo_pod_matches_product_independent_of_vendor(vendor: str, product: str) -> None:
    detected, _ = _detect_with_eeprom(_hat_eeprom(product=product, vendor=vendor))
    assert detected


def test_vendor_atom_can_follow_other_atoms() -> None:
    atom = struct.pack("<HHI", 4, 0, 5) + b"abc"
    atom += struct.pack("<H", _crc16(atom))
    eeprom = _hat_eeprom()
    header = struct.pack("<4sBBHI", b"R-Pi", 1, 0, 2, len(eeprom) + len(atom))
    assert _detect_with_eeprom(header + atom + eeprom[12:])[0]


def test_i2c_read_uses_high_and_low_address_bytes() -> None:
    eeprom = _hat_eeprom(vendor="v" * 255, product="POD 4001444 rev F")
    detected, bus = _detect_with_eeprom(eeprom)
    assert detected
    assert bus.messages[3][2] == b"\x01\x0c"


def test_invalid_32_bit_size_is_rejected_before_full_read() -> None:
    eeprom = bytearray(_hat_eeprom())
    struct.pack_into("<I", eeprom, 8, 0x10000 + len(eeprom))
    detected, bus = _detect_with_eeprom(bytes(eeprom))
    assert not detected
    assert len(bus.messages) == 1


def test_varo_pod_falls_back_when_eeprom_cannot_be_read() -> None:
    with patch(
        "flight_controller_detector.linux.navigator.SMBus",
        side_effect=OSError("I2C unavailable"),
    ):
        assert not VaroPod().detect()


def test_varo_pod_detection_precedes_existing_board_detectors() -> None:
    class ExistingBoard:
        def detect(self) -> bool:
            raise AssertionError("existing detector should not run after VaroPod matches")

    with (
        patch.object(LinuxFlightControllerDetector, "previously_detected", None),
        patch.object(VaroPod, "detect", return_value=True),
        patch(
            "flight_controller_detector.linux.navigator.platform.machine",
            return_value="armv7l",
        ),
        patch.object(LinuxFlightController, "get_all_boards", return_value=[ExistingBoard]),
    ):
        detected = LinuxFlightControllerDetector.detect_boards()

    assert isinstance(detected, VaroPod)
    assert detected.name == "VaroPod-v1"
    assert detected.manufacturer == "Remora Robotics"
    assert detected.platform == Platform.Navigator


def test_varo_pod_detection_falls_back_to_existing_boards() -> None:
    class ExistingBoard:
        def __init__(self) -> None:
            self.name = "Existing board"

        def detect(self) -> bool:
            return True

    with (
        patch.object(LinuxFlightControllerDetector, "previously_detected", None),
        patch.object(VaroPod, "detect", return_value=False),
        patch.object(LinuxFlightController, "get_all_boards", return_value=[ExistingBoard]),
    ):
        detected = LinuxFlightControllerDetector.detect_boards()

    assert isinstance(detected, ExistingBoard)


def test_varo_pod_preserves_cache_and_ignore_cache() -> None:
    cached = VaroPod()
    with (
        patch.object(LinuxFlightControllerDetector, "previously_detected", cached),
        patch.object(VaroPod, "detect", return_value=False) as detect,
        patch.object(LinuxFlightController, "get_all_boards", return_value=[]),
    ):
        assert LinuxFlightControllerDetector.detect_boards() is cached
        detect.assert_not_called()
        assert LinuxFlightControllerDetector.detect_boards(ignore_cache=True) is None
        detect.assert_called_once()


def test_varo_pod_uses_navicube_64_bit_architecture_detection() -> None:
    class FakeElf:
        def __init__(self, _file: object) -> None:
            pass

        @staticmethod
        def get_machine_arch() -> str:
            return "AArch64"

    with (
        patch(
            "flight_controller_detector.linux.navigator.platform.machine",
            return_value="aarch64",
        ),
        patch("flight_controller_detector.linux.navigator.ELFFile", FakeElf),
    ):
        board = VaroPod()

    assert board.name == "VaroPod-v164"
    assert board.platform == Platform.Navigator64
