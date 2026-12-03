import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import refresh_catalogs as refresh


class RefreshSafetyTests(unittest.TestCase):
    def test_preview_keeps_canonical_title_and_id(self):
        result = refresh.preview({'id': 123, 'title': 'A Film', 'poster_path': '/p.jpg'}, 'tt1234567')
        self.assertEqual(result['id'], 'tt1234567')
        self.assertEqual(result['poster'], 'https://image.tmdb.org/t/p/w500/p.jpg')

    def test_incomplete_source_never_overwrites_existing_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / 'catalog/movie'
            folder.mkdir(parents=True)
            (root / 'manifest.json').write_text(json.dumps({'catalogs': [
                {'id': 'oscar-all'}, {'id': 'rt-top-250'}]}))
            original = '{"metas":[{"id":"keep-me"}]}'
            (folder / 'oscar-all.json').write_text(original)
            with patch.object(refresh, 'ROOT', root), patch.object(refresh, 'TMDB_KEY', 'test'), \
                 patch.object(refresh, 'MDB_KEY', 'test'), patch.object(refresh, 'AWARDS', {'oscar': 28}), \
                 patch.object(refresh, 'fetch', return_value={'items': [], 'item_count': 98}):
                with self.assertRaisesRegex(ValueError, 'incomplete'):
                    refresh.refresh()
            self.assertEqual((folder / 'oscar-all.json').read_text(), original)


if __name__ == '__main__':
    unittest.main()
