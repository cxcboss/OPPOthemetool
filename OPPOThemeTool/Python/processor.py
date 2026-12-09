#!/usr/bin/env python3
"""OPPO 主题的无覆盖打包、解包。只依赖 Python 标准库。"""
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile


LAYOUT = '.oppo-theme-layout.json'
PLAIN_DIRS = {'picture', 'theme-widget'}
ZIP_HEADERS = (b'PK\x03\x04', b'PK\x05\x06')


def clean_label(value, fallback=''):
    value = re.sub(r'[/\\:\x00-\x1f\x7f]', '_', value).strip(' .')
    # Leave room for version, numbered suffixes, and the file extension.
    return value.encode('utf-8')[:110].decode('utf-8', 'ignore') or fallback


def metadata(source):
    path = source / 'themeInfo.xml'
    if not path.is_file():
        return None
    try:
        return ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError(f'themeInfo.xml 格式无效：{exc}') from exc


def get_output_folder_name(source_folder):
    info = metadata(Path(source_folder))
    if info is None:
        return None
    editor = (info.findtext('EditorVersion') or '').strip()
    summary = ''.join((info.findtext('Summary') or '').split())
    if editor.isdigit() and summary:
        return clean_label(editor[:-3] + summary) or None
    return None


def is_zip_file(file_path):
    try:
        with open(file_path, 'rb') as f:
            return f.read(4) in ZIP_HEADERS
    except OSError:
        return False


def ignored(name):
    return name in ('.DS_Store', '__MACOSX') or name.startswith('._')


def checked(path):
    if path.is_symlink() or not (path.is_file() or path.is_dir()):
        raise ValueError(f'仅支持普通文件和目录：{path.name}')
    return path


def children(folder):
    return [checked(path) for path in sorted(folder.iterdir()) if not ignored(path.name)]


def copy_tree(src, dst):
    if src.is_dir():
        dst.mkdir()
        for child in children(src):
            copy_tree(child, dst / child.name)
    else:
        with src.open('rb') as origin, dst.open('xb') as out:
            shutil.copyfileobj(origin, out)


def extract(src, dest):
    """Extract only regular entries into this fresh staging directory."""
    dest.mkdir()
    with zipfile.ZipFile(src) as package:
        for member in package.infolist():
            parts = member.filename.rstrip('/').split('/')
            if any(p in ('', '.', '..') or '\\' in p for p in parts):
                raise ValueError('不支持此压缩包路径')
            if any(ignored(p) for p in parts):
                continue
            mode = stat.S_IFMT(member.external_attr >> 16)
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError('压缩包包含非普通文件')
            path = dest.joinpath(*parts)
            if member.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with package.open(member) as origin, path.open('xb') as out:
                    shutil.copyfileobj(origin, out)


def add_entry(archive, path, name):
    if not path.is_dir():
        archive.write(path, name)
        return
    contents = children(path)
    if not contents:
        archive.writestr(name + '/', b'')
    for child in contents:
        add_entry(archive, child, name + '/' + child.name)


def add_component(outer, folder, name, scratch, prefix=None):
    # Stream one nested archive at a time; large components need not fit in RAM.
    nested = scratch / 'component.zip'
    with zipfile.ZipFile(nested, 'w', zipfile.ZIP_DEFLATED) as archive:
        if prefix:
            add_entry(archive, folder, prefix)
        else:
            for child in children(folder):
                add_entry(archive, child, child.name)
    outer.write(nested, name, compress_type=zipfile.ZIP_STORED)


def publish(staged, parent, stem, suffix=''):
    # Reserve exclusively, then publish a completed result on the same volume.
    for index in itertools.count(1):
        candidate = parent / (stem + (f' ({index})' if index > 1 else '') + suffix)
        directory = staged.is_dir()
        try:
            if directory:
                candidate.mkdir()
            else:
                with candidate.open('xb'):
                    pass
        except FileExistsError:
            continue
        try:
            os.replace(staged, candidate)
        except BaseException:
            if directory:
                candidate.rmdir()
            else:
                candidate.unlink()
            raise
        return candidate


def empty_layout():
    return {'version': 1, 'raw_root': [], 'zip_root': [], 'zip_lock': [], 'raw_advance': False}


def load_layout(source):
    layout = empty_layout()
    path = source / LAYOUT
    if not path.exists():
        return layout
    data = json.loads(checked(path).read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or data.keys() != layout.keys() or data['version'] != 1
            or type(data['raw_advance']) is not bool):
        raise ValueError('无法读取解包目录结构记录')
    for key in ('raw_root', 'zip_root', 'zip_lock'):
        if not isinstance(data[key], list) or not all(isinstance(s, str) for s in data[key]):
            raise ValueError('解包目录结构记录无效')
    # Names are only matched against actual direct children, never used as paths.
    return data


