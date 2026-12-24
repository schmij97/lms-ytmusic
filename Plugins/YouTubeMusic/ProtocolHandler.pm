package Plugins::YouTubeMusic::ProtocolHandler;

# Implements the ytm:// protocol scheme for Lyrion Music Server.
#
# Flow:
#   1. LMS calls getNextTrack() when a ytm://VIDEO_ID URL is about to play.
#   2. We point the track at our local Python proxy's /stream/VIDEO_ID
#      endpoint (http://127.0.0.1:PORT/stream/VIDEO_ID), which internally
#      pipes yt-dlp's output through ffmpeg to produce a clean, sequential
#      MP3 stream. This avoids moov-atom-at-end-of-file issues that prevent
#      hardware Squeezebox decoders from playing raw YouTube CDN MP4/WebM.
#   3. Since the proxy is local plain HTTP, we extend the base HTTP handler
#      (no TLS needed) and just substitute the stream URL in new().

use strict;
use warnings;
use base qw(Slim::Player::Protocols::HTTP);

use Scalar::Util       qw(blessed);

use Slim::Utils::Log;
use Slim::Utils::Prefs;
use Slim::Player::ProtocolHandlers;
use Slim::Player::Source;
use Slim::Player::Playlist;

use Plugins::YouTubeMusic::API;

my $prefs = preferences('plugin.youtubemusic');
my $log   = Slim::Utils::Log->addLogCategory({
    category     => 'plugin.youtubemusic',
    defaultLevel => 'INFO',
    description  => 'PLUGIN_YOUTUBEMUSIC',
});

# ── Capability declarations ──────────────────────────────────────────────────

sub isRemote        { 1 }
sub isAudio         { 1 }
sub isAudioURL      { 1 }
sub canDirectStream { 0 }
sub songBytes       {}

# Audio format — determined at startup by querying the proxy's /codec
# endpoint, which probes ffmpeg for available encoders. Defaults to mp3
# but falls back to aac on platforms like piCorePlayer where libmp3lame
# is not available.
my $_audio_format = 'mp3';
my %_radio_active;  # tracks which clients have radio running

# Required for scrobbling. Slim::Plugin::AudioScrobbler::Plugin::canScrobble
# rejects any remote track whose handler does not implement this, so without
# it YouTube Music plays are silently never submitted to Last.fm/ListenBrainz.
# 'P' = chosen by the user; 'R' = internet radio, which AudioScrobbler filters
# out unless the include_radio pref is enabled.
sub audioScrobblerSource {
    my ($class, $client) = @_;
    my $client_id = ($client && $client->id) // '';
    return ($client_id && $_radio_active{$client_id}) ? 'R' : 'P';
}

sub _init_audio_format {
    my ($attempt) = @_;
    $attempt ||= 1;
    my $port = preferences('plugin.youtubemusic')->get('proxy_port') || 9876;
    Slim::Networking::SimpleAsyncHTTP->new(
        sub {
            my $http = shift;
            my $data = eval { JSON::XS::decode_json($http->content) };
            if ($data && $data->{format}) {
                my $fmt = $data->{format};
                # Normalise format strings to what LMS expects
                $fmt = 'aac' if $fmt eq 'adts';
                $fmt = 'flc' if $fmt eq 'flac';
                $_audio_format = $fmt;
                $log->info("Audio format set to: $fmt");
            }
        },
        sub {
            # The proxy may still be starting (slow on a Pi). Keep trying for
            # about a minute instead of staying on mp3 until LMS restarts.
            if ($attempt < 12) {
                $log->info("Could not query codec from proxy (attempt $attempt), retrying in 5s");
                Slim::Utils::Timers::setTimer(
                    undef, Time::HiRes::time() + 5,
                    sub { _init_audio_format($attempt + 1) }
                );
            } else {
                $log->warn("Could not query codec from proxy, defaulting to mp3");
            }
        },
    )->get("http://127.0.0.1:$port/codec");
}

sub formatOverride  { $_audio_format }
sub getFormatForURL { $_audio_format }
sub contentType     { $_audio_format }

# Seeking. The proxy always serves constant-bitrate 192 kbps MP3, so a time
# maps straight to a byte offset. LMS requests that offset with
# "Range: bytes=N-" (Slim::Player::Protocols::HTTP::requestString), fixes up
# the progress bar, and skips the bytes itself if the proxy can't honour the
# range yet. AAC/FLAC fallbacks have no fixed bytes-per-second, so they
# stay non-seekable.
#
# Deliberately not conditional on the duration being known: Slim::Player::Song
# caches this answer for the whole track, and the duration often arrives a
# moment after playback starts, so a duration check here could leave a track
# permanently unseekable. The byte offset doesn't need the duration anyway.
use constant SEEK_BITRATE => 192_000;

