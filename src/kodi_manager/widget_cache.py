"""Stale-while-revalidate cache for add-on widget rows.

Skins call add-on directories for every widget row each time a hub opens.
Heavy add-ons (POV, for example) spend 1-2 seconds of CPU per call before any
artwork can appear, and every row is requested at once. This module stores the
last listing of each row on disk so a row can be served from a lightweight
plugin call, then refreshed one at a time in the background by the service.

Widget URL:
    plugin://service.kodi.addonadmin/?mode=cached&source=<encoded directory URL>
    [&reload=$INFO[Window(Home).Property(km_widgets)]]

`reload` is ignored by the cache; it only lets the skin reload rows after the
service bumps ``Window(Home).Property(km_widgets)`` with fresh data.

Only stdlib imports at module level: this runs in every widget invocation.
"""
import hashlib
import json
import math
import os
import re
import time
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

try:
    from . import extension
except ImportError:
    import extension

PLUGIN_URL = "plugin://service.kodi.addonadmin/"
RELOAD_PROPERTY = "km_widgets"
RELOAD_INFO = "$INFO[Window(Home).Property(%s)]" % RELOAD_PROPERTY

TTL_PROGRESS = 15 * 60
TTL_DEFAULT = 6 * 3600
TTL_STATIC = 24 * 3600
PRUNE_AFTER = 21 * 86400
MAX_ITEMS = 200
MAX_CAST = 8

FIELDS = ["title", "genre", "year", "rating", "votes", "playcount", "director", "trailer",
          "tagline", "plot", "originaltitle", "lastplayed", "writer", "studio", "mpaa",
          "cast", "country", "imdbnumber", "premiered", "runtime", "firstaired", "season",
          "episode", "showtitle", "thumbnail", "fanart", "art", "resume", "uniqueid",
          "dateadded", "tag"]

_PROGRESS_MODES = {"build_continue_episode", "build_next_episode", "build_in_progress_episode"}
# TMDb Helper (and its Bingie fork) use ?info=... for routes and resolve
# their play items through setResolvedUrl, so those leaves stay playable.
TMDB_HELPERS = {"plugin.video.tmdb.bingie.helper", "plugin.video.themoviedb.helper"}
_PROGRESS_INFOS = {"trakt_ondeck", "trakt_ondeck_unwatched", "trakt_nextepisodes", "trakt_history",
                   "trakt_upnext", "trakt_inprogress", "trakt_watchlist", "trakt_recommendations",
                   "trakt_calendar", "trakt_mostwatched_user"}
_PROGRESS_ACTIONS = {"in_progress_movies", "in_progress_tvshows", "trakt_recommendations",
                     "trakt_watchlist", "trakt_watchlist_lists"}
_STATIC_MODES = {"build_season_list", "build_episode_list"}
_CONTENT = {"build_season_list": "seasons", "build_episode_list": "episodes",
            "build_continue_episode": "episodes", "build_next_episode": "episodes",
            "build_in_progress_episode": "episodes", "build_movie_list": "movies",
            "build_tvshow_list": "tvshows"}
_MEDIA = {"movie", "tvshow", "season", "episode", "musicvideo"}


def validate_source(source):
    """Accept only browseable video add-on directories, never action endpoints (see route_guard)."""
    try:
        from .route_guard import check_directory
    except ImportError:
        from route_guard import check_directory
    return check_directory(source, "Action endpoints cannot be cached")


def strip_skin_reload(source):
    """Drop skin reload counters ($INFO[...]) from a source: the cache has its own."""
    return re.sub(r"&reload=\$INFO\[[^\]]*\]", "", source)


def cache_url(source, reload=True, pages=None, hide_watched=False, exclude_genres=(), full=False):
    """Cached widget URL. ``pages`` reads that many source pages (following the
    add-on's Next page item); ``hide_watched`` drops watched items when shown."""
    params = {"mode": "cached", "source": validate_source(strip_skin_reload(source))}
    if pages:
        params["pages"] = str(_clamp_pages(pages))
    if hide_watched:
        params["hide_watched"] = "true"
    if exclude_genres:
        params["exclude_genres"] = ",".join(normalize_genres(exclude_genres))
    if full:
        params["full"] = "true"
    url = PLUGIN_URL + "?" + urlencode(params)
    return url + "&reload=" + RELOAD_INFO if reload else url


