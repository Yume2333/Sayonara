"""Compile the authoritative localized scripts into linked Markdown chapters."""
from collections import Counter, defaultdict
from itertools import islice
import json
from pathlib import Path
import re
import subprocess

from adieu_flow import Program, State, walk
from adieu_tools import GAME, ChineseArchive


ROOT = Path(__file__).resolve().parent.parent
ROUTES = ('睦月', '望美', '真昼', '御幸', '羽由')
FRONT = """# 对你说再见 ～comment te dire adieu～

本文由 1.01 汉化包的剧本生成。章节按分支编排，不代表一次游玩能顺次经过所有小节。分支中重用的场景用链接指回第一次排入的正文；场景内可由不同条件触发的文字按指令位置排列。

汉化版 011 跳过原版姓名输入，保存 `aaaa`／`bbbb` 作为占位。正文的姓名变量采用原版默认名「人見広介」。保留汉化原有用字、标点和缺漏；452/2 的日文对白在汉化包中为空，不补译。空消息只留下源码标记。

本作含令人不适的描写。序章取自游戏的起始场景；正文从场景 020 出发，分别模拟两种游戏设定值。图片文字依据脚本中的显示指令和源图裁切插入；汉化补丁没有替换的原版图片文字保留原文。回想剧本、鉴赏界面的 AVI 滚动标题、未定位的图片文字、系统资料及原版主题歌见附录。本版未与 Windows 实机逐条比对。

"""

READER_FRONT = """# 对你说再见 ～comment te dire adieu～

本作含可能令人不适的描写。

本书收录不同选择下的故事。阅读时，可点击选项前往相应情节。

"""


def load_catalog(source):
    images = json.loads(source.read_text(encoding='utf-8'))
    for record in images.values():
        strips = record.setdefault('strips', [])
        for x0, y0, x1, height, rows in record.pop('rows', []):
            for i, line in enumerate(rows):
                if line:
                    strips.append([x0, y0 + i * height, x1, y0 + (i + 1) * height - 1, line])
    return images


def crop_text(record, crop):
    if crop is None or crop == (0, 0, 639, 479):
        return ([(-i, t) for i, t in enumerate(record.get('full', []), 1)]
                + [(i, row[4]) for i, row in enumerate(record['strips'])])
    x0, y0, x1, y1 = crop
    return [(i, row[4]) for i, row in enumerate(record['strips'])
            if min(x1, row[2]) - max(x0, row[0]) >= (row[2] - row[0]) * .75
            and min(y1, row[3]) - max(y0, row[1]) >= (row[3] - row[1]) * .75]


def chapter(state):
    if state.route:
        return f'route-{state.route:02}'
    return f'day-{state.day:02}'


def chapter_order(ch):
    return ch != 'prologue', ch == 'appendix', ch.startswith('route-'), ch


def chapter_title(name, reader=False):
    if name == 'prologue':
        return '序章'
    if name == 'appendix':
        return '附录' if reader else '附录：回想剧本、未定位内容、图中文字与其他资料'
    group, n = name.split('-')
    return f'第 {int(n)} 天' if group == 'day' else f'{ROUTES[int(n) - 1]}路线（第九天起）'


def position(state, sid):
    if sid == 20:
        return state.ip - 1
    for frame, owner, dest in state.stack:
        if frame == 'scene' and owner == 20:
            return dest - 1
    return state.title_ip


def message_anchor(sid, mid):
    return f'm-{sid:03}-{mid}'


def choice_anchor(key):
    sid, menu, *context = key
    suffix = '-' + context[0] if context else ''
    return f'choice-{sid:03}-{menu}{suffix}'


def chapter_menu(key, ch):
    return (*key, ch) if key[0] in (20, 21) else key


def section_anchor(ch, sid, rank):
    return f'{ch}-s{sid:03}-{rank}'


