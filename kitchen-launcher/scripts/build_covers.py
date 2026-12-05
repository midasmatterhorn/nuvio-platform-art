#!/usr/bin/env python3
"""Build the four kitchen-launcher covers from what is currently popular.

Sources: TMDB trending films/series (Nuvio, Google TV), Apple Top Albums plus
Deezer (YouTube Music), and fixed most-viewed YouTube music videos (YouTube).
Every cover is rendered from template/cover.html through Chromium and validated
before a manifest with per-file sha256 is published.

Never log or print a URL: TMDB URLs contain the API key.
"""
import argparse
import concurrent.futures
import functools
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageStat

KITCHEN = Path(__file__).resolve().parents[1]
TEMPLATE = KITCHEN / 'template'
DEFAULT_OUT = KITCHEN / 'covers'
STATE_PATH = KITCHEN / '.build-state.json'
LAST_RUN_PATH = KITCHEN / '.last-run'
SEED_ROOT = Path('/Volumes/Extreme APFS/scratch/kitchen-seed')

COVERS = ('nuvio', 'youtube', 'ytmusic', 'googletv')
SEED_DIRS = ('nuvio', 'googletv', 'music', 'yt')
SEED_FILES = tuple('%02d.jpg' % i for i in range(12))
COVER_SIZE = (1549, 1760)
DESIGN_SIZE = (704, 800)
EXPORT_ZOOM = 2.2
MIN_TILES = 6
NEED_TILES = 12
NUVIO_TITLES = 20   # Nuvio's card shows small posters, so it carries more titles than the others
MIN_BRIGHTNESS = 58
MIN_COVER_BRIGHTNESS = 12

# Fallback artwork only: twelve well-known music videos, plus spares, used when the chart
# cannot be read or when a charting video has no usable thumbnail.
YOUTUBE_IDS = ('dQw4w9WgXcQ', 'kJQP7kiw5Fk', 'RgKAFK5djSk', 'OPf0YbXqDm0',
               'YQHsXMglC9A', 'CevxZvSJLk8', 'nfWlot6h_JM', '60ItHLz5WEA',
               'hT_nvWreIhg', '09R8_2nJtjg', 'JGwWNGJdvx8', 'fJ9rUzIMcZQ')
YOUTUBE_EXTRA_IDS = ('kXYiU_JCYtU', 'j5-yKhDd64s', 'y6120QOlsfU')
YOUTUBE_HOST = 'i.ytimg.com'
# YouTube's own trending and chart pages answer "sign in" to anything not logged in, so the
# YouTube cover follows Apple's Top Music Videos chart and finds each video on YouTube by search.
YOUTUBE_SEARCH_HOST = 'www.youtube.com'
YOUTUBE_SEARCH_FILTER = 'EgIQAQ=='   # type: video
BROWSER_USER_AGENT = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                      'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36')

APPLE_COUNTRIES = ('us', 'gb', 'de', 'jp', 'tr')

ALLOWED_HOSTS = frozenset({
    'api.themoviedb.org',
    'image.tmdb.org',
    'rss.marketingtools.apple.com',
    'api.deezer.com',
    YOUTUBE_HOST,
    YOUTUBE_SEARCH_HOST,
})
# Apple and Deezer serve artwork from rotating CDN subdomains.
ALLOWED_HOST_SUFFIXES = ('mzstatic.com', 'dzcdn.net')

USER_AGENT = 'Nuvio-kitchen-covers/1.0'


class SourceError(RuntimeError):
    """A source failed. The message never contains a URL or a secret."""


# --------------------------------------------------------------------------
# URL and path security
# --------------------------------------------------------------------------

def host_allowed(host):
    host = (host or '').lower().rstrip('.')
    if host in ALLOWED_HOSTS:
        return True
    return any(host == suffix or host.endswith('.' + suffix)
               for suffix in ALLOWED_HOST_SUFFIXES)


def check_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname:
        raise ValueError('Only https URLs from the allow-list are permitted')
    if parts.port not in (None, 443):
        raise ValueError('Only the default https port is permitted')
    if not host_allowed(parts.hostname):
        raise ValueError('Host is not on the allow-list')