def normalize_genres(values):
    """Bound display preferences; absent metadata never excludes an item."""
    if not isinstance(values, (list, tuple, set)) or len(values) > 16:
        raise ValueError("Genres must be a list of at most 16 names")
    result = set()
    for value in values:
        if not isinstance(value, str) or not value.strip() or len(value) > 64 or "," in value:
            raise ValueError("Invalid genre name")
        result.add(value.strip().casefold())
    return tuple(sorted(result))


def genre_excluded(item, excluded):
    genres = item.get("genre") or []
    if isinstance(genres, str):
        genres = re.split(r"\s*[,/|;]\s*", genres)
    if not isinstance(genres, (list, tuple)):
        return False
    return bool(set(excluded).intersection(g.strip().casefold() for g in genres if isinstance(g, str)))


def source_from_cache_url(url):
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    if parsed.netloc != "service.kodi.addonadmin" or query.get("mode") != ["cached"]:
        return None
    return query.get("source", [None])[0]


MAX_PAGES = 5
_LIST_MODES = {"build_movie_list", "build_tvshow_list", "build_trakt_list"}
POV_NEXT_ART = "special://home/addons/plugin.video.pov/resources/skins/Default/media/item_next.png"


def _clamp_pages(value):
    try:
        return max(1, min(MAX_PAGES, int(value)))
    except (TypeError, ValueError):
        return 1


def is_list_row(source):
    """Movie/show lists with a browseable directory behind the row.

    ``build_*_list`` routes are shared by POV and the Fen family; TMDb Helper
    lists are its widget rows. Other add-ons are recognised from their own
    listing instead (see ``view_more_url``).
    """
    parsed = urlsplit(source)
    query = parse_qs(parsed.query)
    if is_progress(source):
        # Refresh frequency and availability of a full list are independent.
        # Continue watching and next episodes have no matching poster grid.
        route = {key: values[0] for key, values in query.items() if len(values) == 1}
        if parsed.netloc in TMDB_HELPERS and route.get("tmdb_type") in ("movie", "tv"):
            return route.get("info") in ("trakt_history", "trakt_recommendations", "trakt_watchlist")
        if parsed.netloc == "plugin.video.pov" and route.get("mode") in ("build_movie_list", "build_tvshow_list"):
            return route.get("action") in ("trakt_watchlist", "trakt_watchlist_lists", "trakt_recommendations")
        return False
    if query.get("mode", [""])[0] in _LIST_MODES:
        return True
    if parsed.netloc in TMDB_HELPERS:
        return query.get("widget") == ["true"] or query.get("info") == ["trakt_userlist"]
    return False


def default_pages(source):
    """Known list routes show about 20 items per page; read two so rows are not sparse."""
    if is_progress(source) or urlsplit(source).netloc in TMDB_HELPERS:
        return 1
    return 2 if is_list_row(source) else 1


def view_more_url(source, has_more=False):
    """The full, paged listing behind a row, or None for rows without one.

    Known list routes always get one; any other add-on's row gets one when its
    listing offered a further page.
    """
    if not is_list_row(source):
        return source if has_more and not is_progress(source) else None
    parsed = urlsplit(source)
    if parsed.netloc in TMDB_HELPERS:
        pairs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "widget"]
    elif parsed.netloc == "plugin.video.pov" and parse_qs(parsed.query).get("action") == ["trakt_watchlist_lists"]:
        # The recent/random preview always stops at 40, even outside a widget.
        # Use the standard watchlist directory with the user's display settings.
        pairs = [(k, "trakt_watchlist" if k == "action" else v)
                 for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "new_page"]
    else:
        return source
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(pairs), ""))


def row_options(query):
    """(pages, hide_watched) from a cached widget URL's query."""
    source = query.get("source", [""])[0]
    pages = query.get("pages", [None])[0]
    pages = _clamp_pages(pages) if pages else default_pages(source)
    return pages, query.get("hide_watched", ["false"])[0] == "true"


def _route(source):
    query = parse_qs(urlsplit(source).query)
    return query.get("mode", [""])[0], query.get("action", [""])[0]