def collect(program, catalog, max_events, illustrations=None):
    sections, menus = {}, {}
    scenes, messages, images, terminals = set(), set(), set(), Counter()
    displays = set()
    destinations = defaultdict(Counter)
    by_scene = defaultdict(dict)
    image_names = catalog.keys() | illustrations.assets.keys() if illustrations else catalog
    for start, completed in ((1, 0), (20, 0), (20, 1)):
        pending = None
        for state, (kind, key, value) in islice(walk(program, completed, image_names, start), max_events):
            ch = 'prologue' if start == 1 else chapter(state)
            if kind == 'option':
                pending = (chapter_menu(key, ch), value)
                continue
            target = None
            if kind == 'scene':
                rank = position(state, key)
                sections.setdefault((ch, rank, key), state.title.strip())
                scenes.add(key)
                if key != 21:
                    target = section_anchor(ch, key, rank)
            elif kind == 'message':
                rank = position(state, key)
                sections.setdefault((ch, rank, key), state.title.strip())
                messages.add((key, value))
                target = message_anchor(key, value)
                by_scene[key][(state.ip - 1, 1, target)] = ('message', value)
            elif kind == 'image':
                ip, name, crop = value
                if illustrations:
                    illustrations.record((ch, position(state, key), key), ip, name, crop, state.title.strip())
                if name not in catalog:
                    continue
                fragments = crop_text(catalog[name], crop)
                if fragments:
                    displays.add((key, ip, name, crop or (), program.code[key][ip][1]))
                for strip, line in fragments:
                    images.add((name, strip))
                    # The same animation may repaint a strip several times.
                    label = (name, strip, ch if key == 20 else '',
                             state.previous_message if state.previous_message[:1] == (key,) else ())
                    slot = by_scene[key].setdefault(('image', label), ip)
                    if key == 20 and slot != ip:
                        continue
                    sections.setdefault((ch, position(state, key), key), state.title.strip())
                    by_scene[key][(slot, 0, label)] = ('image', (name, line))
            elif kind == 'choice':
                key = chapter_menu(key, ch)
                _, entries = value
                rank = position(state, key[0])
                record = menus.setdefault(key, [entries, set()])
                record[1].update(i for i, _, enabled in entries if enabled)
                sections.setdefault((ch, rank, key[0]), state.title.strip())
                target = choice_anchor(key)
                by_scene[key[0]][(state.ip - 1, 2, target)] = ('choice', key)
            elif kind == 'end':
                terminals[(state.day, state.route, key, str(value))] += 1
                rank = len(program.code[key]) if value == 'eof' else state.ip - 1
                sections.setdefault((ch, rank, key), state.title.strip())
                target = section_anchor(ch, key, rank)
                by_scene[key][(rank, 3, target)] = ('end', value)
            if pending and target:
                menu, ix = pending
                destinations[menu, ix][target] += 1
                pending = None
    return sections, menus, by_scene, destinations, scenes, messages, images, terminals, displays


def replace_name(text):
    return text.replace('＊Ａ', '人見').replace('＊Ｂ', '広介')


def transcription_block(text):
    return '\n'.join(line.rstrip() for line in text.rstrip('\x1a\r\n').splitlines()).strip()


def dispatcher_transfers(program):
    return [op[1:] for op in program.code[20] if isinstance(op, list) and op[0] == 'JumpToScene']


def movie_sites(program):
    sites = defaultdict(dict)
    for sid, ops in program.code.items():
        for ip, op in enumerate(ops):
            if not isinstance(op, list) or op[0] != 'Sound' or not op[1].startswith('Movie'):
                continue
            if op[:2] != ['Sound', 'MovieLoop'] or op[2][:2] != ['Literal', '.']:
                raise ValueError(f'unsupported movie instruction at {sid}/{ip}: {op}')
            sites[sid].setdefault(op[2][2].upper(), []).append(ip)
    return sites