def tile_path(root, cover, index):
    """Build tiles/<cover>/<NN>.jpg from fixed names only."""
    if cover not in COVERS:
        raise ValueError('Unknown cover key')
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < 100:
        raise ValueError('Tile index must be an integer 0..99')
    base = Path(root).resolve()
    path = (base / cover / ('%02d.jpg' % index)).resolve()
    if base not in path.parents:
        raise ValueError('Tile path escapes its root')
    return path


def cover_png_path(out_dir, cover):
    if cover not in COVERS:
        raise ValueError('Unknown cover key')
    base = Path(out_dir).resolve()
    path = (base / (cover + '.png')).resolve()
    if base not in path.parents:
        raise ValueError('Cover path escapes its root')
    return path


def seed_path(ref):
    """Resolve seed://<folder>/<NN>.jpg against a fixed allow-list."""
    if not ref.startswith('seed://'):
        raise ValueError('Not a seed reference')
    rest = ref[len('seed://'):]
    folder, _, name = rest.partition('/')
    if folder not in SEED_DIRS or name not in SEED_FILES:
        raise ValueError('Seed reference is not on the allow-list')
    return SEED_ROOT / folder / name


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, timeout, browser=False):
    check_url(url)
    opener = urllib.request.build_opener(SafeRedirectHandler)
    headers = {'User-Agent': BROWSER_USER_AGENT, 'Accept-Language': 'en-US,en;q=0.9'} \
        if browser else {'User-Agent': USER_AGENT}
    req = urllib.request.Request(url, headers=headers)
    return opener.open(req, timeout=timeout)


def fetch_bytes(url, timeout=20, attempts=3, browser=False):
    last = None
    for attempt in range(attempts):
        try:
            with _open(url, timeout, browser=browser) as response:
                data = response.read(30 * 1024 * 1024 + 1)
            if len(data) > 30 * 1024 * 1024:
                raise ValueError('Response too large')
            return data
        except Exception as exc:  # noqa: BLE001 - every source is best-effort
            last = exc
            if attempt < attempts - 1:
                time.sleep(attempt + 1)
    # Never include the URL: TMDB query strings carry the API key.
    raise SourceError('Source request failed: ' + type(last).__name__)


def fetch_json(url, timeout=20, attempts=3):
    try:
        return json.loads(fetch_bytes(url, timeout=timeout, attempts=attempts))
    except SourceError:
        raise
    except ValueError as exc:
        raise SourceError('Source returned invalid JSON: ' + type(exc).__name__)


# --------------------------------------------------------------------------
# Selection logic (pure and unit-tested)
# --------------------------------------------------------------------------

def interleave(films, series, total=NUVIO_TITLES):
    """film, series, film, series ... taking what exists."""
    result = []
    for i in range(total):
        pool = films if i % 2 == 0 else series
        index = i // 2
        if index < len(pool):
            result.append(pool[index])
    return result


def _title_key(item):
    return (item.get('title') or '').strip().casefold()


def dedupe_titles(items):
    seen = set()
    result = []
    for item in items:
        key = _title_key(item)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def pick_tmdb_sets(movies, shows):
    """Nuvio: 10 films interleaved with 10 series. Google TV: the next 12 films."""
    half = NUVIO_TITLES // 2
    films = dedupe_titles(movies)
    series = dedupe_titles(shows)
    nuvio_films = films[:half]
    nuvio = interleave(nuvio_films, series[:half], NUVIO_TITLES)
    used = {_title_key(item) for item in nuvio_films}
    google_tv = [item for item in films[half:half + NEED_TILES] if _title_key(item) not in used]
    return nuvio, google_tv


def score_albums(rankings, limit=NEED_TILES):
    """Sum (26 - rank) across countries, dedupe case-insensitively."""
    scores = {}
    albums = {}
    for rows in rankings.values():
        for rank, row in enumerate(rows, 1):
            name = (row.get('name') or '').strip()
            artist = (row.get('artistName') or '').strip()
            artwork = (row.get('artworkUrl100') or '').strip()
            if not name or not artist or not artwork:
                continue
            key = (name.casefold(), artist.casefold())
            scores[key] = scores.get(key, 0) + (26 - rank)
            albums.setdefault(key, {
                'title': name,
                'artist': artist,
                'url': artwork.replace('100x100', '600x600'),
                'label': artist + ' - ' + name,
            })
    ordered = sorted(albums, key=lambda key: (-scores[key], key[0], key[1]))
    return [albums[key] for key in ordered[:limit]]


