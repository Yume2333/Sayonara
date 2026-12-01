"""Offline reader for the 1.01 Chinese patch's resource archive."""
from dataclasses import dataclass
from hashlib import md5
from pathlib import PureWindowsPath
import struct
import zlib


_KEY = bytes.fromhex('89 f5 43 c2 56 54 58 04 db f9 94 72 67 ba f7')
_KEY_ORDER = (
    11, 12, 13, 14, 8, 9, 10, 4, 5, 6, 7, 1, 2, 3, 12, 13, 14, 0, 9, 10, 11,
    5, 6, 7, 8, 2, 3, 4, 13, 14, 0, 1, 10, 11, 12, 6, 7, 8, 9, 3, 4, 5,
    14, 0, 1, 2, 11, 12, 13, 7, 8, 9, 10, 4, 5, 6, 0, 1, 2, 3,
)
_SBOX = bytes.fromhex(
    '2089efbc667ddd48d444512556ed939546e5117c73cf21147a8f19d733b78a8e'
    '92d36ead01e4bd0e674ea224fda774ff9e2db93262a8faeb368dc3f7f03f9402'
    'e0a9d6b43e16756c13aca19fa02f2babc2afb238c47017dc5915a4829d0855fb'
    'd82c5eb3e2265a7728ca22ce2345e7f61d6d4a47b0063c91410d4d970c7f5fc'
    '7396505e896d28118b50a79bb30c18bfcdb4058e960805035bf90da0b6a849b6'
    '85b881f2af3427e871e1a57bab69af27b52a6d02798be71cd7269e15449a3636'
    'fcc3dc8d9aa0fc61cc0fe86eade07ecf8c929b19c5c8343f9f5b8cb09f1001'
    'b2e85ae4b125dd164784cd51053046b8c343a3703f461c5eee376314fe6dfa5993b'
)
_ROUND_KEYS = bytes(_KEY[i] for i in _KEY_ORDER)
_FOOTER = struct.Struct('<9I16sI')
_ENTRY = struct.Struct('<4I')
_CHUNK = 65536


def decrypt(data):
    """Decode each full 8-byte block; the final 0–7 bytes are stored as-is."""
    result = bytearray(data)
    s, k = _SBOX, _ROUND_KEYS
    for offset in range(0, len(result) & ~7, 8):
        a, b, c, d, e, f, g, h = result[offset:offset + 8]
        for i in range(0, 56, 7):
            e ^= s[a ^ k[i]]
            f ^= s[b ^ k[i + 1]]
            g ^= s[c ^ k[i + 2]]
            h ^= s[d ^ k[i + 3]]
            b ^= s[e ^ k[i + 4]]
            c ^= s[f ^ e]
            d ^= s[g ^ k[i + 5]]
            a ^= s[h ^ k[i + 6]]
        result[offset:offset + 8] = bytes((
            a, b, c, d, e ^ s[a ^ k[56]], f ^ s[b ^ k[57]],
            g ^ s[c ^ k[58]], h ^ s[d ^ k[59]],
        ))
    return bytes(result)


@dataclass(frozen=True)
class Resource:
    path: PureWindowsPath
    offset: int
    size: int


class ChineseArchive:
    def __init__(self, data):
        self.data = data
        end = len(data) - _FOOTER.size
        if end < 32:
            raise ValueError('missing Chinese archive footer')
        _, _, _, stored, plain, start, names_size, count, size, digest, _ = (
            _FOOTER.unpack_from(data, end)
        )
        if (size != len(data) or not 32 <= start <= end or stored != end - start
                or stored != plain or names_size + count * _ENTRY.size + 8 != plain):
            raise ValueError('invalid Chinese archive directory layout')
        directory = decrypt(data[start:end])
        if md5(directory, usedforsecurity=False).digest() != digest:
            raise ValueError('Chinese archive directory checksum mismatch')
        self.directory_offset = start
        self.entries = {}
        for i in range(count):
            index, offset, length, flags = _ENTRY.unpack_from(directory, names_size + i * _ENTRY.size)
            if index >= names_size or flags != 0x33 or not 32 <= offset < start:
                raise ValueError(f'invalid directory entry {i}')
            name_end = directory.index(0, index, names_size)
            path = PureWindowsPath(directory[index:name_end].decode('ascii'))
            if not path.parts or path.anchor or '..' in path.parts or path in self.entries:
                raise ValueError(f'invalid or duplicate archive path: {path}')
            self.entries[path] = Resource(path, offset, length)

    def read(self, path):
        entry = self.entries[PureWindowsPath(path)]
        count = (entry.size + _CHUNK - 1) // _CHUNK
        offset = entry.offset
        table = offset - count * 4
        if table < 32:
            raise ValueError(f'invalid chunk table for {entry.path}')
        result = bytearray()
        for i in range(count):
            size, = struct.unpack_from('<I', self.data, table + i * 4)
            if not 0 < size <= self.directory_offset - offset:
                raise ValueError(f'invalid chunk {i} for {entry.path}')
            expected = min(_CHUNK, entry.size - len(result))
            chunk = zlib.decompressobj()
            unpacked = chunk.decompress(decrypt(self.data[offset:offset + size]), expected + 1)
            if not chunk.eof or len(unpacked) != expected:
                raise ValueError(f'invalid decompressed chunk {i} for {entry.path}')
            result.extend(unpacked)
            offset += size
        return bytes(result)
