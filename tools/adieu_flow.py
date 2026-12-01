"""Walk the AVG32 story dispatcher and record the order of its branches."""
from collections import defaultdict
from dataclasses import dataclass, field
import operator
from pathlib import Path

from adieu_script import decode_text, fields, labels, raw_text, sexp


OPS = {'Eq': operator.eq, 'NotEq': operator.ne, 'Lt': operator.lt,
       'Gt': operator.gt, 'Geq': operator.ge, 'Leq': operator.le}
ARITH = {'AddVal': operator.add, 'SubVal': operator.sub,
         'MulVal': operator.mul, 'DivVal': lambda a, b: int(a / b)}
DAYS = dict(zip('一 二 三 四 五 六 七 八 九 十 十一'.split(), range(1, 12)))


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
    last_image: str = ''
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
                     self.buffers.copy(), self.last_image, self.previous_message)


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
    def __init__(self, folder, chinese=True):
        self.chinese = chinese
        self.decode = localized if chinese else str
        self.code = {}
        self.labels = {}
        self.menu_ids = {}
        self.menu_labels = {}
        self.read_words = set()
        for file in sorted(folder.glob('SEEN*.adieu')):
            sid = int(file.stem[4:])
            ops, offsets = [], {}
            for block in labels(sexp(file.read_text(encoding='utf-8'))):
                offsets[block['name']] = len(ops)
                ops.extend(block['opcodes'])
            self.code[sid], self.labels[sid] = ops, offsets
        if 20 not in self.code:
            raise ValueError(f'SEEN020 missing from {folder}')
        self.story = self.closure(stop_at_menu=True)
        bit_reads, entry_writes = defaultdict(set), defaultdict(set)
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
                if sid not in self.story:
                    continue
                if op[0] == 'Condition':
                    self.record_reads(op[1], sid, bit_reads)
                elif op[:2] == ['Choice', 'Choice']:
                    for row in self.menu_rows(op):
                        for node in row:
                            if node[0] == 'Condition':
                                self.record_reads(node[1:], sid, bit_reads)
                elif op[0] in ('SetVal', 'AddValSelf'):
                    self.read_words.add(int(op[2][0]))
                elif ip == 0 and op[0] == 'SetFlag':
                    entry_writes[int(op[1][0])].add(sid)
        self.location_menu = next(self.code[sid][ip] for sid, ip in self.menu_ids
                                  if sid == 20 and self.code[sid][ip][2][0] == '100')
        self.read_bits = {bit for bit, readers in bit_reads.items() if readers - entry_writes[bit]}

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

    def record_reads(self, expr, sid, bit_reads):
        for term in expr:
            if isinstance(term, list) and term[0].startswith(('Flag', 'Bit')):
                name, lhs, rhs = term
                if name.startswith('Bit'):
                    bit_reads[int(lhs[0])].add(sid)
                else:
                    self.read_words.add(int(lhs[0]))
                if name.startswith('Flag') and not name.endswith('Const'):
                    self.read_words.add(int(rhs[0]))

    @staticmethod
    def menu_rows(op):
        return fields(op[4][0])['texts']

    def menu(self, state, op):
        for index, (title, conditions) in enumerate(self.menu_labels[id(op)], 1):
            enabled = all(condition(state, expr) for expr in conditions)
            yield index, title, enabled

    def jump(self, state, label):
        state.ip = self.labels[state.sid][label]

    def snapshot(self, state):
        return (state.sid, state.ip, state.stack, state.completed, state.day, state.title, state.route,
                frozenset((k, v) for k, v in state.words.items() if k in self.read_words),
                frozenset((k, v) for k, v in state.bits.items() if k in self.read_bits))

    def image(self, state, op):
        kind, variant, *args = op
        if kind == 'Graphics':
            if variant in ('LoadToBuf', 'LoadToBuf2') and args[0][0] == 'Literal':
                state.last_image = args[0][-1]
                state.buffers[state.value(args[1])] = state.last_image
            elif variant in ('Load', 'Load3') and args[0][0] == 'Literal':
                return args[0][-1], None
            elif variant == 'LoadEffect':
                d = fields(args)
                name = d['file'][-1]
                if name == '?':
                    name = state.buffers.get(1, state.last_image)
                crop = tuple(state.value(d[key]) for key in ('sx1', 'sy1', 'sx2', 'sy2'))
                return name, crop
        elif kind == 'Buffer' and variant == 'CopyNewPos':
            d = fields(args)
            src, dst = state.value(d['srcpdt']), state.value(d['dstpdt'])
            name = state.buffers.get(src)
            if dst == 0 and name:
                crop = tuple(state.value(d[key]) for key in ('srcx1', 'srcy1', 'srcx2', 'srcy2'))
                return name, crop
            if dst != 0 and src != dst and dst in state.buffers:
                state.buffers.pop(dst)
        return None

    def advance(self, state, image_names):
        """Yield events up to a choice or a terminal instruction."""
        budget = 200_000
        while budget:
            budget -= 1
            sid, ip = state.sid, state.ip
            if ip == len(self.code[sid]):
                yield 'end', sid, 'eof'
                return
            op = self.code[sid][ip]
            state.ip += 1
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
                state.sid = state.value(args[-1])
                state.ip = 0
                if args[0] == 'Jump' and state.sid in (10, 11):
                    yield 'end', sid, 'return-to-menu'
                    return
                yield 'scene', state.sid, state.title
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
                state.assign(('39', 'Const'), 1)
            elif op == ['System', '.', 'GameEnd']:
                yield 'end', sid, 'game-end'
                return
            elif name == 'SetFlag':
                state.assign(args[0], state.value(args[1]), True)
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
            elif image_names and name in ('Graphics', 'Buffer'):
                display = self.image(state, op)
                if display and display[0] in image_names:
                    yield 'image', sid, (ip, *display)
        raise ValueError(f'no choice or terminal after 200,000 instructions: {state}')


def walk(program, completed=0, image_names=()):
    """Depth-first, menu order; merge identical states at each menu."""
    todo = [(State(completed=completed), None)]
    seen = set()
    while todo:
        state, entered = todo.pop()
        if entered:
            yield state, ('option', entered[0], entered[1])
        for event in program.advance(state, image_names):
            yield state, event
            if event[0] != 'choice':
                continue
            key = program.snapshot(state)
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
                        new.assign(('39', 'Const'), dest[index])
                    else:
                        new.assign(dest, index)
                    if new.sid == 20 and new.day == 9 and len(entries) == 5:
                        new.route = index
                    todo.append((new, (menu, index)))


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