def _extra_progress_modes():
    """Progress ``mode`` values a private extension adds (WIDGET_PROGRESS_MODES)."""
    modes = extension.attr("WIDGET_PROGRESS_MODES", ())
    return {str(mode) for mode in modes} if isinstance(modes, (list, tuple, set, frozenset)) else set()


def _extra_playable_modes(addon_id):
    """Playable leaf ``mode`` values a private extension declares for one add-on, or None."""
    table = extension.attr("WIDGET_PLAYABLE_MODES", {})
    modes = table.get(addon_id) if isinstance(table, dict) else None
    return {str(mode) for mode in modes} if isinstance(modes, (list, tuple, set, frozenset)) else None


def is_progress(source):
    mode, action = _route(source)
    info = parse_qs(urlsplit(source).query).get("info", [""])[0]
    return (mode in _PROGRESS_MODES or action in _PROGRESS_ACTIONS or info in _PROGRESS_INFOS
            or (bool(mode) and mode in _extra_progress_modes()))


def helper_item(item, source):
    """Rebuild the ListItem properties TMDb Helper sets but JSON-RPC drops.

    Returns (properties, playable). TMDb Helper exposes every unique id as
    ``<name>_id``, every item URL parameter as ``item.<name>``, the source's
    ``widget`` flag, and marks ``info=play`` leaves playable (it resolves them
    with setResolvedUrl unless its "only resolve strm" option is on).

    Leaves of an add-on listed in the private extension's WIDGET_PLAYABLE_MODES
    are playable when their ``mode`` is one of its modes, and get no properties.
    """
    item_url = urlsplit(item.get("file", ""))
    playable_modes = _extra_playable_modes(item_url.netloc) if item_url.netloc else None
    if playable_modes is not None:
        return {}, parse_qs(item_url.query).get("mode", [""])[0] in playable_modes
    if urlsplit(source).netloc not in TMDB_HELPERS:
        return {}, False
    props = {"%s_id" % k: str(v) for k, v in (item.get("uniqueid") or {}).items() if k and v}
    query = parse_qs(urlsplit(item.get("file", "")).query)
    for key, values in query.items():
        if key and values and values[0]:
            props["item." + key] = values[0]
    if query.get("tmdb_type"):
        props["item.type"] = query["tmdb_type"][0]
    widget = parse_qs(urlsplit(source).query).get("widget")
    if widget:
        props["widget"] = widget[0]
    playable = urlsplit(item.get("file", "")).netloc in TMDB_HELPERS and query.get("info") == ["play"]
    return props, playable


def ttl_for(source):
    if is_progress(source):
        return TTL_PROGRESS
    return TTL_STATIC if _route(source)[0] in _STATIC_MODES else TTL_DEFAULT


def cache_key(source):
    return hashlib.sha1(source.encode("utf-8")).hexdigest()[:24]


def content_for(source, files):
    content = _CONTENT.get(_route(source)[0])
    if content:
        return content
    kinds = {media_type(item) for item in files}
    if len(kinds) == 1:
        return {"movie": "movies", "tvshow": "tvshows", "season": "seasons",
                "episode": "episodes", "musicvideo": "musicvideos"}.get(kinds.pop() or "", "videos")
    return "videos"


def media_type(item, content=None):
    kind = item.get("type")
    if kind in _MEDIA:
        return kind
    season, episode = item.get("season", -1), item.get("episode", -1)
    if isinstance(episode, int) and episode > 0:
        return "episode"
    if isinstance(season, int) and season >= 0 and item.get("filetype") == "directory":
        return "season"
    return {"movies": "movie", "tvshows": "tvshow", "seasons": "season", "episodes": "episode"}.get(content or "")


def _next_page(item):
    label = re.sub(r"\[/?(?:COLOR[^\]]*|B|I)\]", "", str(item.get("label", "")), flags=re.I).strip()
    return item.get("filetype") == "directory" and bool(re.match(r"next\s+page", label, re.I))


def _unwrap_image(value):
    if not isinstance(value, str):
        return ""
    if value.startswith("image://"):
        return unquote(value[8:]).rstrip("/")
    return value


def _artwork(item):
    art = item.get("art")
    if not isinstance(art, dict):
        return {}
    return {key: _unwrap_image(value) for key, value in art.items() if isinstance(value, str) and value}