def dedupe_albums(items, limit=NEED_TILES):
    seen = set()
    result = []
    for item in items:
        key = ((item.get('title') or '').casefold(),
               (item.get('artist') or '').casefold())
        if not key[0] or key in seen:
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= limit:
            break
    return result


def fill_albums(primary, secondary, limit=NEED_TILES):
    """Apple first, Deezer only to fill the remaining slots."""
    result = list(primary[:limit])
    seen = {((item.get('title') or '').casefold(),
             (item.get('artist') or '').casefold()) for item in result}
    for item in secondary:
        key = ((item.get('title') or '').casefold(),
               (item.get('artist') or '').casefold())
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= limit:
            break
    return result[:limit]


def keep_bright(items, brightness, minimum=MIN_BRIGHTNESS):
    return [item for item in items if brightness(item) >= minimum]


def manifest_version(now=None):
    return (now or datetime.now(timezone.utc)).strftime('%Y%m%d%H%M')


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def make_manifest(files, now=None):
    """files: {cover: Path}. All four must be present."""
    missing = [cover for cover in COVERS if cover not in files]
    if missing:
        raise ValueError('Missing covers: ' + ', '.join(missing))
    moment = now or datetime.now(timezone.utc)
    return {
        'version': manifest_version(moment),
        'generatedAt': moment.isoformat(timespec='seconds').replace('+00:00', 'Z'),
        'covers': {
            cover: {'file': cover + '.png', 'sha256': sha256_file(files[cover])}
            for cover in COVERS
        },
    }


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def tmdb_trending(kind, api_key):
    if not api_key or api_key == 'none':
        raise SourceError('TMDB key is not available')
    query = urllib.parse.urlencode({'api_key': api_key, 'language': 'en-US'})
    url = 'https://api.themoviedb.org/3/trending/%s/week?%s' % (kind, query)
    data = fetch_json(url)
    items = []
    for row in data.get('results') or []:
        title = row.get('title') or row.get('name')
        poster = row.get('poster_path')
        if not title or not poster:
            continue
        items.append({
            'title': title,
            'url': 'https://image.tmdb.org/t/p/w342' + poster,
            'label': title,
        })
    if not items:
        raise SourceError('TMDB returned no posters')
    return items


def apple_rankings(countries=APPLE_COUNTRIES, kind='albums'):
    """kind: 'albums' or 'music-videos'. A country that fails is skipped."""
    rankings = {}

    def one(country):
        url = ('https://rss.marketingtools.apple.com/api/v2/%s/music/'
               'most-played/25/%s.json' % (country, kind))
        data = fetch_json(url)
        return country, ((data.get('feed') or {}).get('results') or [])

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(countries)) as pool:
        futures = [pool.submit(one, country) for country in countries]
        for future in concurrent.futures.as_completed(futures):
            try:
                country, rows = future.result()
            except Exception as exc:  # noqa: BLE001 - skip a failing country
                print('Apple: skipped a country (' + type(exc).__name__ + ')')
                continue
            if rows:
                rankings[country] = rows
    if not rankings:
        raise SourceError('Apple returned no %s charts' % kind)
    return rankings


def deezer_albums():
    data = fetch_json('https://api.deezer.com/chart/0/tracks?limit=25')
    albums = []
    seen = set()
    for track in data.get('data') or []:
        album = track.get('album') or {}
        title = (album.get('title') or track.get('title') or '').strip()
        artist = ((album.get('artist') or {}).get('name')
                  or (track.get('artist') or {}).get('name') or '').strip()
        cover = album.get('cover_xl') or album.get('cover_big') or ''
        if not title or not cover:
            continue
        key = album.get('id') or (title.casefold(), artist.casefold())
        if key in seen:
            continue
        seen.add(key)
        albums.append({
            'title': title,
            'artist': artist,
            'url': cover,
            'label': (artist + ' - ' if artist else '') + title,
        })
    if not albums:
        raise SourceError('Deezer returned no album art')
    return albums