def emit(script, out, max_events, illustrations=None, reader=False):
    data = {row['scene_id']: {int(k): v for k, v in row['messages'].items()}
            for row in map(json.loads, (script / 'script.jsonl').read_text(encoding='utf-8').splitlines())}
    program = illustrations.program(script / 'cn') if illustrations else Program(script / 'cn')
    japanese = Program(script / 'jp', chinese=False)
    if dispatcher_transfers(program) != dispatcher_transfers(japanese) or program.closure() != japanese.closure():
        raise ValueError('Chinese and Japanese dispatcher transfers or scene closure differ')
    movies = json.loads((ROOT / 'data' / 'cn_video_text.json').read_text(encoding='utf-8'))
    archive = ChineseArchive((GAME / 'adieu_cn.DAT').read_bytes())
    movie_assets = {path.stem.upper() for path in archive.entries if path.suffix.lower() == '.avi'}
    if movie_assets != movies.keys():
        raise ValueError('movie transcription inventory differs from archive')
    gallery_movies = movie_sites(program)
    if gallery_movies != movie_sites(japanese):
        raise ValueError('Chinese and Japanese movie call sites differ')
    if gallery_movies.keys() & program.story:
        raise ValueError('a movie instruction is in the story graph, not in the gallery')
    called_movies = {name for entries in gallery_movies.values() for name in entries}
    if called_movies - movie_assets:
        raise ValueError(f'missing movie resources: {sorted(called_movies - movie_assets)}')
    localized_catalog = load_catalog(ROOT / 'data' / 'cn_image_text.json')
    original_catalog = load_catalog(ROOT / 'data' / 'original_image_text.json')
    if localized_catalog.keys() & original_catalog.keys():
        raise ValueError('an original-image transcription would override a localized asset')
    catalog = {**localized_catalog, **original_catalog}
    sections, menus, by_scene, destinations, scenes, messages, images, terminals, displays = collect(
        program, catalog, max_events, illustrations)
    artwork = illustrations.select(chapter_order) if illustrations else {}
    files, anchors = defaultdict(list), {}
    reader_anchors, last_title = {}, {}
    printed_messages, printed_choices, canonical = set(), set(), {}
    printed_ui = set()

    def append(ch, line):
        files[ch].append(line)

    def anchor(ch, name):
        if name in anchors:
            raise ValueError(f'duplicate anchor {name}')
        anchors[name] = ch
        if reader:
            reader_anchors[name] = f'passage-{len(reader_anchors) + 1}'
        append(ch, f'<a id="{reader_anchors.get(name, name)}"></a>')

    def body_message(ch, sid, mid):
        if (sid, mid) in printed_messages:
            raise ValueError(f'duplicate message {sid}/{mid}')
        printed_messages.add((sid, mid))
        anchor(ch, message_anchor(sid, mid))
        text = replace_name(data[sid][mid])
        if text.strip():
            append(ch, text)
        elif not reader and (sid, mid) == (452, 2):
            append(ch, '〔编注：汉化包在此处没有对白，未补译。〕')

    def body_menu(ch, key, entries):
        if key in printed_choices:
            return
        printed_choices.add(key)
        anchor(ch, choice_anchor(key))
        append(ch, '**请选择**' if reader else '**选项**')
        for index, title, _ in entries:
            ranks = destinations[key, index]
            targets = sorted(ranks, key=lambda item: (-ranks[item], item))
            if reader:
                if targets:
                    links = [f'[[{targets[0]}|{title}]]']
                    links.extend(f'[[{target}|另一种走向]]' for target in targets[1:])
                    append(ch, '- ' + ' · '.join(links))
                elif key in menus and index not in menus[key][1]:
                    append(ch, f'- {title}（暂不可选）')
                else:
                    append(ch, f'- {title}')
            elif targets:
                links = '、'.join(f'[[{target}|分支 {i}]]' for i, target in enumerate(targets, 1))
                append(ch, f'- {title} → {links}')
            elif key not in menus:
                append(ch, f'- {title}（该菜单没有在模拟路径上执行）')
            elif index not in menus[key][1]:
                append(ch, f'- {title}（该选项的字节码条件未满足）')
            else:
                append(ch, f'- {title}（本次未定位到后续）')

    for ch, rank, sid in sorted(sections.keys() | artwork.keys()):
        section = ch, rank, sid
        title = sections[section] if section in sections else artwork[section][0][1]
        handle = section_anchor(ch, sid, rank)
        anchor(ch, handle)
        title = title.split('，', 1)[-1] or '场景'
        parts = by_scene[sid]
        if reader:
            if title not in ('场景', '∴移动') and last_title.get(ch) != title:
                append(ch, f'### {title}')
            elif sid not in (20, 21):
                append(ch, '***')
            last_title[ch] = title
        if sid not in (20, 21) and sid in canonical:
            if reader:
                append(ch, f'[[{canonical[sid]}|回看这一段]]。')
            else:
                append(ch, f'### {title} · {sid:03}\n\n同 [[{canonical[sid]}|场景 {sid:03}]]。')
            for _, _, markdown in artwork.get(section, ()):
                append(ch, markdown)
            continue
        if sid not in (20, 21):
            canonical[sid] = handle
        if not reader:
            append(ch, f'### {title} · {sid:03}')
        entries = {k: v for k, v in parts.items() if isinstance(k[0], int)}
        entries.update({(ip, -1, i): ('illustration', markdown)
                        for i, (ip, _, markdown) in enumerate(artwork.get(section, ()))})
        for (slot, kind, token), (event, value) in sorted(entries.items(), key=lambda row: row[0][:2]):
            if sid == 20 and slot != rank:
                continue
            if event == 'end' and sid in (20, 21) and token != handle:
                continue
            if event == 'choice' and len(value) == 3 and value[2] != ch:
                continue
            if sid == 21 and kind == 0 and (slot, token) in printed_ui:
                continue
            if event == 'message':
                if (sid, value) in printed_messages:
                    if reader:
                        if data[sid][value].strip():
                            append(ch, f'[[{message_anchor(sid, value)}|回看这段对白]]。')
                    else:
                        append(ch, f'同 [[{message_anchor(sid, value)}|场景 {sid:03}／消息 {value}]]。')
                else:
                    body_message(ch, sid, value)
            elif event == 'choice':
                if value in printed_choices:
                    append(ch, f'[[{choice_anchor(value)}|回看选项]]。' if reader
                           else f'同 [[{choice_anchor(value)}|选项]]。')
                else:
                    body_menu(ch, value, menus[value][0])
            elif event == 'end':
                append(ch, '（完）' if reader else
                       '（返回标题菜单）' if value == 'return-to-menu' else '（本分支结束）')
            elif event == 'illustration':
                append(ch, value)
            else:
                name, line = value
                if sid == 20 and token[2] != ch:
                    continue
                if sid == 21:
                    printed_ui.add((slot, token))
                caption = '\\\n'.join(f'> {line}' for line in line.splitlines())
                append(ch, caption if reader else f'<!-- {name}, SEEN{sid:03}:{slot} -->\n' + caption)

    appendix = 'appendix'
    unplaced = set(data) - scenes - {20}
    outside = set(data) - program.closure()
    menu_only = program.closure() - program.story
    recollections = {}
    for i, op in enumerate(program.code[16]):
        if isinstance(op, list) and op[:2] == ['JumpToScene', 'Call']:
            guard = program.code[16][i - 3]
            if guard[0] != 'Condition' or guard[1][1][0] != 'BitEq' or guard[1][1][2] != ['1', 'Const']:
                raise ValueError(f'unexpected recollection guard at 016/{i}')
            recollections[int(op[-1][0])] = (i, int(guard[1][1][1][0]))
    incoming = {int(op[-1][0]) for scene in program.code.values() for op in scene
                if isinstance(op, list) and op[0] == 'JumpToScene'}
    reasons = {}
    reader_extras = {}
    printed_movies = set()
    for sid, scene_messages in sorted(data.items()):
        missing = sorted(mid for mid in scene_messages if (sid, mid) not in printed_messages)
        if sid in unplaced or missing:
            if sid == 998 and sid not in incoming:
                reason = '仅含结束游戏指令；未找到任何脚本转入。'
            elif sid in outside and sid not in incoming:
                purpose = {30: '另一个补充资料菜单', 816: '另一个启动提示场景'}.get(sid)
                reason = (f'{purpose}；' if purpose else '') + '不是 GAMEEXE.INI 指定的启动场景；未找到任何脚本转入。'
            elif sid in recollections:
                instruction, flag = recollections[sid]
                reason = f'标题菜单的回想剧本：场景 016 在标志 {flag} 解锁后从指令 {instruction} 调用；不是新游戏日程的一环。'
            elif sid in menu_only:
                reason = '标题菜单、游戏设置或鉴赏界面；这段脚本没有编号正文对白。'
            elif sid in unplaced:
                reason = '故事静态调用图中存在转入，但已模拟状态未触发；不判定为死代码。'
            else:
                reason = ('场景可达；以下只有空白消息，不含对白。'
                          if all(not scene_messages[mid].strip() for mid in missing)
                          else '场景可达；以下是汉化字节码跳过的可变姓名版对白，不是缺失的剧情。')
            reasons[sid] = reason
            if reader:
                if missing:
                    reader_extras[sid] = missing
                continue
            append(appendix, f'### 场景 {sid:03}')
            append(appendix, reason)
            if not missing:
                append(appendix, '没有未归档的编号对白。')
            for mid in missing:
                body_message(appendix, sid, mid)
            if sid in gallery_movies:
                append(appendix, '**鉴赏界面的 AVI 滚动标题**（循环播放，括号内为本场景的指令索引）')
                captions = []
                for name, indices in gallery_movies[sid].items():
                    slots = '、'.join(str(i) for i in indices)
                    captions.append(f'- `{name}.avi`（`MovieLoop` {slots}）：{movies[name]["text"]}')
                    printed_movies.add(name)
                append(appendix, '\n'.join(captions))
    if reader:
        append(appendix, '### 回想')
        titles = catalog['ME_03']['full']
        if len(titles) != len(recollections):
            raise ValueError('recollection titles do not match the menu calls')
        for sid, title in zip(recollections, titles):
            if sid not in reader_extras:
                continue
            append(appendix, f'#### {title}')
            for mid in reader_extras.pop(sid):
                body_message(appendix, sid, mid)

        append(appendix, '### 故事拾遗')
        for sid, missing in reader_extras.items():
            if any(data[sid][mid].strip() for mid in missing):
                append(appendix, '***')
            for mid in missing:
                body_message(appendix, sid, mid)

        append(appendix, '### 画廊题词')
        for sid, entries in sorted(gallery_movies.items()):
            page, = {op[2][-1] for op in program.code[sid] if isinstance(op, list)
                     and op[:2] == ['Graphics', 'LoadToBuf'] and op[2][-1].startswith('CM_C')}
            append(appendix, f'#### {catalog[page]["full"][0]}')
            append(appendix, '\n'.join(f'- {movies[name]["text"]}' for name in entries))
            printed_movies.update(entries)
    if printed_movies != called_movies:
        raise ValueError('a gallery movie site was omitted from the appendix')
    if unlocated_movies := movie_assets - printed_movies:
        append(appendix, '### 其他题词' if reader else '## 未定位的 AVI 滚动标题')
        for name in sorted(unlocated_movies):
            append(appendix, f'- {movies[name]["text"]}' if reader else
                   f'- `{name}.avi`（未找到播放指令）：{movies[name]["text"]}')
    executed_menus = {key[:2] for key in menus}
    for (sid, ip), index in program.menu_ids.items():
        key = (sid, index)
        if key not in executed_menus:
            append(appendix, '### 其他选项' if reader else f'### 未定位选项：场景 {sid:03}／菜单 {index}')
            body_menu(appendix, key, list(program.menu(State(), program.code[sid][ip])))

    append(appendix, '### 画外文字' if reader else '## 图片文字（未定位条目及界面资源）')
    for name, record in catalog.items():
        remaining = [row[4] for i, row in enumerate(record['strips']) if (name, i) not in images]
        remaining.extend(line for i, line in enumerate(record.get('full', []), 1)
                         if (name, -i) not in images)
        if reader:
            if name == 'ME_03' or name.startswith('CM_C'):
                remaining = remaining[1:] if name.startswith('CM_C') else []
        else:
            remaining.extend(f'同 {ref}。' for ref in record.get('same_as', []))
        if remaining:
            source = '（原版未替换）' if name in original_catalog else ''
            heading = '***' if reader else f'### {name}{source}'
            append(appendix, heading + '\n\n' + '\n\n'.join(remaining))
    ini = program.ini
    if not re.search(rb'^#SEEN_START=001\s*$', ini, re.M):
        raise ValueError('unexpected start scene in localized GAMEEXE.INI')
    assets = sorted((GAME / 'OMAKE').glob('*.txt'))
    if not reader:
        append(appendix, '## 系统资料与主题歌')
        append(appendix, '### 汉化包 GAMEEXE.INI\n\n```ini\n' +
               transcription_block(ini.decode('gb18030')) + '\n```')
        assets.insert(0, GAME / '请读我.txt')
    for asset in assets:
        raw = asset.read_bytes()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gb18030')
        if reader:
            lyrics = ['\\\n'.join(stanza.splitlines()) for stanza in transcription_block(text).split('\n\n')]
            append(appendix, '### 主题歌\n\n' + '\n\n'.join(lyrics))
        else:
            append(appendix, f'### {asset.stem}\n\n```text\n{transcription_block(text)}\n```')

    expected = {(sid, mid) for sid, scene in data.items() for mid in scene}
    if printed_messages != expected:
        raise ValueError('message coverage differs from archive')
    expected_menus = {(sid, index) for (sid, _), index in program.menu_ids.items()}
    if not expected_menus <= {key[:2] for key in printed_choices}:
        raise ValueError('menu coverage differs from archive')

    def resolve(content, ch, single=False):
        def link(match):
            target, label = match.groups()
            file = anchors[target]
            href = f'{file}.md' if file != ch and not single else ''
            return f'[{label}]({href}#{reader_anchors.get(target, target)})'
        return re.sub(r'\[\[([^|\]]+)\|([^\]]+)\]\]', link, content)

    ordered = sorted(files, key=chapter_order)
    chapter_dir = out / 'chapters'
    chapter_dir.mkdir(parents=True, exist_ok=True)
    front = READER_FRONT if reader else FRONT
    full = [front] if reader else [front, '## 目录\n']
    index = [front, '## 目录\n']
    for ch in ordered:
        title = chapter_title(ch, reader)
        if not reader:
            full.append(f'- [{title}](#{ch})')
        index.append(f'- [{title}](chapters/{ch}.md)')
    for ch in ordered:
        title = chapter_title(ch, reader)
        body = '\n\n'.join(files[ch])
        full.append(f'\n<a id="{ch}"></a>\n\n## {title}\n\n' + resolve(body, ch, True))
        chapter_body = resolve(body, ch)
        if illustrations:
            chapter_body = chapter_body.replace('](images/', '](../images/')
        (chapter_dir / f'{ch}.md').write_text(f'# {title}\n\n[目录](../README.md)\n\n' +
                                             chapter_body + '\n', encoding='utf-8')
    (out / 'README.md').write_text('\n'.join(index) + '\n', encoding='utf-8')
    (out / 'full.md').write_text('\n'.join(full) + '\n', encoding='utf-8')
    stats = dict(chapters=len(ordered) - 1, placed_scenes=len(scenes | {20}), unplaced_scenes=sorted(unplaced),
                 max_events_per_initial_state=max_events, static_outside_020=sorted(outside),
                 appendix_scene_reasons=reasons,
                 reached_message_ids=len(messages), appendix_message_ids=len(expected - messages),
                 message_ids=len(printed_messages), choice_menus=len(expected_menus),
                 choice_labels=sum(len(program.menu_labels[id(program.code[sid][ip])])
                                   for sid, ip in program.menu_ids),
                 dispatcher_transfers_match_japanese=True,
                 image_resources=len(localized_catalog), original_image_resources=len(original_catalog),
                 image_fragments_placed=len(images),
                 image_display_sites=[dict(scene=s, instruction=ip, asset=name, crop=crop, opcode=op)
                                      for s, ip, name, crop, op in sorted(displays)],
                 video_resources=len(movie_assets), video_frames=sum(row['frames'] for row in movies.values()),
                 video_resources_with_chinese_text=sum(bool(re.search(r'[\u3400-\u9fff]', row['text']))
                                                       for row in movies.values()),
                 video_resources_without_text=sum(not row['text'] for row in movies.values()),
                 video_story_resources=0, video_appendix_resources=len(movies),
                 video_resources_without_sites=sorted(unlocated_movies),
                 video_call_sites=[dict(scene=sid, instruction=ip, asset=name)
                                   for sid, entries in sorted(gallery_movies.items())
                                   for ip, name in sorted((ip, name) for name, ips in entries.items() for ip in ips)],
                 video_call_sites_match_japanese=True,
                 enabled_choices_without_destination=[(*key, i) for key, (_, active) in sorted(menus.items())
                                                      for i in sorted(active) if not destinations[key, i]],
                 unexecuted_archive_menus=sorted(expected_menus - executed_menus),
                 terminals=[list(k) + [n] for k, n in sorted(terminals.items())])
    (out / 'verification.json').write_text(json.dumps(stats, ensure_ascii=False, indent=2) + '\n',
                                           encoding='utf-8')
    print(f"{stats['chapters']} chapters; {stats['placed_scenes']} placed scenes; "
          f"{len(unplaced)} unplaced scenes; {len(printed_messages)} message IDs; "
          f"{len(images)} placed image fragments")


