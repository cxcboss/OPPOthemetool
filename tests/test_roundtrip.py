"""Asset-level regression checks using ordinary, synthetic creator projects."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

CODE = Path(os.environ.get('OPPO_PROCESSOR_FILE',
            Path(__file__).resolve().parents[1] / 'OPPOThemeTool/Python/processor.py'))
import importlib.util
spec = importlib.util.spec_from_file_location('tested_processor', CODE)
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)

INFO = b'<Theme><EditorVersion>13001000</EditorVersion><Summary>Spring &amp; Summer</Summary><VersionName>v2</VersionName></Theme>'


def zipped(entries):
    result = BytesIO()
    with zipfile.ZipFile(result, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return result.getvalue()


def contents(data):
    with zipfile.ZipFile(BytesIO(data)) as zf:
        return {x.filename: zf.read(x) for x in zf.infolist()}


def setfile(folder, name, data):
    dest = folder / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def tree(folder):
    return {str(x.relative_to(folder)): x.read_bytes() if x.is_file() else None
            for x in folder.rglob('*')}


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / '主题素材'
        self.project.mkdir()
        setfile(self.project, 'themeInfo.xml', INFO)

    def unpack(self, path, parent=None):
        result = p.unpack_theme(path, parent or self.root)
        self.assertTrue(result['success'], result)
        return Path(result['output_folder'])

    def pack(self, src):
        result = p.pack_theme(src)
        self.assertTrue(result['success'], result)
        return Path(result['output_file'])

    def test_creator_project_roundtrip_assets_and_edit(self):
        for name in ['图标/相机.png', 'credits.txt', 'picture/主页.png',
                     'theme-widget/卡片/时钟.json', 'lockscreen/advance/动效.xml',
                     'lockscreen/预览.jpg', 'lockscreen/palettes/蓝色.bin', '.creator-notes']:
            setfile(self.project, name, name.encode('utf-8') + bytes(range(64)))
        (self.project / 'theme-widget/空目录').mkdir()
        (self.project / '图标/empty').mkdir()
        before = tree(self.project)
        first = self.pack(self.project)
        self.assertEqual(first.name, '主题素材v2.theme')
        result = self.unpack(first)
        self.assertEqual(result.name, '13001Spring&Summer')
        reopened = tree(result)
        reopened.pop(p.LAYOUT)
        self.assertEqual(reopened, before)
        setfile(result, 'lockscreen/advance/动效.xml', b'edited')
        setfile(result, 'theme-widget/卡片/时钟.json', b'edited-widget')
        built = contents(self.pack(result).read_bytes())
        self.assertEqual(contents(built['lockscreen/lockstyle'])['advance/动效.xml'], b'edited')
        self.assertEqual(built['theme-widget/卡片/时钟.json'], b'edited-widget')
        self.assertNotIn(p.LAYOUT, built)
        self.assertEqual(tree(self.project), before)

    def test_vendor_layout_roundtrip_unknown_resources_and_distinct_lock_modules(self):
        entries = {'themeInfo.xml': INFO, 'music/loop.ogg': bytes(range(80)),
                   'picture/empty/': b'', 'credits.txt': b'author',
                   'icons.zip': zipped({'icon.png': b'icon'}),
                   'com.vendor.launcher': zipped({'layout.xml': b'launcher'}),
                   'lockscreen/preview.jpg': b'preview',
                   'lockscreen/lockstyle': zipped({'advance/a.xml': b'primary'}),
                   'lockscreen/night.zip': zipped({'advance/a.xml': b'night'}),
                   'lockscreen/compat': zipped({'advance/a.xml': b'compat'})}
        original = self.root / '主题.THEME'
        original.write_bytes(zipped(entries))
        digest = hashlib.sha256(original.read_bytes()).hexdigest()
        dest = self.unpack(original)
        self.assertEqual((dest / 'lockscreen/advance/a.xml').read_bytes(), b'primary')
        setfile(dest, 'lockscreen/night.zip/advance/a.xml', b'edited')
        data = contents(self.pack(dest).read_bytes())
        self.assertEqual(set(data), set(entries))
        for name in entries:
            if name == 'lockscreen/night.zip':
                self.assertEqual(contents(data[name]), {'advance/a.xml': b'edited'})
            elif entries[name].startswith(b'PK'):
                self.assertEqual(contents(data[name]), contents(entries[name]))
            else:
                self.assertEqual(data[name], entries[name])
        self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), digest)

    def test_plain_advance_and_unusual_lockstyle_do_not_merge(self):
        entries = {'themeInfo.xml': INFO, 'lockscreen/advance/loose.xml': b'loose',
                   'lockscreen/lockstyle': zipped({'clock.xml': b'clock'})}
        original = self.root / 'layout.theme'
        original.write_bytes(zipped(entries))
        out = self.unpack(original)
        self.assertEqual((out/'lockscreen/advance/loose.xml').read_bytes(), b'loose')
        self.assertEqual((out/'lockscreen/lockstyle/clock.xml').read_bytes(), b'clock')
        repacked = contents(self.pack(out).read_bytes())
        self.assertEqual(set(entries), set(repacked))
        self.assertEqual(contents(repacked['lockscreen/lockstyle']), {'clock.xml': b'clock'})

    def test_repeat_pack_never_replaces_existing_file_or_directory(self):
        first = self.root / '主题素材v2.theme'
        first.write_bytes(b'original release')
        existing_dir = self.root / '主题素材v2 (2).theme'
        existing_dir.mkdir()
        a, b = self.pack(self.project), self.pack(self.project)
        self.assertEqual([a.name, b.name], ['主题素材v2 (3).theme', '主题素材v2 (4).theme'])
        self.assertEqual(first.read_bytes(), b'original release')
        self.assertTrue(existing_dir.is_dir())

    def test_repeat_unpack_does_not_merge_old_or_source_directories(self):
        src = self.root / '13001Spring&Summer'
        self.project.rename(src)
        setfile(src, 'icons', zipped({'clock.png': b'pixels'}))
        before = tree(src)
        old = self.root / '13001Spring&Summer (2)'
        setfile(old, 'notes.txt', b'unrelated edits')
        a, b = self.unpack(src), self.unpack(src)
        self.assertEqual([a.name, b.name], ['13001Spring&Summer (3)', '13001Spring&Summer (4)'])
        self.assertEqual(tree(src), before)
        self.assertEqual(tree(old), {'notes.txt': b'unrelated edits'})

    def test_parallel_operations_reserve_independent_outputs(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            packages = list(pool.map(self.pack, [self.project] * 3))
            folders = list(pool.map(self.unpack, [packages[0]] * 3))
        self.assertEqual(len(set(packages)), 3)
        self.assertEqual(len(set(folders)), 3)
        self.assertTrue(all((f/'themeInfo.xml').read_bytes() == INFO for f in folders))

    def test_unpack_without_summary_names_a_new_folder(self):
        setfile(self.project, 'themeInfo.xml', b'<Theme/>')
        setfile(self.project, 'picture/1.png', b'image')
        packaged = self.pack(self.project)
        out = self.unpack(packaged)
        self.assertEqual(out.name, '主题素材 (2)')
        self.assertEqual((out / 'picture/1.png').read_bytes(), b'image')
        self.assertFalse((self.root/'picture').exists())

    def test_entry_types_and_empty_components_survive(self):
        for path in ['icons', 'lockscreen/advance', 'theme-widget', 'picture']:
            (self.project / path).mkdir(parents=True)
        setfile(self.project, '.DS_Store', b'finder')
        built = contents(self.pack(self.project).read_bytes())
        self.assertEqual(contents(built['icons']), {})
        self.assertEqual(contents(built['lockscreen/lockstyle']), {'advance/': b''})
        self.assertIn('theme-widget/', built)
        self.assertIn('picture/', built)
        self.assertNotIn('.DS_Store', built)

    def test_failed_write_leaves_no_output_and_no_work_directory(self):
        setfile(self.project, 'picture/1.png', b'original')
        existing = self.root / '主题素材v2.theme'
        existing.write_bytes(b'old release')
        before = tree(self.root)
        with patch.object(p, 'add_entry', side_effect=OSError('磁盘空间不足')):
            r = p.pack_theme(self.project)
        self.assertFalse(r['success'])
        self.assertIn('磁盘空间不足', r['error'])
        self.assertEqual(tree(self.root), before)
        package = self.pack(self.project)
        before = tree(self.root)
        with patch.object(p, 'copy_tree', side_effect=OSError('读取中断')):
            r = p.unpack_theme(package, self.root)
        self.assertFalse(r['success'])
        self.assertEqual(tree(self.root), before)

    def test_rejects_missing_metadata_and_nested_output(self):
        no_meta = self.root/'empty'; no_meta.mkdir()
        self.assertFalse(p.pack_theme(no_meta)['success'])
        self.assertFalse(p.unpack_theme(self.project, self.project/'output')['success'])
        self.assertFalse((self.project/'output').exists())

    def test_cli_json_status_and_result_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix='主题 工作区 ', dir=self.root) as d:
            section = Path(d)
            setfile(section, 'themeInfo.xml', INFO)
            call = subprocess.run([sys.executable, str(CODE), 'pack', d], capture_output=True, check=True)
            result = json.loads(call.stdout)
            self.assertTrue(Path(result['output_file']).is_file())
            call = subprocess.run([sys.executable, str(CODE), 'unpack', result['output_file']],
                                  capture_output=True, check=True)
            self.assertTrue(json.loads(call.stdout)['success'])
            err = subprocess.run([sys.executable, str(CODE), 'pack', str(self.root/'no-theme')],
                                 capture_output=True)
            self.assertNotEqual(err.returncode, 0)
            self.assertFalse(json.loads(err.stdout)['success'])


if __name__ == '__main__':
    unittest.main()