def youtube_candidate_ids():
    return list(YOUTUBE_IDS) + list(YOUTUBE_EXTRA_IDS)


def thumbnail_urls(video_id):
    if not re.match(r'^[A-Za-z0-9_-]{11}$', video_id):
        raise ValueError('Invalid video id')
    base = 'https://%s/vi/%s/' % (YOUTUBE_HOST, video_id)
    return base + 'maxresdefault.jpg', base + 'hqdefault.jpg'


def mean_brightness(data):
    with Image.open(io.BytesIO(data)) as image:
        return ImageStat.Stat(image.convert('L')).mean[0]


def choose_thumbnail(video_id, fetch=fetch_bytes):
    """Return (bytes, url) preferring maxres, falling back to hqdefault."""
    last = None
    for url in thumbnail_urls(video_id):
        try:
            return fetch(url), url
        except Exception as exc:  # noqa: BLE001 - try the next size
            last = exc
    raise SourceError('YouTube thumbnail failed: ' + type(last).__name__)


def youtube_tiles(fetch=fetch_bytes, need=NEED_TILES):
    ids = youtube_candidate_ids()

    def one(video_id):
        data, url = choose_thumbnail(video_id, fetch=fetch)
        return {'data': data, 'url': url, 'label': video_id,
                'brightness': mean_brightness(data)}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(one, video_id) for video_id in ids]
        candidates = []
        skipped = 0
        for future in futures:
            try:
                candidates.append(future.result())
            except Exception:  # noqa: BLE001 - one bad id must not stop us
                skipped += 1
    if skipped:
        print('YouTube: skipped %d fixed-list thumbnails' % skipped)
    candidates.sort(key=lambda item: ids.index(item['label']))
    bright = keep_bright(candidates, lambda item: item['brightness'])
    if len(bright) < need:
        raise SourceError('YouTube produced too few bright thumbnails')
    return bright[:need]


# --------------------------------------------------------------------------
# YouTube cover: what is charting worldwide, found on YouTube by search
# --------------------------------------------------------------------------

_VIDEO_RE = re.compile(
    r'"videoRenderer":\{"videoId":"(?P<id>[A-Za-z0-9_-]{11})"'
    r'.{0,1200}?"title":\{"runs":\[\{"text":"(?P<title>.*?)"\}\]'
    r'.{0,1500}?"longBylineText":\{"runs":\[\{"text":"(?P<channel>.*?)"', re.S)


def parse_search_results(html):
    """Hits on a YouTube results page, in page order, as dicts with id, title, channel and views."""
    results = []
    seen = set()

    def unescape(raw):
        try:
            return json.loads('"' + raw + '"')
        except ValueError:
            return raw

    for start in re.finditer(r'"videoRenderer":\{"videoId":"[A-Za-z0-9_-]{11}"', html):
        window = html[start.start():start.start() + 12000]
        match = _VIDEO_RE.match(window)
        if not match:
            continue
        video_id = match.group('id')
        if video_id in seen:
            continue
        seen.add(video_id)
        rest = window[match.end():match.end() + 4000]
        count = re.search(r'"viewCountText":\{"simpleText":"([\d,]+) views"', rest)
        results.append({
            'id': video_id,
            'title': unescape(match.group('title')),
            'channel': unescape(match.group('channel')),
            'views': int(count.group(1).replace(',', '')) if count else 0,
        })
    return results


_UNHELPFUL_WORDS = frozenset((
    'the', 'and', 'feat', 'ft', 'with', 'from', 'for', 'official', 'video', 'lyric',
    'lyrics', 'audio', 'visualizer', 'remastered', 'remaster', 'version', 'live', 'edit',
))


def song_words(name):
    """Distinct words of a song title, without bracketed parts and filler words."""
    plain = re.sub(r'\([^)]*\)', ' ', name or '')
    words = []
    for word in re.findall(r'[^\W_]+', plain.casefold(), re.UNICODE):
        if len(word) >= 3 and word not in _UNHELPFUL_WORDS and word not in words:
            words.append(word)
    return words


