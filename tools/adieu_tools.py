#!/usr/bin/env python3
"""《对你说再见》提取工具。

子命令：
  decode-text  用精确编码规则把 data/cn_scenes_rawcodes.jsonl 重新解码为中文剧本
  jp-seen      解包日文原版 DAT/SEEN.TXT（PACL + LZ）为逐场景字节码
  coverage     按消息编号比对日文 SEEN 与中文提取，列出缺失消息
  cn-archive   解包 1.01 汉化补丁及中文 SEEN 场景字节码
  pdt          把 PDT10 图片解码为 PNG（需要 Pillow）
"""
import argparse
import json
import re
import struct
from pathlib import Path

from cn_archive import ChineseArchive

ROOT = Path(__file__).resolve().parent.parent
GAME = ROOT / '对你说再见～comment te dire adieu～'
RAWCODES = ROOT / 'data' / 'cn_scenes_rawcodes.jsonl'


# ---------------------------------------------------------------- 中文字码

def decode_cn_code(code: str) -> str:
    """汉化补丁字码 -> 字符。

    规则：GB2312 区位按 JIS 方式编为 Shift-JIS；GB 第 16 区起（汉字）
    首字节在合法 SJIS 首字节序列 81..9F,E0..FC 中前移 5 位。
    0x839F 以下为 GB 1..9 区（标点、全角字母、假名），不移位。
    """
    s1, s2 = int(code[:2], 16), int(code[2:], 16)
    if (s1 << 8 | s2) >= 0x839F:
        idx = (s1 - 0x81 if s1 <= 0x9F else s1 - 0xE0 + 31) + 5
        s1 = 0x81 + idx if idx <= 30 else 0xE0 + idx - 31
    j1 = ((s1 - 0x70) if s1 < 0xE0 else (s1 - 0xB0)) * 2 - 1
    if s2 >= 0x9F:
        j1 += 1
        j2 = s2 - 0x7E
    else:
        j2 = s2 - 0x1F - (1 if s2 >= 0x80 else 0)
    return bytes([j1 + 0x80, j2 + 0x80]).decode('gbk')


def load_rawcodes():
    with RAWCODES.open(encoding='utf-8') as f:
        return {d['scene_id']: d for d in map(json.loads, f)}


def entry_text(e) -> str:
    if e['kind'] == 'asset':
        return e['text']
    return ''.join(decode_cn_code(c) for c in e['raw_codes']).lstrip('\u3000')


def cmd_decode_text(args):
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('w', encoding='utf-8') as f:
        for sid, d in sorted(load_rawcodes().items()):
            f.write(f'# scene {sid:03d}\n')
            for e in d['entries']:
                t = entry_text(e)
                if e['kind'] == 'message':
                    f.write(f"[msg {e['ident']} @0x{e['offset']:04X}] {t}\n")
                elif e['kind'] == 'choice':
                    f.write(f"[choice @0x{e['offset']:04X}] {t}\n")
                else:
                    f.write(f"[asset 0x{e['subtype']:02X} @0x{e['offset']:04X}] {t}\n")
            f.write('\n')
    print(f'wrote {out}')


# ---------------------------------------------------------------- 日文 SEEN

def avg_lz(src: bytes, usz: int, step: int = 1) -> bytes:
    """AVG32 LZ：标志位高位优先，1=字面量，0=2 字节回引用。
    回引用 w：距离 ((w>>4)+1)*step 字节，长度 (w&0xF)+2 个单位（step=1）。"""
    out = bytearray()
    i = 0
    while len(out) < usz:
        flag = src[i]
        i += 1
        for b in range(8):
            if len(out) >= usz:
                break
            if flag & (0x80 >> b):
                out.append(src[i])
                i += 1
            else:
                w = src[i] | (src[i + 1] << 8)
                i += 2
                d = (w >> 4) + 1
                for _ in range((w & 0xF) + 2):
                    out.append(out[-d])
    return bytes(out)


def unpack_seen(data):
    if data[:4] != b'PACL' or len(data) < 32:
        raise ValueError('invalid SEEN archive header')
    n = struct.unpack_from('<I', data, 0x10)[0]
    scenes = {}
    for k in range(n):
        o = 0x20 + k * 32
        name = data[o:o + 16].split(b'\0')[0].decode()
        off, csz, size, _ = struct.unpack_from('<4I', data, o + 16)
        blk = data[off:off + csz]
        if (not re.fullmatch(r'SEEN\d{3}\.TXT', name) or len(blk) != csz
                or csz < 16 or blk[:4] != b'PACK'):
            raise ValueError(f'invalid SEEN archive entry {name!r}')
        usz, packed = struct.unpack_from('<2I', blk, 8)
        if packed != csz or usz != size:
            raise ValueError(f'inconsistent PACK lengths for {name}')
        payload = blk[16:]
        if blk[4:8] == b'\0' + name[5:8].encode():
            if not payload or any(flag != 0xff for flag in payload[::9]):
                raise ValueError(f'invalid Chinese PACK literal flags for {name}')
            scene = b''.join(payload[i + 1:i + 9] for i in range(0, len(payload), 9))
            if len(scene) == usz - 1:
                scene += b'\0'
        elif blk[4:8] == b'\0' * 4:
            scene = avg_lz(payload, usz)
        else:
            raise ValueError(f'unrecognized PACK header for {name}')
        sid = int(name[4:7])
        if (sid in scenes or len(scene) != size or not scene.startswith(b'TPC32')
                or not scene.endswith(b'\0')):
            raise ValueError(f'invalid SEEN scene {name}')
        scenes[sid] = scene
    return scenes


