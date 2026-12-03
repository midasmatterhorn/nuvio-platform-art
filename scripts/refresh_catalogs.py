#!/usr/bin/env python3
"""Refresh public Nuvio catalogs without ever publishing API credentials."""
import concurrent.futures
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1] / 'verified-catalogs'
TMDB_KEY = os.environ.get('NUVIO_TMDB_API_KEY', '')
MDB_KEY = os.environ.get('NUVIO_MDBLIST_API_KEY', '')
AWARDS = {'oscar': 28, 'cannes': 229, 'golden-globe': 2469}
GENRES = {'drama': 18, 'comedy': 35, 'crime': 80, 'thriller': 53,
          'romance': 10749, 'history': 36, 'adventure': 12, 'war': 10752}


def fetch(url, params):
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(url + '?' + query, headers={'User-Agent': 'Nuvio-catalog-refresh/1.0'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=35) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            if attempt == 2:
                # Never print the URL: query strings can contain API keys.
                raise RuntimeError('Source request failed: ' + type(exc).__name__) from None
            time.sleep(attempt + 1)


def preview(item, imdb=None):
    identifier = item.get('id')
    title = item.get('title') or item.get('name')
    if not identifier or not title:
        raise ValueError('Source returned an item without an id or title')
    def image(path, size):
        return 'https://image.tmdb.org/t/p/' + size + path if path else ''
    return {'id': imdb or 'tmdb:' + str(identifier), 'type': 'movie', 'name': title,
            'poster': image(item.get('poster_path'), 'w500'),
            'background': image(item.get('backdrop_path'), 'w1280'),
            'releaseInfo': (item.get('release_date') or '')[:4]}


def refresh():
    if not TMDB_KEY or not MDB_KEY:
        raise RuntimeError('Both catalog API secrets are required')
    manifest = json.loads((ROOT / 'manifest.json').read_text())
    catalogs = {item['id'] for item in manifest['catalogs']}
    expected = {x for x in catalogs if x.startswith(tuple(slug + '-' for slug in AWARDS))} | {'rt-top-250'}
    if expected != catalogs:
        raise ValueError('Unexpected catalog IDs in manifest')
    result = {}
    for slug, list_id in AWARDS.items():
        url = 'https://api.themoviedb.org/3/list/' + str(list_id)
        first = fetch(url, {'api_key': TMDB_KEY, 'language': 'en-US', 'page': 1})
        items = first.get('items') or []
        for page in range(2, (first.get('total_pages') or 1) + 1):
            items += fetch(url, {'api_key': TMDB_KEY, 'language': 'en-US', 'page': page}).get('items') or []
        if len(items) < 40 or len(items) < (first.get('item_count') or 0) * 0.9:
            raise ValueError('Award list incomplete: ' + slug)
        result[slug + '-all'] = [preview(x) for x in items]
        for genre, genre_id in GENRES.items():
            catalog_id = slug + '-' + genre
            if catalog_id in catalogs:
                result[catalog_id] = [preview(x) for x in items if genre_id in (x.get('genre_ids') or [])]

    items = fetch('https://api.mdblist.com/lists/l33tlamer/rotten-tomatoes-top-250/items',
                  {'apikey': MDB_KEY, 'limit': 1000}).get('movies') or []
    if len(items) < 200:
        raise ValueError('Rotten Tomatoes list incomplete')
    old = json.loads((ROOT / 'catalog/movie/rt-top-250.json').read_text())['metas']
    previous = {entry['id']: entry for entry in old}

    def resolve(item):
        imdb = item.get('imdb_id')
        tmdb = (item.get('ids') or {}).get('tmdb')
        if not imdb or not tmdb:
            raise ValueError('Critics list entry missing identifiers')
        if imdb in previous:
            return previous[imdb]
        detail = fetch('https://api.themoviedb.org/3/movie/' + str(tmdb),
                       {'api_key': TMDB_KEY, 'language': 'en-US'})
        return preview(detail, imdb)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        result['rt-top-250'] = list(pool.map(resolve, items))
    if set(result) != expected:
        raise ValueError('Refusing to publish an incomplete set of catalogs')
    for catalog_id, rows in result.items():
        ids = [row['id'] for row in rows]
        if not rows or len(ids) != len(set(ids)):
            raise ValueError('Empty or duplicated catalog: ' + catalog_id)
    # Validate the entire batch before writing any output.
    for catalog_id, rows in result.items():
        path = ROOT / 'catalog/movie' / (catalog_id + '.json')
        path.write_text(json.dumps({'metas': rows}, ensure_ascii=False, separators=(',', ':')))
    (ROOT / 'catalog-summary.json').write_text(json.dumps({key: len(rows) for key, rows in result.items()}, indent=2) + '\n')
    print('Validated and refreshed', len(result), 'catalogs')


if __name__ == '__main__':
    refresh()