def title_matches(name, title):
    """True when at least half of the song's words appear in the result's title."""
    words = song_words(name)
    if not words:
        return False
    present = set(re.findall(r'[^\W_]+', (title or '').casefold(), re.UNICODE))
    return sum(1 for word in words if word in present) * 2 >= len(words)


def search_query(item):
    plain = re.sub(r'\([^)]*\)', ' ', item.get('title') or '')
    return '%s %s official video' % (item.get('artist') or '', ' '.join(plain.split()))


_UNOFFICIAL_WORDS = frozenset((
    'lyric', 'lyrics', 'reaction', 'react', 'reacts', 'review', 'analysis', 'cover', 'fanmade',
    'tutorial', 'interview', 'explained', 'parody', 'karaoke', 'instrumental', 'nightcore',
    'slowed', 'sped', 'teaser', 'trailer', 'behind', 'snippet',
))
_NEUTRAL_WORDS = frozenset(('official', 'music', 'video', 'mv', 'hd', '4k', 'audio', 'visualiser'))
MIN_HIT_SCORE = 3.0   # the whole title matches and it is official, or the title is only artist and song


def hit_score(name, artist, title):
    """How well a search hit is the song's own video. Below 0 it is not the song."""
    words = song_words(name)
    if not words:
        return -1.0
    tokens = set(re.findall(r'[^\W_]+', (title or '').casefold(), re.UNICODE))
    ratio = sum(1 for word in words if word in tokens) / len(words)
    if ratio < 0.5:
        return -1.0
    score = 2.0 * ratio
    if 'official' in tokens:
        score += 1.0
    if 'music' in tokens and 'video' in tokens:
        score += 1.0
    artist_words = {w for w in re.findall(r'[^\W_]+', (artist or '').casefold(), re.UNICODE) if len(w) >= 2}
    if artist_words and artist_words <= tokens:
        score += 0.5
    bad = tokens & _UNOFFICIAL_WORDS
    score -= 3.0 * len(bad)
    # A plain upload whose title is only artist and song counts as the video too, as long as
    # it carries no other words (an interview that quotes the title does not qualify).
    if ratio == 1.0 and not bad:
        extra = tokens - set(words) - artist_words - _UNHELPFUL_WORDS - _NEUTRAL_WORDS
        if len(extra) <= 2:
            score = max(score, 3.0)
    return score


MIN_VIEWS_FOR_OTHER_CHANNEL = 200000   # a hit not on the artist's own channel must be widely watched


_FAN_CHANNEL_WORDS = ('stan', 'fanclub', 'fan page', 'edits', 'edit', 'reaction', 'update', 'news', 'daily')


def own_channel(artist, channel):
    """True for the artist's channel or a VEVO label channel. The word "official" alone is not
    enough: many small re-upload channels carry it in their name."""
    text = re.sub(r'\s+', ' ', (channel or '').casefold()).strip()
    collapsed = re.sub(r'[^\w]', '', text)
    if any(word in text for word in _FAN_CHANNEL_WORDS):
        return False
    if 'vevo' in collapsed:
        return True
    # Any one act of a collaboration is enough: "Drake" is the channel of "Drake & Don Toliver".
    acts = re.split(r'&|,|;|\band\b|\bund\b|\bx\b', (artist or '').casefold())
    for act in acts:
        words = {w for w in re.findall(r'[^\W_]+', act, re.UNICODE) if len(w) >= 4}
        if words and all(w in collapsed for w in words):
            return True
    return False


def pick_hit(name, artist, results):
    """The best hit for a song as {'id', 'title', ...}, or None when none of them is it.

    Hits on the artist's own channel win, and there the most watched one is taken (a re-upload
    may call itself "official" in its title; the artist's real upload has the views). A hit
    elsewhere is taken only when it passes the same title checks and has been watched widely.
    """
    ranked = []
    for position, hit in enumerate(results):
        score = hit_score(name, artist, hit.get('title'))
        if score < MIN_HIT_SCORE:
            continue
        own = own_channel(artist, hit.get('channel'))
        if not own and (score < 3.5 or hit.get('views', 0) < MIN_VIEWS_FOR_OTHER_CHANNEL):
            continue
        ranked.append(((((1, hit.get('views', 0), score)) if own else (0, score, hit.get('views', 0), -position)), hit))
    if not ranked:
        return None
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return ranked[0][1]