def load_jp_seen():
    return unpack_seen((GAME / 'DAT' / 'SEEN.TXT').read_bytes())


def cmd_cn_archive(args):
    archive = ChineseArchive(Path(args.archive).read_bytes())
    out = Path(args.out)
    for path in archive.entries:
        target = out.joinpath('resources', *path.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(path))
    scenes = unpack_seen((out / 'resources' / 'DAT' / 'SEEN.TXT').read_bytes())
    scene_dir = out / 'scenes'
    scene_dir.mkdir(parents=True, exist_ok=True)
    for sid, code in sorted(scenes.items()):
        (scene_dir / f'SEEN{sid:03d}.bin').write_bytes(code)
    print(f'{len(archive.entries)} resources, {len(scenes)} Chinese scenes -> {out}')


JP_MSG = re.compile(rb'\xff(....)((?:[\x81-\x9f\xe0-\xfc][\x40-\xfc]|[\x20-\x7e])+)\x00', re.S)


def jp_messages(code: bytes):
    for m in JP_MSG.finditer(code):
        mid = struct.unpack('<I', m.group(1))[0]
        if mid < 100000:
            yield mid, m.group(2).decode('cp932', 'replace')


def cmd_jp_seen(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    scenes = load_jp_seen()
    for sid, code in scenes.items():
        (out / f'SEEN{sid:03d}.bin').write_bytes(code)
    with (out / 'jp_messages.txt').open('w', encoding='utf-8') as f:
        for sid in sorted(scenes):
            f.write(f'# scene {sid:03d}\n')
            for mid, t in jp_messages(scenes[sid]):
                f.write(f'[msg {mid}] {t}\n')
            f.write('\n')
    print(f'{len(scenes)} scenes -> {out}')


def cmd_coverage(args):
    jp, cn = load_jp_seen(), load_rawcodes()
    print('scene sets equal:', sorted(jp) == sorted(cn))
    missing = 0
    for sid in sorted(jp):
        cn_ids = {e['ident'] for e in cn[sid]['entries'] if e['kind'] == 'message'}
        for mid, t in jp_messages(jp[sid]):
            if mid not in cn_ids and t.strip('\u3000 '):
                missing += 1
                print(f'scene {sid:03d} msg {mid}: {t[:40]}')
    print('non-blank JP messages missing in CN:', missing)


# ---------------------------------------------------------------- PDT

def decode_pdt(b: bytes):
    from PIL import Image
    assert b[:5] == b'PDT10', b[:8]
    _, w, h, _, _, moff = struct.unpack_from('<6I', b, 8)
    n = w * h * 3
    px = bytearray()
    i = 0x20
    while len(px) < n:
        flag = b[i]
        i += 1
        for k in range(8):
            if len(px) >= n:
                break
            if flag & (0x80 >> k):
                px += b[i:i + 3]
                i += 3
            else:
                wd = b[i] | (b[i + 1] << 8)
                i += 2
                d = ((wd >> 4) + 1) * 3
                for _ in range(((wd & 0xF) + 1) * 3):
                    px.append(px[-d])
    img = Image.frombytes('RGB', (w, h), bytes(px[:n]), 'raw', 'BGR')
    if moff:
        mask = bytearray()
        i = moff
        while len(mask) < w * h:
            flag = b[i]
            i += 1
            for k in range(8):
                if len(mask) >= w * h:
                    break
                if flag & (0x80 >> k):
                    mask.append(b[i])
                    i += 1
                else:
                    cnt, d = b[i] + 2, b[i + 1] + 1
                    i += 2
                    for _ in range(cnt):
                        mask.append(mask[-d])
        img.putalpha(Image.frombytes('L', (w, h), bytes(mask[:w * h])))
    return img


def cmd_pdt(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for p in map(Path, args.files):
        decode_pdt(p.read_bytes()).save(out / (p.stem + '.png'))
        print(p.name)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True)
    p = sub.add_parser('decode-text')
    p.add_argument('--out', default=str(ROOT / 'build' / 'cn_scenes_decoded.txt'))
    p.set_defaults(fn=cmd_decode_text)
    p = sub.add_parser('jp-seen')
    p.add_argument('--out', default=str(ROOT / 'build' / 'jp_seen'))
    p.set_defaults(fn=cmd_jp_seen)
    p = sub.add_parser('coverage')
    p.set_defaults(fn=cmd_coverage)
    p = sub.add_parser('cn-archive')
    p.add_argument('--archive', default=str(GAME / 'adieu_cn.DAT'))
    p.add_argument('--out', default=str(ROOT / 'build' / 'cn_archive'))
    p.set_defaults(fn=cmd_cn_archive)
    p = sub.add_parser('pdt')
    p.add_argument('files', nargs='+')
    p.add_argument('--out', default=str(ROOT / 'build' / 'pdt_png'))
    p.set_defaults(fn=cmd_pdt)
    args = ap.parse_args()
    args.fn(args)


if __name__ == '__main__':
    main()