sub canSeek { $_audio_format eq 'mp3' ? 1 : 0 }

sub getSeekData {
    my ($class, $client, $song, $newtime) = @_;
    return {
        sourceStreamOffset => int(SEEK_BITRATE / 8 * $newtime),
        timeOffset         => $newtime,
    };
}

# Substitute the local proxy stream URL before the base class opens the
# socket, same pattern used by RadioParadise's protocol handler.
sub new {
    my $class  = shift;
    my $args   = shift;
    my $client = $args->{client};
    my $song   = $args->{song};

    my $streamUrl = $song ? $song->streamUrl() : undef;
    unless ($streamUrl) {
        $log->error('No resolved stream URL available for ' . ($args->{url} // 'unknown'));
        return undef;
    }

    if ($args->{url} && $args->{redir}) {
        if ($args->{redir} ne $args->{url}) {
            $streamUrl = $args->{url};
        } else {
            $log->error("Redirection loop for url: $streamUrl");
        }
    }

    $log->info("Opening local proxy stream: $streamUrl");

    return $class->SUPER::new({
        url    => $streamUrl,
        song   => $song,
        client => $client,
    });
}

# ── Main resolution ───────────────────────────────────────────────────────────

# Browse ID for a pasted playlist link, or undef if the URL is not one.
#   ...?list=OLAK5uy_...        (album playlist, any URL shape)  -> OLAK5uy_...
#   .../playlist?list=PL...     (a playlist's own page)           -> VLPL...
# A watch?v=...&list=... link is a single video and keeps playing as one.
sub _playlist_browse_id {
    my ($url) = @_;
    return $1 if $url =~ m{[?&]list=(OLAK5uy_[A-Za-z0-9_\-]+)};
    return "VL$1" if $url =~ m{/playlist\?(?:[^#]*&)?list=([A-Za-z0-9_\-]+)};
    return undef;
}

# Extract a YouTube video ID from any of the URL shapes we handle:
#   ytm://VIDEO_ID                         (our native scheme)
#   youtube://VIDEO_ID                     (philippe44 compat)
#   youtube://www.youtube.com/v/VIDEO_ID   (philippe44 compat)
#   https://www.youtube.com/watch?v=ID     (plain YouTube URL)
#   https://youtu.be/VIDEO_ID             (short URL)
sub explodePlaylist {
    my ($class, $client, $url, $callback) = @_;
    # Handle playlist/album URLs from the browser address bar
    if (my $list_id = _playlist_browse_id($url)) {
        $log->info("explodePlaylist: resolving playlist $list_id");
        Plugins::YouTubeMusic::PlaylistProtocolHandler->explodePlaylist($client, "ytmplaylist://$list_id", $callback);
        return;
    }
    # Handle ytmplaylist:// URLs
    if ($url =~ m{^ytmplaylist://}) {
        Plugins::YouTubeMusic::PlaylistProtocolHandler->explodePlaylist($client, $url, $callback);
        return;
    }
    # Handle single ytm:// track URLs
    if ($url =~ m{^ytm://([A-Za-z0-9_\-]+)}) {
        $callback->([$url]);
        return;
    }
    # Handle real YouTube watch URLs
    my $vid = _extract_video_id($url);
    if ($vid) {
        $callback->(["ytm://$vid"]);
        return;
    }
    $log->warn("explodePlaylist: unrecognised URL $url");
    $callback->([]);
}

sub _extract_video_id {
    my ($url) = @_;
    my ($vid);
    ($vid) = $url =~ m{^ytm://([A-Za-z0-9_\-]+)}                    and return $vid;
    ($vid) = $url =~ m{^youtube://([A-Za-z0-9_\-]+)$}               and return $vid;
    ($vid) = $url =~ m{youtube://(?:www\.)?youtube\.com/v/([A-Za-z0-9_\-]+)} and return $vid;
    ($vid) = $url =~ m{[?&]v=([A-Za-z0-9_\-]+)}                     and return $vid;
    ($vid) = $url =~ m{music\.youtube\.com/watch\?.*v=([A-Za-z0-9_\-]+)}  and return $vid;
    ($vid) = $url =~ m{youtu\.be/([A-Za-z0-9_\-]+)}                and return $vid;
    return undef;
}


sub getNextTrack {
    my ($class, $song, $successCb, $errorCb) = @_;

    my $url   = $song->currentTrack()->url;
    # Check if this is a playlist/album URL from browser address bar
    if (my $list_id = _playlist_browse_id($url)) {
        $log->info("Detected playlist URL, exploding ytmplaylist://$list_id");
        Plugins::YouTubeMusic::PlaylistProtocolHandler->explodePlaylist(
            $song->master(), "ytmplaylist://$list_id",
            sub {
                my $urls = shift;
                unless ($urls && @$urls) { $errorCb->("Failed to load playlist"); return; }
                $song->master()->execute(['playlist', 'clear']);
                $song->master()->execute(['playlist', 'add', $_]) for @$urls;
                $song->master()->execute(['play']);
                $successCb->() if $successCb;
            }
        );
        return;
    }
    my $vid = _extract_video_id($url);

    unless ($vid) {
        $log->error("Unrecognised URL: $url");
        $errorCb->('Invalid YouTube Music URL');
        return;
    }


    my $port       = $prefs->get('proxy_port') || 9876;
    # Loopback: canDirectStream is 0, so LMS always fetches the stream itself
    # and players never connect to the proxy (which only listens on 127.0.0.1).
    # LMS drops a stream whose response headers take longer than
    # remotestreamtimeout, so the proxy is told how long it may hold back
    # its answer (to report a track it cannot download as a 404).
    my $hold = (preferences('server')->get('remotestreamtimeout') || 15) - 3;
    $hold = 1 if $hold < 1;
    my $streamUrl  = "http://127.0.0.1:$port/stream/$vid?wait=$hold";

    # If autoplay is disabled, ensure repeat is off so player stops after queue ends
    unless ($prefs->get('autoplay') // 1) {
        $song->master()->execute(['playlist', 'repeat', 0]) if eval { $song->master() };
    }
    $log->info("Routing playback through local proxy: $streamUrl");

    $song->streamUrl($streamUrl);

    # Kick off a non-blocking metadata fetch (title/artist/artwork)
    _fetch_metadata($vid, $song);
    # Start downloading current track NOW before LMS opens the stream
    $log->info("EARLY PREFETCH START $vid");
    Plugins::YouTubeMusic::API->prefetch($vid, sub {});


    # Only trigger prefetch chain for the first track — subsequent tracks
    # are prefetched by the chain itself as playback progresses
    my $prefetch_client = eval { $song->master() };
    _prefetch_with_client($prefetch_client) if $prefetch_client;
    $successCb->();
}

sub _prefetch_with_client {
    my ($client) = @_;
    return unless $client;
    my $current_index = eval { Slim::Player::Source::playingSongIndex($client) };
    return unless defined $current_index;
    my $next_index = $current_index + 1;
    my $count      = eval { Slim::Player::Playlist::count($client) } || 0;
    $log->info("Prefetch: current=$current_index next=$next_index count=$count");
    if ($next_index >= $count - 2 || ($count - $next_index) <= 2) {
        my $cur_track = eval { Slim::Player::Playlist::track($client, $current_index) };
        if ($cur_track) {
            my $cur_url = eval { $cur_track->url } // '';
            my ($cur_vid) = $cur_url =~ m{^ytm://([A-Za-z0-9_\-]+)};
            _start_radio($client, $cur_vid) if $cur_vid && $prefs->get('autoplay') // 1;
        }
        return;
    }
    my $next_track = eval { Slim::Player::Playlist::track($client, $next_index) };
    return unless $next_track;
    my $next_url = eval { $next_track->url };
    return unless $next_url;
    my ($next_vid) = $next_url =~ m{^ytm://([A-Za-z0-9_\-]+)};
    return unless $next_vid;
    $log->info("Prefetching next track: $next_vid");
    Plugins::YouTubeMusic::API->prefetch($next_vid, sub {});
    # Also prefetch 2 tracks ahead for smoother progressive serving
    my $next2_index = $next_index + 1;
    if ($next2_index < $count) {
        my $next2_track = eval { Slim::Player::Playlist::track($client, $next2_index) };
        if ($next2_track) {
            my $next2_url = eval { $next2_track->url } // '';
            my ($next2_vid) = $next2_url =~ m{^ytm://([A-Za-z0-9_\-]+)};
            if ($next2_vid) {
                $log->info("Prefetching 2 ahead: $next2_vid");
                Plugins::YouTubeMusic::API->prefetch($next2_vid, sub {});
            }
        }
    }
}

sub _prefetch_next_track {
    my ($song) = @_;
    $log->info("_prefetch_next_track called");

    my $client = eval { $song->master() };
    unless ($client) { $log->debug("Prefetch: no client"); return; }

    my $current_index = eval { Slim::Player::Source::playingSongIndex($client) };
    unless (defined $current_index) { $log->debug("Prefetch: no current_index, err=$@"); return; }

    my $next_index = $current_index + 1;
    my $count      = eval { Slim::Player::Playlist::count($client) } || 0;
    if ($next_index >= $count - 2 || ($count - $next_index) <= 2) {
        # Queue is empty — auto-continue with radio based on current track
        $log->debug("Prefetch: queue empty, starting radio from current track");
        my $cur_track = eval { Slim::Player::Playlist::track($client, $current_index) };
        if ($cur_track) {
            my $cur_url = eval { $cur_track->url } // '';
            my ($cur_vid) = $cur_url =~ m{^ytm://([A-Za-z0-9_\-]+)};
            _start_radio($client, $cur_vid) if $cur_vid && $prefs->get('autoplay') // 1;
        }
        return;
    }

    my $next_track = eval { Slim::Player::Playlist::track($client, $next_index) };
    unless ($next_track) { $log->debug("Prefetch: no next_track at index $next_index, err=$@"); return; }

    my $next_url = eval { $next_track->url };
    unless ($next_url) { $log->debug("Prefetch: no next_url"); return; }

    $log->debug("Prefetch: next_url is $next_url");

    my ($next_vid) = $next_url =~ m{^ytm://([A-Za-z0-9_\-]+)};
    unless ($next_vid) { $log->debug("Prefetch: next_url didn't match ytm:// pattern"); return; }

    $log->debug("Prefetching next track: $next_vid");
    Plugins::YouTubeMusic::API->prefetch($next_vid, sub {
        my $result = shift;
        if ($result && ref $result eq 'HASH') {
            $log->debug("Prefetch status for $next_vid: " . ($result->{status} // 'unknown'));
        }
    });
}

# ── Metadata ──────────────────────────────────────────────────────────────────

# In-memory metadata cache keyed by video ID. We avoid writing to the
# track's DB relations (artist is a Contributor object, not a plain
# string, and fighting that plumbing for remote/ephemeral tracks isn't
# worth it) and instead let getMetadataFor read straight from here.
my %_metadata_cache;

# Called synchronously by Plugin.pm/PlaylistProtocolHandler.pm with data we
# already have on hand from search/browse results, so the cache is warm
# before LMS ever needs it - avoids a placeholder-text flash while the
# normal async getSongInfo fetch would otherwise still be in flight.
#
# The first browse/search result for a track wins, but it does replace an
# entry that only came from getSongInfo: that lookup describes the video
# (video-still cover, channel name, no album), and it can easily run first,
# e.g. for a queue LMS restores after a restart.
sub primeMetadata {
    my ($class, $video_id, $info) = @_;
    return unless $video_id && $info;

    my $have = $_metadata_cache{$video_id};
    return if $have && $have->{primed};
    $have ||= {};

    $_metadata_cache{$video_id} = {
        title    => $info->{title}     || $have->{title}    || '',
        artist   => $info->{artist}    || $have->{artist}   || '',
        album    => $info->{album}     || $have->{album}    || '',
        duration => $info->{duration}  || $have->{duration} || 0,
        cover    => $info->{thumbnail} || $have->{cover}    || '',
        primed   => 1,
    };
}


sub reset_radio {
    my ($client) = @_;
    return unless $client;
    my $client_id = $client->id // '';
    delete $_radio_active{$client_id} if $client_id;
    $log->debug("Radio flag reset for $client_id");
}

sub _start_radio {
    my ($client, $video_id) = @_;
    return unless $client && $video_id;

    # Don't trigger radio if already running for this client
    my $client_id = $client->id // '';
    if ($_radio_active{$client_id}) {
        $log->debug("Radio already active for $client_id, skipping");
        return;
    }
    $_radio_active{$client_id} = 1;

    $log->info("Starting radio from videoId: $video_id");
    $log->info("Radio client: " . ($client->id // "unknown") . " name: " . ($client->name // "unknown"));

    Plugins::YouTubeMusic::API->browseRadio($video_id, sub {
        my $data = shift;
        unless ($data && ref $data eq 'ARRAY' && @$data) {
            $log->warn("Radio returned no tracks for $video_id");
            return;
        }

        # Skip the first track if it's the same as current
        my @tracks = grep { $_->{videoId} && $_->{videoId} ne $video_id } @$data;
        unless (@tracks) {
            $log->warn("Radio returned no new tracks for $video_id");
            return;
        }

        # Prime metadata cache for radio tracks so queue shows
        # correct titles/artwork instead of raw video IDs
        for my $track (@tracks) {
            next unless $track->{videoId};
            Plugins::YouTubeMusic::ProtocolHandler->primeMetadata(
                $track->{videoId}, $track
            );
        }
        my @urls = map { "ytm://$_->{videoId}" } @tracks;
        $log->info("Adding " . scalar(@urls) . " radio tracks to queue");

        # Add tracks to the end of the current playlist
        # Add tracks individually — addtracks listRef can fail for some player types
        for my $url (@urls) {
            $client->execute(['playlist', 'add', $url]);
        }
        # Re-run prefetch now that queue has tracks
        _prefetch_with_client($client);
        # Reset radio flag after a delay so radio can fire again
        # when the added tracks eventually run out
        Slim::Utils::Timers::setTimer(
            $client, Time::HiRes::time() + 300,
            sub { delete $_radio_active{$client_id}; }
        );
    });
}

# The player endpoint behind getSongInfo describes the video, not the
# release: its thumbnail is a video still, it has no album, and the artist
# is the channel name. When browse/search already primed the cache with the
# album's own title, artist and cover, keep those and only fill in gaps.
sub _merge_song_info {
    my ($video_id, $info) = @_;
    my $have = $_metadata_cache{$video_id} || {};

    return $_metadata_cache{$video_id} = {
        title    => $have->{title}    || $info->{title}     || '',
        artist   => $have->{artist}   || $info->{artist}    || '',
        album    => $have->{album}    || $info->{album}     || '',
        duration => $info->{duration} || $have->{duration}  || 0,
        cover    => $have->{cover}    || $info->{thumbnail} || '',
        primed   => $have->{primed},
    };
}

sub _fetch_metadata {
    my ($video_id, $song) = @_;

    Plugins::YouTubeMusic::API->getSongInfo($video_id, sub {
        my $info = shift;
        return unless $info && ref $info eq 'HASH';

        my $meta = _merge_song_info($video_id, $info);

        my $track = $song->currentTrack();
        $track->title($meta->{title})       if $meta->{title};
        $track->secs($meta->{duration})     if $meta->{duration};
        $track->coverurl($meta->{cover})    if $meta->{cover};
        $track->update();

        Slim::Control::Request::notifyFromArray(undef, ['newmetadata']);
        $log->debug("Metadata updated for $video_id: " . ($info->{title} // '?') . " by " . ($info->{artist} // '?'));
    });
}

# ── getMetadataFor (called when building Now Playing info) ────────────────────

sub getMetadataFor {
    my ($class, $client, $url) = @_;

    my ($vid) = $url =~ m{^ytm://([A-Za-z0-9_\-]+)};
    return {} unless $vid;

    my $cached = $_metadata_cache{$vid};

    # If no cache entry, trigger a background fetch
    unless ($cached) {
        Plugins::YouTubeMusic::API->getSongInfo($vid, sub {
            my $info = shift;
            return unless $info && ref $info eq 'HASH';
            _merge_song_info($vid, $info);
            Slim::Control::Request::notifyFromArray(undef, ['newmetadata']);
        });
    }

    my %meta  = (
        title   => ($cached && $cached->{title})  ? $cached->{title}  : "YouTube Music - $vid",
        artist  => ($cached && $cached->{artist}) ? $cached->{artist} : '',
        album   => ($cached && $cached->{album}) ? $cached->{album} : ' | YouTube Music',
        cover   => ($cached && $cached->{cover})  ? $cached->{cover}
                    : Plugins::YouTubeMusic::Plugin->_pluginDataFor('icon'),
        type    => 'YouTube Music',
        bitrate => '192k CBR',
        duration => ($cached && $cached->{duration}) ? $cached->{duration} : undef,
    );

    return \%meta;
}

# ── Icon ──────────────────────────────────────────────────────────────────────

sub getIcon {
    return Plugins::YouTubeMusic::Plugin->_pluginDataFor('icon');
}

1;