def find_video(item, fetch=fetch_bytes):
    """Search YouTube for a chart entry and return the video id of its official video."""
    url = 'https://%s/results?%s' % (YOUTUBE_SEARCH_HOST, urllib.parse.urlencode(
        {'search_query': search_query(item), 'sp': YOUTUBE_SEARCH_FILTER}))
    page = fetch(url, browser=True).decode('utf-8', 'replace')
    results = parse_search_results(page)
    hit = pick_hit(item.get('title'), item.get('artist'), results)
    # YouTube now and then answers with a page that carries no videos; ask again before giving up.
    for attempt in range(2):
        if hit is not None or len(results) >= 5:
            break
        time.sleep(1 + attempt)
        page = fetch(url, browser=True).decode('utf-8', 'replace')
        results = parse_search_results(page)
        hit = pick_hit(item.get('title'), item.get('artist'), results)
    if hit is None:
        raise SourceError('YouTube search found no matching video')
    return hit['id']


def youtube_chart_tiles(fetch=fetch_bytes, need=NEED_TILES, rankings=None):
    """Thumbnails of the videos on the worldwide music-video chart, in chart order.

    A video that cannot be found, or whose thumbnail is too dark, is skipped. Any remaining
    slots are filled from the fixed list. Each tile: {'url', 'label', 'source'}.
    """
    if rankings is None:
        rankings = apple_rankings(kind='music-videos')
    chart = score_albums(rankings, limit=need + 8)

    def one(item):
        video_id = find_video(item, fetch=fetch)
        data, url = choose_thumbnail(video_id, fetch=fetch)
        return video_id, url, data

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(one, item) for item in chart]
        found = []
        for item, future in zip(chart, futures):
            try:
                found.append((item,) + future.result())
            except Exception as exc:  # noqa: BLE001 - skip one unfound video
                print('YouTube: could not find a charting video (' + type(exc).__name__ + ')')

    tiles, used = [], set()
    for item, video_id, url, data in found:
        if video_id in used:
            continue
        used.add(video_id)
        if mean_brightness(data) < MIN_BRIGHTNESS:
            continue
        tiles.append({'url': url, 'label': item['label'], 'source': 'chart'})
    from_chart = len(tiles)
    if len(tiles) < need:
        for item in youtube_tiles(fetch=fetch, need=need):
            if len(tiles) >= need:
                break
            if item['label'] not in used:
                tiles.append(dict(item, source='fixed'))
    if len(tiles) < need:
        raise SourceError('YouTube produced too few thumbnails')
    print('YouTube: %d from the chart, %d from the fixed list'
          % (from_chart, len(tiles) - from_chart))
    return tiles[:need]


# --------------------------------------------------------------------------
# Offline seed
# --------------------------------------------------------------------------

def seed_tiles():
    films = ['seed://nuvio/%02d.jpg' % i for i in (0, 2, 4, 6, 8, 10)]
    series = ['seed://nuvio/%02d.jpg' % i for i in (1, 3, 5, 7, 9, 11)]
    return {
        'nuvio': interleave(films, series, NEED_TILES),
        'googletv': ['seed://googletv/%02d.jpg' % i for i in range(12)],
        'ytmusic': ['seed://music/%02d.jpg' % i for i in range(12)],
        'youtube': ['seed://yt/%02d.jpg' % i for i in range(12)],
    }


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def load_state(path=STATE_PATH):
    try:
        state = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    clean = {}
    for cover in COVERS:
        rows = state.get(cover)
        if isinstance(rows, list):
            urls = [row for row in rows if isinstance(row, str) and row]
            if urls:
                clean[cover] = urls
    return clean


def state_refs(state, cover, minimum=MIN_TILES):
    urls = state.get(cover) or []
    if len(urls) < minimum:
        return []
    return list(urls)


# --------------------------------------------------------------------------
# Downloading tiles (index names only)
# --------------------------------------------------------------------------

