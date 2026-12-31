"""Release and pull-request build identities.

The committed title stays PPSA99996. A pull-request build sets NUVIO_CHANNEL=pr
and NUVIO_PR_BUILD to a positive integer. That build uses PPSA99995, a -pr
version suffix, and /data/nuvio-pr.
"""
from pathlib import Path
import json
import os
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]

RELEASE_TITLE = 'PPSA99996'
PR_TITLE = 'PPSA99995'
RELEASE_DATA = '/data/nuvio'
PR_DATA = '/data/nuvio-pr'
RELEASE_DOWNLOAD = '/download0/nuvio'
PR_DOWNLOAD = '/download0/nuvio-pr'
RELEASE_NAME = 'Nuvio Pro'
PR_NAME = 'Nuvio Pro PR'
PR_TAG = re.compile(r'^pr-(\d+)$')
TEXT_SUFFIXES = {'.c', '.h', '.cpp', '.hpp', '.js', '.json', '.html', '.css', '.txt', '.md', '.sh'}
HELPER_SOURCES = (
    'promote.c', 'ui_server.c', 'close.c', 'self_updater.c',
    'app_info.h', 'webui_roots.h', 'ps5_self_update_protocol.h',
)


def name():
    value = os.environ.get('NUVIO_CHANNEL', 'release').strip() or 'release'
    if value not in ('release', 'pr'):
        raise RuntimeError('NUVIO_CHANNEL must be release or pr')
    return value


def is_pr():
    return name() == 'pr'


def pr_build():
    raw = os.environ.get('NUVIO_PR_BUILD', '').strip()
    if not raw.isdigit() or raw.startswith('0'):
        raise RuntimeError('NUVIO_PR_BUILD must be a positive integer')
    number = int(raw)
    if number > 999:
        raise RuntimeError('NUVIO_PR_BUILD exceeds the PR contentVersion band')
    return number


def title():
    return PR_TITLE if is_pr() else RELEASE_TITLE


def title_name():
    return PR_NAME if is_pr() else RELEASE_NAME


def concept_id():
    return title()[-5:]


def data_dir():
    return PR_DATA if is_pr() else RELEASE_DATA


def store_zip():
    return title() + '.zip'


def release_version():
    version = (ROOT / 'VERSION').read_text().strip()
    if not version:
        raise RuntimeError('VERSION is empty')
    return version


def version():
    base = release_version()
    if is_pr():
        return f'{base}-pr.{pr_build()}'
    return base


def content_version():
    if is_pr():
        return f'01.001.{pr_build():03d}'
    identity = json.loads((ROOT / 'sce_sys' / 'param.json').read_text())
    return identity['contentVersion']


def next_build_number(tags):
    highest = 0
    for tag in tags:
        match = PR_TAG.fullmatch(str(tag))
        if match:
            highest = max(highest, int(match.group(1)))
    number = highest + 1
    if number > 999:
        raise RuntimeError('PR build number exceeds the PR contentVersion band')
    return number


def rewrite_text(text):
    if not is_pr():
        return text
    if PR_TITLE in text or PR_DATA in text or PR_DOWNLOAD in text:
        raise RuntimeError('PR identity rewrite ran on a tree that already has the PR identity')
    return (text
            .replace(RELEASE_DATA, PR_DATA)
            .replace(RELEASE_DOWNLOAD, PR_DOWNLOAD)
            .replace(RELEASE_TITLE, PR_TITLE))


def rewrite_tree(root):
    root = Path(root)
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        updated = rewrite_text(text)
        if updated != text:
            path.write_text(updated)


def stamp_param(path):
    path = Path(path)
    param = json.loads(path.read_text())
    param['titleId'] = title()
    param['conceptId'] = concept_id()
    param['contentId'] = param['contentId'].replace(RELEASE_TITLE, title())
    param['contentVersion'] = content_version()
    param['localizedParameters']['en-US']['titleName'] = title_name()
    path.write_text(json.dumps(param, indent=2) + '\n')


def stage_scripts(work):
    """Write helper sources with the active identity. Release builds use the originals."""
    if not is_pr():
        return ROOT / 'scripts'
    work = Path(work)
    scripts = work / 'channel' / 'scripts'
    vendor = work / 'channel' / 'vendor'
    scripts.mkdir(parents=True, exist_ok=True)
    vendor.mkdir(parents=True, exist_ok=True)
    for source_name in HELPER_SOURCES:
        source = ROOT / 'scripts' / source_name
        scripts.joinpath(source_name).write_text(rewrite_text(source.read_text()))
    shutil.copyfile(ROOT / 'vendor' / 'sha256.h', vendor / 'sha256.h')
    return scripts
