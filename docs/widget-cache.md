# Widget cache

Skins fill each home-screen row by calling a video add-on. Heavy add-ons (Fen, POV, TMDb Helper and
similar) spend 1–3 seconds per row before anything appears, and a hub asks for all its rows at
once. The widget cache serves each row from its last listing on disk instead, so rows appear in
about half a second, and refreshes them one at a time in the background.

It needs Kodi 20 or newer, an installed/enabled video add-on with a supported read-only listing
route, and a skin that can select that row as a widget. It cannot cache arbitrary action/play routes
or make an unauthenticated provider work; see [route limits](api.md#home-layout-supported-skins).

![Without the cache, the skin asks the add-on for every row at once and waits 1–3 seconds per row. With Kodi Manager, rows come from a cache in about half a second, and a background refresher updates them one at a time, never during playback.](images/widget-cache.svg)

Measured on an NVIDIA Shield (Kodi 22 beta 2, Bingie skin), from opening a page until its rows
appeared:

| Page | Without the cache | With the cache |
| --- | --- | --- |
| Movies | about 3 s | about 1 s |
| TV shows | about 4 s | about 0.5 s |
| Favourites | about 6 s | about 0.5 s |

## Add a row

There are three ways. They all produce the same cached row.

### From any add-on folder (any skin)

1. In Kodi, open the add-on folder you want as a row: a film list, a Trakt list, a genre.
2. Open the context menu (long-press OK, or `C`) and choose **Add to Kodi Manager cached rows**.
   Give the row a name.
3. In your skin's widget or row picker, browse to **Add-ons → Kodi Manager → Cached rows** and
   pick the row.

The **Cached rows** folder lists every saved row for the current profile.

### By pasting a path

Skins with a "custom widget path" field accept a cached path directly:

```
plugin://service.kodi.addonadmin/?mode=cached&source=<URL-encoded add-on folder>&reload=$INFO[Window(Home).Property(km_widgets)]
```

The dashboard's **Cached rows** page builds it for you: paste the add-on folder path under **Add a
row**, then use **Copy URL**. Over the API, `GET /api/widget-cache/url?source=<add-on folder>` does the
same.

### Automatically (Skin Shortcuts skins)

Turn on **Route new skin widget rows through the widget cache** in Kodi Manager's settings. Each
time Kodi starts, Kodi Manager switches direct rows over to cached ones. The skin picks up the
change the next time it rebuilds its menu, usually the next start or profile switch.

- **Skins covered.** It understands skins that keep a `widgetPath` per menu item (most Skin
  Shortcuts skins), and Bingie-style widget groups (`*-10000-1`, `*hub`).
- **Add-ons covered by default:** Fen, Fen Light and POV `build_*` lists, and TMDb Helper widget
  rows.
- **Other add-ons:** list their IDs under **Also route rows from these add-ons**, for example
  `plugin.video.example`.
- **Never touched:** live TV, music and library rows, menus, and rows already cached.
- **Backups.** The original files are copied to
  `addon_data/script.skinshortcuts/kodi-manager-backups/autocache-<time>/` first.

## Row options

Add these to a cached path:

| Option | Effect |
| --- | --- |
| `&pages=N` | Read N pages (1–5) by following the add-on's own Next page item. Fen, Fen Light and POV lists read 2 by default; other rows read 1. |
| `&hide_watched=true` | Leave watched items out of this row only. Useful for "unseen films" rows next to "everything by this studio" rows. |

## What every cached row gets

- **View more.** A final item that opens the add-on's full, paged list. It appears whenever the
  add-on offers another page or has a known list route. This includes movie and TV watchlists,
  recommendations and TMDb Helper watch history. A recent POV watchlist preview opens the
  standard watchlist with your display settings. Continue Watching and Next Episodes keep their
  resume shortcuts.
- **Background refresh.** Rows refresh one at a time, never during playback:

  | Row type | Refreshed |
  | --- | --- |
  | Progress rows: continue watching, watchlists, recommendations | Every 15 minutes, 5 seconds after playback stops, and when TMDb Helper finishes a Trakt sync |
  | Other lists | Every 6 hours, plus one pass 2 minutes after playback |
  | Season and episode lists | Daily |

- **Live reload.** When fresh data differs, Kodi Manager bumps
  `Window(Home).Property(km_widgets)` and the skin reloads the row.
- **Fallback.** Failed requests, including a failed later page, retain the last complete listing.
  An unexpectedly empty discovery row also retains its previous items; an empty progress or
  watchlist row is accepted because it can mean you finished or removed everything.
- **Retries.** Failed rows retry after 1, 2, 4, 8… minutes, capped at an hour. A successful
  refresh clears the failure state. `GET /api/widget-cache` includes each cached row's
  consecutive failures and next retry time. Health records store no source URL or raw errors.
  Rows unused for 3 weeks are dropped.

## Row item limit

Cached URLs accept `exclude_genres=family,kids` and `hide_watched=true` to curate a
row from its existing metadata. Genre matching ignores case; items without genre
metadata remain visible. Preferences belong to the row, so profiles sharing the
same source can show different suggestions without changing the cached source or
Trakt list. This is a discovery preference, not an age-certification filter.

Filtered rows keep these preferences when opening **View more**. Its
`full=true` URL displays the entire cached selection without the skin's row item
limit. If more provider pages exist, the provider's normal browser remains
available beyond that selection.

Many skins show only so many items per row. Set **Row item limit** to that number so the View more
item is never cut off. With 0, Kodi Manager uses Bingie's own limit
(`Skin.String(WidgetsGlobalLimit)`) when it finds one.

## Limits

- **Background work.** Refreshes run one row at a time, at most two rows per batch, with a
  10-second pause between batches. A batch stops starting new rows after 10 seconds; an
  in-flight provider request still needs to finish. Playback, dialogs and recent remote
  input pause background work. So does nobody watching (screensaver or display off, or no
  remote input for an hour): each refresh runs the source add-on, and doing that all night
  grows Kodi's memory for rows nobody sees. Stale rows are swept as soon as someone is back.
  Stale rows requested by the visible hub get queue priority. Existing artwork and item
  counts are retained.

- **Context menus.** Listings are read through Kodi's JSON-RPC. Titles, artwork, ratings, cast,
  resume points, watched state and IDs are kept, but an add-on's own context menu is not. Kodi
  Manager adds watchlist, browse-show and "already watched" entries where it can.
- **TMDb Helper.** Kodi Manager restores the `<id>_id`, `item.*` and `widget` properties skins read.
  It keeps play items playable, following TMDb Helper's **Only resolve strm** setting.
- **Freshness.** Rows can be up to one refresh interval old. Each row still costs about 0.5 seconds,
  because Kodi starts a Python interpreter per call.
- **First load.** A row's first load is slower, because it fills the cache.

## Manage and undo

| Task | How |
| --- | --- |
| See cached rows, their age, status and item count | Dashboard **Cached rows**, or `GET /api/widget-cache` |
| Refresh everything now | **Refresh all now** on that page, or `POST /api/widget-cache/refresh` |
| List, add or remove picker rows | That page, or `GET/POST /api/widget-cache/rows`, `POST /api/widget-cache/rows/remove` |
| Undo automatic routing | Copy the files from the `autocache-<time>` backup back into `addon_data/script.skinshortcuts/` |
| Clear the cache | Delete `addon_data/service.kodi.addonadmin/widget_cache/entries/` |

See the [API guide](api.md) for authentication.

## Kodi 22 beta note

Kodi 22 beta 2 can crash when an add-on that reuses its Python interpreter (POV, for example) is
asked for several rows at once. Once rows are cached, the source add-on is only called by the
background refresher, one row at a time. A row's first load still calls it directly, so if you see
crashes, turn off the add-on's "reuse language invoker" option.

The background refresher claims only its next two eligible jobs. Jobs waiting for retry keep their files and priority, and other pending jobs remain untouched; a large queue no longer gets deleted and rewritten each batch.
