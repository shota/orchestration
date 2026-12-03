import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import qinbox  # noqa: E402


def make_png(path: Path):
    """Write a minimal valid 8x8 PNG using stdlib only."""
    w, h = 8, 8
    raw = b''.join(b'\x00' + b'\x4a\x90\xd9' * w for _ in range(h))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
    path.write_bytes(png)


class QinboxSampleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        proj = self.root / 'projects' / 'sample-app'
        proj.mkdir(parents=True)
        (proj / 'project.yaml').write_text('ticket_prefix: DEMO\n', encoding='utf-8')
        self.img = self.root / 'demo.png'
        make_png(self.img)
        self.inbox = qinbox.Inbox(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _sample_card(self, kind='人力QA', with_image=True):
        card = {
            'ticket': 'DEMO-105',
            'step': 'step6',
            'kind': kind,
            'title': '注文一覧の保存絞り込みUI確認',
            'overview': '機械的QAは合格済み。見た目だけ確認。',
            'status_text': 'ステージング反映済み',
            'check_items': ['ボタンが重なっていないこと'],
            'questions': [{
                'key': '1',
                'text': '問題なければ進めてよいですか',
                'options': [
                    {'key': 'OK', 'label': '合格', 'effect': '次へ進む', 'risk': 'なし'},
                    {'key': 'NG', 'label': '不合格', 'effect': '差し戻す', 'risk': '遅延'},
                ],
                'recommended': 'OK',
                'reason': '機械的QA合格済み',
            }],
        }
        if with_image:
            card['images'] = [{'path': str(self.img), 'caption': '一覧ヘッダーの確認'}]
        return card

    def test_requires_image_for_ui_and_manual_qa(self):
        with self.assertRaises(qinbox.InboxError):
            self.inbox.add('sample-app', self._sample_card(kind='人力QA', with_image=False))
        with self.assertRaises(qinbox.InboxError):
            self.inbox.add('sample-app', self._sample_card(kind='画面確認', with_image=False))

    def test_add_answer_and_archive_roundtrip(self):
        qid = self.inbox.add('sample-app', self._sample_card())
        self.assertEqual(qid, 'DEMO-Q1')
        os.environ['QINBOX_NOTIFY_MODE'] = 'stdout'
        try:
            q = self.inbox.answer(qid, 'OK', via='browser')
        finally:
            os.environ.pop('QINBOX_NOTIFY_MODE', None)
        self.assertEqual(q['answer']['choices'], {'1': 'OK'})
        self.assertTrue(q['answer']['notified'])
        self.inbox.archive(qid)
        self.assertEqual(self.inbox.list(), [])


if __name__ == '__main__':
    unittest.main()
