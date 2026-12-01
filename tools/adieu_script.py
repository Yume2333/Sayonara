"""Round-trip AVG32 bytecode and export authoritative Chinese script data."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess

from adieu_tools import GAME, ChineseArchive, decode_cn_code, load_jp_seen, load_rawcodes, unpack_seen


TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|#?\(|\)|[^\s()]+')


def sexp(source):
    """Read the subset of serde-lexpr emitted by the reference disassembler."""
    stack = [[]]
    for token in TOKEN.findall(source.split('\n\n', 1)[1]):
        if token in ('(', '#('):
            child = []
            stack[-1].append(child)
            stack.append(child)
        elif token == ')':
            stack.pop()
        else:
            stack[-1].append(json.loads(token) if token.startswith('"') else token)
    if len(stack) != 1 or len(stack[0]) != 1:
        raise ValueError('invalid scene disassembly')
    return stack[0][0]


def raw_text(text):
    return bytes(ord(c) if ord(c) < 128 else ord(c) - 0xe000 for c in text)


def decode_text(raw):
    result = []
    i = 0
    while i < len(raw):
        if raw[i] < 0x80:
            result.append(chr(raw[i]))
            i += 1
        else:
            result.append(decode_cn_code(raw[i:i + 2].hex()))
            i += 2
    return ''.join(result)


def fields(seq):
    return {item[0]: item[2] if item[1:2] == ['.'] else item[1:] for item in seq}


def labels(scene):
    return [fields(label) for label in fields(scene)['labels']]


def instructions(scene):
    for label in labels(scene):
        yield from label['opcodes']


def messages(scene):
    return {
        int(op[1][0]): op[2][2]
        for op in instructions(scene)
        if isinstance(op, list) and op[0] == 'TextZenkaku' and op[2][0] == 'Literal'
    }


def choices(scene):
    return [
        [node[2] for row in fields(op[4][0])['texts'] for node in row
         if node[0] in ('TextZenkaku', 'TextHankaku')]
        for op in instructions(scene)
        if isinstance(op, list) and op[:2] == ['Choice', 'Choice']
    ]


def checked_scene(executable, folder, sid, data, chinese):
    stem = folder / f'SEEN{sid:03d}'
    source = stem.with_suffix('.bin')
    source.write_bytes(data)
    env = os.environ.copy()
    env.pop('ADIEU_RAW_TEXT', None)
    if chinese:
        env['ADIEU_RAW_TEXT'] = '1'
    for action, suffix in [('disasm', '.bin'), ('asm', '.adieu')]:
        subprocess.run([executable, action, str(stem.with_suffix(suffix))], env=env,
                       stdout=subprocess.DEVNULL, check=True)
    if stem.with_suffix('.TXT').read_bytes() != data:
        raise ValueError(f'disassembly round-trip changed {source}')
    return sexp(stem.with_suffix('.adieu').read_text(encoding='utf-8'))


def compile_script(executable, out):
    archive = ChineseArchive((GAME / 'adieu_cn.DAT').read_bytes())
    cn = unpack_seen(archive.read(r'DAT\SEEN.TXT'))
    jp = load_jp_seen()
    provisional = load_rawcodes()
    if cn.keys() != jp.keys() or cn.keys() != provisional.keys():
        raise ValueError('Chinese, Japanese and provisional scene sets differ')
    for folder in ('cn', 'jp'):
        (out / folder).mkdir(parents=True, exist_ok=True)
    report = dict(scenes=len(cn), round_trips=0, messages=0, provisional_messages=0,
                  choice_menus=0, choice_labels=0, provisional_choices=0,
                  jp_nonblank_cn_blank=[], assets_byte_matched=0)
    with (out / 'script.jsonl').open('w', encoding='utf-8') as stream:
        for sid in sorted(cn):
            japanese = checked_scene(executable, out / 'jp', sid, jp[sid], False)
            chinese = checked_scene(executable, out / 'cn', sid, cn[sid], True)
            report['round_trips'] += 2
            jmsgs = messages(japanese)
            cmsgs = {mid: raw_text(s) for mid, s in messages(chinese).items()}
            if cmsgs.keys() != jmsgs.keys():
                raise ValueError(f'Chinese and Japanese message IDs differ in scene {sid}')
            menus = [[raw_text(s) for s in menu] for menu in choices(chinese)]
            if list(map(len, menus)) != list(map(len, choices(japanese))):
                raise ValueError(f'Chinese and Japanese choice shapes differ in scene {sid}')
            seen_choices = Counter(s for menu in menus for s in menu)
            old_messages = set()
            for entry in provisional[sid]['entries']:
                kind = entry['kind']
                raw = bytes.fromhex(''.join(entry['raw_codes']))
                if kind == 'message':
                    mid = entry['ident']
                    if cmsgs.get(mid) != raw:
                        raise ValueError(f'provisional message differs at {sid}/{mid}')
                    old_messages.add(mid)
                elif kind == 'choice':
                    if not seen_choices[raw]:
                        raise ValueError(f'provisional choice is absent in scene {sid}')
                    seen_choices[raw] -= 1
                    report['provisional_choices'] += 1
                elif kind == 'asset':
                    if raw + b'\0' not in cn[sid]:
                        raise ValueError(f'provisional asset is absent in scene {sid}')
                    report['assets_byte_matched'] += 1
            decoded = {mid: decode_text(raw) for mid, raw in cmsgs.items()}
            if {mid for mid, text in decoded.items() if text.strip()} != old_messages:
                raise ValueError(f'provisional nonblank message coverage differs in scene {sid}')
            for mid, text in decoded.items():
                if not text.strip() and jmsgs[mid].strip():
                    report['jp_nonblank_cn_blank'].append(
                        dict(scene=sid, message=mid, jp=jmsgs[mid], cn_bytes=cmsgs[mid].hex()))
            report['messages'] += len(cmsgs)
            report['provisional_messages'] += len(old_messages)
            report['choice_menus'] += len(menus)
            report['choice_labels'] += sum(map(len, menus))
            stream.write(json.dumps(dict(scene_id=sid, messages=decoded,
                                         choices=[[decode_text(s) for s in menu] for menu in menus]),
                                    ensure_ascii=False) + '\n')
    (out / 'verification.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"{report['scenes']} scenes; {report['round_trips']} byte-identical round trips")
    print(f"{report['messages']} message IDs; {report['provisional_messages']} provisional messages match")
    print(f"{report['choice_menus']} choice menus; {report['choice_labels']} labels; "
          f"{report['provisional_choices']} provisional labels match")
    print(f"{report['assets_byte_matched']} provisional asset strings present in Chinese bytecode")
    print(f"{len(report['jp_nonblank_cn_blank'])} nonblank Japanese messages are blank in Chinese")


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adieu', required=True, help='binary built with tools/adieu-reference.patch')
    parser.add_argument('--out', type=Path, default=Path('build/script'))
    args = parser.parse_args()
    compile_script(str(Path(args.adieu).resolve()), args.out)