def normalise(files):
    out = []
    for item in files:
        if (not isinstance(item, dict) or not isinstance(item.get("file"), str)
                or not item["file"].strip() or _next_page(item)):
            continue
        item = dict(item)
        art = _artwork(item)
        for key in ("thumbnail", "fanart"):
            image = _unwrap_image(item.pop(key, None))
            if image:
                art.setdefault("thumb" if key == "thumbnail" else key, image)
        item["art"] = art
        if isinstance(item.get("cast"), list):
            item["cast"] = [dict(c, thumbnail=_unwrap_image(c.get("thumbnail")))
                            for c in item["cast"][:MAX_CAST] if isinstance(c, dict)]
        out.append({k: v for k, v in item.items() if v not in (None, "", [], {})})
        if len(out) >= MAX_ITEMS:
            break
    return out


def _next_page_url(source, current, item):
    """Accept only the same add-on route on a later page."""
    path = item.get("file")
    if not isinstance(path, str):
        return None
    try:
        validate_source(path)
    except ValueError:
        return None
    want, got = urlsplit(source), urlsplit(path)
    wq, gq = parse_qs(want.query), parse_qs(got.query)
    if got.netloc != want.netloc or path == current:
        return None
    for key in ("mode", "action", "info"):
        if wq.get(key) != gq.get(key):
            return None
    return path if gq.get("new_page") or gq.get("page") else None


def fetch(jsonrpc, source, pages=1):
    """Read the source directory through Kodi JSON-RPC. Raises on any failure."""
    return fetch_listing(jsonrpc, source, pages)[0]


def fetch_listing(jsonrpc, source, pages=1):
    """Read up to ``pages`` pages. Returns (items, has_more, next_page_art).

    Follows the add-on's own Next page item; any failed page raises so a
    partial refresh cannot replace the last complete listing. ``has_more`` says the add-on offered another page.
    """
    current, out, more, art = validate_source(source), [], False, None
    seen, visited = set(), set()
    for _page in range(_clamp_pages(pages)):
        visited.add(current)
        reply = jsonrpc("Files.GetDirectory", {"directory": current, "media": "video", "properties": FIELDS})
        if not isinstance(reply, dict) or reply.get("error") or not isinstance(reply.get("result"), dict):
            raise ValueError("Source directory could not be read")
        result = reply["result"]
        limits = result.get("limits")
        total = limits.get("total") if isinstance(limits, dict) else None
        # Kodi can omit files on a confirmed zero-result listing. Treat a
        # malformed page as a failed refresh, never as "finished watching".
        files = result.get("files", [] if total == 0 else None)
        if not isinstance(files, list):
            raise ValueError("Invalid source directory listing")
        # No JSON-RPC limits were requested, so this count covers the whole
        # directory, including any Next page entry supplied by the add-on.
        if total is not None and (type(total) is not int or total != len(files)):
            raise ValueError("Inconsistent source directory count")
        page = normalise(files)
        nxt = [item for item in files if isinstance(item, dict) and _next_page(item)]
        current = _next_page_url(source, current, nxt[0]) if len(nxt) == 1 else None
        if current in visited:
            raise ValueError("Circular source directory pagination")
        if files and not page and not current:
            raise ValueError("Source directory has no usable entries")
        for item in page:
            if item["file"] not in seen:
                seen.add(item["file"])
                out.append(item)
        more = bool(current)
        if nxt and not art:
            item_art = _artwork(nxt[0])
            art = item_art.get("thumb") or item_art.get("icon") or _unwrap_image(nxt[0].get("thumbnail")) or None
        if not current or len(out) >= MAX_ITEMS:
            break
    return out[:MAX_ITEMS], more, art


def preview_items(files, limit=6):
    """A few titles and HTTPS poster URLs from a cached listing, for the dashboard's row cards."""
    out = []
    for item in files if isinstance(files, list) else []:
        if not isinstance(item, dict):
            continue
        art = item.get("art")
        if not isinstance(art, dict):
            art = {}
        poster = next((v for v in (art.get("poster"), art.get("thumb")) if isinstance(v, str) and v.startswith("https://") and len(v) <= 600), "")
        title = re.sub(r"\[/?(?:COLOR[^\]]*|B|I)\]", "", str(item.get("title") or item.get("label") or ""), flags=re.I).strip()[:80]
        if title or poster:
            out.append({"title": title, "poster": poster})
        if len(out) >= limit:
            break
    return out


