import threading
import time
import unittest
import subprocess
import sys
import os
from pathlib import Path
PLUGIN=Path(__file__).resolve().parents[1]/'Plugins/YouTubeMusic'
sys.path.insert(0,str(PLUGIN))
from audio_cache import CHUNK, managed_popen, serve
try:
    from prefetch_cache import Cache
except ImportError:
    from audio_cache import Cache



def wait_until(fn, timeout=4):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return
        time.sleep(.01)
    raise AssertionError('Timed out')


class CacheTests(unittest.TestCase):
    def test_source_finished_empty_before_reader_is_registered(self):
        from unittest.mock import patch
        c = self.make(lambda _: iter(()))
        job = c.get('empty', playback=True)
        wait_until(lambda: job.done and job.finished)
        with patch.object(c, 'get', return_value=job):
            with c.reader('empty') as (_, chunks):
                self.assertEqual(list(chunks), [])
            with self.assertRaises(ValueError):
                with c.reader('empty', 1):
                    pass

    def make(self, source, **cfg):
        settings = dict(total_mib=4, track_mib=2, ahead_mib=1,
                        max_background_sources=1, max_sources=4, max_playback_sources=3, min_available_mib=128)
        settings.update(cfg)
        cache = Cache(source, settings,
                      memory=lambda: 1024**3)
        self.addCleanup(cache.close)
        return cache

    def test_long_future_pauses_then_streams_intact_beyond_budget(self):
        count = 100
        def source(_):
            for i in range(count):
                yield bytes([i % 251]) * CHUNK
        c = self.make(source)
        j = c.get('long')
        wait_until(lambda: j.paused and j.end == 1048576)
        self.assertEqual(j.end, 1048576)
        time.sleep(.1)
        self.assertEqual(j.end, 1048576)
        total = 0
        with c.reader('long') as (_, chunks):
            for i, chunk in enumerate(chunks):
                self.assertEqual(chunk, bytes([i % 251]) * CHUNK)
                total += len(chunk)
                self.assertLessEqual(c.used, c.total)
                self.assertLessEqual(j.size, c.track)
        self.assertEqual(total, count * CHUNK)
        self.assertTrue(j.rolling)

    def test_short_previous_and_byte_seek(self):
        data = b'0123456789' * 10000
        def source(_):
            for i in range(0, len(data), CHUNK):
                yield data[i:i+CHUNK]
        c = self.make(source)
        with c.reader('first') as (_, chunks):
            self.assertEqual(b''.join(chunks), data)
        with c.reader('second') as (_, chunks):
            self.assertEqual(b''.join(chunks), data)
        with c.reader('first', 12345) as (_, chunks):
            self.assertEqual(b''.join(chunks), data[12345:])

    def test_duplicate_requests_have_one_writer(self):
        calls = []
        def source(video):
            calls.append(video)
            for _ in range(50):
                yield b'x' * CHUNK
        c = self.make(source)
        threads = [threading.Thread(target=c.get, args=('same',)) for _ in range(20)]
        for t in threads: t.start()
        for t in threads: t.join()
        wait_until(lambda: calls)
        self.assertEqual(calls, ['same'])

    def test_cancel_idle_releases_bytes_and_allows_new_jobs(self):
        def source(_):
            for _ in range(100): yield b'x' * CHUNK
        c = self.make(source, idle_seconds=1)
        j = c.get('future')
        wait_until(lambda: j.paused and j.end == 1048576)
        wait_until(lambda: j.cancelled, timeout=3)
        wait_until(lambda: j.finished)
        c.sweep()
        self.assertEqual(c.used, 0)
        self.assertNotIn('future', c.jobs)

    def test_two_live_readers_receive_identical_data(self):
        def source(_):
            for i in range(80): yield bytes([i]) * CHUNK
        c = self.make(source)
        with c.reader('same') as (_, one), c.reader('same') as (_, two):
            for i in range(80):
                self.assertEqual(next(one), bytes([i]) * CHUNK)
                self.assertEqual(next(two), bytes([i]) * CHUNK)
            self.assertEqual(list(one), [])
            self.assertEqual(list(two), [])

    def test_pressure_aborts_instead_of_growing(self):
        def source(_):
            for _ in range(100): yield b'x' * CHUNK
        c = self.make(source)
        c.memory = lambda: 1
        j = c.get('pressure')
        wait_until(lambda: j.cancelled)
        wait_until(lambda: j.finished)
        self.assertEqual(c.used, 0)
        self.assertIn('memory', j.error)

    def test_lru_keeps_recent_complete_entry_within_total(self):
        def source(_):
            for _ in range(24): yield b'x' * CHUNK
        c = self.make(source)
        for video in ('one', 'two', 'three'):
            with c.reader(video) as (_, chunks):
                for _ in chunks: pass
            self.assertLessEqual(c.used, c.total)
        self.assertIn('two', c.jobs)
        self.assertIn('three', c.jobs)
        self.assertNotIn('one', c.jobs)

    def test_stalled_source_children_are_terminated_and_reaped(self):
        spawned = []
        def source(_):
            proc = managed_popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                 stdout=subprocess.PIPE)
            spawned.append(proc)
            try:
                data = proc.stdout.read(CHUNK)
                if data: yield data
            finally:
                proc.stdout.close()
        c = self.make(source, first_byte_seconds=1)
        j = c.get('stall')
        wait_until(lambda: spawned)
        wait_until(lambda: j.cancelled, timeout=3)
        wait_until(lambda: spawned[0].poll() is not None)
        wait_until(lambda: j.finished)
        self.assertEqual(c.used, 0)

    def test_http_completed_range_and_live_seek_rejected(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError
        data = bytes(range(256)) * 1024
        def source(_):
            for i in range(0, len(data), CHUNK): yield data[i:i+CHUNK]
        c = self.make(source)
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self): serve(self, c, self.path[1:], 'audio/flac')
            def log_message(self, *_): pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = 'http://127.0.0.1:%s/' % server.server_port
        with urlopen(base + 'one', timeout=3) as response:
            self.assertEqual(response.read(), data)
        with urlopen(Request(base + 'one', headers={'Range': 'bytes=12345-'}), timeout=3) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers['Content-Range'], 'bytes 12345-262143/262144')
            self.assertEqual(response.read(), data[12345:])
        # A seek into a track that is still downloading joins the live job
        # and answers from the requested offset (it must not fail the track).
        def long_source(_):
            for _ in range(100): yield b'x' * CHUNK
        c.source = long_source
        job = c.get('long')
        wait_until(lambda: job.paused and job.end == 1048576)
        with urlopen(Request(base + 'long', headers={'Range': 'bytes=1048600-'}), timeout=5) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers['Content-Range'], 'bytes 1048600-')
            self.assertEqual(response.read(1000), b'x' * 1000)
        self.assertTrue(job.playback_requested)
        for name in ('unknown', 'one'):
            with self.assertRaises(HTTPError) as exc:
                urlopen(Request(base + name, headers={'Range': 'bytes=262144-'}), timeout=3)
            self.assertEqual(exc.exception.code, 416)
        self.assertEqual(exc.exception.headers['Content-Range'], 'bytes */262144')
        self.assertNotIn('unknown', c.jobs)

    def test_reader_pins_entry_before_another_writer_can_evict_it(self):
        c = self.make(lambda _: iter([b'abc']))
        job = c.get('cached')
        wait_until(lambda: job.finished)
        with c.reader('cached', 1) as (entry, chunks):
            with c.cv:
                self.assertFalse(c._evict(None))
            self.assertIs(entry, job)
            self.assertEqual(b''.join(chunks), b'bc')

    def test_cancel_during_read_returns_reservation_once(self):
        gate = threading.Event()
        entered = threading.Event()
        def source(_):
            entered.set()
            gate.wait(3)
            yield b'late'
        c = self.make(source)
        with c.reader('blocked') as (job, _):
            self.assertTrue(entered.wait(2))
        self.assertEqual(c.used, CHUNK)
        gate.set()
        wait_until(lambda: job.finished)
        self.assertEqual(c.used, 0)
        self.assertFalse(job.parts)

    def test_waiting_playback_expires_when_all_slots_are_busy(self):
        def source(_):
            while True:
                yield b'x' * CHUNK
        c = self.make(source, max_sources=1, max_playback_sources=1, first_byte_seconds=1)
        with c.reader('busy') as (_, first):
            next(first)
            with c.reader('queued') as (job, chunks):
                wait_until(lambda: job.cancelled, timeout=3)
                with self.assertRaises(RuntimeError):
                    next(chunks)

    def test_long_previous_restarts_from_zero(self):
        calls = []
        def source(video):
            calls.append(video)
            for _ in range(50): yield b'x' * CHUNK
        c = self.make(source)
        with c.reader('long') as (_, chunks):
            self.assertEqual(sum(map(len, chunks)), 50 * CHUNK)
        with c.reader('long') as (_, chunks):
            self.assertEqual(sum(map(len, chunks)), 50 * CHUNK)
        self.assertEqual(calls, ['long', 'long'])

    def test_playback_heartbeat_preserves_future_and_cancels_after_radio(self):
        def source(_):
            for _ in range(100): yield b'x' * CHUNK
        c = self.make(source)
        one, two = c.get('player-one-next'), c.get('player-two-next')
        wait_until(lambda: one.paused and two.paused)
        with c.cv:
            one.touched = two.touched = time.monotonic() - 20
        c.plan({'player-two-next'})
        self.assertTrue(one.cancelled)
        self.assertFalse(two.cancelled)
        with c.cv:
            two.touched = time.monotonic() - 20
        c.plan(set())
        self.assertTrue(two.cancelled)
        with c.reader('playing') as (job, chunks):
            with c.cv:
                job.touched = time.monotonic() - 20
            c.plan(set())
            self.assertFalse(job.cancelled)
            self.assertEqual(next(chunks), b'x' * CHUNK)


    def test_three_players_each_have_next_with_one_background_pipeline(self):
        from contextlib import ExitStack
        calls = []
        def source(video):
            calls.append(video)
            for i in range(80): yield bytes([i]) * CHUNK
        c = self.make(source)
        futures = [c.get('next-%d' % i) for i in range(3)]
        wait_until(lambda: futures[0].end == 1048576 and futures[0].paused)
        self.assertEqual(sum(j.source_active for j in futures), 1)
        with ExitStack() as stack:
            streams = [stack.enter_context(c.reader('current-%d' % i))[1] for i in range(3)]
            for block in range(80):
                for stream in streams:
                    self.assertEqual(next(stream), bytes([block]) * CHUNK)
                    self.assertLessEqual(c.used, c.total)
                    self.assertLessEqual(sum(j.source_active for j in c.jobs.values()), 4)
                    self.assertLessEqual(sum(j.source_active and not j.playback_requested
                                             for j in c.jobs.values()), 1)
            for stream in streams: self.assertEqual(list(stream), [])
        self.assertEqual(len([j for j in c.jobs.values() if not j.done and not j.cancelled]), 3)
        self.assertIn('next-0', calls)
        self.assertNotIn('next-1', calls)  # queued, NOT forgotten or rejected
        with c.reader('next-0') as (_, chunks):
            wait_until(lambda: 'next-1' in calls)
            self.assertEqual(sum(map(len, chunks)), 80 * CHUNK)

    def test_completed_entries_do_not_exhaust_pending_admission(self):
        def source(video):
            if video.startswith('old'):
                yield b'a' * CHUNK
            else:
                for _ in range(80): yield b'b' * CHUNK
        c = self.make(source, max_pending_jobs=3)
        for i in range(8):
            with c.reader('old-%d' % i) as (_, chunks):
                self.assertEqual(sum(map(len, chunks)), CHUNK)
        self.assertEqual(sum(j.done for j in c.jobs.values()), 8)
        jobs = [c.get('future-%d' % i) for i in range(3)]
        self.assertEqual(len(jobs), 3)
        # Full queue of speculative jobs: playback takes a queued slot.
        with c.reader('current') as (_, chunks):
            self.assertEqual(next(chunks), b'b' * CHUNK)
        self.assertTrue(any(j.cancelled for j in jobs))


    def test_http_headers_arrive_before_delayed_first_audio_byte(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from http.client import HTTPConnection
        release = threading.Event()
        self.addCleanup(release.set)
        def source(_):
            release.wait(3)
            yield b'delayed-audio'
        c = self.make(source)
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self): serve(self, c, 'slow', 'audio/flac')
            def log_message(self, *_): pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=.5)
        self.addCleanup(conn.close)
        conn.request('GET', '/')
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertFalse(release.is_set())
        release.set()
        self.assertEqual(response.read(), b'delayed-audio')

    def test_v156_response_wait_has_deadline_and_reports_empty_source(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from http.client import HTTPConnection
        release = threading.Event()
        self.addCleanup(release.set)
        def source(video):
            if video == 'empty':
                return
            release.wait(3)
            yield b'audio-after-deadline'
        c = self.make(source)
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                serve(self, c, self.path[1:], 'audio/flac', response_wait=.15)
            def log_message(self, *_): pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=1)
        self.addCleanup(conn.close)
        conn.request('GET', '/slow')
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertFalse(release.is_set())  # headers bounded even with no audio
        release.set()
        self.assertEqual(response.read(), b'audio-after-deadline')
        conn.close()
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=1)
        self.addCleanup(conn.close)
        conn.request('GET', '/empty')
        response = conn.getresponse()
        self.assertEqual(response.status, 404)
        response.read()

    def test_three_players_and_two_background_prefixes_share_one_budget(self):
        from contextlib import ExitStack
        def source(video):
            for i in range(60): yield bytes([i]) * CHUNK
        c = self.make(source, max_background_sources=2, max_sources=5)
        futures = [c.get('future-%d' % i) for i in range(6)]
        wait_until(lambda: sum(j.end == 1048576 and j.paused for j in futures) == 2)
        self.assertEqual(sum(j.source_active for j in futures), 2)
        with ExitStack() as stack:
            streams = [stack.enter_context(c.reader('current-%d' % i))[1] for i in range(3)]
            for i in range(60):
                for stream in streams:
                    self.assertEqual(next(stream), bytes([i]) * CHUNK)
                    self.assertLessEqual(c.used, c.total)
                    self.assertLessEqual(sum(j.source_active for j in c.jobs.values()), 5)
            for stream in streams:
                self.assertEqual(list(stream), [])
        self.assertEqual(len([j for j in futures if not j.cancelled]), 6)




if __name__ == '__main__':
    unittest.main()