def write_epub(pandoc, work, out, illustrated=False):
    title = '对你说再见 ～comment te dire adieu～' + ('（插图版）' if illustrated else '')
    subprocess.run([pandoc, '-f', 'markdown+raw_html-implicit_figures', '--toc', '--split-level=2',
                    '-M', 'lang=zh-Hans', '-M', f'title={title}', '--resource-path', str(work),
                    str(work / 'full.md'), '-o', str(out)], check=True)


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', type=Path, default=Path('build/script'))
    parser.add_argument('--out', type=Path, default=ROOT / 'novel')
    parser.add_argument('--reader', action='store_true', help='write reader Markdown instead of research Markdown')
    parser.add_argument('--epub', type=Path, help='also build a reader EPUB with Pandoc')
    parser.add_argument('--pandoc', default='pandoc')
    parser.add_argument('--max-events', type=int, default=0,
                        help='event budget per initial state; 0 disables the budget')
    args = parser.parse_args()
    if args.epub and not args.reader:
        parser.error('--epub requires --reader')
    if args.reader and args.out.resolve() == ROOT / 'novel':
        parser.error('--reader requires a separate --out directory')
    emit(args.script, args.out, args.max_events or None, reader=args.reader)
    if args.epub:
        write_epub(args.pandoc, args.out, args.epub)
