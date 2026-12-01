"""Walk the AVG32 story dispatcher and record the order of its branches."""
from collections import defaultdict, deque
from dataclasses import dataclass, field
import operator
from pathlib import Path
import re

from adieu_script import GAME, ChineseArchive, decode_text, fields, labels, raw_text, sexp


OPS = {'Eq': operator.eq, 'NotEq': operator.ne, 'Lt': operator.lt,
       'Gt': operator.gt, 'Geq': operator.ge, 'Leq': operator.le}
ARITH = {'AddVal': operator.add, 'SubVal': operator.sub,
         'MulVal': operator.mul, 'DivVal': lambda a, b: int(a / b)}
DAYS = dict(zip('一 二 三 四 五 六 七 八 九 十 十一'.split(), range(1, 12)))
SCREEN = (0, 0, 639, 479)


def overlap(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    return (x0, y0, x1, y1) if x0 <= x1 and y0 <= y1 else None


def translate(rect, dx, dy):
    x0, y0, x1, y1 = rect
    return x0 + dx, y0 + dy, x1 + dx, y1 + dy


def outside(rect, cut):
    shared = overlap(rect, cut)
    if shared is None:
        yield rect
        return
    x0, y0, x1, y1 = rect
    a, b, c, d = shared
    for left, top, right, bottom in ((x0, y0, x1, b - 1), (x0, d + 1, x1, y1),
                                     (x0, b, a - 1, d), (c + 1, b, x1, d)):
        if left <= right and top <= bottom:
            yield left, top, right, bottom


def clipped(regions, crop):
    for name, rect, dx, dy in regions:
        shared = overlap(rect, crop)
        if shared is not None:
            yield name, shared, dx, dy


@dataclass
class State:
    sid: int = 20
    ip: int = 0
    stack: tuple = ()
    words: dict = field(default_factory=dict)
    bits: dict = field(default_factory=dict)
    completed: int = 0
    day: int = 1
    title: str = ''
    route: int = 0
    title_ip: int = 0
    buffers: dict = field(default_factory=dict)
    previous_message: tuple = ()

    def value(self, operand):
        n, kind = operand
        return int(n) if kind == 'Const' else self.words.get(int(n), 0)

    def assign(self, dest, value, bits=False):
        index = self.value(dest)
        memory = self.bits if bits else self.words
        value = ((value + (1 << 31)) % (1 << 32)) - (1 << 31)
        if value:
            memory[index] = value
        else:
            memory.pop(index, None)

    def fork(self):
        return State(self.sid, self.ip, self.stack, self.words.copy(), self.bits.copy(),
                     self.completed, self.day, self.title, self.route, self.title_ip,
                     self.buffers.copy(), self.previous_message)

    def image_snapshot(self):
        return tuple(sorted(self.buffers.items()))


def condition(state, expr):
    def group(items):
        result = True
        combine = operator.and_
        for term in items:
            if term == 'DecDepth':
                return result
            if term in ('And', 'Or'):
                combine = operator.and_ if term == 'And' else operator.or_
                continue
            if term == 'IncDepth':
                term_result = group(items)
            else:
                name, lhs, rhs = term
                lval, rval = state.value(lhs), state.value(rhs)
                if name.startswith('Bit'):
                    term_result = OPS[name[3:]](state.bits.get(lval, 0), rval)
                elif name.startswith('Flag'):
                    op = name[4:].removesuffix('Const')
                    term_result = OPS[op](state.words.get(lval, 0),
                                          rval if name.endswith('Const') else state.words.get(rval, 0))
                else:
                    term_result = OPS[name](lval, rval)
            result = combine(result, term_result)
        return result

    return group(iter(expr))


def localized(text):
    return decode_text(raw_text(text))


class Program:
    image_commands = {'Graphics', 'Buffer'}

    def __init__(self, folder, chinese=True):
        self.chinese = chinese
        self.decode = localized if chinese else str
        if chinese:
            archive = ChineseArchive((GAME / 'adieu_cn.DAT').read_bytes())
            self.ini = archive.read(next(path for path in archive.entries if path.name == 'GAMEEXE.INI'))
        else:
            self.ini = (GAME / 'GAMEEXE.INI').read_bytes()
        self.effects = {int(n): tuple(map(int, coords.split(b',')))
                        for n, coords in re.findall(rb'^#SEL\.(\d+)=(\d+,\d+,\d+,\d+),', self.ini, re.M)}
        self.code = {}
        self.labels = {}
        self.menu_ids = {}
        self.menu_labels = {}
        for file in sorted(folder.glob('SEEN*.adieu')):
            sid = int(file.stem[4:])
            ops, offsets = [], {}
            for block in labels(sexp(file.read_text(encoding='utf-8'))):
                offsets[block['name']] = len(ops)
                ops.extend(block['opcodes'])
            self.code[sid], self.labels[sid] = ops, offsets
        if 20 not in self.code:
            raise ValueError(f'SEEN020 missing from {folder}')
        self.story = self.closure(stop_at_menu=True) | {1, 900}
        for sid, ops in self.code.items():
            for ip, op in enumerate(ops):
                if not isinstance(op, list):
                    continue
                if op[:2] == ['Choice', 'Choice']:
                    self.menu_ids[sid, ip] = 1 + sum(s == sid for s, _ in self.menu_ids)
                    self.menu_labels[id(op)] = [
                        (''.join(self.decode(node[2]) for node in row
                                 if node[0] in ('TextZenkaku', 'TextHankaku')),
                         [node[1:] for node in row if node[0] == 'Condition'])
                        for row in self.menu_rows(op)
                    ]
        self.location_menu = next(self.code[sid][ip] for sid, ip in self.menu_ids
                                  if sid == 20 and self.code[sid][ip][2][0] == '100')
        self.live = self.live_variables()
        self.next_story = {}
        self.next_display = {}
        for sid in self.story:
            ops = self.code[sid]
            for projection, graphic in ((self.next_story, False), (self.next_display, True)):
                next_ip = len(ops)
                positions = [next_ip] * (next_ip + 1)
                for ip in range(len(ops) - 1, -1, -1):
                    if self.story_op(ops[ip], graphic):
                        next_ip = ip
                    positions[ip] = next_ip
                projection[sid] = positions

    def closure(self, stop_at_menu=False):
        pending, seen = [20], set()
        while pending:
            sid = pending.pop()
            if sid in seen:
                continue
            seen.add(sid)
            pending.extend(int(op[-1][0]) for op in self.code[sid]
                           if isinstance(op, list) and op[0] == 'JumpToScene'
                           and not (stop_at_menu and op[1] == 'Jump' and int(op[-1][0]) in (10, 11)))
        return seen

    @staticmethod
    def condition_reads(expr):
        reads = set()
        for term in expr:
            if isinstance(term, list):
                name, (lhs, lk), (rhs, rk) = term
                lhs, rhs = int(lhs), int(rhs)
                if name.startswith('Bit'):
                    reads.add(~lhs)
                elif name.startswith('Flag') or lk == 'Var':
                    reads.add(lhs)
                if name.startswith('Flag') and not name.endswith('Const'):
                    reads.add(rhs)
                if rk == 'Var':
                    reads.add(rhs)
        return reads

    @classmethod
    def story_op(cls, op, graphic):
        return isinstance(op, list) and (
            op[0] in {'Condition', 'Jump', 'Call', 'JumpToScene', 'Return', 'SetFlag',
                      'SetVal', 'SetValLiteral', 'AddValSelf', 'SetMulti', 'TextZenkaku',
                      'SetValRandom', 'SetFlagRandom', *ARITH}
            or op[:2] in (['Choice', 'Choice'], ['System', 'SetTitle'], ['SystemVar', 'GetGameSpeckInit'],
                           ['SystemVar', 'SetGameSpeckInit'], ['AreaBuffer', 'GetClickedArea2'])
            or op == ['System', '.', 'GameEnd']
            or graphic and op[0] in cls.image_commands)

    def live_variables(self):
        # Return edges include every call site, not just the active call stack.
        callers, locals_, predecessors = defaultdict(set), defaultdict(set), defaultdict(set)
        for sid in self.story:
            for ip, op in enumerate(self.code[sid]):
                if not isinstance(op, list):
                    continue
                if op[:2] == ['JumpToScene', 'Call']:
                    target, mode = op[-1]
                    if mode != 'Const':
                        raise ValueError(f'unresolved scene call operand: {sid}/{ip}: {op}')
                    callers[int(target)].add((sid, ip + 1))
                elif op[0] == 'Call':
                    locals_[sid].add((sid, ip + 1))

        live, kills, dependencies = {}, {}, {}
        for sid in self.story:
            for ip, op in enumerate(self.code[sid]):
                node = sid, ip
                edges = {(sid, ip + 1)}
                reads, writes = set(), set()
                if isinstance(op, list):
                    name, *args = op
                    if name == 'Condition':
                        reads.update(self.condition_reads(args[0]))
                        edges.add((sid, self.labels[sid][args[1][-1]]))
                    elif name in ('Jump', 'Call'):
                        if name == 'Jump':
                            edges.clear()
                        edges.add((sid, self.labels[sid][args[-1]]))
                    elif name == 'JumpToScene':
                        target, mode = args[-1]
                        if mode != 'Const':
                            raise ValueError(f'unresolved scene transfer operand: {sid}/{ip}: {op}')
                        if args[0] == 'Jump':
                            edges.clear()
                        if int(target) in self.story:
                            edges.add((int(target), 0))
                    elif name == 'Return' and args[-1] != 'ClearStack':
                        edges = locals_[sid] if args[-1] == 'SameScene' else callers[sid]
                    elif name in ('SetVal', 'SetValLiteral', 'SetFlag', 'AddValSelf', *ARITH):
                        (dest, dk), (src, sk) = args
                        dest, src = int(dest), int(src)
                        if dk == 'Const':
                            writes.add(~dest if name == 'SetFlag' else dest)
                        else:
                            reads.add(dest)
                        if name in ARITH or name == 'AddValSelf':
                            reads.add(dest)
                        if name in ('SetVal', 'AddValSelf') or sk == 'Var':
                            reads.add(src)
                        if dk == 'Const':
                            dependencies[node], reads = reads, set()
                    elif name == 'SetMulti' and all(a[1] == 'Const' for a in args[1:]):
                        writes.update(~k if args[0] == 'Bit' else k
                                      for k in range(int(args[1][0]), int(args[2][0]) + 1))
                    elif op[:2] == ['Choice', 'Choice']:
                        writes.add(int(args[1][0]))
                        for _, conditions in self.menu_labels[id(op)]:
                            for expr in conditions:
                                reads.update(self.condition_reads(expr))
                    elif op[:2] == ['SystemVar', 'GetGameSpeckInit']:
                        writes.add(int(args[-1][0]))
                    elif op[:2] == ['AreaBuffer', 'GetClickedArea2']:
                        writes.update((37, 38, 39) if sid == 21 else (35, 37, 39))
                        if sid == 21:
                            reads.update((68, 60, 61, 62, 63, 64, 66))
                    elif name in ('Graphics', 'Buffer'):
                        reads.update(int(a[0]) for arg in args for a in
                                     ([arg] if isinstance(arg, list) and arg[-1:] == ['Var']
                                      else arg[1:] if isinstance(arg, list) else [])
                                     if isinstance(a, list) and a[-1:] == ['Var'])
                live[node], kills[node] = reads, writes
                for target in edges:
                    predecessors[target].add(node)
        queue = deque(node for node, reads in live.items() if reads)
        while queue:
            node = queue.popleft()
            for parent in predecessors[node]:
                extra = live[node] - kills[parent] - live[parent]
                if kills[parent] & live[node] and parent in dependencies:
                    extra |= dependencies[parent] - live[parent]
                if extra:
                    live[parent].update(extra)
                    queue.append(parent)
        return live

    @staticmethod
    def menu_rows(op):
        return fields(op[4][0])['texts']

    def menu(self, state, op):
        for index, (title, conditions) in enumerate(self.menu_labels[id(op)], 1):
            enabled = all(condition(state, expr) for expr in conditions)
            yield index, title, enabled

    def jump(self, state, label):
        state.ip = self.labels[state.sid][label]

    def snapshot(self, state, before=False):
        live = self.live[state.sid, state.ip if before else state.ip - 1]
        words = state.words
        # The dispatcher only compares the first two visit counters to each
        # other, and only tests the other three for equality with three.
        counts = (
            (words.get(10, 0) - words.get(11, 0), *(min(words.get(k, 0), 4) for k in (12, 13, 14)))
            if state.day <= 6 and live & {10, 11, 12, 13, 14} else ()
        )
        return (state.sid, state.ip, state.stack, state.completed, state.day, state.title_ip, state.route,
                counts, tuple(words.get(k, 0) for k in live if k >= 0 and k not in (10, 11, 12, 13, 14)),
                frozenset((k, v) for k, v in state.bits.items() if ~k in live))

    def image(self, state, op, image_names):
        def loaded(name):
            if name.startswith(('?', '*')):
                return state.buffers.get(1, ())
            return ((name, SCREEN, 0, 0),) if name in image_names else ()

        def store(buffer, regions):
            if regions:
                state.buffers[buffer] = regions
            else:
                state.buffers.pop(buffer, None)

        def display(regions, crop=SCREEN):
            for name, rect, dx, dy in clipped(regions, crop):
                yield name, translate(rect, -dx, -dy)

        kind, variant, *args = op
        if kind == 'Graphics':
            if variant in ('LoadToBuf', 'LoadToBuf2', 'LoadToBuf3') and args[0][0] == 'Literal':
                name, dst = args[0][-1], state.value(args[1])
                regions = loaded(name)
                store(dst, regions)
                if dst == 0:
                    yield from display(regions)
            elif variant in ('Load', 'Load2', 'Load3') and args[0][0] == 'Literal':
                regions = loaded(args[0][-1])
                store(1, regions)
                yield from display(regions, self.effects[state.value(args[1])])
            elif variant in ('LoadEffect', 'LoadEffect2', 'LoadEffect3'):
                d = fields(args)
                regions = loaded(d['file'][-1])
                store(1, regions)
                crop = tuple(state.value(d[key]) for key in ('sx1', 'sy1', 'sx2', 'sy2'))
                yield from display(regions, crop)
            elif variant == 'LoadComposite':
                store(1, ())
        elif kind == 'Buffer' and variant in ('CopyNewPos', 'CopyNewPosMask', 'CopySamePos'):
            d = fields(args)
            src = state.value(d['srcpdt'])
            if src & (1 << 31):
                src = 0
            x0, y0, x1, y1 = (state.value(d[key]) for key in ('srcx1', 'srcy1', 'srcx2', 'srcy2'))
            if variant == 'CopySamePos':
                dst, dx, dy, refresh = 0, 0, 0, True
            else:
                dst = state.value(d['dstpdt'])
                refresh = dst == 0
                if dst & (1 << 31):
                    dst = 0
                dx, dy = state.value(d['dstx1']) - min(x0, x1), state.value(d['dsty1']) - min(y0, y1)
            crop = overlap((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), SCREEN)
            if crop is not None:
                crop = overlap(crop, translate(SCREEN, -dx, -dy))
            if crop is None:
                return
            source = tuple(clipped(state.buffers.get(src, ()), crop))
            if variant == 'CopySamePos' and src == 0:
                yield from display(source)
                return
            target = translate(crop, dx, dy)
            if variant == 'CopyNewPos' and 0 < state.value(args[-1][-1]) < 255:
                kept = list(state.buffers.get(dst, ()))
            else:
                kept = [(name, piece, ox, oy) for name, rect, ox, oy in state.buffers.get(dst, ())
                        for piece in outside(rect, target)]
            kept.extend((name, translate(rect, dx, dy), ox + dx, oy + dy)
                        for name, rect, ox, oy in source)
            store(dst, tuple(dict.fromkeys(kept)))
            if refresh:
                yield from display(source)

    def advance(self, state, image_names, checkpoints=None):
        """Yield events up to a choice or a terminal instruction."""
        budget = 200_000
        projection = self.next_display if image_names else self.next_story
        while budget:
            budget -= 1
            sid = state.sid
            ip = projection[sid][state.ip]
            if ip == len(self.code[sid]):
                yield 'end', sid, 'eof'
                return
            op = self.code[sid][ip]
            state.ip = ip + 1
            if not isinstance(op, list):
                continue
            name, *args = op
            if name == 'Condition':
                if not condition(state, args[0]):
                    self.jump(state, args[1][-1])
            elif name in ('Jump', 'Call'):
                if name == 'Call':
                    state.stack += (('local', sid, state.ip),)
                self.jump(state, args[-1])
            elif name == 'JumpToScene':
                if args[0] == 'Call':
                    state.stack += (('scene', sid, state.ip),)
                elif args[0] != 'Jump':
                    raise ValueError(op)
                target_sid = state.value(args[-1])
                if args[0] == 'Jump' and target_sid in (10, 11):
                    yield 'end', sid, 'return-to-menu'
                    return
                state.sid, state.ip = target_sid, 0
                yield 'scene', state.sid, state.title
                if checkpoints is not None and sid == 20 and state.sid != 21:
                    key = (self.snapshot(state, before=True),
                           state.image_snapshot(),
                           state.previous_message if image_names else ())
                    if key in checkpoints:
                        return
                    checkpoints.add(key)
            elif name == 'Return':
                kind = args[-1]
                if kind == 'ClearStack':
                    state.stack = ()
                    continue
                frame = 'local' if kind == 'SameScene' else 'scene'
                if not state.stack or state.stack[-1][0] != frame:
                    yield 'end', sid, ('return', kind, state.stack)
                    return
                _, state.sid, state.ip = state.stack[-1]
                state.stack = state.stack[:-1]
            elif op[:2] == ['System', 'SetTitle']:
                decode_title = (lambda s: raw_text(s).decode('gbk')) if self.chinese else str
                state.title = ''.join(decode_title(x[2]) for x in args[1:]
                                      if x[0] in ('TextZenkaku', 'TextHankaku'))
                prefix = state.title.partition('日目')[0]
                if self.chinese and state.title.startswith('第') and '天' in state.title:
                    state.day = DAYS[state.title[1:].partition('天')[0]]
                elif prefix.isdecimal():
                    state.day = int(prefix)
                if sid == 20:
                    state.title_ip = ip
                yield 'title', sid, state.title
            elif op[:2] == ['Choice', 'Choice']:
                yield 'choice', (sid, self.menu_ids[sid, ip]), (args[1], tuple(self.menu(state, op)))
                return
            elif op[:2] == ['AreaBuffer', 'GetClickedArea2'] and sid == 21:
                slots = {i: state.words.get(slot, 0)
                         for i, slot in enumerate((68, 60, 61, 62, 63, 64, 66), 1)}
                entries = [(i, name, bool(slots[i])) for i, name, _ in self.menu(state, self.location_menu)]
                yield 'choice', (21, 1), (slots, tuple(entries))
                return
            elif op[:2] == ['AreaBuffer', 'GetClickedArea2'] and sid == 19:
                state.assign(args[1], 1)
                state.assign(args[2], 0)
            elif op == ['System', '.', 'GameEnd']:
                yield 'end', sid, 'game-end'
                return
            elif name == 'SetFlag':
                state.assign(args[0], state.value(args[1]), True)
            elif name in ('SetValRandom', 'SetFlagRandom'):
                raise ValueError(f'unsupported random instruction at {sid}/{ip}: {op}')
            elif name in ('SetVal', 'SetValLiteral', 'AddValSelf', *ARITH):
                dest, src = map(state.value, args)
                before = state.words.get(dest, 0)
                if name == 'SetValLiteral':
                    ans = src
                elif name == 'AddValSelf':
                    ans = before + state.words.get(src, 0)
                elif name in ARITH:
                    ans = ARITH[name](before, src)
                else:
                    ans = state.words.get(src, 0)
                state.assign(args[0], ans)
            elif name == 'SetMulti':
                kind, a, b, operand = args
                for index in range(state.value(a), state.value(b) + 1):
                    state.assign((str(index), 'Const'), state.value(operand), kind == 'Bit')
            elif op[:2] == ['SystemVar', 'GetGameSpeckInit']:
                state.assign(args[-1], state.completed)
            elif op[:2] == ['SystemVar', 'SetGameSpeckInit']:
                state.completed = state.value(args[-1])
            elif name == 'TextZenkaku' and args[1][0] == 'Literal':
                state.previous_message = (sid, int(args[0][0]))
                yield 'message', sid, state.previous_message[1]
            elif image_names and name in self.image_commands:
                for display in self.image(state, op, image_names):
                    yield 'image', sid, (ip, *display)
        raise ValueError(f'no choice or terminal after 200,000 instructions: {state}')


def walk(program, completed=0, image_names=(), start=20):
    """Depth-first, menu order; merge identical states at each menu."""
    todo = [(State(sid=start, completed=completed), None)]
    seen, checkpoints = set(), set()
    yield todo[0][0], ('scene', start, '')
    while todo:
        state, entered = todo.pop()
        if entered:
            yield state, ('option', entered[0], entered[1])
            state.route = entered[2]
        for event in program.advance(state, image_names, checkpoints):
            yield state, event
            if event[0] != 'choice':
                continue
            key = (program.snapshot(state),
                   state.image_snapshot())
            if key in seen:
                break
            seen.add(key)
            menu, (dest, entries) = event[1:]
            for index, title, enabled in reversed(entries):
                if enabled:
                    new = state.fork()
                    if isinstance(dest, dict):
                        new.assign(('37', 'Const'), 0)
                        new.assign(('38', 'Const'), dest[index])
                    else:
                        new.assign(dest, index)
                    route = index if new.sid == 20 and new.day == 9 and len(entries) == 5 else new.route
                    todo.append((new, (menu, index, route)))


if __name__ == '__main__':
    import argparse
    from collections import Counter

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', type=Path, default=Path('build/script/cn'))
    parser.add_argument('--japanese', action='store_true')
    parser.add_argument('--completed', type=int, default=0)
    args = parser.parse_args()
    program = Program(args.script, not args.japanese)
    counts = Counter()
    scenes, messages, choices, endings = set(), set(), set(), Counter()
    for state, (kind, key, value) in walk(program, args.completed):
        counts[kind] += 1
        if kind == 'scene':
            scenes.add(key)
        elif kind == 'message':
            messages.add((key, value))
        elif kind == 'option':
            choices.add((key, value))
        elif kind == 'end':
            endings[(state.day, state.route, key, repr(value))] += 1
    print(f'{len(scenes)} called scenes, {len(messages)} messages, {len(choices)} menu options')
    print('events:', sorted(counts.items()))
    print('terminals:', sorted(endings.items()))
