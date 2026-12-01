"""Strict parsing of CAN frames; no feature engineering or scaling."""
from __future__ import annotations

import math
import re

NORMAL_PATTERN = re.compile(
    r"^Timestamp:\s+(\d+\.\d+)\s+ID:\s+([0-9A-Fa-f]+)\s+"
    r"(\S+)\s+DLC:\s+(\d+)\s*(.*)$"
)
HEX_ID = re.compile(r"^[0-9A-Fa-f]{1,8}$")
HEX_BYTE = re.compile(r"^[0-9A-Fa-f]{2}$")

def parse_frame(text: str, *, normal: bool = False):
    """Return timestamp, integer CAN ID, DLC, eight padded bytes, original flag."""
    if normal:
        match = NORMAL_PATTERN.fullmatch(text.strip())
        if match is None:
            raise ValueError("Invalid Normal text record")
        timestamp_text, id_text, extra, dlc_text, data_text = match.groups()
        if extra != "000":
            raise ValueError("Unexpected Normal format field")
        data = data_text.split()
        flag = "R"
    else:
        fields = [part.strip() for part in text.strip().split(",")]
        if len(fields) < 4:
            raise ValueError("Incomplete CSV record")
        timestamp_text, id_text, dlc_text = fields[:3]
        data, flag = fields[3:-1], fields[-1]
    timestamp = float(timestamp_text)
    if not math.isfinite(timestamp) or timestamp < 0:
        raise ValueError("Invalid timestamp")
    if HEX_ID.fullmatch(id_text) is None:
        raise ValueError("Invalid CAN ID")
    can_id = int(id_text, 16)
    if can_id > 0x1FFFFFFF:
        raise ValueError("CAN ID exceeds 29 bits")
    dlc = int(dlc_text)
    if not 0 <= dlc <= 8:
        raise ValueError("DLC must be between zero and eight")
    if len(data) < dlc:
        raise ValueError("Missing payload bytes")
    if len(data) > dlc and (len(data) != 8 or any(data[dlc:])):
        raise ValueError("Unexpected bytes after DLC")
    present = data[:dlc]
    if any(HEX_BYTE.fullmatch(value) is None for value in present):
        raise ValueError("Invalid payload byte")
    if flag not in ("R", "T"):
        raise ValueError("Unknown R/T flag")
    payload = tuple(int(value, 16) for value in present) + (0,) * (8 - dlc)
    return timestamp, can_id, dlc, payload, flag

def class_label(flag: str, attack_class_id: int) -> int:
    if flag == "R":
        return 0
    if flag == "T" and attack_class_id in (1, 2, 3, 4):
        return attack_class_id
    raise ValueError("Attack flag is incompatible with source class")
