# YouTube Music for Lyrion Music Server (LMS)

Browse, search, and stream YouTube Music to your Squeezebox players through
Lyrion Music Server (formerly Logitech Media Server).

## Disclaimer

This is an independent, unofficial project. It is not affiliated with,
endorsed by, or sponsored by Google LLC or YouTube. "YouTube" and
"YouTube Music" are trademarks of Google LLC, referenced here only to
describe the service this tool interacts with.

This plugin works by calling YouTube Music's internal (InnerTube) web API,
which is undocumented and not intended for third-party use. It may stop
working at any time if Google changes that API, and its continued
functionality is not guaranteed. Use it at your own risk, and in
accordance with YouTube's Terms of Service.

> This plugin uses YouTube Music's unofficial InnerTube API. It may stop
> working if Google changes that API without notice. See
> [If the API changes](#if-the-api-changes) below for how to fix it.

## What's New in 1.5.12

- **Fixed two downloads writing over the same track** (thanks to davemunneke, #39) — if a track's "urgent" download started while a background download of the same track was already running, both wrote to the same temporary file and the track could be cut off partway through. The urgent download now stands aside when one is already in progress. Only affects the older prefetch path (audio cache off)
- **Fixed a harmless startup warning** — LMS logged `"my" variable $port masks earlier declaration` for `Settings.pm` at startup (reported by Paul Webster). No change in behavior

## What's New in 1.5.11

- **Seeking works while a track is still downloading** — with the audio cache on, clicking partway into a track that hadn't finished downloading made LMS skip to the next song. It now waits for the download to reach that point and carries on from there (it can take a few seconds on a slow board). Once a track has finished downloading, seeks are instant

## What's New in 1.5.10

- **Optional audio cache limit** (thanks to an-over) — in Settings, you can turn on a size-limited cache (64–4096 MiB, default 256) for prefetched tracks. The cache is held in the proxy's memory, not on disk, so on a 1 GB board such as a Raspberry Pi 3 a limit of 64–128 MiB is a safer choice. Off by default; changing the size needs an LMS restart
- **Look-ahead is now a setting** — choose how many upcoming tracks are downloaded in the background: 0, 1 or 2 (default 2). Works on its own, no restart needed
- **Smarter background downloads** — with the cache on, downloads follow what is actually playing: tracks no longer needed are cancelled, and background downloads pause so they don't compete with the track you're listening to

## What's New in 1.5.9

- **Tracks start about three times faster on Raspberry Pi and other ARM systems** — after finding a track's audio address, the plugin used to start a second yt-dlp that looked the same track up all over again, which cost 30 seconds or more on a Pi 3. It now hands that second yt-dlp the address that was already found, so it only has to download. If that ever fails it falls back to the old way

## What's New in 1.5.8

- **Much faster track starts** — YouTube stopped giving audio links to the browser-embedded client the plugin used for its quick lookup, so every track failed once, then fell back to a slower second lookup. On a Raspberry Pi 3 that meant about 35 seconds before a track started (over a minute when several were being prepared). The quick lookup now uses yt-dlp's normal clients and succeeds on the first try
- **yt-dlp and its challenge solver kept in step** — yt-dlp needs a matching version of its JavaScript solver (yt-dlp-ejs). The plugin was stuck on an old one, which fails on YouTube's current player. It now installs whichever version your yt-dlp requires, and updates it when yt-dlp is updated
- **Update yt-dlp works on Raspberry Pi and other ARM systems** — the update downloaded from a web address that doesn't exist, so on these systems it could silently leave an old yt-dlp in place. It now fetches the correct file from PyPI and checks its checksum

## What's New in 1.5.7

- **No more silent playback after a restart** — if the plugin asked the proxy which audio format it serves before the proxy was ready (common on a slow Raspberry Pi or piCorePlayer), it stayed on MP3 until LMS was restarted again, even though the proxy was serving FLAC. It now keeps retrying for about a minute
- **Cleaner proxy start-up** — a harmless "name '_find_ffmpeg' is not defined" warning at start-up is gone

## What's New in 1.5.6

- **Unavailable tracks are skipped** — when YouTube won't serve a track (removed, region-blocked, or yt-dlp can't extract it), LMS now skips to the next track instead of playing the track's whole length as silence. A track that is only slow to start still plays: the proxy holds its answer back for less than LMS's own *Remote stream timeout* (Settings → Advanced → Network), so LMS never gives up on it
- **Windows: Node.js found in its default location** — the default install folders (`C:\Program Files\nodejs`) were mistyped in the plugin and never matched
- **Fewer double downloads** — a track that is slow to start no longer triggers a second, competing download of the same file

## What's New in 1.5.5

- **Pasted playlist links now play** — a link to a regular playlist, such as `https://youtube.com/playlist?list=PL...`, loads the whole playlist into your queue. Before this, only album links (`list=OLAK5uy_...`) worked and a regular playlist link produced an empty queue. A `watch?v=...&list=...` link still plays just that one video.

## What's New in 1.5.4

- **YouTube URLs without a subdomain** — links such as `https://youtube.com/playlist?list=OLAK5uy_...` are now recognised, so they no longer need `www.`, `m.` or `music.` added in front before LMS will pass them to the plugin

> **Tip:** If playback suddenly stops working, first click **Update yt-dlp** in **Settings → Advanced → YouTube Music**. YouTube changes its bot checks often and a current yt-dlp is usually the fix.

## What's New in 1.5.3

- **Touchscreen tap-to-play fixed** — On Jivelite/piCorePlayer touchscreens (SB Touch, SB Radio), tapping a search result now plays it immediately; previously it would spin forever and require a hold + Play instead
- **Play all on artist song lists** — "Play all" on an artist's Top Songs or other song sections now works correctly
- **Hold menu on artist song sections** — Holding "Top songs", "Videos" or "Live performances" on an artist page now shows the Play / Add / Play next menu, same as albums and playlists

## What's New in 1.5.2

- **Full playlist support** — Saved playlists with more than 100 tracks now load completely (previously capped at ~100)
- **Go to artist / Go to album** — Track context menu now has shortcuts to browse an artist's or album's full catalogue
- **Better section headers** — Fixed display of section names in Home/Browse views that were showing blank or incorrect titles
- **Windows: Node.js 22+ required** — Explicitly documented; older Node versions caused proxy startup failures
- **Library sort order** — Artist and album library lists are now sorted alphabetically, ignoring "The" and accents

## What's New in 1.5.0

- **Recent search history** — Search remembers your last 50 searches; open Search to see them, or remove individual entries from within
- **Unplayable track replacement** — if a saved track has gone private or been removed, the proxy automatically finds and streams a matching copy so playback continues silently
- **Podcast / ARM streaming fix** — HLS-format audio (used by many podcasts and some songs) now streams correctly on Raspberry Pi / ARM hardware; previously it silently produced no audio
- **Playlist search fixed** — Search → Playlists now returns real playlists instead of mixed results
- **Menu reordered** — top-level menu now follows the YouTube Music app order: Search first, then Saved Playlists, then discovery sections

## Features

- Browse Home, Charts & Trending, New Releases, Moods & Genres, Podcasts
- Search (Songs, Albums, Artists, Playlists) with recent search history
- Saved Playlists — save favourite playlists so they always appear in the menu (no sign-in needed)
- Play individual songs or explode a full playlist/album into your queue
- Background prefetching of upcoming tracks (configurable look-ahead, optional memory-bounded cache) so transitions are near-instant
- Automatic replacement of private/removed tracks with a matching playable copy
- Works on real Squeezebox hardware (tested on Squeezebox Radio) and
  software players (squeezeslave)
- Correct title, artist, and artwork metadata
- Compatible with philippe44's LMS-YouTube plugin — existing `youtube://` 
  Favorites continue to work if switching from that plugin to this one

> **Note:** When searching for podcasts, individual episodes appear under
> the **Songs** category. This is expected — they play correctly as audio
> tracks. To browse full podcast shows, use the **Podcasts** menu section.

## Requirements

- Lyrion Music Server 9.0+
- Python 3.9+
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- ffmpeg
- [Node.js](https://nodejs.org/) 22 or newer
- `libio-socket-ssl-perl` (Perl SSL support)

On Raspberry Pi OS / Debian:

```bash
sudo apt install -y python3 python3-pip ffmpeg libio-socket-ssl-perl libnet-ssleay-perl
sudo pip3 install yt-dlp --break-system-packages
```
### piCorePlayer notes

- Install `pcp-ffmpeg.tcz` from the pCP extension manager — **not** `ffmpeg.tcz` which does not work on pCP at all
- `pcp-ffmpeg.tcz` lacks libmp3lame (MP3 encoding support), so the plugin automatically falls back to FLAC
- yt-dlp must be installed via the **Download yt-dlp** button in Settings → Advanced → YouTube Music (persists in LMS cache across reboots)

> **Tip:** Once installed, you can update yt-dlp at any time from **Settings → Advanced → YouTube Music → Update yt-dlp** without needing command line access.


### Pasting YouTube Music URLs

You can paste YouTube Music URLs directly into LMS to play tracks or full albums:

**Single track** — copy the URL from the YouTube Music browser address bar while a song is playing:
`https://music.youtube.com/watch?v=dQw4w9WgXcQ`

**Album or playlist** — copy the URL from the YouTube Music browser address bar while viewing an album:
`https://music.youtube.com/playlist?list=OLAK5uy_...`

To use: go to **Settings → Advanced → YouTube Music**, paste the URL, browse to it and play. Or use the **Add URL to playlist** feature in LMS directly. Full metadata (title, artist, duration, artwork) is retrieved automatically — no authentication required.

### Windows notes

Getting Python detected correctly by LMS on Windows requires installing Python system-wide rather than per-user. When running the Python installer:

1. On the first screen, tick **"Add Python to PATH"** and click **"Customize installation"**
2. On the next screen, select **"py launcher"** and **"for all users"**, then click Next
3. On the advanced options screen, select **"Install Python for all users"** — this installs to `C:\Program Files\Python3xx` instead of the per-user AppData folder, which LMS can reliably detect. Also ensure **"Add Python to environment variables"** is checked

After installation, verify in a CMD terminal (Run as Administrator) that both `py.exe --version` and `python.exe --version` return the same Python version. Then restart LMS and use the **Download yt-dlp** button in **Settings → Advanced → YouTube Music**.

**Node.js:** install Node.js 22 or newer from [nodejs.org](https://nodejs.org/) (the default install location is detected automatically).

**ffmpeg:** if the settings page shows "FFMPEG NOT FOUND", download a full build (for example the "release full" zip from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/)), extract it to a folder such as `C:\Program Files\ffmpeg`, and add its `bin` folder to the system `PATH` (Advanced System Properties → Environment Variables). Restart LMS afterwards. If something is still not found, enter the full path in **Path Overrides** (see Configuration below).

> **Note:** If the Download button shows a "Failed to fetch" error, manually download `yt-dlp.exe` from the [yt-dlp releases page](https://github.com/yt-dlp/yt-dlp/releases) and place it in `C:\ProgramData\Lyrion\Cache\InstalledPlugins\Plugins\YouTubeMusic\Bin\`

### Ubuntu/Debian notes

The `apt` version of yt-dlp is severely outdated (2022). Use pipx instead:

sudo apt install pipx
pipx install yt-dlp


To update later: `pipx upgrade yt-dlp`

The update button in **Settings → Advanced → YouTube Music** also supports pipx installs.

## Quick Setup (no command line needed)

Once the plugin is installed via the repo URL below, go to **Settings → Advanced → YouTube Music** and click **Download yt-dlp**. This automatically downloads the correct yt-dlp binary for your platform directly into the plugin directory — no sudo required, no PATH issues.

Use the **Update yt-dlp** button in the same location to keep it current as YouTube changes its systems.

## Installation (recommended)

1. Make sure the requirements above are installed.
2. In the LMS web interface, go to **Settings → Manage Plugins**.
3. Scroll to the bottom to **Additional Repositories** and paste:
https://raw.githubusercontent.com/schmij97/lms-ytmusic/main/repo.xml

4. Click **Apply**.
5. Refresh the page. A new section, **"YouTube Music for LMS,"** appears
   with the plugin listed. Check the box next to **YouTube Music** and
   click **Apply** again.
6. Restart LMS when prompted.
7. **YouTube Music** will now appear under **My Apps** in your LMS menu.

## Manual installation (fallback)

> **Note:** The repository installation method above is strongly recommended. Installing manually (by copying files) means LMS won't manage the plugin — future updates will not appear in the GUI and you'll need to repeat the manual process each time.

If you can't use the repository method, download the latest release ZIP
from the [Releases page](https://github.com/schmij97/lms-ytmusic/releases)
and extract it directly into your LMS plugins directory:

```bash
unzip YouTubeMusic-X.Y.Z.zip
sudo cp -r Plugins/YouTubeMusic /var/lib/squeezeboxserver/cache/InstalledPlugins/Plugins/
sudo chown -R squeezeboxserver:nogroup /var/lib/squeezeboxserver/cache/InstalledPlugins/Plugins/YouTubeMusic
sudo systemctl restart logitechmediaserver
```

If the plugin doesn't appear after restarting, you may need to manually
enable it:

```bash
sudo nano /var/lib/squeezeboxserver/prefs/plugin/state.prefs
```

Add a line `YouTubeMusic: enabled` right after the `---` at the top, save,
and restart LMS again.

**Switching from manual to repo install:** If you previously installed manually and updates aren't appearing in the GUI, reinstall through the repo to fix it: uncheck the plugin in Manage Plugins, apply, restart, then reinstall from the repo listing.

## Configuration

In LMS, go to **Settings → Advanced → YouTube Music** to configure the plugin.

### Path Overrides
The settings page shows auto-discovered paths for Python, yt-dlp, ffmpeg, and Node.js under **Discovered Paths**. If a binary isn't being found automatically (common on Windows when LMS runs as a service), you can specify exact paths in the **Path Overrides** section.

> **Note:** The red "Path not found" warning next to an override field requires the proxy to be running. If the proxy isn't starting due to a bad path, enter the correct path, save, and restart LMS — the warning will appear on the next page load once the proxy is running.

### Proxy Port
Change the local proxy port (default `9876`) if it conflicts with something else on your system.

## Saved Playlists

You can save YouTube Music playlists so they always appear in the **Saved Playlists** menu. The menu appears once at least one playlist is saved. This works without signing in; when you are signed in, your account's own playlists are listed under **My Library → My Playlists**.

**To add a playlist using the URL helper (easiest):**
1. Open [music.youtube.com](https://music.youtube.com) in a browser
2. Navigate to the playlist you want to add
3. Copy the URL from the address bar
4. In LMS **Settings → Advanced → YouTube Music**, paste the URL into the **Add from URL** field and click **Add** — the BrowseID is extracted automatically

**To add manually**, enter one per line as: Playlist Name|VLPLxxxxxxxxxx

> **Note:** Playlists saved here must be set to **Public** or **Unlisted (Hidden)** on YouTube Music.

## Troubleshooting

**Plugin doesn't show up after adding the repository.** LMS caches
repository data for 5 minutes. Wait a few minutes and refresh the
Manage Plugins page. If you've already manually installed the plugin
(see above), it won't show as "available to install" since it's already
active — that's expected.

**No audio plays / decoder errors on hardware Squeezeboxes.** Make sure
`ffmpeg` is installed; the plugin pipes `yt-dlp` output through `ffmpeg`
to produce a clean MP3 stream, since raw YouTube CDN files aren't
reliably playable by hardware decoders.

**Wrong song plays after selecting one from search/browse.** This was a
bug in earlier versions related to non-deterministic search ordering;
should not occur in 1.1.0+. If it does, file an issue.

**Playback fails, or YouTube says it wants to confirm you're not a bot.**
First click **Update yt-dlp** in **Settings → Advanced → YouTube Music**.
YouTube changes its bot checks often, and an out-of-date yt-dlp is the most
common cause. After updating, play a track again; no LMS restart is needed.

**"yt-dlp not found."** Confirm it's in your PATH: `which yt-dlp`. If
not, reinstall: `sudo pip3 install yt-dlp --break-system-packages`.

**Check the proxy is alive:**

```bash
curl http://127.0.0.1:9876/ping
```

Should return `{"status": "ok"}`.

**Enable debug logging:** In LMS, go to **Settings → Advanced → Logging**,
set `plugin.youtubemusic` to **Debug**, and check
`/var/log/squeezeboxserver/server.log`.

## If the API changes

YouTube occasionally updates internal values used by their web client.
This plugin's only YouTube-specific code lives in `ytmproxy.py`. Two
constants near the top are the most likely things to need updating:

```python
API_KEY = "AIzaSyC9XL3ZjWddXya6X74dJoCTL-KLET5YdCE"
_CLIENT = {
    "clientName":    "WEB_REMIX",
    "clientVersion": "1.20240918.01.00",
    ...
}
```

To find current values: open `music.youtube.com` in a browser, open dev
tools → Network tab, inspect any request's payload/headers for
`clientVersion` and `X-Goog-Api-Key`.

If YouTube changes the *structure* of search/browse responses (rather
than just version strings), the parsing functions in `ytmproxy.py`
(`_parse_song`, `_shelf_items`, `_classify_and_parse`, etc.) may need
updates to match the new JSON shape. Inspecting a raw response and
comparing it to the current parsing logic is the way to find what
changed.

## Architecture

| Component | Role |
|-----------|------|
| `Plugin.pm` | Menus, lifecycle, proxy management |
| `API.pm` | Async HTTP calls to local proxy |
| `ProtocolHandler.pm` | `ytm://` scheme, streaming, metadata |
| `PlaylistProtocolHandler.pm` | `ytmplaylist://` scheme — play whole playlist/album |
| `Settings.pm` | Web settings page |
| `ytmproxy.py` | Python sidecar on `127.0.0.1:9876` — InnerTube API, streaming, prefetch |

**Request flow:**
```
Device → LMS → ytmproxy.py → yt-dlp | ffmpeg → MP3 → Device
                    ↘ /prefetch/<id>  (background, next track)
```

## License

GPL-2.0, consistent with the LMS plugin ecosystem.

## Acknowledgements

- [philippe44/LMS-YouTube](https://github.com/philippe44/LMS-YouTube) —
  streaming architecture reference
- [paul-1/plugin-SiriusXM](https://github.com/paul-1/plugin-SiriusXM) —
  local proxy pattern reference
- [OuterTune/OuterTune](https://github.com/OuterTune/OuterTune) —
  InnerTube API research

## Optional audio cache limit

The Audio cache section in plugin settings can limit retained audio across all
players. The limit is disabled by default. You can set it to any whole number
from 64 to 4096 MiB (default 256 MiB). Choose a size that leaves room for LMS,
Python, ffmpeg and Node. The limit covers only cached audio data.

The look-ahead setting selects zero, one or two future tracks per player's queue.
It defaults to two, matching the previous behavior. Restart LMS after changing
cache mode or size.

With the limit enabled, long recordings use a rolling buffer. Already-read audio
is released when space is needed. A completed recording can be reused while its
entire contents remain cached; otherwise it is downloaded again from the start.
Byte-range requests require a complete retained track. This does not add FLAC
seeking to the LMS protocol handler.

The bounded cache keeps at most two background sources and five sources in total.
Half the byte budget is reserved from speculative buffers; consumption windows
leave room for concurrent readers. Idle unfinished entries expire after ten
minutes. The cache does not persist audio to disk.

Tests (Python standard library; Perl is used when available):

```sh
python -m unittest discover -s tests
```

### Playback-aware prefetch

Future tracks retain up to 8 MiB, then apply pipe backpressure until playback
needs more data. Three playback source slots and two background slots share one
audio budget. A server heartbeat combines current and future tracks across all
players and cancels unfinished work no player needs. This is active only when
the cache limit is enabled. Normal disconnect and shutdown cleanup also applies.

The proxy preserves the negotiated `?wait=` window for HTTP response headers.
Slow extraction must not delay those headers beyond LMS's stream timeout.