def unpack_locks(source, dest, layout, scratch):
    dest.mkdir()
    for item in children(source):
        if not item.is_file() or not is_zip_file(item):
            copy_tree(item, dest / item.name)
            if item.name == 'advance':
                layout['raw_advance'] = True
            continue
        extract(item, scratch)
        entries = children(scratch)
        # Keep the traditional editable lockscreen/advance workflow when possible.
        if (item.name == 'lockstyle' and len(entries) == 1 and entries[0].name == 'advance'
                and entries[0].is_dir() and not (source / 'advance').exists()):
            entries[0].rename(dest / 'advance')
            scratch.rmdir()
        else:
            scratch.rename(dest / item.name)
            layout['zip_lock'].append(item.name)


def unpack_theme(theme_path, parent_folder):
    try:
        source = checked(Path(theme_path).absolute())
        parent = Path(parent_folder or '.').resolve()
        if source.is_dir() and (source.resolve() == parent or source.resolve() in parent.parents):
            raise ValueError('输出目录不能位于源主题内')
        if not source.is_dir() and (source.suffix.lower() != '.theme' or not is_zip_file(source)):
            raise ValueError('请选择有效的 .theme 文件')
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.oppo-', dir=parent) as tmp:
            work = Path(tmp)
            original = source
            if source.is_file():
                source = work / 'source'
                extract(original, source)
            inputs = children(source)
            if (source / LAYOUT).exists():
                raise ValueError('此目录已解包，请选择原主题')
            if not ((source / 'themeInfo.xml').is_file() or (source / 'theme-widget').is_dir()
                    or any(f.is_file() and is_zip_file(f) for f in inputs)
                    or ((source / 'lockscreen').is_dir() and
                        any(f.is_file() and is_zip_file(f) for f in children(source / 'lockscreen')))):
                raise ValueError('未找到主题资源')
            fallback = original.stem if original.is_file() else original.name
            label = get_output_folder_name(source) or clean_label(fallback, '主题')
            dest = work / 'result'
            dest.mkdir()
            layout = empty_layout()
            for item in inputs:
                target = dest / item.name
                if item.name == 'lockscreen' and item.is_dir():
                    unpack_locks(item, target, layout, work / 'lock-component')
                elif item.is_file() and is_zip_file(item):
                    extract(item, target)
                    layout['zip_root'].append(item.name)
                else:
                    copy_tree(item, target)
                    if item.is_dir():
                        layout['raw_root'].append(item.name)
            (dest / LAYOUT).write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding='utf-8')
            output = publish(dest, parent, label)
        return {'success': True, 'output_folder': str(output), 'message': '解包完成'}
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
        return {'success': False, 'error': str(exc)}


def pack_locks(archive, source, layout, work):
    inputs = children(source)
    if not inputs:
        archive.writestr('lockscreen/', b'')
    for item in inputs:
        name = 'lockscreen/' + item.name
        if item.is_dir() and item.name in layout['zip_lock']:
            add_component(archive, item, name, work)
        elif item.is_dir() and item.name == 'advance' and not layout['raw_advance']:
            if (source / 'lockstyle').exists():
                raise ValueError('锁屏组件重名：lockstyle')
            add_component(archive, item, 'lockscreen/lockstyle', work, 'advance')
        else:
            add_entry(archive, item, name)


def pack_theme(folder_path):
    try:
        source = checked(Path(folder_path).absolute())
        if not source.is_dir():
            raise ValueError('请选择主题文件夹')
        inputs = children(source)
        info = metadata(source)
        if info is None:
            raise ValueError('缺少 themeInfo.xml')
        version = clean_label(info.findtext('VersionName') or '')
        label = clean_label(source.name, '主题') + version
        layout = load_layout(source)
        with tempfile.TemporaryDirectory(prefix='.oppo-', dir=source.parent) as tmp:
            work = Path(tmp)
            staged = work / 'theme.zip'
            with zipfile.ZipFile(staged, 'w', zipfile.ZIP_DEFLATED) as archive:
                for item in inputs:
                    name = item.name
                    if name == LAYOUT:
                        continue
                    if item.is_file():
                        add_entry(archive, item, name)
                    elif name in layout['zip_root']:
                        add_component(archive, item, name, work)
                    elif name == 'lockscreen':
                        pack_locks(archive, item, layout, work)
                    elif name in PLAIN_DIRS or name in layout['raw_root']:
                        add_entry(archive, item, name)
                    else:
                        add_component(archive, item, name, work)
            output = publish(staged, source.parent, label, '.theme')
        return {'success': True, 'output_file': str(output), 'message': '打包完成'}
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
        return {'success': False, 'error': str(exc)}


def main(args):
    if len(args) == 2 and args[0] == 'pack':
        result = pack_theme(args[1])
    elif len(args) in (2, 3) and args[0] == 'unpack':
        result = unpack_theme(args[1], args[2] if len(args) == 3 else Path(args[1]).absolute().parent)
    else:
        result = {'success': False, 'error': '参数无效'}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['success'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
