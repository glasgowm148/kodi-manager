"""Widget cache: stale-while-revalidate rows served without calling the source add-on."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "kodi_manager"))
import widget_cache as wc  # noqa: E402
import widget_plugin  # noqa: E402

MOVIES = "plugin://plugin.video.pov/?mode=build_movie_list&action=tmdb_media_discover&name=Hidden+gems"
CONTINUE = "plugin://plugin.video.pov/?mode=build_continue_episode"
SEASONS = "plugin://plugin.video.pov/?mode=build_season_list&tmdb_id=82728"


def listing(*titles, extra=None):
    files = [{"label": t, "title": t, "file": "plugin://plugin.video.pov/?mode=playback.media&tmdb_id=%d" % (i + 1),
              "filetype": "file", "type": "movie", "year": 2001, "rating": 7.5, "votes": "1,234",
              "art": {"poster": "image://https%3a%2f%2fimage.tmdb.org%2fp%2fw780%2fa.jpg/"},
              "uniqueid": {"tmdb": str(i + 1), "imdb": "tt%d" % i},
              "resume": {"position": 0, "total": 0}, "cast": [{"name": "A%d" % n, "role": "R", "order": n} for n in range(12)]}
             for i, t in enumerate(titles)]
    files.append({"label": "Next Page >>", "file": MOVIES + "&new_page=2", "filetype": "directory"})
    return {"result": {"files": files + (extra or [])}}


class FakeRPC:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self, method, params=None):
        self.calls.append((method, params))
        return self.reply


@pytest.mark.parametrize("source", [MOVIES, CONTINUE, SEASONS,
                                    "plugin://plugin.video.pov/?mode=build_trakt_list&slug=little-favourites&list_type=my_lists"])
def test_directory_sources_are_accepted(source):
    assert wc.validate_source(source) == source


@pytest.mark.parametrize("source", ["plugin://plugin.video.pov/?mode=playback.media&tmdb_id=1",
                                    "plugin://plugin.video.pov/?mode=mark_as_watched_unwatched_movie",
                                    "plugin://plugin.video.pov/?mode=manager_watchlist",
                                    "plugin://script.module.x/?mode=build_list", "http://example.com/", ""])
def test_action_and_foreign_sources_are_rejected(source):
    with pytest.raises(ValueError):
        wc.validate_source(source)


def test_cache_url_round_trip_ignores_reload():
    url = wc.cache_url(MOVIES)
    assert url.endswith("&reload=$INFO[Window(Home).Property(km_widgets)]")
    assert wc.source_from_cache_url(url) == MOVIES
    assert parse_qs(urlsplit(url).query)["mode"] == ["cached"]


def test_ttls_follow_row_kind():
    assert wc.ttl_for(CONTINUE) == wc.TTL_PROGRESS
    assert wc.ttl_for("plugin://plugin.video.pov/?mode=build_movie_list&action=in_progress_movies") == wc.TTL_PROGRESS
    assert wc.ttl_for(SEASONS) == wc.TTL_STATIC
    assert wc.ttl_for(MOVIES) == wc.TTL_DEFAULT


def test_fetch_normalises_listing():
    rpc = FakeRPC(listing("Up", "Coco"))
    files = wc.fetch(rpc, MOVIES)
    assert [f["label"] for f in files] == ["Up", "Coco"]  # next-page control dropped
    assert files[0]["art"]["poster"] == "https://image.tmdb.org/p/w780/a.jpg"
    assert len(files[0]["cast"]) == wc.MAX_CAST
    assert "resume" not in files[0] or files[0]["resume"]
    method, params = rpc.calls[0]
    assert method == "Files.GetDirectory" and params["directory"] == MOVIES and "uniqueid" in params["properties"]


def test_bad_optional_metadata_does_not_hide_playable_entries_or_repeat_a_title():
    reply = listing("First", "Second")
    files = reply["result"]["files"]
    files[0].update(art=["invalid"], cast=[None, {"name": "Actor"}])
    files[1].update(art={"poster": ["invalid"], "thumb": "https://example.org/thumb"})
    files[-1]["art"] = "invalid"
    files.insert(1, files[0])
    rows, more, art = wc.fetch_listing(FakeRPC(reply), MOVIES)
    assert [row["label"] for row in rows] == ["First", "Second"]
    assert rows[0]["cast"][0]["name"] == "Actor"
    assert rows[1]["art"] == {"thumb": "https://example.org/thumb"}
    assert more and art is None


def test_fetch_raises_on_error_so_old_cache_survives():
    with pytest.raises(ValueError):
        wc.fetch(FakeRPC({"error": {"code": -32602}}), MOVIES)


def test_save_load_and_change_detection(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    files = wc.fetch(FakeRPC(listing("Up")), MOVIES)
    assert cache.save(MOVIES, files, now=100) is True
    assert cache.save(MOVIES, files, now=200) is False
    entry = cache.load(MOVIES)
    assert entry["fetched_at"] == 200 and entry["content"] == "movies"
    assert cache.save(MOVIES, wc.fetch(FakeRPC(listing("Up", "Coco")), MOVIES), now=300) is True
    assert cache.load(CONTINUE) is None


def test_corrupt_or_mismatched_entry_is_a_miss(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    os.makedirs(cache.entries)
    Path(cache.entry_path(MOVIES)).write_text("{bad")
    assert cache.load(MOVIES) is None
    Path(cache.entry_path(MOVIES)).write_text(json.dumps({"source": CONTINUE, "files": []}))
    assert cache.load(MOVIES) is None


def test_staleness_and_queue_priority(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    cache.save(CONTINUE, [], now=0)
    cache.save(SEASONS, [], now=wc.TTL_STATIC)
    assert cache.queue_stale(now=wc.TTL_DEFAULT + 1) == 2
    assert cache.take_queue() == [CONTINUE, MOVIES]
    assert cache.take_queue() == []
    cache.request(MOVIES)
    cache.request(MOVIES)
    assert cache.take_queue() == [MOVIES]


def test_prune_removes_unused_rows(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    os.utime(cache.entry_path(MOVIES), (0, 0))
    cache.save(CONTINUE, [], now=wc.PRUNE_AFTER)
    assert cache.prune(now=wc.PRUNE_AFTER + 10) == 1
    assert cache.load(MOVIES) is None and cache.load(CONTINUE) is not None


def test_refreshes_do_not_keep_an_unshown_row_alive(tmp_path):
    """A row removed from the skin is refreshed only until PRUNE_AFTER, then pruned."""
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    now = 0
    while now <= wc.PRUNE_AFTER:
        now += wc.TTL_DEFAULT + 1
        assert cache.queue_stale(now=now) == (0 if now > wc.PRUNE_AFTER else 1)
        if cache.take_queue():
            cache.save(MOVIES, [{"label": "Up", "file": "x"}], now=now)
    assert cache.load(MOVIES)["used_at"] == 0
    assert cache.prune(now=now) == 1 and cache.load(MOVIES) is None
    assert cache.queue_stale(now=now) == 0


def test_served_row_keeps_refreshing(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    now = 0
    while now <= 2 * wc.PRUNE_AFTER:
        now += wc.TTL_DEFAULT + 1
        cache.touch(MOVIES, now=now)
        assert cache.queue_stale(now=now) == 1
        assert cache.take_queue() == [MOVIES]
        cache.save(MOVIES, [], now=now)
        assert cache.prune(now=now) == 0
    assert now - cache.load(MOVIES)["used_at"] <= 86400


def test_legacy_entry_without_used_at_falls_back_to_mtime(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    os.makedirs(cache.entries)
    path = cache.entry_path(MOVIES)
    Path(path).write_text(json.dumps({"source": MOVIES, "fetched_at": 0, "files": []}))
    os.utime(path, (100, 100))
    assert cache.prune(now=wc.PRUNE_AFTER + 50) == 0
    cache.save(MOVIES, [], now=wc.PRUNE_AFTER)  # A refresh keeps the legacy use time.
    assert cache.load(MOVIES)["used_at"] == 100
    assert cache.prune(now=wc.PRUNE_AFTER + 101) == 1


# Setters InfoTagVideo has on Kodi 20+; Kodi 19's tag has none of them.
KODI20_SETTERS = ("setTitle", "setYear", "setMpaa", "setPlot", "setTagLine", "setOriginalTitle", "setIMDBNumber",
                  "setPremiered", "setFirstAired", "setTrailer", "setLastPlayed", "setDateAdded", "setPlaycount",
                  "setTvShowTitle", "setDuration", "setGenres", "setDirectors", "setWriters", "setStudios",
                  "setCountries", "setTags", "setSeason", "setEpisode", "setMediaType", "setRating",
                  "setUniqueIDs", "setResumePoint", "setCast")


class FakeTag:
    """Kodi 20+ InfoTagVideo: only the real setters exist."""

    def __init__(self):
        self.calls = {}
        for name in KODI20_SETTERS:
            setattr(self, name, (lambda n: lambda *args: self.calls.__setitem__(n, args))(name))


class Kodi19Tag:
    """Kodi 19 InfoTagVideo: getters only."""

    def getTitle(self):
        return ""


class FakeListItem:
    tag_class = FakeTag

    def __init__(self, label="", path="", offscreen=False):
        self.label, self.path, self.tag, self.art, self.props, self.context = label, path, self.tag_class(), {}, {}, []
        self.info, self.unique_ids, self.cast = {}, None, None

    def getVideoInfoTag(self):
        return self.tag

    def setArt(self, art):
        self.art = art

    def setProperties(self, props):
        self.props.update(props)

    def setProperty(self, key, value):
        self.props[key] = value

    def addContextMenuItems(self, items):
        self.context = items


class Kodi19ListItem(FakeListItem):
    tag_class = Kodi19Tag

    def setInfo(self, kind, info):
        assert kind == "video"
        self.info.update(info)

    def setUniqueIDs(self, ids, default=""):
        self.unique_ids = (ids, default)

    def setCast(self, cast):
        self.cast = cast


class FakePlugin:
    def __init__(self):
        self.items, self.content, self.ended = [], None, None

    def setContent(self, handle, content):
        self.content = content

    def addDirectoryItems(self, handle, items, total):
        self.items.extend(items)

    def endOfDirectory(self, handle, succeeded=True, cacheToDisc=True):
        self.ended = succeeded


def kodi_modules(tmp_path, rpc):
    xbmc = SimpleNamespace(executeJSONRPC=lambda req: json.dumps(rpc(json.loads(req)["method"], json.loads(req)["params"])),
                           log=lambda *a: None, LOGWARNING=2, Actor=lambda *a: a)
    return xbmc, SimpleNamespace(ListItem=FakeListItem), FakePlugin(), SimpleNamespace(translatePath=lambda p: str(tmp_path))


def test_render_keeps_source_urls_and_metadata(tmp_path):
    files = wc.fetch(FakeRPC(listing("Up")), MOVIES)
    files[0]["resume"] = {"position": 30, "total": 120}
    plugin = FakePlugin()
    wc.render(SimpleNamespace(Actor=lambda *a: a), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"})
    url, li, folder = plugin.items[0]
    assert url == files[0]["file"] and folder is False and plugin.ended is True
    assert "IsPlayable" not in li.props  # POV plays through its own route
    assert li.props["watchedprogress"] == "25" and li.props["km_tmdb_id"] == "1"
    assert li.tag.calls["setUniqueIDs"][1] == "tmdb"
    assert li.tag.calls["setRating"][:2] == (7.5, 1234)
    assert li.tag.calls["setResumePoint"] == (30.0, 120.0)
    assert li.art["poster"].startswith("https://")


def test_render_on_kodi19_falls_back_to_setinfo(tmp_path):
    files = wc.fetch(FakeRPC(listing("Up")), MOVIES)
    files[0].update(resume={"position": 30, "total": 120}, season=1, episode=2, showtitle="Show",
                    cast=[{"name": "A", "role": "B"}])
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=Kodi19ListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"})
    li = plugin.items[0][1]
    assert li.info["title"] == "Up" and li.info["season"] == 1 and li.info["episode"] == 2
    assert li.info["tvshowtitle"] == "Show" and li.info["mediatype"] == "movie"
    assert li.info["rating"] == 7.5
    assert li.unique_ids[1] == "tmdb"
    assert li.props["ResumeTime"] == "30" and li.props["TotalTime"] == "120"
    assert li.cast[0]["name"] == "A"


def test_render_on_kodi20_never_calls_setinfo():
    files = wc.fetch(FakeRPC(listing("Up")), MOVIES)
    plugin = FakePlugin()
    wc.render(SimpleNamespace(Actor=lambda *a: a), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"})
    li = plugin.items[0][1]
    assert not hasattr(li, "setInfo") and li.tag.calls["setMediaType"] == ("movie",)


def test_serve_miss_fetches_then_hit_skips_source(tmp_path):
    rpc = FakeRPC(listing("Up"))
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, rpc)
    argv = ["plugin://service.kodi.addonadmin/", "1", "?" + wc.cache_url(MOVIES).split("?", 1)[1]]
    wc.serve(argv, xbmc, gui, plugin, vfs)
    # Two pages read (list rows default to 2); one film plus the View more item.
    assert len(rpc.calls) == 2 and len(plugin.items) == 2
    plugin2 = FakePlugin()
    wc.serve(argv, xbmc, gui, plugin2, vfs)
    assert len(rpc.calls) == 2 and len(plugin2.items) == 2 and plugin2.ended is True


def test_serve_stale_hit_queues_refresh(tmp_path):
    rpc = FakeRPC(listing("Up"))
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, rpc)
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(CONTINUE, [], now=0)
    wc.serve(["x", "1", "?mode=cached&source=" + CONTINUE.replace("?", "%3F").replace("=", "%3D")], xbmc, gui, plugin, vfs)
    assert rpc.calls == [] and plugin.ended is True
    assert cache.take_queue() == [CONTINUE]


def test_serve_failure_ends_directory_unsuccessfully(tmp_path):
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, FakeRPC({"error": {}}))
    wc.serve(["x", "1", "?mode=cached&source=plugin%3A%2F%2Fplugin.video.pov%2F%3Fmode%3Dplayback.media"], xbmc, gui, plugin, vfs)
    assert plugin.ended is False and plugin.items == []


def test_plugin_entry_routes_cached_mode_without_addon_index(tmp_path, monkeypatch):
    called = []
    monkeypatch.setitem(sys.modules, "xbmc", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "xbmcgui", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "xbmcplugin", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "xbmcvfs", SimpleNamespace())
    monkeypatch.setattr(wc, "serve", lambda *a: called.append(a[0]))
    widget_plugin.main(["x", "1", "?mode=cached&source=x"])
    assert called == [["x", "1", "?mode=cached&source=x"]]


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_refresher_refreshes_serially_and_bumps_on_change(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    rpc, bumps, clock = FakeRPC(listing("Up")), [], Clock(10 ** 6)
    r = wc.Refresher(cache, rpc, lambda: False, bumps.append, clock=clock)
    r.next_sweep = 0
    assert r.tick() == 1  # first sweep queues the stale row
    assert len(rpc.calls) == 2 and bumps == [str(10 ** 6)]  # two pages
    clock.t += wc.Refresher.BATCH_PAUSE
    cache.request(MOVIES)
    assert r.tick() == 1 and len(bumps) == 1  # unchanged data: no skin reload


def test_refresher_waits_while_playing_and_after_playback_refreshes_progress(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    clock = Clock(1000)
    cache.save(CONTINUE, [], now=clock.t)
    cache.save(MOVIES, [], now=clock.t)
    playing = [True]
    rpc = FakeRPC(listing("Up"))
    r = wc.Refresher(cache, rpc, lambda: playing[0], lambda v: None, clock=clock)
    r.next_sweep = 10 ** 9
    r.playback_stopped()
    clock.t += 10
    assert r.tick() == 0 and rpc.calls == []
    playing[0] = False
    assert r.tick() == 1 and rpc.calls[0][1]["directory"] == CONTINUE
    clock.t += 200
    assert r.tick() == 2


def test_refresher_fetches_nothing_while_unattended_and_catches_up_on_return(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    rpc, clock, away = FakeRPC(listing("Up")), Clock(10 ** 6), [True]
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=clock, is_unattended=lambda: away[0])
    r.next_sweep = 0
    r.playback_stopped()
    for _ in range(3):
        clock.t += 400  # several sweeps and the after-playback refreshes fall due
        assert r.tick() == 0
    assert rpc.calls == []
    away[0] = False
    r.next_sweep = clock.t + 10 ** 6  # the return itself must trigger the catch-up sweep
    assert r.tick() >= 1 and rpc.calls


def test_refresher_treats_a_failing_unattended_check_as_attended(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [], now=0)
    rpc = FakeRPC(listing("Up"))

    def broken():
        raise RuntimeError("no GUI")
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=Clock(10 ** 6), is_unattended=broken)
    r.next_sweep = 0
    assert r.tick() == 1


def test_refresher_keeps_old_rows_when_source_fails(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, [{"label": "Up", "file": "plugin://plugin.video.pov/?x=1"}], now=0)
    r = wc.Refresher(cache, FakeRPC({"error": {}}), lambda: False, lambda v: None, clock=Clock(10 ** 6))
    r.next_sweep = 0
    r.tick()
    assert cache.load(MOVIES)["files"][0]["label"] == "Up"


def test_cache_url_drops_skin_reload_counters_and_watchlists_refresh_fast():
    src = "plugin://plugin.video.pov/?mode=build_movie_list&action=trakt_watchlist&reload=$INFO[Window(Home).Property(widgetreload)]"
    assert wc.source_from_cache_url(wc.cache_url(src)) == "plugin://plugin.video.pov/?mode=build_movie_list&action=trakt_watchlist"
    assert wc.ttl_for(src) == wc.TTL_PROGRESS


TMDB = "plugin://plugin.video.tmdb.bingie.helper/?info=trakt_trending&tmdb_type=movie&widget=true"


def tmdb_item():
    return {"label": "Up", "file": "plugin://plugin.video.tmdb.bingie.helper/?info=play&tmdb_type=movie&tmdb_id=14160",
            "filetype": "file", "type": "movie", "uniqueid": {"tmdb": "14160", "imdb": "tt1049413"}}


def test_tmdb_helper_rows_are_cacheable_and_personal_ones_refresh_fast():
    assert wc.validate_source(TMDB) == TMDB
    assert wc.ttl_for(TMDB) == wc.TTL_DEFAULT
    assert wc.ttl_for("plugin://plugin.video.tmdb.bingie.helper/?info=trakt_ondeck_unwatched&tmdb_type=movie&widget=true") == wc.TTL_PROGRESS
    src = TMDB + "&reload=$INFO[Window(Home).Property(TMDbBingieHelper.Widgets.Reload)]&reload=$INFO[Window(Home).Property(x)]"
    assert wc.source_from_cache_url(wc.cache_url(src)) == TMDB


def test_tmdb_helper_properties_and_playability_are_restored():
    props, playable = wc.helper_item(tmdb_item(), TMDB)
    assert playable is True
    assert props["tmdb_id"] == "14160" and props["imdb_id"] == "tt1049413"
    assert props["item.info"] == "play" and props["item.type"] == "movie" and props["widget"] == "true"
    assert wc.helper_item(tmdb_item(), MOVIES) == ({}, False)
    folder = dict(tmdb_item(), file="plugin://plugin.video.tmdb.bingie.helper/?info=details&tmdb_type=tv&tmdb_id=1")
    assert wc.helper_item(folder, TMDB)[1] is False


def test_render_marks_only_tmdb_play_leaves_playable():
    plugin = FakePlugin()
    pov = {"label": "Coco", "file": "plugin://plugin.video.pov/?mode=playback.media&tmdb_id=2", "filetype": "file", "type": "movie"}
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": TMDB, "files": [tmdb_item()], "content": "movies"})
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": [pov], "content": "movies"})
    tmdb_li, pov_li = plugin.items[0][1], plugin.items[1][1]
    assert tmdb_li.props["IsPlayable"] == "true" and tmdb_li.props["tmdb_id"] == "14160"
    assert "IsPlayable" not in pov_li.props and "tmdb_id" not in pov_li.props


def test_external_reload_property_queues_personal_rows(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    clock = Clock(1000)
    cache.save(CONTINUE, [], now=clock.t)
    cache.save(MOVIES, [], now=clock.t)
    token = ["a"]
    rpc = FakeRPC(listing("Up"))
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=clock, external_reload=lambda: token[0])
    r.next_sweep = 10 ** 9
    assert r.tick() == 0  # first value only primes
    token[0] = "b"
    assert r.tick() == 1 and rpc.calls[0][1]["directory"] == CONTINUE



class PagedRPC:
    """Serves page N of a source with a Next page item until the last page."""

    def __init__(self, pages, fail_on=None):
        self.pages, self.fail_on, self.calls = pages, fail_on, []

    def __call__(self, method, params=None):
        directory = params["directory"]
        self.calls.append(directory)
        page = int(parse_qs(urlsplit(directory).query).get("new_page", ["1"])[0])
        if page == self.fail_on:
            return {"error": {"code": -1}}
        files = [{"label": "Film %d-%d" % (page, i), "file": "plugin://plugin.video.pov/?mode=playback.media&tmdb_id=%d%d" % (page, i),
                  "filetype": "file", "type": "movie", "playcount": i % 2} for i in range(3)]
        if page < self.pages:
            files.append({"label": "[B]Next Page >>[/B]", "filetype": "directory",
                          "file": MOVIES + "&new_page=%d&exit_list_params=x" % (page + 1)})
        return {"result": {"files": files}}


def test_fetch_follows_next_page_up_to_the_requested_pages():
    rpc = PagedRPC(pages=5)
    files = wc.fetch(rpc, MOVIES, pages=3)
    assert [f["label"] for f in files][::3] == ["Film 1-0", "Film 2-0", "Film 3-0"] and len(files) == 9
    assert len(rpc.calls) == 3 and "new_page=3" in rpc.calls[-1]
    assert len(wc.fetch(PagedRPC(pages=1), MOVIES, pages=3)) == 3  # stops on the last page
    with pytest.raises(ValueError):
        wc.fetch(PagedRPC(pages=5, fail_on=2), MOVIES, pages=3)  # do not cache partial success


def test_circular_next_page_cannot_replace_a_complete_listing():
    first = MOVIES + "&new_page=1"

    class Circular(PagedRPC):
        def __call__(self, method, params=None):
            result = super().__call__(method, params)
            if len(self.calls) == 2:
                result["result"]["files"][-1]["file"] = first
            return result

    rpc = Circular(pages=5)
    with pytest.raises(ValueError):
        wc.fetch(rpc, first, pages=4)
    assert len(rpc.calls) == 2


def test_fetch_ignores_next_page_items_to_other_routes():
    class Odd(PagedRPC):
        def __call__(self, method, params=None):
            reply = super().__call__(method, params)
            reply["result"]["files"][-1]["file"] = "plugin://plugin.video.pov/?mode=build_tvshow_list&action=x&new_page=2"
            return reply
    rpc = Odd(pages=3)
    assert len(wc.fetch(rpc, MOVIES, pages=3)) == 3 and len(rpc.calls) == 1


def test_list_rows_get_view_more_and_default_pages():
    assert wc.default_pages(MOVIES) == 2 and wc.default_pages(CONTINUE) == 1 and wc.default_pages(SEASONS) == 1
    assert wc.view_more_url(MOVIES) == MOVIES
    assert wc.view_more_url(CONTINUE) is None and wc.view_more_url(SEASONS) is None
    assert wc.view_more_url(TMDB) == "plugin://plugin.video.tmdb.bingie.helper/?info=trakt_trending&tmdb_type=movie"
    assert wc.view_more_url("plugin://plugin.video.tmdb.bingie.helper/?info=trakt_ondeck_unwatched&tmdb_type=movie&widget=true") is None
    url = wc.cache_url(MOVIES, pages=9, hide_watched=True)
    q = parse_qs(urlsplit(url).query)
    assert wc.row_options(q) == (wc.MAX_PAGES, True)
    assert wc.row_options(parse_qs(urlsplit(wc.cache_url(MOVIES)).query)) == (2, False)


@pytest.mark.parametrize("media", ["movie", "tv"])
@pytest.mark.parametrize("info", ["trakt_history", "trakt_watchlist", "trakt_recommendations"])
def test_personal_helper_rows_open_the_list_and_keep_fast_refresh(info, media):
    directory = f"plugin://plugin.video.tmdb.bingie.helper/?info={info}&tmdb_type={media}&genres=comedy"
    row = directory + "&widget=true"
    assert wc.view_more_url(row) == directory
    assert wc.default_pages(row) == 1 and wc.ttl_for(row) == wc.TTL_PROGRESS


@pytest.mark.parametrize("mode", ["build_movie_list", "build_tvshow_list"])
def test_watchlist_preview_opens_full_directory(mode):
    prefix = f"plugin://plugin.video.pov/?mode={mode}&action="
    source = prefix + "trakt_watchlist_lists&new_page=recent&name=Films+%26+shows"
    directory = prefix + "trakt_watchlist&name=Films+%26+shows"
    assert wc.view_more_url(source) == directory
    for row in (source, directory, prefix + "trakt_recommendations"):
        assert wc.default_pages(row) == 1 and wc.ttl_for(row) == wc.TTL_PROGRESS
        assert wc.view_more_url(row) == (directory if row == source else row)


@pytest.mark.parametrize("row", [
    CONTINUE,
    "plugin://plugin.video.pov/?mode=build_movie_list&action=in_progress_movies",
    "plugin://plugin.video.pov/?mode=build_tvshow_list&action=in_progress_tvshows",
    "plugin://plugin.video.tmdb.bingie.helper/?info=trakt_history&tmdb_type=episode&widget=true",
    "plugin://plugin.video.tmdb.bingie.helper/?info=trakt_ondeck&tmdb_type=tv&widget=true",
    "plugin://plugin.video.other/?mode=build_movie_list&action=trakt_watchlist_lists&new_page=recent",
])
def test_resume_and_unrelated_rows_do_not_gain_personal_list_links(row):
    assert wc.view_more_url(row, has_more=True) is None


def test_render_hides_watched_on_request_and_appends_view_more():
    files = wc.fetch(PagedRPC(pages=1), MOVIES)
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"}, hide_watched=True, view_more=MOVIES)
    labels = [li.label for _, li, _ in plugin.items]
    assert labels == ["Film 1-0", "Film 1-2", "View more"]
    url, li, folder = plugin.items[-1]
    assert url == MOVIES and folder is True and li.props["specialsort"] == "bottom"
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"})
    assert [li.label for _, li, _ in plugin.items] == ["Film 1-0", "Film 1-1", "Film 1-2"]


def test_genre_preferences_roundtrip_without_changing_shared_cache_identity():
    url = wc.cache_url(MOVIES, exclude_genres=[" Family ", "Kids", "family"])
    query = parse_qs(urlsplit(url).query)
    assert query["exclude_genres"] == ["family,kids"]
    assert wc.source_from_cache_url(url) == MOVIES
    for invalid in ("Family", [""], ["Family,Kids"], [None], ["x" * 65]):
        with pytest.raises(ValueError):
            wc.normalize_genres(invalid)


def test_genre_filter_keeps_unclassified_items_and_fills_row_before_limit():
    files = listing("Family film", "Unclassified", "Crime film", "Watched film")["result"]["files"][:-1]
    files[0]["genre"] = "Adventure / Family"
    files[2]["genre"] = ["Crime", None]
    files[3]["playcount"] = 1
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"},
              exclude_genres=("family", "kids"), hide_watched=True, limit=3, view_more=MOVIES)
    assert [li.label for _, li, _ in plugin.items] == ["Unclassified", "Crime film", "View more"]
    assert plugin.items[1][0] == files[2]["file"]


def test_watchlist_reserves_last_slot_even_if_preview_has_no_next_page(tmp_path, monkeypatch):
    row = "plugin://plugin.video.pov/?mode=build_movie_list&action=trakt_watchlist_lists&new_page=recent"
    files = listing(*[f"Film {i}" for i in range(40)])["result"]["files"][:-1]
    rpc = FakeRPC(None)
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, rpc)
    wc.WidgetCache(str(tmp_path)).save(row, files, more=False)
    monkeypatch.setattr(wc, "configured_row_limit", lambda: 40)
    url = wc.cache_url(row, reload=False)
    wc.serve(["x", "1", "?" + urlsplit(url).query], xbmc, gui, plugin, vfs)
    assert len(plugin.items) == 40 and not rpc.calls
    path, item, folder = plugin.items[-1]
    assert folder and item.label == "View more"
    assert path == "plugin://plugin.video.pov/?mode=build_movie_list&action=trakt_watchlist"


def test_filtered_view_more_keeps_preferences_and_shows_entire_cached_list(tmp_path, monkeypatch):
    files = listing("Family", *["Crime %d" % i for i in range(9)])["result"]["files"][:-1]
    files[0]["genre"] = ["Family"]
    rpc = FakeRPC({"result": {"files": files}})
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, rpc)
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, files, more=False)
    monkeypatch.setattr(wc, "configured_row_limit", lambda: 4)
    url = wc.cache_url(MOVIES, exclude_genres=["Family"], hide_watched=True, reload=False)
    wc.serve(["x", "1", "?" + url.split("?", 1)[1]], xbmc, gui, plugin, vfs)
    assert len(plugin.items) == 4 and plugin.items[-1][1].label == "View more"
    more = plugin.items[-1][0]
    assert parse_qs(urlsplit(more).query)["exclude_genres"] == ["family"]
    assert parse_qs(urlsplit(more).query)["hide_watched"] == ["true"]
    plugin.items.clear()
    wc.serve(["x", "1", "?" + more.split("?", 1)[1]], xbmc, gui, plugin, vfs)
    assert [li.label for _, li, _ in plugin.items] == ["Crime %d" % i for i in range(9)]
    assert rpc.calls == []
    assert cache.load(MOVIES)["files"] == files


def test_serve_with_more_pages_than_cached_queues_a_deeper_refresh(tmp_path):
    rpc = PagedRPC(pages=5)
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, rpc)
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, wc.fetch(rpc, MOVIES, 2), pages=2)
    rpc.calls.clear()
    wc.serve(["x", "1", "?" + wc.cache_url(MOVIES, pages=4).split("?", 1)[1]], xbmc, gui, plugin, vfs)
    assert rpc.calls == [] and plugin.ended is True
    assert cache.take_queue() == [MOVIES] and cache.pages_for(MOVIES) == 4
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=Clock(10 ** 6))
    r.next_sweep = 10 ** 9
    cache.request(MOVIES, pages=4)
    assert r.tick() == 1 and len(rpc.calls) == 4 and cache.load(MOVIES)["pages"] == 4


def test_view_more_stays_inside_the_skin_widget_limit():
    files = wc.fetch(PagedRPC(pages=3), MOVIES, pages=3)
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"}, view_more=MOVIES, limit=5)
    assert [li.label for _, li, _ in plugin.items] == ["Film 1-0", "Film 1-1", "Film 1-2", "Film 2-0", "View more"]
    assert wc.skin_widget_limit(SimpleNamespace(getInfoLabel=lambda label: "21")) == 21
    assert wc.skin_widget_limit(SimpleNamespace(getInfoLabel=lambda label: "")) == 0


class _Q:
    def __init__(self):
        self.calls = []
    def queue_stale(self, now, progress_only=False, everything=False):
        self.calls.append("progress" if progress_only else "everything" if everything else "stale")
        return 0
    def prune(self, now):
        return 0
    def take_queue(self, **kwargs):
        return []


def test_refresher_waits_while_kodi_is_busy_and_skips_full_refresh_after_failed_start():
    clock = Clock(10 ** 6)
    cache, busy = _Q(), [True]
    r = wc.Refresher(cache, FakeRPC({}), lambda: False, lambda v: None, clock=clock, is_busy=lambda: busy[0])
    r.playback_started()
    clock.t += 20  # a failed start: stopped after 20 seconds
    r.playback_stopped()
    clock.t += 500
    assert r.tick() == 0 and cache.calls == []  # busy (e.g. POV searching): nothing runs
    busy[0] = False
    r.tick()
    assert "everything" not in cache.calls and "progress" in cache.calls


def test_refresher_rate_limits_full_refreshes():
    clock = Clock(10 ** 6)
    cache = _Q()
    r = wc.Refresher(cache, FakeRPC({}), lambda: False, lambda v: None, clock=clock)
    for _ in range(2):
        r.playback_started()
        clock.t += 300
        r.playback_stopped()
        clock.t += 200
        r.tick()
    assert cache.calls.count("everything") == 1


def test_refresher_treats_busy_errors_as_busy():
    def broken():
        raise RuntimeError("kodi shutting down")
    r = wc.Refresher(_Q(), FakeRPC({}), lambda: False, lambda v: None, clock=Clock(10 ** 6), is_busy=broken)
    assert r.tick() == 0


def test_empty_failed_row_does_not_offer_a_dead_view_more_tile():
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": [], "content": "movies"}, view_more=MOVIES)
    assert plugin.items == []


def test_outage_backoff_retains_listing_and_clears_after_recovery(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    files = wc.fetch(FakeRPC(listing('Existing')), MOVIES)
    cache.save(MOVIES, files, now=100)
    clock = Clock(200)
    cache.request(MOVIES)
    r = wc.Refresher(cache, FakeRPC({'error': {'code': -1}}), lambda: False, lambda v: None, clock=clock)
    assert r.tick() == 0
    assert cache.load(MOVIES)['files'] == files
    assert cache.health(MOVIES)['failures'] == 1
    clock.t += 10
    assert r.tick() == 0
    assert cache.health(MOVIES)['failures'] == 1
    clock.t = 260
    r.jsonrpc = FakeRPC(listing('Recovered'))
    assert r.tick() == 1
    assert cache.health(MOVIES) == {}
    assert cache.load(MOVIES)['files'][0]['label'] == 'Recovered'


def test_silent_empty_discovery_failure_preserves_good_cache(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(MOVIES, wc.fetch(FakeRPC(listing('Existing')), MOVIES), now=100)
    cache.request(MOVIES)
    r = wc.Refresher(cache, FakeRPC({'result': {'files': []}}), lambda: False, lambda v: None, clock=Clock(200))
    assert r.tick() == 0
    assert cache.load(MOVIES)['files'][0]['label'] == 'Existing'
    assert cache.health(MOVIES)['reason'] == 'unexpected_empty'
    # An empty Continue Watching row can legitimately mean everything was watched.
    cache.save(CONTINUE, wc.fetch(FakeRPC(listing('Existing')), CONTINUE), now=100)
    cache.request(CONTINUE)
    r.clock.t += 10
    assert r.tick() == 1
    assert cache.load(CONTINUE)['files'] == []


def test_refresh_batches_preserve_queued_work_and_priority(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    sources = [MOVIES + '&year=%s' % i for i in range(6)]
    for source in sources:
        cache.request(source)
    cache.request(CONTINUE, priority=True)
    clock = Clock(200)
    rpc = FakeRPC({'result': {'files': []}})
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=clock)
    assert r.tick() == 2
    assert rpc.calls[0][1]['directory'] == CONTINUE
    assert cache.status()['queued'] == 5
    assert r.tick() == 0
    clock.t += 10
    assert r.tick() == 2
    assert cache.status()['queued'] == 3


def test_later_page_failure_does_not_replace_complete_cached_row(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    previous = wc.fetch(FakeRPC(listing('Saved A', 'Saved B')), MOVIES)
    cache.save(MOVIES, previous, now=100, pages=2)
    calls = []
    def rpc(method, params):
        calls.append(params)
        return listing('Partial') if len(calls) == 1 else {'error': {'code': -1}}
    cache.request(MOVIES)
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=Clock(200))
    assert r.tick() == 0
    assert cache.load(MOVIES)['files'] == previous
    assert cache.health(MOVIES)['failures'] == 1


def test_cold_failure_is_queued_for_automatic_recovery(tmp_path):
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, FakeRPC({'error': {'code': -1}}))
    wc.serve(['x', '1', '?mode=cached&source=' + wc.urlencode({'source': MOVIES}).split('=', 1)[1]], xbmc, gui, plugin, vfs)
    cache = wc.WidgetCache(str(tmp_path))
    assert plugin.ended is False
    assert cache.load(MOVIES) is None
    assert cache.health(MOVIES)['failures'] == 1
    assert cache.take_queue() == [MOVIES]


def test_bounded_queue_preserves_unselected_jobs_and_skips_backoff(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.request(CONTINUE, priority=True, pages=4)
    cache.request(MOVIES)
    cache.record_failure(CONTINUE, 100)
    path = Path(cache.queue, wc.cache_key(CONTINUE) + ".json")
    original = path.read_bytes()
    assert cache.take_queue(limit=1, ready=lambda source: cache.retry_ready(source, 100)) == [MOVIES]
    assert path.read_bytes() == original
    assert cache.take_queue(limit=1, ready=lambda source: cache.retry_ready(source, 200)) == [CONTINUE]
    assert cache.pages_for(CONTINUE) == 4
    assert cache.take_queue() == []


def test_refresher_does_not_rewrite_unselected_jobs(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    for index in range(30):
        cache.request(MOVIES + "&fixture=" + str(index))
    untouched = {p.name: p.read_bytes() for p in Path(cache.queue).glob("*.json")}
    clock = Clock(100)
    refresher = wc.Refresher(cache, FakeRPC(listing("A")), lambda: False, lambda value: None, clock=clock)
    refresher.next_sweep = 1000
    assert refresher.tick() == 2
    remaining = list(Path(cache.queue).glob("*.json"))
    assert len(remaining) == 28
    assert all(p.read_bytes() == untouched[p.name] for p in remaining)


def test_stopped_refresher_does_not_call_native_quiet_checks(tmp_path):
    calls = []
    refresher = wc.Refresher(wc.WidgetCache(tmp_path), FakeRPC({}),
                             lambda: calls.append('native player'), lambda value: calls.append('native reload'))
    assert refresher.tick(lambda: True) == 0
    assert calls == []


def test_stop_during_listing_preserves_cache_without_native_reload(tmp_path):
    from threading import Event
    cache = wc.WidgetCache(tmp_path)
    cache.save(CONTINUE, listing('Before')['result']['files'], 10 ** 6)
    cache.request(CONTINUE)
    stop, bumps = Event(), []

    def rpc(method, params=None):
        stop.set()
        return listing('After')

    refresher = wc.Refresher(cache, rpc, lambda: False, bumps.append, clock=Clock(10 ** 6))
    assert refresher.tick(stop.is_set) == 0
    assert cache.load(CONTINUE)['files'][0]['label'] == 'Before'
    assert bumps == []


def test_refresher_drops_queued_jobs_of_rows_no_longer_shown(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    cache.save(CONTINUE, [{"label": "A", "file": "x"}], now=0)
    cache.request(CONTINUE, priority=True)  # Queued just before the row went unused.
    rpc = FakeRPC(listing("B"))
    clock = Clock(wc.PRUNE_AFTER + 3600)
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=clock)
    r.next_sweep = 10 ** 12
    r.tick()
    assert rpc.calls == [] and cache.load(CONTINUE)["used_at"] == 0 and cache.status()["queued"] == 0
    # When the sweep prunes the entry first, its queued job goes too: no resurrection.
    cache.request(CONTINUE, priority=True)
    r.next_sweep, r.next_work = 0, 0
    r.tick()
    assert rpc.calls == [] and cache.load(CONTINUE) is None and cache.status()["queued"] == 0


def test_refresher_does_not_retry_never_cached_failing_rows_forever(tmp_path):
    cache = wc.WidgetCache(str(tmp_path))
    rpc = FakeRPC({"error": {"code": -32602}})
    clock = Clock(10 ** 6)
    cache.record_failure(MOVIES, clock.t)  # serve()'s cold failure path
    cache.request(MOVIES, priority=True)
    r = wc.Refresher(cache, rpc, lambda: False, lambda v: None, clock=clock)
    for _ in range(48):
        clock.t += 3600
        r.next_work = 0
        r.tick()
    assert len(rpc.calls) == 1 and cache.status()["queued"] == 0
    # An existing row keeps retrying with backoff.
    cache.save(SEASONS, [{"label": "S1", "file": "x"}], now=clock.t)
    cache.request(SEASONS)
    clock.t += 1
    r.next_work = 0
    r.tick()
    assert cache.status()["queued"] == 1


def test_first_fetches_requested_by_serve_count_as_use(tmp_path):
    import time
    xbmc, gui, plugin, vfs = kodi_modules(tmp_path, FakeRPC(listing("Up")))
    before = time.time()
    wc.serve(["x", "1", "?" + wc.cache_url(MOVIES).split("?", 1)[1]], xbmc, gui, plugin, vfs)
    assert wc.WidgetCache(str(tmp_path)).load(MOVIES)["used_at"] >= before
    # A cold failure retried by the refresher also records the skin's request as a use.
    cache = wc.WidgetCache(str(tmp_path / "cold"))
    cache.record_failure(SEASONS, 0)
    cache.request(SEASONS, priority=True)
    clock = Clock(5000)
    wc.Refresher(cache, FakeRPC(listing("Up")), lambda: False, lambda v: None, clock=clock).tick()
    assert cache.load(SEASONS)["used_at"] == 5000
    cache.save(SEASONS, [], now=9000)  # A background refresh keeps it.
    assert cache.load(SEASONS)["used_at"] == 5000
    cache.save(SEASONS, [], now=9500, used_at=9400)
    assert cache.load(SEASONS)["used_at"] == 9400


def test_short_playback_keeps_a_pending_full_refresh(tmp_path):
    clock = Clock(10 ** 6)
    r = wc.Refresher(wc.WidgetCache(str(tmp_path)), FakeRPC({}), lambda: False, lambda v: None, clock=clock)
    r.playback_started()
    clock.t += 2400
    r.playback_stopped()
    clock.t += 30
    r.playback_started()
    clock.t += 40
    r.playback_stopped()  # A failed start right after a real episode.
    assert [kind for _at, kind in r.after_playback] == ["progress", "everything"]


def test_touch_keeps_the_listing_last_for_the_empty_row_count(tmp_path):
    import metrics
    cache = wc.WidgetCache(str(tmp_path))
    os.makedirs(cache.entries)
    legacy = {"source": MOVIES, "fetched_at": 10 ** 9, "digest": "x", "pages": 1, "more": False,
              "next_art": None, "content": "movies", "files": []}
    Path(cache.entry_path(MOVIES)).write_text(json.dumps(legacy, separators=(",", ":")))
    cache.touch(MOVIES, now=10 ** 9 + 10)
    assert list(json.loads(Path(cache.entry_path(MOVIES)).read_text()))[-1] == "files"
    assert metrics.widget_row_counts(str(tmp_path), ttl=wc.ttl_for, now=10 ** 9 + 10)["empty"] == 1
    # Entries an earlier touch() wrote with used_at after the listing still count.
    Path(cache.entry_path(MOVIES)).write_text(json.dumps(dict(legacy, used_at=1000000010.123456), separators=(",", ":")))
    assert metrics.widget_row_counts(str(tmp_path), ttl=wc.ttl_for, now=10 ** 9 + 10)["empty"] == 1


@pytest.mark.parametrize("result", [{"files": None}, {"files": "unavailable"}, {"files": [{}]},
                                     {"files": [{"label": "Next page", "filetype": "directory"}]},
                                     {"files": [], "limits": {"total": 3}},
                                     {"files": [{"file": "film.mkv"}], "limits": {"total": 2}},
                                     {"limits": {"total": False}}])
def test_malformed_progress_response_retains_the_working_row(tmp_path, result):
    cache = wc.WidgetCache(tmp_path)
    saved = wc.fetch(FakeRPC(listing("Keep my progress")), CONTINUE)
    cache.save(CONTINUE, saved, now=100)
    cache.request(CONTINUE)
    bumps = []
    refresher = wc.Refresher(cache, FakeRPC({"result": result}), lambda: False, bumps.append, clock=Clock(200))
    assert refresher.tick() == 0
    assert cache.load(CONTINUE)["files"] == saved
    assert cache.health(CONTINUE)["failures"] == 1
    assert not bumps


def test_legitimate_zero_result_can_clear_progress_when_kodi_omits_files():
    assert wc.fetch(FakeRPC({"result": {"limits": {"total": 0}}}), CONTINUE) == []


def test_cached_bad_playcount_cannot_break_hide_watched():
    files = wc.fetch(FakeRPC(listing("Unknown", "Watched")), MOVIES)
    files[0]["playcount"] = "?"
    files[1]["playcount"] = "1"
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files}, hide_watched=True)
    assert [item[0] for item in plugin.items] == [files[0]["file"]]


def test_failed_second_page_cannot_publish_a_partial_listing():
    responses = iter([listing("Page one"), {"result": {"files": None}}])
    with pytest.raises(ValueError):
        wc.fetch(lambda *args: next(responses), MOVIES, pages=2)


def test_navigation_changes_refresh_a_row_even_when_the_films_stay_the_same(tmp_path):
    cache = wc.WidgetCache(tmp_path)
    files = wc.fetch(FakeRPC(listing('Film')), MOVIES)
    assert cache.save(MOVIES, files, more=False)
    assert cache.save(MOVIES, files, more=True)
    assert cache.save(MOVIES, files, more=True, next_art="image.png")
    assert not cache.save(MOVIES, files, more=True, next_art="image.png")
    assert cache.save(MOVIES, files, more=False)


@pytest.mark.parametrize("resume", [{"position": 12, "total": "0"}, {"position": "NaN", "total": 10},
                                    {"position": "Infinity", "total": 10}, ["bad"]])
def test_bad_resume_point_does_not_interrupt_cached_row(resume):
    files = wc.fetch(FakeRPC(listing("Broken", "Playable")), MOVIES)
    files[0]["resume"] = resume
    plugin = FakePlugin()
    wc.render(SimpleNamespace(), SimpleNamespace(ListItem=FakeListItem), plugin, 1,
              {"source": MOVIES, "files": files, "content": "movies"})
    assert plugin.ended and len(plugin.items) == 2
    assert "watchedprogress" not in plugin.items[0][1].props