def _digest(files):
    return hashlib.sha1(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()


class WidgetCache:
    def __init__(self, root):
        self.root = root
        self.entries = os.path.join(root, "entries")
        self.queue = os.path.join(root, "queue")
        self.queued_pages = {}
        self.health_dir = os.path.join(root, "health")

    def _write(self, path, data, fsync=True):
        try:
            from .fsutil import atomic_write_json
        except ImportError:
            from fsutil import atomic_write_json
        atomic_write_json(path, data, fsync=fsync, separators=(",", ":"))

    def entry_path(self, source):
        return os.path.join(self.entries, cache_key(source) + ".json")

    def load(self, source):
        try:
            with open(self.entry_path(source), encoding="utf-8") as fh:
                entry = json.load(fh)
        except (OSError, ValueError):
            return None
        return entry if isinstance(entry, dict) and entry.get("source") == source and isinstance(entry.get("files"), list) else None

    def save(self, source, files, now=None, pages=1, more=False, next_art=None, used_at=None):
        """Store a listing. Returns True when it differs from the previous one.

        ``used_at`` records a use (serve() passes it when the skin asked for the
        row). Otherwise a refresh is not a use: the last time the row was shown is
        kept so rows the skin no longer requests stop refreshing and are pruned. A
        first listing without ``used_at`` counts as used now: its job came from
        serve() (prune() drops the queued jobs of the entries it removes).
        """
        now = time.time() if now is None else now
        old = self.load(source)
        digest = _digest(files)
        if used_at is None:
            used_at = now if old is None else self.used_at(old, self._mtime(self.entry_path(source)))
        self._write(self.entry_path(source), {"source": source, "fetched_at": now, "used_at": used_at,
                                              "digest": digest,
                                              "pages": _clamp_pages(pages), "more": bool(more),
                                              "next_art": next_art,
                                              "content": content_for(source, files), "files": files})
        self.record_success(source)
        return (old is None or old.get("digest") != digest or bool(old.get("more")) != bool(more)
                or old.get("next_art") != next_art)

    def health(self, source):
        try:
            with open(os.path.join(self.health_dir, cache_key(source) + ".json"), encoding="utf-8") as fh:
                value = json.load(fh)
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def record_failure(self, source, now, reason="unavailable"):
        previous = self.health(source)
        failures = min(20, int(previous.get("failures", 0)) + 1)
        # The health file contains no provider URL, token, title or raw exception.
        self._write(os.path.join(self.health_dir, cache_key(source) + ".json"), {
            "failures": failures, "last_failure": now, "reason": reason,
            "retry_at": now + min(3600, 60 * 2 ** min(failures - 1, 6))}, fsync=False)

    def record_success(self, source):
        try:
            os.remove(os.path.join(self.health_dir, cache_key(source) + ".json"))
        except FileNotFoundError:
            pass

    def retry_ready(self, source, now):
        return now >= float(self.health(source).get("retry_at", 0))

    def is_stale(self, entry, now=None):
        now = time.time() if now is None else now
        return now - float(entry.get("fetched_at", 0)) > ttl_for(entry["source"])

    @staticmethod
    def _mtime(path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0

    @staticmethod
    def used_at(entry, mtime=0.0):
        """Last time a row was shown. Entries written before ``used_at`` existed
        fall back to the file mtime / fetch time."""
        try:
            return float(entry["used_at"])
        except (KeyError, TypeError, ValueError):
            return max(float(mtime or 0), float(entry.get("fetched_at", 0) or 0))

    def touch(self, source, now=None, entry=None):
        """Record use in the entry's ``used_at`` at most once a day."""
        path = self.entry_path(source)
        now = time.time() if now is None else now
        entry = self.load(source) if entry is None else entry
        if not entry or ("used_at" in entry and now - self.used_at(entry) <= 86400):
            return
        try:
            # Re-read right before writing so a refresh saved since serve() loaded the entry is kept.
            data = dict(self.load(source) or entry, used_at=now)
            data["files"] = data.pop("files", [])  # Keep the listing last (see metrics._entry_glance).
            self._write(path, data, fsync=False)
        except OSError:
            pass

    def request(self, source, priority=False, pages=None):
        path = os.path.join(self.queue, cache_key(source) + ".json")
        if priority or pages or not os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    previous = json.load(fh)
            except (OSError, ValueError):
                previous = {}
            job = {"source": source, "priority": bool(priority or previous.get("priority")),
                   "at": previous.get("at", time.time())}
            pages = max(pages or 1, previous.get("pages", 1))
            if pages:
                job["pages"] = _clamp_pages(pages)
            self._write(path, job, fsync=False)  # A lost job is re-queued by the next sweep.

    def pages_for(self, source):
        """Pages to read when refreshing: whatever a row asked for, at least the default."""
        entry = self.load(source) or {}
        return max(self.queued_pages.get(source, 1), _clamp_pages(entry.get("pages", 1)), default_pages(source))

    def take_queue(self, limit=None, ready=None):
        """Claim eligible jobs in priority order; leave unselected files untouched."""
        try:
            names = [n for n in os.listdir(self.queue) if n.endswith(".json")]
        except OSError:
            return []
        jobs = []
        for name in names:
            path = os.path.join(self.queue, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    job = json.load(fh)
                if not isinstance(job, dict) or not isinstance(job.get("source"), str):
                    raise ValueError("Invalid queued job")
                jobs.append((job, path))
            except (OSError, ValueError):
                try:
                    os.remove(path)
                except OSError:
                    pass
        jobs.sort(key=lambda pair: (not pair[0].get("priority"), pair[0].get("at", 0)))
        seen, out = set(), []
        for job, path in jobs:
            source = job["source"]
            if source in seen or (ready is not None and not ready(source)):
                continue
            if limit is not None and len(out) >= limit:
                break
            try:
                os.remove(path)
            except OSError:
                continue
            if job.get("pages"):
                self.queued_pages[source] = max(self.queued_pages.get(source, 1), _clamp_pages(job["pages"]))
            seen.add(source)
            out.append(source)
        return out

    def all_entries(self):
        try:
            names = sorted(n for n in os.listdir(self.entries) if n.endswith(".json"))
        except OSError:
            return []
        out = []
        for name in names:
            path = os.path.join(self.entries, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    entry = json.load(fh)
                if not isinstance(entry, dict) or not isinstance(entry.get("source"), str):
                    continue
                entry["_used_at"] = self.used_at(entry, os.path.getmtime(path))
            except (OSError, ValueError, TypeError):
                continue
            out.append(entry)
        return out

    def queue_stale(self, now=None, progress_only=False, everything=False):
        now = time.time() if now is None else now
        count = 0
        for entry in self.all_entries():
            if now - entry["_used_at"] > PRUNE_AFTER:
                continue  # No longer shown by the skin: let prune() drop it instead of refreshing.
            progress = is_progress(entry["source"])
            if progress_only and not progress:
                continue
            if everything or progress_only or self.is_stale(entry, now):
                self.request(entry["source"], priority=progress)
                count += 1
        return count

    def prune(self, now=None):
        now = time.time() if now is None else now
        removed = 0
        for entry in self.all_entries():
            if now - entry["_used_at"] > PRUNE_AFTER:
                try:
                    os.remove(self.entry_path(entry["source"]))
                    removed += 1
                except OSError:
                    pass
                try:
                    # A job queued before the row went unused must not recreate it as freshly used.
                    os.remove(os.path.join(self.queue, cache_key(entry["source"]) + ".json"))
                except OSError:
                    pass
        return removed

    def status(self, now=None):
        now = time.time() if now is None else now
        rows = []
        for entry in self.all_entries():
            rows.append({"source": entry["source"], "items": len(entry.get("files", [])),
                         "fetched_at": int(float(entry.get("fetched_at", 0) or 0)),
                         "preview": preview_items(entry.get("files", [])),
                         "age_seconds": int(now - float(entry.get("fetched_at", 0))),
                         "stale": self.is_stale(entry, now), "progress": is_progress(entry["source"]),
                         "health": self.health(entry["source"])})
        try:
            queued = len([n for n in os.listdir(self.queue) if n.endswith(".json")])
        except OSError:
            queued = 0
        return {"root": self.root, "entries": rows, "queued": queued}


_INFO_KEYS = {"title": "title", "year": "year", "mpaa": "mpaa", "plot": "plot", "tagline": "tagline",
              "originaltitle": "originaltitle", "imdbnumber": "imdbnumber", "premiered": "premiered",
              "firstaired": "aired", "trailer": "trailer", "lastplayed": "lastplayed",
              "dateadded": "dateadded", "playcount": "playcount", "showtitle": "tvshowtitle",
              "runtime": "duration", "genre": "genre", "director": "director", "writer": "writer",
              "studio": "studio", "country": "country", "tag": "tag"}


def _positive_number(value):
    if isinstance(value, bool):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(number) or number <= 0:
        return 0
    # Legacy Kodi stores integer seconds as strings such as "30".
    return int(number) if number.is_integer() else number


def _set_info(xbmc, li, item, kind, resume):
    """JSON-RPC item fields to ListItem metadata on Kodi 19 and 20+ (see kodi_compat)."""
    try:
        from .kodi_compat import set_video_info
    except ImportError:
        from kodi_compat import set_video_info
    info = {label: item[key] for key, label in _INFO_KEYS.items() if key in item}
    for key in ("season", "episode"):
        if isinstance(item.get(key), int) and item[key] >= 0:
            info[key] = item[key]
    if kind:
        info["mediatype"] = kind
    rating = votes = None
    if item.get("rating"):
        try:
            rating = float(item["rating"])
            votes = int(str(item.get("votes", 0)).replace(",", "") or 0)
        except (TypeError, ValueError):
            rating = None
    unique_ids = item.get("uniqueid") if isinstance(item.get("uniqueid"), dict) else None
    set_video_info(li, info, resume=resume, unique_ids=unique_ids, default_id="tmdb",
                   rating=rating, votes=votes or 0, cast=item.get("cast") if isinstance(item.get("cast"), list) else None,
                   actor=getattr(xbmc, "Actor", None))


def render(xbmc, xbmcgui, xbmcplugin, handle, entry, today=None, helper_playable=True,
           hide_watched=False, view_more=None, limit=0, view_more_art=None, exclude_genres=()):
    content = entry.get("content") or content_for(entry["source"], entry["files"])
    xbmcplugin.setContent(handle, content)
    today = today or time.strftime("%Y-%m-%d")
    try:
        from .item_actions import item_actions
    except ImportError:
        from item_actions import item_actions
    items = []
    for item in entry["files"]:
        if genre_excluded(item, exclude_genres):
            continue
        if hide_watched and _positive_number(item.get("playcount")) > 0:
            continue
        url = item["file"]
        folder = item.get("filetype") == "directory"
        kind = media_type(item, content)
        li = xbmcgui.ListItem(label=item.get("label") or item.get("title") or "", path=url, offscreen=True)
        point = item.get("resume")
        resume = {key: _positive_number(point.get(key)) for key in ("position", "total")} if isinstance(point, dict) else {}
        _set_info(xbmc, li, item, kind, resume)
        li.setArt(item.get("art") or {})
        props, context = item_actions(item, kind, entry["source"])
        extra, playable = helper_item(item, entry["source"])
        playable = playable and helper_playable
        props.update(extra)
        if resume.get("position") and resume.get("total"):
            props["watchedprogress"] = str(int(100 * min(1, resume["position"] / resume["total"])))
        if str(item.get("lastplayed", ""))[:10] == today:
            props["km_watched_today"] = "true"
        if props:
            li.setProperties(props)
        if context:
            li.addContextMenuItems(context)
        # Like the source add-on: folders browse; POV leaves run POV's own play
        # route (never playable); TMDb Helper play leaves resolve a URL.
        if playable and not folder:
            li.setProperty("IsPlayable", "true")
        items.append((url, li, folder))
    if view_more and limit > 1 and len(items) > limit - 1:
        # The skin shows at most ``limit`` items: keep room for View more.
        items = items[:limit - 1]
    if view_more and (items or entry.get("more")):
        li = xbmcgui.ListItem(label="View more", path=view_more, offscreen=True)
        art = view_more_art or (POV_NEXT_ART if urlsplit(view_more).netloc == "plugin.video.pov" else "DefaultFolder.png")
        li.setArt({"thumb": art, "poster": art, "icon": art})
        li.setProperties({"specialsort": "bottom", "km_view_more": "true"})
        items.append((view_more, li, True))
    xbmcplugin.addDirectoryItems(handle, items, len(items))
    xbmcplugin.endOfDirectory(handle, succeeded=True, cacheToDisc=False)


def helper_resolves(source):
    """TMDb Helper marks play items playable unless "only resolve strm" is on."""
    helper = urlsplit(source).netloc
    if helper not in TMDB_HELPERS:
        return True
    try:
        import xbmcaddon
        return xbmcaddon.Addon(helper).getSetting("only_resolve_strm") != "true"
    except Exception:
        return True


def skin_widget_limit(xbmc, configured=0):
    """Most items a skin shows in one row (0 = no known limit).

    The "Row item limit" setting wins; otherwise use Bingie's
    Skin.String(WidgetsGlobalLimit) when the skin defines it.
    """
    try:
        if int(configured or 0) > 0:
            return int(configured)
    except (TypeError, ValueError):
        pass
    try:
        return int(xbmc.getInfoLabel("Skin.String(WidgetsGlobalLimit)") or 0)
    except (ValueError, TypeError, AttributeError):
        return 0


def configured_row_limit():
    try:
        import xbmcaddon
        return int(xbmcaddon.Addon("service.kodi.addonadmin").getSetting("widget_row_limit") or 0)
    except Exception:
        return 0


def jsonrpc_via(xbmc):
    def call(method, params=None):
        return json.loads(xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})))
    return call


def cache_root(xbmcvfs):
    return xbmcvfs.translatePath("special://profile/addon_data/service.kodi.addonadmin/widget_cache")


def serve(argv, xbmc, xbmcgui, xbmcplugin, xbmcvfs):
    handle = int(argv[1])
    cache = source = None
    try:
        query = parse_qs(argv[2].lstrip("?"))
        source = validate_source(query.get("source", [""])[0])
        pages, hide_watched = row_options(query)
        excluded = normalize_genres(query.get("exclude_genres", [""])[0].split(",")) if query.get("exclude_genres") else ()
        full = query.get("full") == ["true"]
        cache = WidgetCache(cache_root(xbmcvfs))
        entry = cache.load(source)
        if entry is None:
            files, more, next_art = fetch_listing(jsonrpc_via(xbmc), source, pages)
            entry = {"source": source, "files": files, "content": content_for(source, files),
                     "more": more, "next_art": next_art}
            try:
                cache.save(source, files, pages=pages, more=more, next_art=next_art, used_at=time.time())
            except OSError:
                pass
        else:
            if _clamp_pages(entry.get("pages", 1)) < pages:
                cache.request(source, priority=True, pages=pages)
            elif cache.is_stale(entry):
                cache.request(source, priority=True)
            cache.touch(source, entry=entry)
        more = view_more_url(source, bool(entry.get("more")))
        if excluded and not full:
            more = cache_url(source, reload=False, pages=pages, hide_watched=hide_watched,
                             exclude_genres=excluded, full=True)
        elif full and not entry.get("more"):
            more = None
        render(xbmc, xbmcgui, xbmcplugin, handle, entry, helper_playable=helper_resolves(source),
               hide_watched=hide_watched, view_more=more,
               limit=0 if full else skin_widget_limit(xbmc, configured_row_limit()),
               view_more_art=entry.get("next_art"), exclude_genres=excluded)
    except Exception as exc:
        if cache is not None and source is not None:
            try:
                cache.record_failure(source, time.time())
                cache.request(source, priority=True)
            except OSError:
                pass
        xbmc.log("Kodi Manager widget cache: %s" % type(exc).__name__, xbmc.LOGWARNING)
        xbmcplugin.endOfDirectory(handle, succeeded=False, cacheToDisc=False)


def __getattr__(name):
    """``Refresher`` moved to widget_refresher.py (service side); it is still importable from here."""
    if name == "Refresher":
        try:
            from .widget_refresher import Refresher
        except ImportError:
            from widget_refresher import Refresher
        return Refresher
    raise AttributeError("module %r has no attribute %r" % (__name__, name))
