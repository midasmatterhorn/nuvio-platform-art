#!/usr/bin/env python3
"""Offline unit tests for build_covers.py. No network, no browser, no build."""
import hashlib
import io
import json
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import build_covers as bc


class SelectionTests(unittest.TestCase):
    def test_interleaves_films_and_series(self):
        films = ['F%d' % i for i in range(6)]
        series = ['S%d' % i for i in range(6)]
        self.assertEqual(bc.interleave(films, series, 12),
                         ['F0', 'S0', 'F1', 'S1', 'F2', 'S2',
                          'F3', 'S3', 'F4', 'S4', 'F5', 'S5'])

    def test_interleave_takes_what_exists(self):
        self.assertEqual(bc.interleave(['F0', 'F1'], [], 12), ['F0', 'F1'])

    def test_google_tv_is_disjoint_and_after_nuvio(self):
        movies = [{'title': 'Film %02d' % i} for i in range(24)]
        shows = [{'title': 'Show %02d' % i} for i in range(12)]
        nuvio, google_tv = bc.pick_tmdb_sets(movies, shows)
        self.assertEqual(len(nuvio), bc.NUVIO_TITLES)
        self.assertEqual(len(google_tv), 12)
        nuvio_titles = {item['title'] for item in nuvio}
        google_titles = {item['title'] for item in google_tv}
        self.assertTrue(nuvio_titles.isdisjoint(google_titles))
        half = bc.NUVIO_TITLES // 2
        self.assertEqual(google_titles, {'Film %02d' % i for i in range(half, half + 12)})
        self.assertEqual(len(nuvio_titles), bc.NUVIO_TITLES)   # no title repeats on the card
        # film, series, film, series ...
        self.assertTrue(nuvio[0]['title'].startswith('Film'))
        self.assertTrue(nuvio[1]['title'].startswith('Show'))

    def test_google_tv_never_repeats_a_title(self):
        half = bc.NUVIO_TITLES // 2
        movies = ([{'title': 'Film %02d' % i} for i in range(half)]
                  + [{'title': 'Film 00'}]          # duplicate title
                  + [{'title': 'Film %02d' % i} for i in range(half, half + 11)])
        nuvio, google_tv = bc.pick_tmdb_sets(movies, [])
        used = {item['title'] for item in nuvio}
        self.assertEqual(len(used), half)
        self.assertFalse(used & {item['title'] for item in google_tv})
        self.assertNotIn('Film 00', [item['title'] for item in google_tv])

    def test_apple_scores_and_dedupes_case_insensitively(self):
        rankings = {
            'us': [
                {'name': 'Alpha', 'artistName': 'One', 'artworkUrl100': 'https://x/100x100bb.jpg'},
                {'name': 'Beta', 'artistName': 'Two', 'artworkUrl100': 'https://x/100x100bb.jpg'},
                {'name': 'Gamma', 'artistName': 'Three', 'artworkUrl100': 'https://x/100x100bb.jpg'},
            ],
            'gb': [
                {'name': 'beta', 'artistName': 'two', 'artworkUrl100': 'https://x/100x100bb.jpg'},
                {'name': 'Delta', 'artistName': 'Four', 'artworkUrl100': 'https://x/100x100bb.jpg'},
            ],
        }
        ranked = bc.score_albums(rankings)
        self.assertEqual([item['title'] for item in ranked],
                         ['Beta', 'Alpha', 'Delta', 'Gamma'])
        self.assertEqual(ranked[0]['url'], 'https://x/600x600bb.jpg')
        self.assertEqual(len(ranked), 4)

    def test_apple_ignores_incomplete_rows(self):
        rankings = {'us': [
            {'name': 'No art', 'artistName': 'A'},
            {'name': '', 'artistName': 'B', 'artworkUrl100': 'https://x/100x100bb.jpg'},
        ]}
        self.assertEqual(bc.score_albums(rankings), [])

    def test_deezer_fills_only_the_gap(self):
        primary = [{'title': 'P%d' % i, 'artist': 'A'} for i in range(8)]
        secondary = ([{'title': 'P0', 'artist': 'A'}]
                     + [{'title': 'D%d' % i, 'artist': 'B'} for i in range(8)])
        filled = bc.fill_albums(primary, secondary)
        self.assertEqual(len(filled), 12)
        self.assertEqual([item['title'] for item in filled[:8]],
                         ['P%d' % i for i in range(8)])
        self.assertEqual([item['title'] for item in filled[8:]],
                         ['D0', 'D1', 'D2', 'D3'])
        self.assertEqual(len(bc.dedupe_albums(secondary)), 9)

    def test_brightness_filter_drops_dark_tiles(self):
        values = [10, 57.9, 58, 90]
        kept = bc.keep_bright(values, lambda value: value)
        self.assertEqual(kept, [58, 90])

    def test_brightness_uses_pil_mean(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            dark = Path(directory) / 'dark.jpg'
            light = Path(directory) / 'light.jpg'
            Image.new('RGB', (10, 10), (0, 0, 0)).save(dark)
            Image.new('RGB', (10, 10), (255, 255, 255)).save(light)
            self.assertLess(bc.mean_brightness(dark.read_bytes()), bc.MIN_BRIGHTNESS)
            self.assertGreater(bc.mean_brightness(light.read_bytes()), 250)


class YouTubeChartTests(unittest.TestCase):
    def _page(self, rows):
        return ''.join(
            '"videoRenderer":{"videoId":"%s","thumbnail":{},"title":{"runs":[{"text":"%s"}]},'
            '"longBylineText":{"runs":[{"text":"%s"},"navigationEndpoint":{"x":1}],'
            '"viewCountText":{"simpleText":"%d views"}' % (vid, title, channel, views)
            for vid, title, channel, views in rows)

    def test_parses_search_results_in_order_without_duplicates(self):
        page = 'x' + self._page([('aaaaaaaaaaa', 'Song One (Official Video)', 'SingerVEVO', 1200000),
                                 ('aaaaaaaaaaa', 'dup', 'SingerVEVO', 1),
                                 ('bbbbbbbbbbb', 'Song \" Two', 'Someone', 900)])
        self.assertEqual(bc.parse_search_results(page), [
            {'id': 'aaaaaaaaaaa', 'title': 'Song One (Official Video)', 'channel': 'SingerVEVO',
             'views': 1200000},
            {'id': 'bbbbbbbbbbb', 'title': 'Song " Two', 'channel': 'Someone', 'views': 900}])

    def test_title_needs_half_the_songs_words(self):
        self.assertTrue(bc.title_matches('Blinding Lights', 'Blinding Lights (Official Video)'))
        self.assertTrue(bc.title_matches('Die With A Smile', 'Lady Gaga & Bruno Mars - Die With A Smile'))
        self.assertTrue(bc.title_matches('Song (feat. Someone)', 'Song'))
        self.assertFalse(bc.title_matches('Blinding Lights', 'Some Other Clip'))
        self.assertFalse(bc.title_matches('(feat. x)', 'anything'))

    def test_query_drops_bracketed_parts(self):
        self.assertEqual(bc.search_query({'title': 'Hit (feat. Friend)', 'artist': 'A B'}),
                         'A B Hit official video')

    def test_hit_score_prefers_the_official_video(self):
        self.assertGreaterEqual(bc.hit_score('petal in the pavement', 'Ariana Grande',
                                             'Ariana Grande - petal in the pavement (official music video)'), 3.5)
        self.assertGreaterEqual(bc.hit_score('In der Weihnachtsbäckerei', 'Rolf Zuckowski',
                                             'Rolf Zuckowski | In der Weihnachtsbäckerei'), bc.MIN_HIT_SCORE)
        self.assertLess(bc.hit_score('petal in the pavement', 'Ariana Grande',
                                     'Ariana Grande - petal in the pavement (Lyric Video)'), 0)
        self.assertLess(bc.hit_score('petal in the pavement', 'Ariana Grande',
                                     'REACTION: Ariana Grande - petal in the pavement'), 0)
        # an interview that merely mentions the song title is not the song's video
        self.assertLess(bc.hit_score('Hit Song', 'A B', 'How A B Wrote "Hit Song" | Pitchfork'),
                        bc.MIN_HIT_SCORE)
        self.assertLess(bc.hit_score('Hit Song', 'A B', 'A B - Some Other Clip'), 0)

    def test_own_channel_matches_the_artist_or_a_label_channel(self):
        self.assertTrue(bc.own_channel('Drake', 'DrakeVEVO'))
        self.assertFalse(bc.own_channel('ILLIT', 'HYBE LABELS Official'))       # judged by views instead
        self.assertFalse(bc.own_channel('Drake', 'Lion Rapper Official Music'))
        self.assertTrue(bc.own_channel('Shakira & Burna Boy', 'shakiraVEVO'))
        self.assertTrue(bc.own_channel('Drake & Don Toliver', 'Drake'))
        self.assertTrue(bc.own_channel('Rolf Zuckowski und seine Freunde', 'Rolf Zuckowski - Musik für Kinder'))
        self.assertFalse(bc.own_channel('Drake', 'THE NIGHT WATCH'))
        self.assertFalse(bc.own_channel('Ariana Grande', 'Ariana Grande Stan Fan'))

    def test_pick_hit_prefers_the_artists_channel_over_re_uploads(self):
        own = {'id': 'aaaaaaaaaaa', 'title': 'Drake - Quebec', 'channel': 'DrakeVEVO', 'views': 17000000}
        reupload = {'id': 'bbbbbbbbbbb', 'title': 'DRAKE - QUEBEC (OFFICIAL VIDEO)',
                    'channel': 'THE NIGHT WATCH', 'views': 912000}
        small = {'id': 'ccccccccccc', 'title': 'Drake - Quebec (Official Music Video)',
                 'channel': 'Rap Village', 'views': 41000}
        self.assertEqual(bc.pick_hit('Quebec', 'Drake', [reupload, small, own])['id'], 'aaaaaaaaaaa')
        # on the artist's own channel the most watched upload wins, not the one saying "official"
        real = dict(own, views=17000000, title='Drake, Don Toliver - Solar Eclipse')
        louder = dict(own, id='ddddddddddd', views=900000, title='Drake, Don Toliver - Solar Eclipse (Official Video)')
        self.assertEqual(bc.pick_hit('Solar Eclipse', 'Drake & Don Toliver', [louder, real])['id'],
                         'aaaaaaaaaaa')
        # no official channel found: a widely watched full-title match is taken, a small one is not
        self.assertEqual(bc.pick_hit('Quebec', 'Drake', [small, reupload])['id'], 'bbbbbbbbbbb')
        self.assertIsNone(bc.pick_hit('Quebec', 'Drake', [small]))

    def test_pick_hit_takes_the_best_match_and_nothing_when_none_qualifies(self):
        def hit(vid, title, views=1000000):
            return {'id': vid, 'title': title, 'channel': 'ArianaGrandeVevo', 'views': views}
        results = [hit('aaaaaaaaaaa', 'Ariana Grande - petal'),
                   hit('bbbbbbbbbbb', 'Ariana Grande - petal in the pavement (official music video)'),
                   hit('ccccccccccc', 'petal in the pavement (Lyric Video)')]
        self.assertEqual(bc.pick_hit('petal in the pavement', 'Ariana Grande', results)['id'],
                         'bbbbbbbbbbb')
        self.assertIsNone(bc.pick_hit('Hit Song', 'A B', [hit('aaaaaaaaaaa', 'A B - Other Song (Official Video)'),
                                                          hit('bbbbbbbbbbb', 'How A B wrote Hit Song | interview')]))
        self.assertIsNone(bc.pick_hit('Hit Song', 'A B', []))

    def _tiles(self, page_for, thumbs, rankings):
        def fake(url, timeout=20, attempts=3, browser=False):
            if browser:
                return page_for[url].encode()
            return thumbs[url]
        return fake

    def test_chart_tiles_follow_the_chart_and_fill_from_the_fixed_list(self):
        from PIL import Image
        bright, dark = Image.new('RGB', (8, 8), (255, 255, 255)), Image.new('RGB', (8, 8), (0, 0, 0))
        bright_bytes, dark_bytes = io.BytesIO(), io.BytesIO()
        bright.save(bright_bytes, 'JPEG'); dark.save(dark_bytes, 'JPEG')
        rankings = {'us': [{'name': 'Hit %d' % i, 'artistName': 'Singer',
                            'artworkUrl100': 'https://x/100x100bb.jpg'} for i in range(8)]}
        chart = bc.score_albums(rankings, limit=20)
        ids = {item['label']: 'vid%08d' % i for i, item in enumerate(chart)}      # 11 characters
        pages = {}
        for i, item in enumerate(chart):
            # every query finds its video first, except entry 0, whose first hit is a wrong clip
            pairs = ([('zzzzzzzzzzz', 'Wrong clip', 'Someone Else', 5)] if i == 0 else [])
            pairs.append((ids[item['label']], item['title'] + ' (Official Video)', 'SingerVEVO', 2000000))
            pages[bc.search_query(item)] = self._page(pairs)
        thumbs = {}
        for i, item in enumerate(chart):
            for url in bc.thumbnail_urls(ids[item['label']]):
                thumbs[url] = dark_bytes.getvalue() if i == 1 else bright_bytes.getvalue()
        fetched = []

        def fake(url, timeout=20, attempts=3, browser=False):
            fetched.append(url)
            if browser:
                for query, page in pages.items():
                    if urllib.parse.quote_plus(query) in url:
                        return page.encode()
                raise RuntimeError('unexpected search')
            return thumbs.get(url, bright_bytes.getvalue())       # fixed-list thumbnails are bright

        tiles = bc.youtube_chart_tiles(fetch=fake, need=10, rankings=rankings)
        self.assertEqual(len(tiles), 10)
        self.assertEqual([t['source'] for t in tiles], ['chart'] * 7 + ['fixed'] * 3)
        # entry 1 is too dark and skipped; the others keep their chart order
        self.assertEqual([t['label'] for t in tiles[:7]],
                         [chart[0]['label']] + [item['label'] for item in chart[2:8]])
        # entry 0 was found through its second hit
        self.assertIn(bc.thumbnail_urls(ids[chart[0]['label']])[0], fetched)

    def test_chart_is_empty_when_nothing_can_be_found(self):
        def fake(url, timeout=20, attempts=3, browser=False):
            if browser:
                return b'<html>sign in</html>'
            raise RuntimeError('no thumbnails')
        rankings = {'us': [{'name': 'Hit', 'artistName': 'S', 'artworkUrl100': 'https://x/100x100bb.jpg'}]}
        with self.assertRaises(bc.SourceError):
            bc.youtube_chart_tiles(fetch=fake, rankings=rankings)

    def test_youtube_search_host_is_allow_listed_and_gated_to_https(self):
        bc.check_url('https://www.youtube.com/results?search_query=x')
        with self.assertRaises(ValueError):
            bc.check_url('http://www.youtube.com/results?search_query=x')


class ManifestTests(unittest.TestCase):
    def test_manifest_hashes_every_cover(self):
        now = datetime(2026, 12, 5, 12, 34, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            files = {}
            for cover in bc.COVERS:
                path = Path(directory) / (cover + '.png')
                path.write_bytes(('pixels-' + cover).encode())
                files[cover] = path
            manifest = bc.make_manifest(files, now=now)
            self.assertEqual(manifest['version'], '202612051234')
            self.assertEqual(manifest['generatedAt'], '2026-12-05T12:34:00Z')
            self.assertEqual(list(manifest['covers']), list(bc.COVERS))
            for cover in bc.COVERS:
                expected = hashlib.sha256(('pixels-' + cover).encode()).hexdigest()
                self.assertEqual(manifest['covers'][cover]['sha256'], expected)
                self.assertEqual(manifest['covers'][cover]['file'], cover + '.png')
            # The published JSON round-trips.
            self.assertIn('covers', json.loads(json.dumps(manifest)))

    def test_manifest_refuses_a_missing_cover(self):
        with tempfile.TemporaryDirectory() as directory:
            partial = {}
            for cover in bc.COVERS[:-1]:
                path = Path(directory) / (cover + '.png')
                path.write_bytes(b'x')
                partial[cover] = path
            with self.assertRaises(ValueError):
                bc.make_manifest(partial)

    def test_version_is_utc_twelve_digits(self):
        version = bc.manifest_version(datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc))
        self.assertEqual(version, '202601020304')
        self.assertTrue(version.isdigit())


class PathAllowListTests(unittest.TestCase):
    def test_tile_path_uses_fixed_names(self):
        with tempfile.TemporaryDirectory() as directory:
            path = bc.tile_path(directory, 'nuvio', 3)
            self.assertEqual(path, (Path(directory) / 'nuvio' / '03.jpg').resolve())

    def test_tile_path_rejects_hostile_names(self):
        with tempfile.TemporaryDirectory() as directory:
            for cover in ('../evil', 'nuvio/../../etc', '', 'NUVIO', None):
                with self.assertRaises(ValueError):
                    bc.tile_path(directory, cover, 0)
            for index in ('0', '../0', -1, 100, True, 1.5):
                with self.assertRaises(ValueError):
                    bc.tile_path(directory, 'nuvio', index)

    def test_cover_png_path_is_fixed(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(bc.cover_png_path(directory, 'youtube'),
                             (Path(directory) / 'youtube.png').resolve())
            with self.assertRaises(ValueError):
                bc.cover_png_path(directory, '../../evil')

    def test_seed_reference_is_allow_listed(self):
        path = bc.seed_path('seed://music/07.jpg')
        self.assertEqual(path, bc.SEED_ROOT / 'music' / '07.jpg')
        for ref in ('seed://../etc/passwd', 'seed://music/../../x.jpg',
                    'seed://music/99.jpg', 'seed://other/00.jpg',
                    'https://example.com/x.jpg'):
            with self.assertRaises(ValueError):
                bc.seed_path(ref)

    def test_url_allow_list(self):
        self.assertTrue(bc.check_url('https://image.tmdb.org/t/p/w342/x.jpg') is None)
        self.assertTrue(bc.host_allowed('is1-ssl.mzstatic.com'))
        self.assertTrue(bc.host_allowed('cdn-images.dzcdn.net'))
        for url in ('http://api.themoviedb.org/3/x',
                    'https://evil.example/x.jpg',
                    'https://image.tmdb.org.evil.example/x.jpg',
                    'https://image.tmdb.org:8443/x.jpg',
                    'file:///etc/passwd'):
            with self.assertRaises(ValueError):
                bc.check_url(url)


if __name__ == '__main__':
    unittest.main()
