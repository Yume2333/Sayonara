"""Validate the generated reader editions with python3 -m unittest discover -s tools."""
from collections import Counter
import json
import posixpath
import re
import unittest
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from adieu_novel import ROOT


TECHNICAL = re.compile(
    r'\b(?:SEEN\d+|MESS\d+|[A-Z]{2,}_[A-Z0-9_]+|[A-Z]{2,}\d+\.avi|'
    r'MovieLoop|GAMEEXE\.INI)\b|场景\s*[·：]?\s*\d+|消息\s*\d+|'
    r'事件\s*CG|指令索引|分支\s+\d+|<!--|id="(?:m-\d+|(?:day|route)-\d+-s\d+)')


class ReaderEpubTest(unittest.TestCase):
    def check_edition(self, suffix, illustration_count):
        path = ROOT / 'novel' / f'sayonara-cn{suffix}.epub'
        with ZipFile(path) as book:
            self.assertIsNone(book.testzip())
            self.assertEqual(book.infolist()[0].filename, 'mimetype')
            self.assertEqual(book.read('mimetype'), b'application/epub+zip')
            documents = {}
            for name in book.namelist():
                if name.endswith(('.xml', '.opf', '.ncx', '.xhtml')):
                    raw = book.read(name)
                    xml = ET.fromstring(raw)
                    if name.endswith('.xhtml'):
                        self.assertNotRegex(raw.decode('utf-8'), TECHNICAL, name)
                        documents[name] = xml
            opf = ET.fromstring(book.read('EPUB/content.opf'))
            manifest = {posixpath.join('EPUB', item.attrib['href']): item.attrib['media-type']
                        for item in opf.findall('.//{*}manifest/{*}item')}
            self.assertLessEqual(manifest.keys(), set(book.namelist()))
            ids = {name: {el.attrib['id'] for el in doc.iter() if 'id' in el.attrib}
                   for name, doc in documents.items()}
            images, links = Counter(), 0
            book_text = []
            for name, doc in documents.items():
                self.assertFalse(doc.findall('.//{*}figcaption'), name)
                book_text.append(''.join(doc.itertext()))
                for el in doc.findall('.//{*}a[@href]'):
                    href = urlsplit(el.attrib['href'])
                    if href.scheme or href.netloc:
                        continue
                    target = (posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(href.path)))
                              if href.path else name)
                    self.assertIn(target, manifest, (name, href))
                    if href.fragment:
                        self.assertIn(unquote(href.fragment), ids[target], (name, href))
                    links += 1
                for el in doc.findall('.//{*}img'):
                    self.assertEqual(el.attrib['alt'], '插图')
                    images[posixpath.normpath(posixpath.join(posixpath.dirname(name), el.attrib['src']))] += 1
            self.assertEqual(images, {name: 1 for name, kind in manifest.items() if kind.startswith('image/')})
            self.assertEqual(len(images), illustration_count)
            combined = '\n'.join(book_text)
            for title in ('回想', '天堂之门', '画廊题词', '巢鸭睦月', '主题歌', '回看这一段', '请选择'):
                self.assertIn(title, combined)
            first_day, = (doc for doc in documents.values()
                          if any(h.text == '第 1 天' for h in doc.iterfind('.//{*}h2')))
            for options in first_day.findall('.//{*}ul'):
                if not any('『中庭』' in ''.join(option.itertext()) for option in options):
                    continue
                for place in ('中庭', '图书馆', '弓道场'):
                    option, = (item for item in options if f'『{place}』' in ''.join(item.itertext()))
                    self.assertEqual(''.join(option.itertext()).strip(), f'『{place}』（暂不可选）')
                    self.assertIsNone(option.find('.//{*}a'))
                for place in ('保健室', '教室', '屋顶', '回去'):
                    self.assertTrue(any(link.text == f'『{place}』'
                                        for link in options.findall('.//{*}a[@href]')))
                break
            else:
                self.fail('missing first-day location menu')
            videos = json.loads((ROOT / 'data' / 'cn_video_text.json').read_text(encoding='utf-8'))
            for video in videos.values():
                self.assertIn(video['text'], combined)
            print(f'{path.name}: {len(documents)} XHTML documents, {links} internal links, '
                  f'{len(images)} images, {len(videos)} gallery titles; no technical labels')

    def test_text_edition(self):
        self.check_edition('', 0)

    def test_illustrated_edition(self):
        self.check_edition('-illustrated', 351)
