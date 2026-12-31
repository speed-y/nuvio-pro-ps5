"""Pull-request builds keep a separate title, version and data folder."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import channel  # noqa: E402


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.saved = {key: os.environ.get(key) for key in ('NUVIO_CHANNEL', 'NUVIO_PR_BUILD')}

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_release_channel_keeps_the_published_identity(self):
        os.environ.pop('NUVIO_CHANNEL', None)
        os.environ.pop('NUVIO_PR_BUILD', None)
        self.assertEqual(channel.title(), 'PPSA99996')
        self.assertEqual(channel.data_dir(), '/data/nuvio')
        self.assertEqual(channel.version(), (ROOT / 'VERSION').read_text().strip())
        self.assertEqual(channel.rewrite_text('PPSA99996 /data/nuvio'), 'PPSA99996 /data/nuvio')

    def test_pr_channel_rewrites_identity_once(self):
        os.environ['NUVIO_CHANNEL'] = 'pr'
        os.environ['NUVIO_PR_BUILD'] = '4'
        self.assertEqual(channel.title(), 'PPSA99995')
        self.assertEqual(channel.release_version(), (ROOT / 'VERSION').read_text().strip())
        self.assertEqual(channel.version(), channel.release_version() + '-pr.4')
        self.assertEqual(channel.content_version(), '01.001.004')
        rewritten = channel.rewrite_text('PPSA99996 /data/nuvio/nuvio.conf /data/nuvio/github.token /download0/nuvio')
        self.assertEqual(rewritten, 'PPSA99995 /data/nuvio-pr/nuvio.conf /data/nuvio-pr/github.token /download0/nuvio-pr')
        with self.assertRaises(RuntimeError):
            channel.rewrite_text(rewritten)

    def test_pr_channel_requires_a_build_number(self):
        os.environ['NUVIO_CHANNEL'] = 'pr'
        os.environ.pop('NUVIO_PR_BUILD', None)
        with self.assertRaises(RuntimeError):
            channel.version()

    def test_next_build_ignores_legacy_pr_tags(self):
        self.assertEqual(channel.next_build_number(['pr-16-1f876285030a', 'v0.3.0-alpha.3', 'pr-2']), 3)
        self.assertEqual(channel.next_build_number([]), 1)

    def test_param_stamp_uses_the_pr_title(self):
        os.environ['NUVIO_CHANNEL'] = 'pr'
        os.environ['NUVIO_PR_BUILD'] = '7'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'param.json'
            path.write_text(json.dumps({
                'titleId': 'PPSA99996',
                'conceptId': '99996',
                'contentId': 'UP9000-PPSA99996_00-NUVIOPS500000000',
                'contentVersion': '01.000.020',
                'localizedParameters': {'en-US': {'titleName': 'Nuvio Pro'}},
            }))
            channel.stamp_param(path)
            param = json.loads(path.read_text())
            self.assertEqual(param['titleId'], 'PPSA99995')
            self.assertEqual(param['conceptId'], '99995')
            self.assertIn('PPSA99995', param['contentId'])
            self.assertEqual(param['contentVersion'], '01.001.007')
            self.assertEqual(param['localizedParameters']['en-US']['titleName'], 'Nuvio Pro PR')
