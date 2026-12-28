import ast
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
PLUGIN=ROOT/'Plugins/YouTubeMusic'
PART='part2' if (PLUGIN/'prefetch_cache.py').exists() else 'part1'
sys.path.insert(0,str(PLUGIN))
from audio_cache import CHUNK
from audio_cache import Cache as BaseCache
Cache=importlib.import_module('prefetch_cache').Cache if PART=='part2' else BaseCache

def wait_for(predicate):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        if predicate(): return
        time.sleep(.01)
    raise AssertionError('Timed out')

def perl_run(program):
    perl = shutil.which('perl') or r'C:\Program Files\Git\usr\bin\perl.exe'
    if not Path(perl).is_file(): raise unittest.SkipTest('Perl unavailable')
    result = subprocess.run([perl, '-e', program], capture_output=True, text=True)
    if result.returncode: raise AssertionError(result.stderr)
    return result.stdout

class IntegrationTests(unittest.TestCase):
    def test_three_long_streams_with_two_full_background_buffers(self):
        def source(video):
            for i in range(160):
                yield bytes([i % 251]) * CHUNK
        cache = Cache(source, dict(total_mib=4, ahead_mib=1, max_playback_sources=3))
        self.addCleanup(cache.close)
        futures = [cache.get('future-a'), cache.get('future-b')]
        wait_for(lambda: all(j.paused and j.end == 1048576 for j in futures))
        expected = hashlib.sha256(b''.join(bytes([i % 251]) * CHUNK for i in range(160))).digest()
        barrier = threading.Barrier(3)
        errors, results = [], []
        def read(number):
            try:
                with cache.reader('current-' + str(number)) as (_, chunks):
                    barrier.wait(timeout=5)
                    digest = hashlib.sha256()
                    for chunk in chunks:
                        digest.update(chunk)
                        with cache.cv:
                            assert 0 <= cache.used <= cache.total
                        if number == 1: time.sleep(.001)
                    results.append(digest.digest())
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=read, args=(i,), daemon=True) for i in range(3)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=8)
        self.assertFalse(any(t.is_alive() for t in threads), 'Streams blocked each other')
        self.assertEqual(errors, [])
        self.assertEqual(results, [expected] * 3)

    def test_completed_empty_entries_are_bounded(self):
        cache = Cache(lambda _: iter(()), dict(max_cached_entries=4))
        self.addCleanup(cache.close)
        for i in range(30):
            job = cache.get('empty-' + str(i))
            wait_for(lambda: job.done and job.finished)
        self.assertLessEqual(len(cache.jobs), 4)
        self.assertEqual(cache.used, 0)

    def test_disabled_proxy_keeps_original_prefetch(self):
        ns = dict(__name__='proxy_test', __file__=str(PLUGIN/'ytmproxy.py'))
        exec(compile((PLUGIN/'ytmproxy.py').read_bytes(), 'ytmproxy.py', 'exec'), ns)
        calls = []
        ns['start_prefetch'] = lambda video: calls.append(video) or 'legacy'
        with patch.dict(os.environ, {'YTM_BOUNDED_CACHE': '0'}):
            server = ThreadingHTTPServer(('127.0.0.1',0), ns['_Handler'])
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with urlopen('http://127.0.0.1:%s/prefetch/example' % server.server_port, timeout=2) as response:
                self.assertEqual(json.load(response)['status'], 'legacy')
        self.assertEqual(calls, ['example'])
        self.assertIsNone(ns['_lm_cache'])

    def arm_stream(self, direct, fallback, cancel=False):
        from audio_cache import managed_popen
        ns = dict(__name__='proxy_test', __file__=str(PLUGIN/'ytmproxy.py'))
        exec(compile((PLUGIN/'ytmproxy.py').read_bytes(), 'ytmproxy.py', 'exec'), ns)
        cdn = 'https://cdn.invalid/audio'
        attempts, replacements = [], []
        started = threading.Event()

        def spawn(cmd, **kwargs):
            if cmd[0] == 'downloader':
                attempts.append((cmd[-1], '-f' in cmd))
                data = direct if cmd[-1] == cdn else fallback
                script = 'import sys; sys.stdout.buffer.write(%r)' % data
                if cancel and cmd[-1] == cdn:
                    script = 'import time; time.sleep(15)'
            else:
                script = 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'
            proc = managed_popen([sys.executable, '-c', script], **kwargs)
            if cmd[0] == 'encoder':
                started.set()
            return proc

        ns.update(_ensure_bin_in_path=lambda: None, _get_audio_url=lambda _: cdn,
                  _find_ytdlp=lambda: 'downloader', _find_ffmpeg=lambda: 'encoder',
                  _find_node=lambda: None, _lm_popen=spawn,
                  _replacement_for_unplayable=replacements.append)
        with patch('platform.machine', return_value='armv7l'), patch.dict(
                os.environ, {'YTM_BOUNDED_CACHE': '1'}):
            cache = ns['_lm_get_cache']()
            self.addCleanup(cache.close)
            with cache.reader('track') as (job, chunks):
                self.assertTrue(started.wait(3))
                if not cancel:
                    audio = b''.join(chunks)
            wait_for(lambda: job.finished)
            self.assertEqual(job.cancelled, cancel)
            self.assertEqual(cache.used, 0 if cancel else len(audio))
            self.assertEqual(len(job.procs), 2 * len(attempts))
            self.assertTrue(all(p.poll() is not None and p.stdout.closed for p in job.procs))
            expected = [(cdn, False)]
            if not direct and not cancel:
                expected.append(('https://music.youtube.com/watch?v=track', True))
            self.assertEqual(attempts, expected)
            self.assertEqual(replacements, [] if cancel or direct or fallback else ['track'])
            if not cancel:
                self.assertEqual(audio, direct or fallback)

    def test_arm_direct_url_skips_watch_page(self):
        self.arm_stream(b'direct', b'unexpected')

    def test_arm_empty_direct_url_retries_watch_page(self):
        self.arm_stream(b'', b'fallback')

    def test_arm_both_targets_empty_try_replacement_once(self):
        self.arm_stream(b'', b'')

    def test_arm_cancel_direct_download_without_retry(self):
        self.arm_stream(b'', b'unexpected', cancel=True)

    def test_proxy_wait_and_replacement_audio(self):
        from audio_cache import managed_popen
        ns = dict(__name__='proxy_test', __file__=str(PLUGIN/'ytmproxy.py'))
        exec(compile((PLUGIN/'ytmproxy.py').read_bytes(), 'ytmproxy.py', 'exec'), ns)
        calls = []
        release = threading.Event()
        self.addCleanup(release.set)

        def extract(video):
            calls.append(video)
            if video == 'replacement':
                release.wait(4)
            else:
                return 'https://cdn.invalid/unavailable'

        def spawn(cmd, **kwargs):
            if cmd[0] == 'downloader':
                script = "print('audio')" if cmd[-1].endswith('replacement') else 'pass'
            else:
                script = 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'
            return managed_popen([sys.executable, '-c', script], **kwargs)

        ns.update(_ensure_bin_in_path=lambda: None, _get_audio_url=extract,
                  _find_ytdlp=lambda: 'downloader', _find_ffmpeg=lambda: 'encoder',
                  _find_node=lambda: None, _lm_popen=spawn,
                  _replacement_for_unplayable=lambda _: 'replacement')
        with patch('platform.machine', return_value='armv7l'), patch.dict(
                os.environ, {'YTM_BOUNDED_CACHE': '1'}):
            cache = ns['_lm_get_cache']()
            self.addCleanup(cache.close)
            server = ThreadingHTTPServer(('127.0.0.1', 0), ns['_Handler'])
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            start = time.monotonic()
            url = 'http://127.0.0.1:%s/stream/missing?wait=0.2' % server.server_port
            with urlopen(url, timeout=2) as response:
                self.assertGreaterEqual(time.monotonic() - start, .17)
                self.assertFalse(release.is_set())
                release.set()
                self.assertEqual(response.read().strip(), b'audio')
            self.assertEqual(calls, ['missing', 'replacement'])
            job = cache.jobs['missing']
            wait_for(lambda: job.finished)
            self.assertEqual(len(job.procs), 6)
            self.assertTrue(all(proc.poll() is not None for proc in job.procs))
            self.assertTrue(all(proc.stdout.closed for proc in job.procs))

    def test_enabled_proxy_uses_budget_setting(self):
        ns = dict(__name__='proxy_test', __file__=str(PLUGIN/'ytmproxy.py'))
        exec(compile((PLUGIN/'ytmproxy.py').read_bytes(), 'ytmproxy.py', 'exec'), ns)
        with patch.dict(os.environ, {'YTM_BOUNDED_CACHE': '1', 'YTM_CACHE_MIB': '320'}):
            cache = ns['_lm_get_cache']()
            self.addCleanup(cache.close)
            self.assertEqual(cache.total, 320 * 1048576)
            self.assertEqual(cache.cfg['ahead_mib'], 8 if PART == 'part2' else 80)


    def test_heartbeat_combines_playing_and_paused_queues(self):
        text = (PLUGIN/'Plugin.pm').read_text(encoding='utf-8')
        if PART == 'part1':
            self.assertNotIn('_lowmem_tick', text)
            return
        fn = text[text.index('sub _lowmem_tick {'):]
        harness = r'''
use strict; use warnings; use Time::HiRes;
our ($sent, $timers);
{package FakePrefs; sub get { $_[1] eq 'proxy_port' ? 9876 : 1 }}
{package FakeTrack; sub url { 'ytm://'.$_[0]->[0] }}
{package Slim::Player::Client; sub clients { ('play', 'pause', 'stop') }}
{package Slim::Player::Source; sub playingSongIndex {1} sub playmode {$_[0]}}
{package Slim::Player::Playlist; sub count {4} sub track {bless [$_[0].$_[1]], 'FakeTrack'}}
{package Slim::Utils::Timers; sub setTimer { ++$main::timers }}
{package Slim::Networking::SimpleAsyncHTTP; sub new {bless {},$_[0]} sub get {$main::sent=$_[1]}}
{package URI::Escape; sub uri_escape {$_[0]}}
my $prefs=bless {}, 'FakePrefs';
my ($log, $_lowmem_enabled);
FUNCTION
_lowmem_tick();
die 'Unexpected heartbeat' if $sent || $timers;
$_lowmem_enabled=1;
_lowmem_tick();
die 'Wrong queue union' unless $sent eq 'http://127.0.0.1:9876/lowmem/plan?ids=pause1,pause2,play1,play2';
die 'Timer not scheduled' unless $timers == 1;
print 'ok';
'''.replace('FUNCTION',fn)
        self.assertEqual(perl_run(harness),'ok')

    def test_prefetch_depth_calls_expected_tracks(self):
        text = (PLUGIN/'ProtocolHandler.pm').read_text(encoding='utf-8')
        fn = text[text.index('sub _prefetch_with_client {'):text.index('\nsub _prefetch_next_track {')]
        harness = r'''
use strict; use warnings;
our ($depth, @calls, $enabled);
{package FakePrefs; sub get { $_[1] eq 'autoplay' ? 0 : $_[1] eq 'bounded_cache_enabled' ? $main::enabled : $main::depth }}
{package FakeTrack; sub url { 'ytm://video'.$_[0]->[0] }}
{package Slim::Player::Source; sub playingSongIndex {0}}
{package Slim::Player::Playlist; sub count {3} sub track {bless [$_[1]], 'FakeTrack'}}
{package Plugins::YouTubeMusic::API; sub prefetch {push @main::calls,$_[1]}}
my $prefs=bless {}, 'FakePrefs';
FUNCTION
_prefetch_with_client(bless {},'Client');
die 'Default queue-end behavior changed' if @calls;
$enabled=1;
for $depth (0,1,2) {
  @calls=(); _prefetch_with_client(bless {},'Client');
  die 'Wrong prefetch count' unless @calls==$depth;
  for my $i (0..$#calls) {die 'Wrong track' unless $calls[$i] eq 'video'.($i+1)}
}
print 'ok';
'''.replace('FUNCTION',fn)
        self.assertEqual(perl_run(harness),'ok')

    def test_no_device_config_or_untranslated_cache_labels(self):
        html=(PLUGIN/'HTML/EN/plugins/YouTubeMusic/settings/basic.html').read_text(encoding='utf-8')
        strings=(PLUGIN/'strings.txt').read_text(encoding='utf-8')
        cache, prefetch = html.split('title="PLUGIN_YOUTUBEMUSIC_PREFETCH"')
        self.assertIn('desc="PLUGIN_YOUTUBEMUSIC_CACHE_DESC"', cache)
        self.assertIn('PLUGIN_YOUTUBEMUSIC_CACHE_SHARED', cache)
        self.assertNotIn('cachePrefetchDepth', cache)
        section = prefetch.split('[% END %]')[0]
        self.assertIn('desc="PLUGIN_YOUTUBEMUSIC_PREFETCH_DESC"', section)
        self.assertIn('width:3em', section)
        self.assertIn('FOREACH n IN [0,1,2]', section)
        self.assertNotIn('disabled', section)
        self.assertLess(prefetch.index('id="cachePrefetchDepth"'), prefetch.index('id="prefetchLabel"'))
        self.assertIn('PLUGIN_YOUTUBEMUSIC_CACHE_PER_QUEUE', prefetch)
        self.assertIn('already-played audio is released when space is needed.', strings)
        self.assertIn('Set it to 0 to disable look-ahead. The default is 2.', strings)
        self.assertIn('No LMS restart is required.', strings)
        self.assertEqual(strings.count('<br/><br/>'), 3)
        self.assertEqual('3 simultaneous playback sources' in strings, PART == 'part2')
        for suffix in ('PREFETCH','PREFETCH_DESC','CACHE','CACHE_DESC','CACHE_ENABLE','CACHE_SIZE','CACHE_SHARED','CACHE_DEPTH','CACHE_PER_QUEUE','CACHE_INVALID'):
            self.assertIn('PLUGIN_YOUTUBEMUSIC_'+suffix+'\n',strings)
        self.assertNotIn('lowmem_config.json',(PLUGIN/'ytmproxy.py').read_text())
        self.assertNotIn('192', (PLUGIN/'audio_cache.py').read_text())

    def test_settings_defaults_save_and_invalid_budget(self):
        import re
        module = (PLUGIN/'Settings.pm').read_text(encoding='utf-8')
        module = re.sub(r'^use (?!strict|warnings).*?;\s*$', '', module, flags=re.M)
        module = module.replace('use strict;', "use strict;\nour @ISA=('FakeBase');\nsub preferences {bless {}, 'FakePrefs'}")
        harness = r'''
use strict; use warnings;
our %saved;
{package FakePrefs;
 sub get { $main::saved{$_[1]} }
 sub set { $main::saved{$_[1]}=$_[2] }
}
{package FakeBase;
 sub handler {
    my ($class, $client, $params) = @_;
    if ($params->{saveSettings}) {
        my ($prefs, @names) = $class->prefs();
        for my $name (@names) {
            $prefs->set($name, $params->{"pref_$name"}) if exists $params->{"pref_$name"};
        }
    }
    return $params;
 }
}
{package FakeLog; sub info {} }
{package Slim::Utils::Log; sub addLogCategory {bless {}, 'FakeLog'}}
{package Slim::Utils::Strings; sub string {'Invalid cache size'}}
{package Slim::Networking::SimpleAsyncHTTP; sub new {bless {},$_[0]} sub get {}}
{package URI::Escape; sub uri_escape {$_[0]}}
MODULE
package main;
my $class='Plugins::YouTubeMusic::Settings';
my $p=$class->handler(undef,{});
die 'Not opt-in' unless $p->{pref_bounded_cache_enabled}==0;
die 'Wrong default budget' unless $p->{pref_cache_limit_mib}==256;
die 'Wrong default depth' unless $p->{pref_cache_prefetch_tracks}==2;
$class->handler(undef,{saveSettings=>1,pref_bounded_cache_enabled=>1,pref_cache_limit_mib=>320,pref_cache_prefetch_tracks=>1});
die 'Not saved' unless $saved{bounded_cache_enabled}==1 && $saved{cache_limit_mib}==320 && $saved{cache_prefetch_tracks}==1;
for my $bad ('','x',63,4097,-1,'12.5') {
 my $p=$class->handler(undef,{saveSettings=>1,pref_bounded_cache_enabled=>1,pref_cache_limit_mib=>$bad});
 die 'Bad size saved' unless $saved{cache_limit_mib}==320 && $p->{cache_error};
}
for my $size ('', 'x', 4097, 64, undef) {
 my $params = {saveSettings=>1, pref_cache_prefetch_tracks=>0};
 $params->{pref_cache_limit_mib}=$size if defined $size;
 my $p=$class->handler(undef,$params);
 die 'Disabled size blocked saving' if $p->{cache_error} || !$p->{saveSettings};
 die 'Disabled setting lost budget' unless $saved{bounded_cache_enabled}==0 && $saved{cache_limit_mib}==320;
 die 'Look-ahead not saved' unless $saved{cache_prefetch_tracks}==0;
}
for my $size (64,4096) {
 my $p=$class->handler(undef,{saveSettings=>1,pref_bounded_cache_enabled=>1,pref_cache_limit_mib=>$size});
 die 'Valid boundary rejected' if $p->{cache_error} || $saved{cache_limit_mib} != $size;
}
print 'ok';
'''.replace('MODULE',module)
        self.assertEqual(perl_run(harness),'ok')

if __name__=='__main__': unittest.main()