def atomic_write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix='.' + path.name + '.')
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_tile(tiles_root, cover, index, ref):
    """Download or copy one tile into tiles/<cover>/<NN>.jpg."""
    destination = tile_path(tiles_root, cover, index)
    if ref.startswith('seed://'):
        source = seed_path(ref)
        if not source.is_file():
            raise SourceError('Seed tile is missing')
        data = source.read_bytes()
    elif ref.startswith('https://'):
        data = fetch_bytes(ref)
    else:
        raise ValueError('Tile reference is neither https nor seed://')
    atomic_write_bytes(destination, data)
    return destination


def materialise(refs, cover, tiles_root):
    """Download/copy refs concurrently, indexed by our own fixed names."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(write_tile, tiles_root, cover, index, ref)
                   for index, ref in enumerate(refs)]
        for future in futures:
            future.result()


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def serve_directory(root):
    handler = functools.partial(QuietHandler, directory=str(root))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def render_cover(cover, mark, tiles, staging_root, destination):
    """Render one cover through Chromium at zoom 2.2 and screenshot the element."""
    from playwright.sync_api import sync_playwright

    encoded = urllib.parse.quote(','.join(tiles), safe='')
    # Build the query by hand: urlencode would escape the commas a second time.
    query = 'cover=%s&tiles=%s&mark=%s&z=%s' % (
        urllib.parse.quote(cover, safe=''), encoded,
        urllib.parse.quote(mark, safe=''), EXPORT_ZOOM)

    server, port = serve_directory(staging_root)
    try:
        url = 'http://127.0.0.1:%d/cover.html?%s' % (port, query)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1700, 'height': 2400},
                                        device_scale_factor=1)
                page.goto(url, wait_until='load', timeout=60000)
                page.wait_for_function(
                    '() => document.fonts.status === "loaded" && '
                    'Array.from(document.images).every('
                    'img => img.complete && img.naturalWidth > 0)',
                    timeout=60000)
                page.locator('#cover').screenshot(path=str(destination))
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def stage_template(staging_root):
    staging_root.mkdir(parents=True, exist_ok=True)
    shutil.copy2(TEMPLATE / 'cover.html', staging_root / 'cover.html')
    shutil.copytree(TEMPLATE / 'logos', staging_root / 'logos', dirs_exist_ok=True)
    (staging_root / 'tiles').mkdir(exist_ok=True)


# --------------------------------------------------------------------------
# Validation and publish
# --------------------------------------------------------------------------

def validate_cover(path):
    with Image.open(path) as image:
        size = image.size
        brightness = ImageStat.Stat(image.convert('L')).mean[0]
    if size != COVER_SIZE:
        raise ValueError('Cover has wrong size: %s (expected %s)' % (size, COVER_SIZE))
    if brightness <= MIN_COVER_BRIGHTNESS:
        raise ValueError('Cover is too dark: %.1f' % brightness)
    return brightness


def publish(out_dir, rendered, state, now=None):
    """Validate all four first, then write the manifest and state."""
    means = {}
    for cover in COVERS:
        means[cover] = validate_cover(rendered[cover])

    manifest = make_manifest({cover: rendered[cover] for cover in COVERS}, now=now)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / 'manifest.json'
    atomic_write_bytes(manifest_path,
                       json.dumps(manifest, indent=2).encode('utf-8') + b'\n')
    atomic_write_bytes(STATE_PATH,
                       json.dumps(state, indent=2).encode('utf-8') + b'\n')
    atomic_write_bytes(LAST_RUN_PATH,
                       (datetime.now(timezone.utc)
                        .isoformat(timespec='seconds')
                        .replace('+00:00', 'Z') + '\n').encode('utf-8'))
    return means


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

def gather_online():
    """Return {cover: (refs, labels)} and never raise for one source."""
    api_key = os.environ.get('NUVIO_TMDB_API_KEY', '')
    plan = {}

    try:
        movies = tmdb_trending('movie', api_key)
        shows = tmdb_trending('tv', api_key)
        nuvio, google_tv = pick_tmdb_sets(movies, shows)
        if len(nuvio) >= MIN_TILES:
            plan['nuvio'] = ([item['url'] for item in nuvio],
                             [item['label'] for item in nuvio])
        else:
            print('TMDB: not enough tiles for Nuvio')
        if len(google_tv) >= MIN_TILES:
            plan['googletv'] = ([item['url'] for item in google_tv],
                                [item['label'] for item in google_tv])
        else:
            print('TMDB: not enough tiles for Google TV')
    except Exception as exc:  # noqa: BLE001 - fall back to previous tiles
        print('TMDB: unavailable (' + type(exc).__name__ + '); using fallback')

    albums = []
    try:
        albums = score_albums(apple_rankings())
        print('Apple: %d albums scored' % len(albums))
    except Exception as exc:  # noqa: BLE001 - Deezer can fill alone
        print('Apple: unavailable (' + type(exc).__name__ + ')')
    try:
        deezer = deezer_albums()
        print('Deezer: %d albums' % len(deezer))
    except Exception as exc:  # noqa: BLE001 - Apple can fill alone
        print('Deezer: unavailable (' + type(exc).__name__ + ')')
        deezer = []
    music = fill_albums(albums, deezer)
    if len(music) >= MIN_TILES:
        plan['ytmusic'] = ([item['url'] for item in music],
                           [item['label'] for item in music])
    else:
        print('Music: not enough albums')

    try:
        videos = youtube_chart_tiles()
        plan['youtube'] = ([item['url'] for item in videos],
                           [item['label'] for item in videos])
        print('YouTube: %d videos' % len(videos))
    except Exception as exc:  # noqa: BLE001 - fall back to previous tiles
        print('YouTube: unavailable (' + type(exc).__name__ + '); using fallback')
    return plan


def build(offline=False, out_dir=DEFAULT_OUT):
    state = load_state()
    if offline:
        if not SEED_ROOT.is_dir():
            raise RuntimeError('Offline seed folder is not available')
        refs = {cover: (urls, list(urls))
                for cover, urls in seed_tiles().items()}
        print('Offline: using seed tiles')
    else:
        refs = gather_online()

    plan = {}
    for cover in COVERS:
        if cover in refs:
            urls, labels = refs[cover]
        else:
            urls = state_refs(state, cover)
            labels = urls
        if len(urls) < MIN_TILES:
            raise RuntimeError('Not enough tiles for ' + cover +
                               ' (need at least %d)' % MIN_TILES)
        plan[cover] = (urls, labels)

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix='kitchen-covers-') as temporary:
        staging = Path(temporary)
        stage_template(staging)
        tiles_root = staging / 'tiles'
        rendered = {}

        for cover in COVERS:
            urls, labels = plan[cover]
            materialise(urls, cover, tiles_root)
            local_tiles = ['tiles/%s/%02d.jpg' % (cover, i) for i in range(len(urls))]
            handle, temporary_name = tempfile.mkstemp(prefix='.%s.' % cover,
                                                      suffix='.png', dir=str(out_dir))
            os.close(handle)
            temporary_png = Path(temporary_name)
            try:
                render_cover(cover, _mark_text(cover), local_tiles, staging, temporary_png)
                brightness = validate_cover(temporary_png)
                final = cover_png_path(out_dir, cover)
                os.replace(temporary_png, final)
                rendered[cover] = final
                print('Rendered %s: %.1f mean brightness' % (cover, brightness))
            except BaseException:
                try:
                    temporary_png.unlink()
                except OSError:
                    pass
                raise

        new_state = {cover: plan[cover][0] for cover in COVERS}
        means = publish(out_dir, rendered, new_state)
        for cover in COVERS:
            urls, labels = plan[cover]
            print('%s tiles (%d):' % (cover, len(urls)))
            for label in labels:
                print('  - ' + label)
        return means


MARKS = {
    'nuvio': 'Nuvio',
    'youtube': 'YouTube',
    'ytmusic': 'Music',
    'googletv': 'Google TV',
}


def _mark_text(cover):
    return MARKS[cover]


def main(argv=None):
    parser = argparse.ArgumentParser(description='Build kitchen launcher covers')
    parser.add_argument('--offline', action='store_true',
                        help='use the local seed tiles and skip the network')
    parser.add_argument('--out', metavar='DIR', default=None,
                        help='write covers and manifest here (default kitchen-launcher/covers)')
    args = parser.parse_args(argv)
    out_dir = Path(args.out) if args.out else DEFAULT_OUT
    build(offline=args.offline, out_dir=out_dir)
    print('Published covers and manifest in', out_dir)


if __name__ == '__main__':
    main()
