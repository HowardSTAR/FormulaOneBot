"""Local DB-IP Country Lite ranges. Unknown addresses use the domestic list."""
from bisect import bisect_right
import csv
from functools import lru_cache
import gzip
from ipaddress import ip_address
import os
from pathlib import Path
import re
from socket import AF_INET, AF_INET6, inet_pton
from threading import Lock
import zlib

_load_lock = Lock()


@lru_cache(maxsize=1)
def _ranges(path, modified):
    # Packed network-order bytes keep the full CSV index small and sortable.
    groups = {4: [], 16: []}
    try:
        with gzip.open(path, 'rt', encoding='utf-8-sig') as source:
            for start, end, country in csv.reader(source):
                family = AF_INET6 if ':' in start else AF_INET
                first, last = inet_pton(family, start), inet_pton(family, end)
                if first > last or not re.fullmatch('[A-Z]{2}', country):
                    return None
                groups[len(first)].append(first + last + country.encode('ascii'))
        for size, rows in groups.items():
            rows.sort()
            previous = b''
            for row in rows:
                if previous >= row[:size]:
                    return None
                previous = row[size:2*size]
        return groups
    except (OSError, EOFError, ValueError, csv.Error, zlib.error):
        return None


def foreign_ip(host):
    try:
        address = ip_address(host)
        address = getattr(address, 'ipv4_mapped', None) or address
        if not address.is_global or address.is_multicast:
            return False
        override = os.getenv('AUTH_COUNTRY_DB')
        path = Path(override or 'data/dbip-country-lite.csv.gz')
        if not override and not path.exists():
            path = Path(__file__).resolve().parents[1] / 'geoip' / path.name
        with _load_lock:
            groups = _ranges(path, path.stat().st_mtime_ns)
        if not groups:
            return False
        key = address.packed
        rows = groups[len(key)]
        index = bisect_right(rows, key + b'\xff' * (len(key) + 2)) - 1
        if index < 0:
            return False
        row = rows[index]
        return key <= row[len(key):-2] and row[-2:] not in {b'RU', b'ZZ', b'XX', b'AA', b'EU', b'AP'}
    except (ValueError, OSError):
        return False
