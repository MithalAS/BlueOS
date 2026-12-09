import re
import struct

from loguru import logger
from smbus2 import SMBus, i2c_msg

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


def is_varo_pod() -> bool:
    try:
        return _hat_product_matches(_read_hat_eeprom())
    except OSError as error:
        logger.warning(f"Could not read HAT EEPROM: {error}")
        return False
