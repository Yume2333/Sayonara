"""Build the illustrated Chinese EPUB from the story's display instructions."""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
import json
from pathlib import Path
import subprocess

from adieu_flow import Program, SCREEN, overlap
from adieu_novel import ROOT, emit
from adieu_tools import GAME, ChineseArchive, decode_pdt


BACKGROUND = {
    'HOS01', 'HOS31', 'SE_FOR01', 'SE_FOR02', 'SE_RAIN', 'SE_RM01', 'SE_RM02',
    'SE_ROM', 'SE_SKY', 'SE_TOP01', 'SE_TOP02', 'SE_WAC',
}


def category(name):
    if name.startswith(('BG_', 'BGJ_')) or name in BACKGROUND:
        return 'background'
    if name.startswith(('SA_', 'FG_', 'SE_')):
        return 'cg'
    if name.startswith(('HOS', 'SN_')) or name in {'BLACK', 'WHITE'}:
        return 'effect or animation frame'
    if name.startswith('TC_'):
        return 'character sprite'
    return 'UI, text or credits'


@dataclass(frozen=True)
class Frame:
    asset: str
    base: str
    layers: tuple = ()


class IllustratedProgram(Program):
    image_commands = Program.image_commands | {'MultiPdt'}

    def image(self, state, op, image_names):
        if op[:2] == ['MultiPdt', 'Slideshow']:
            for text, _ in op[-1]:
                if text[1:3] != ['Literal', '.']:
                    raise ValueError(f'non-literal slideshow entry: {text}')
                name = text[-1]
                if name in image_names:
                    state.buffers[1] = ((name, SCREEN, 0, 0),)
                    yield name, SCREEN
                else:
                    state.buffers.pop(1, None)
            return
        if op[:2] != ['Graphics', 'LoadComposite']:
            yield from super().image(state, op, image_names)
            return
        base = op[2][-1]
        regions = ((base, SCREEN, 0, 0),) if base in image_names else ()
        if regions:
            state.buffers[1] = regions
        else:
            state.buffers.pop(1, None)
        crop = self.effects[state.value(op[3][-1])]
        children = op[4][1:]
        cg_layers = [child[0][-1] for child in children if category(child[0][-1]) == 'cg']
        if not cg_layers and category(base) == 'background' and base in image_names:
            yield base, crop
            return
        for asset in dict.fromkeys(([base] if category(base) == 'cg' else []) + cg_layers):
            if asset not in image_names:
                continue
            layers = []
            for filename, method in children:
                if method[1:] == ['.', 'Corner']:
                    bounds, dst = SCREEN, (0, 0)
                elif method[1] in ('Move1', 'Move2'):
                    sx, sy, ex, ey, dx, dy = map(state.value, method[2:8])
                    bounds, dst = (sx, sy, ex, ey), (dx, dy)
                else:
                    layers = None
                    break
                layers.append((filename[-1], bounds, dst))
            yield Frame(asset, base, tuple(layers)) if layers is not None else asset, crop


def box(rect):
    x, y, right, bottom = rect
    return x, y, right + 1, bottom + 1


@dataclass(frozen=True)
class Site:
    section: tuple
    instruction: int
    frame: Frame
    crop: tuple
    title: str


class Illustrations:
    program = IllustratedProgram

    def __init__(self, out):
        self.out = out
        self.sources = {path.stem.upper(): path for path in sorted((GAME / 'PDT').iterdir())
                        if path.suffix.lower() == '.pdt'}
        self.archive = ChineseArchive((GAME / 'adieu_cn.DAT').read_bytes())
        self.localized = {path.stem.upper(): path for path in self.archive.entries
                          if path.suffix.lower() == '.pdt'}
        self.names = self.sources.keys() | self.localized.keys()
        self.assets = {name: category(name) for name in self.names
                       if category(name) in ('background', 'cg')}
        self.sites = {}

    @lru_cache(maxsize=32)
    def image(self, name):
        path = self.localized.get(name)
        data = self.archive.read(path) if path is not None else self.sources[name].read_bytes()
        return decode_pdt(data).convert('RGBA')

    def record(self, section, ip, name, crop, title):
        frame = name if isinstance(name, Frame) else Frame(name, name)
        if frame.asset not in self.assets:
            return
        if not (crop := overlap(crop, SCREEN)):
            return
        self.sites.setdefault((section, ip, frame.asset), Site(section, ip, frame, crop, title))

    def render(self, site):
        frame = site.frame
        composited = bool(frame.layers) and all(name in self.names for name in
                                               (frame.base, *(layer[0] for layer in frame.layers)))
        if composited:
            image = self.image(frame.base).copy()
            for name, rect, dst in frame.layers:
                image.alpha_composite(self.image(name).crop(box(rect)), dst)
        else:
            image = self.image(frame.asset)
        image.crop(box(site.crop)).convert('RGB').save(
            self.out / 'images' / f'{frame.asset}.jpg', quality=85, optimize=True)
        return composited

    def select(self, chapter_order):
        (self.out / 'images').mkdir(parents=True, exist_ok=True)
        sections, emitted = defaultdict(list), {}
        for site in sorted(self.sites.values(),
                           key=lambda s: (chapter_order(s.section[0]), *s.section[1:], s.instruction)):
            asset = site.frame.asset
            if asset not in emitted:
                composed = self.render(site)
                emitted[asset] = dict(asdict(site), category=self.assets[asset], composited=composed,
                                      source='cn' if asset in self.localized else 'jp')
                sections[site.section].append(
                    (site.instruction, site.title, f'![{asset}](images/{asset}.jpg)'))
        skipped = {name: ('no display in the walked story' if name in self.assets else category(name))
                   for name in sorted(self.names - emitted.keys())}
        (self.out / 'illustrations.json').write_text(json.dumps(
            dict(placed=emitted, skipped=skipped), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        counts = Counter(row['category'] for row in emitted.values())
        print(f"{counts['background']} backgrounds; {counts['cg']} event CGs; "
              f"{sum(row['composited'] for row in emitted.values())} composites; {len(skipped)} skipped",
              flush=True)
        return sections


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', type=Path, default=Path('build/script'))
    parser.add_argument('--work', type=Path, default=Path('build/illustrated'))
    parser.add_argument('--out', type=Path, default=ROOT / 'novel' / 'sayonara-cn-illustrated.epub')
    parser.add_argument('--pandoc', default='pandoc')
    args = parser.parse_args()
    work = args.work.resolve()
    emit(args.script, work, None, Illustrations(work))
    subprocess.run([args.pandoc, '-f', 'markdown+raw_html', '--toc', '--split-level=2',
                    '-M', 'lang=zh-Hans', '-M', 'title=对你说再见 ～comment te dire adieu～（插图版）',
                    '--resource-path', str(work), str(work / 'full.md'), '-o', str(args.out)],
                   check=True)


if __name__ == '__main__':
    main()
