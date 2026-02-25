#!/usr/bin/env python3

import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

PARTITION_TABLE_OFFSET = 0x8000
PARTITION_TABLE_SIZE = 0xC00


def get_vscode_port():
    settings_path = Path(".vscode/settings.json")
    if not settings_path.exists():
        raise FileNotFoundError(".vscode/settings.json not found")

    with open(settings_path, "r", encoding="utf-8") as f:
        settings = json.load(f)

    port = settings.get("idf.port")
    if not port:
        raise ValueError("idf.port not set in .vscode/settings.json")

    return port


def detect_chip(port):
    result = subprocess.run(
        ["esptool.py", "--port", port, "chip_id"],
        capture_output=True,
        text=True,
        check=True,
    )

    for line in result.stdout.splitlines():
        if "Detecting chip type" in line:
            return line.rsplit(" ", 1)[-1].strip().lower()

    raise RuntimeError("Could not determine chip type")


def read_flash(port, chip, offset, size, output_file):
    subprocess.check_call([
        "esptool.py",
        "--chip", chip,
        "--port", port,
        "read_flash",
        hex(offset),
        hex(size),
        output_file
    ])


def parse_partition_table(bin_path):
    partitions = []

    with open(bin_path, "rb") as f:
        data = f.read()

    entry_size = 32
    for i in range(0, len(data), entry_size):
        entry = data[i:i + entry_size]
        if entry[:2] != b'\xAA\x50':
            continue

        part_type = entry[2]
        subtype = entry[3]
        offset = struct.unpack("<I", entry[4:8])[0]
        size = struct.unpack("<I", entry[8:12])[0]
        label = entry[12:28].rstrip(b'\x00').decode()

        partitions.append({
            "type": part_type,
            "subtype": subtype,
            "offset": offset,
            "size": size,
            "label": label
        })

    return partitions


def find_ota_info(partitions):
    otadata = None
    ota_slots = {}

    for p in partitions:
        # data partition, subtype 0x00 = otadata
        if p["type"] == 0x01 and p["subtype"] == 0x00:
            otadata = p

        # app partitions, subtype 0x10+ = ota_0, ota_1, etc
        if p["type"] == 0x00 and 0x10 <= p["subtype"] <= 0x1F:
            slot = p["subtype"] - 0x10
            ota_slots[slot] = p

    return otadata, ota_slots


def parse_otadata(bin_path):
    with open(bin_path, "rb") as f:
        data = f.read(32)

    # OTA data structure (simplified):
    # offset 0: ota_seq (uint32)
    # offset 4: crc (uint32)
    ota_seq = struct.unpack("<I", data[0:4])[0]

    if ota_seq == 0xFFFFFFFF or ota_seq == 0:
        return None

    # Active slot = (ota_seq - 1) % number_of_slots
    return ota_seq


def main():
    port = get_vscode_port()
    chip = detect_chip(port)

    print(f"Using port: {port}")
    print(f"Detected chip: {chip}")

    with tempfile.NamedTemporaryFile(delete=True) as part_tmp, \
         tempfile.NamedTemporaryFile(delete=True) as ota_tmp:

        # Read partition table
        read_flash(
            port,
            chip,
            PARTITION_TABLE_OFFSET,
            PARTITION_TABLE_SIZE,
            part_tmp.name
        )

        partitions = parse_partition_table(part_tmp.name)

        print("\nPartition table:")
        for p in partitions:
            print(f"{p['label']:12} offset=0x{p['offset']:08X} size=0x{p['size']:X}")

        otadata_part, ota_slots = find_ota_info(partitions)

        if not otadata_part:
            print("\nNo OTA data partition found.")
            return

        # Read otadata partition (first 0x2000 is enough)
        read_flash(
            port,
            chip,
            otadata_part["offset"],
            min(0x2000, otadata_part["size"]),
            ota_tmp.name
        )

        ota_seq = parse_otadata(ota_tmp.name)

        if ota_seq is None or not ota_slots:
            print("\nNo active OTA slot (factory app likely in use).")
            return

        slot_count = len(ota_slots)
        active_slot = (ota_seq - 1) % slot_count

        if active_slot in ota_slots:
            active = ota_slots[active_slot]
            print(f"\nActive OTA partition: {active['label']}")
        else:
            print("\nUnable to determine active OTA slot.")


if __name__ == "__main__":
    main()
