"""Bounded audio cache with shared byte accounting. Standard library only, Python 3.9+."""
import collections
import contextlib
import logging
import os
import subprocess
import threading
import time

CHUNK = 65536
DEFAULTS = dict(total_mib=256, track_mib=128, ahead_mib=64,
                min_available_mib=0, idle_seconds=600,
                first_byte_seconds=90, stall_seconds=90,
                max_pending_jobs=12, max_cached_entries=64,
                max_playback_sources=5, max_background_sources=2,
                max_sources=5)
_tls = threading.local()


def cancelled():
    job = getattr(_tls, 'job', None)
    return job is not None and job.cancelled


def managed_popen(*args, **kwargs):
    job = getattr(_tls, 'job', None)
    if job and job.cancelled:
        raise RuntimeError('Download cancelled')
    # A full stderr pipe would block the encoder while we read stdout.
    if job and kwargs.get('stderr') == subprocess.PIPE:
        kwargs['stderr'] = subprocess.DEVNULL
    if job and os.name == 'posix':
        kwargs['start_new_session'] = True
    proc = subprocess.Popen(*args, **kwargs)
    if job:
        with job.manager.cv:
            job.procs.append(proc)
            cancelled = job.cancelled
        if cancelled:
            job.manager.stop_processes(job)
    return proc


class RangeError(ValueError):
    def __init__(self, size=None):
        self.size = size


class Job:
    def __init__(self, manager, video):
        self.manager, self.video = manager, video
        self.parts = collections.OrderedDict()
        self.end = self.size = 0
        self.done = self.cancelled = self.rolling = False
        self.error = None
        self.readers = {}
        self.procs = []
        self.touched = self.progress = time.monotonic()
        self.finished = False
        self.playback_requested = False
        self.source_active = False
        self.paused = True  # queued work is not a stalled source


class Cache:
    def __init__(self, source, config=None, memory=lambda: None):
        config = dict(config or {})
        total_mib = config.get('total_mib', DEFAULTS['total_mib'])
        defaults = dict(DEFAULTS, track_mib=max(1, total_mib // 2),
                        ahead_mib=max(1, total_mib // 4))
        self.cfg = dict(defaults, **config)
        for key in DEFAULTS:
            if not isinstance(self.cfg[key], int) or self.cfg[key] < (0 if key == 'min_available_mib' else 1):
                raise ValueError('Invalid cache setting: ' + key)
        self.total = self.cfg['total_mib'] * 1048576
        self.track = self.cfg['track_mib'] * 1048576
        self.ahead = self.cfg['ahead_mib'] * 1048576
        if not CHUNK <= self.ahead <= self.track <= self.total:
            raise ValueError('Require chunk <= ahead <= track <= total')
        if self.cfg['max_playback_sources'] > self.cfg['max_sources']:
            raise ValueError('Playback source limit must fit total source limit')
        spare = self.total - self.ahead * self.cfg['max_background_sources']
        self.unread_window = (spare // self.cfg['max_playback_sources'] // CHUNK) * CHUNK
        if self.unread_window < CHUNK:
            raise ValueError('Cache too small for the configured playback/background lanes')
        self.source, self.memory = source, memory
        self.cv = threading.Condition(threading.RLock())
        self.jobs = collections.OrderedDict()
        self.used = 0
        self.closed = False
        self.on_parent_exit = None
        self.parent_pid = os.getppid()
        threading.Thread(target=self._watch, daemon=True).start()

    def _drop_parts(self, job):
        self.used -= job.size
        job.size = 0
        job.parts.clear()

    def _cancel(self, job, reason):
        job.cancelled = True
        job.error = reason
        self._drop_parts(job)
        logging.info('Audio cache cancel video=%s reason=%s', job.video, reason)
        self.cv.notify_all()

    def _evict(self, exclude):
        # Evict completed entries only when no reader is using them.
        for job in sorted(self.jobs.values(), key=lambda j: j.touched):
            if job is not exclude and job.done and job.finished and not job.readers:
                self._drop_parts(job)
                self.jobs.pop(job.video, None)
                return True
        return False

    def _trim_entries(self):
        while sum(j.done and not j.readers for j in self.jobs.values()) > self.cfg['max_cached_entries']:
            if not self._evict(None):
                break

    def _reclaim_consumed(self, exclude):
        # A completed reader can remain attached while other players catch up.
        # Do not let its already-consumed bytes deadlock the shared budget.
        for job in sorted(self.jobs.values(), key=lambda j: j.touched):
            if job is exclude or not job.readers or not job.parts:
                continue
            offset, data = next(iter(job.parts.items()))
            if offset + len(data) <= min(job.readers.values()):
                job.parts.popitem(last=False)
                job.size -= len(data)
                self.used -= len(data)
                job.rolling = True
                return True
        return False

    def get(self, video, playback=False):
        with self.cv:
            if self.closed:
                raise RuntimeError('Cache closed')
            job = self.jobs.get(video)
            if job and job.done and not job.readers and (job.rolling or not job.size):
                self._drop_parts(job)
                self.jobs.pop(video)
                job = None
            if job and not job.cancelled:
                job.touched = time.monotonic()
                if playback:
                    if (job.source_active and not job.playback_requested
                            and sum(j.source_active and j.playback_requested
                                    for j in self.jobs.values()) >= self.cfg['max_playback_sources']):
                        raise RuntimeError('Playback source limit reached; retry shortly')
                    if not job.playback_requested:
                        job.progress = time.monotonic()
                    job.playback_requested = True
                    self.cv.notify_all()
                return job
            if job:
                if not job.finished:
                    raise RuntimeError('Previous download is stopping; retry shortly')
                self.jobs.pop(video)
            pending = [j for j in self.jobs.values() if not j.done and not j.cancelled]
            if len(pending) >= self.cfg['max_pending_jobs']:
                # Overload admission must not let speculative jobs block playback.
                victim = next((j for j in pending if not j.playback_requested
                               and not j.source_active and not j.readers), None)
                if not playback or victim is None:
                    raise RuntimeError('Pending audio job limit reached; retry shortly')
                self._cancel(victim, 'admission priority for playback')
            job = Job(self, video)
            job.playback_requested = playback
            self.jobs[video] = job
            threading.Thread(target=self._produce, args=(job,), daemon=True).start()
            return job

    def _can_start(self, job):
        active = [j for j in self.jobs.values() if j.source_active]
        if len(active) >= self.cfg['max_sources']:
            return False
        same = sum(j.playback_requested == job.playback_requested for j in active)
        limit = 'max_playback_sources' if job.playback_requested else 'max_background_sources'
        return same < self.cfg[limit]

    def _acquire_source(self, job):
        # A paused source keeps its slot until its processes have exited.
        with self.cv:
            while not job.cancelled and not self.closed:
                if self._can_start(job):
                    job.source_active = True
                    job.paused = False
                    job.progress = time.monotonic()
                    return True
                self.cv.wait(.1)
            return False

    def _produce(self, job):
        _tls.job = job
        generator = None
        try:
            if not self._acquire_source(job):
                return
            generator = self.source(job.video)
            while True:
                # Reserve space BEFORE reading the next chunk. Pipe backpressure
                # pauses yt-dlp/ffmpeg once the future-track prefix is full.
                with self.cv:
                    while True:
                        if job.cancelled or self.closed:
                            return
                        limit = self.track if job.readers else self.ahead
                        if not job.readers and job.size + CHUNK > limit:
                            job.paused = True
                            self.cv.wait(.2)
                            continue
                        # Leave a first-chunk reservation for each not-yet-primed
                        # playback lane, even if its reader arrives slightly later.
                        # Otherwise greedy producers can fill all RAM before a
                        # third stream produces its first byte.
                        primed_others = sum(j is not job and j.source_active
                            and j.playback_requested and j.end > 0 for j in self.jobs.values())
                        unprimed = max(0, self.cfg['max_playback_sources']
                            - primed_others - int(job.playback_requested))
                        budget = self.total - unprimed * CHUNK
                        if (job.size + CHUNK > limit or self.used + CHUNK > budget) and job.readers:
                            floor = min(job.readers.values())
                            while job.parts:
                                offset, data = next(iter(job.parts.items()))
                                if offset + len(data) > floor:
                                    break
                                job.parts.popitem(last=False)
                                job.size -= len(data)
                                self.used -= len(data)
                                job.rolling = True
                                if job.size + CHUNK <= limit and self.used + CHUNK <= budget:
                                    break
                        while self.used + CHUNK > budget and (self._evict(job) or self._reclaim_consumed(job)):
                            pass
                        mem = self.memory()
                        low = mem is not None and mem < self.cfg['min_available_mib'] * 1048576
                        if low:
                            if self._evict(job):
                                continue
                            self._cancel(job, 'low available memory')
                            return
                        unread = job.end - min(job.readers.values()) if job.readers else 0
                        fair = not job.readers or unread + CHUNK <= self.unread_window
                        if fair and job.size + CHUNK <= limit and self.used + CHUNK <= budget:
                            self.used += CHUNK  # reservation shared by all writers
                            job.paused = False
                            job.progress = time.monotonic()
                            break
                        job.paused = True
                        self.cv.wait(.2)
                try:
                    data = next(generator)
                    if not isinstance(data, bytes) or len(data) > CHUNK:
                        raise ValueError('Source must yield bytes chunks <= 64 KiB')
                except StopIteration:
                    with self.cv:
                        self.used -= CHUNK
                        self.cv.notify_all()
                    return
                except BaseException:
                    with self.cv:
                        self.used -= CHUNK
                    raise
                with self.cv:
                    self.used -= CHUNK
                    if job.cancelled:
                        return
                    if data:
                        job.parts[job.end] = data
                        job.size += len(data)
                        job.end += len(data)
                        self.used += len(data)
                    job.progress = time.monotonic()
                    self.cv.notify_all()
        except Exception as exc:
            logging.exception('Audio cache producer failed video=%s', job.video)
            with self.cv:
                if not job.cancelled:
                    self._cancel(job, str(exc))
        finally:
            # Stop children before closing the generator (which may wait on EOF).
            self.stop_processes(job)
            if generator is not None:
                with contextlib.suppress(Exception):
                    generator.close()
            # Only the producer closes pipes, after any blocking read returns.
            for proc in job.procs:
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        with contextlib.suppress(OSError):
                            pipe.close()
            _tls.job = None
            with self.cv:
                job.done = not job.cancelled
                job.finished = True
                job.source_active = False
                self._trim_entries()
                self.cv.notify_all()

    @contextlib.contextmanager
    def reader(self, video, start=0):
        token = object()
        # Pin the same entry we validated before eviction can run.
        with self.cv:
            if start:
                job = self.jobs.get(video)
                if not job or job.cancelled or job.rolling:
                    raise RangeError()
                if job.done:
                    if start < 0 or start >= job.end:
                        raise RangeError(job.end)
                else:
                    # A seek into a track that is still downloading (usually
                    # the one now playing). Download runs faster than real
                    # time, so wait for it to reach the offset instead of
                    # failing the track. This only ever joins an existing
                    # job; it never starts one for a ranged request.
                    job = self.get(video, playback=True)
            else:
                job = self.get(video, playback=True)
                if job.rolling:
                    raise RangeError()
            job.readers[token] = start
            job.touched = time.monotonic()
            self.cv.notify_all()
        try:
            yield job, self._read(job, token)
        finally:
            stop = False
            with self.cv:
                job.readers.pop(token, None)
                job.touched = time.monotonic()
                self._trim_entries()
                if not job.readers and not job.done and not job.cancelled:
                    self._cancel(job, 'last audio reader disconnected')
                    stop = True
                self.cv.notify_all()
            if stop:
                self.stop_processes(job)

    def _read(self, job, token):
        while True:
            with self.cv:
                position = job.readers[token]
                while True:
                    if job.cancelled:
                        raise RuntimeError(job.error)
                    if position in job.parts:
                        found = position, job.parts[position]
                        break
                    found = None
                    if position < job.end:
                        found = next(((o, d) for o, d in job.parts.items()
                                      if o <= position < o + len(d)), None)
                    if found:
                        break
                    if job.done:
                        return
                    self.cv.wait(.2)
                offset, data = found
                data = data[position - offset:]
            yield data
            with self.cv:
                job.readers[token] = position + len(data)
                job.touched = time.monotonic()
                self.cv.notify_all()

    def stop_processes(self, job):
        with self.cv:
            procs = list(job.procs)
        for proc in procs:
            # Each managed POSIX child owns a session, including its helpers.
            if proc.poll() is not None:
                continue
            if os.name == 'posix':
                import signal
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
            else:
                with contextlib.suppress(Exception):
                    proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(Exception):
                    proc.kill()
                    proc.wait(timeout=1)

    def sweep(self):
        stopped = []
        with self.cv:
            now = time.monotonic()
            for job in list(self.jobs.values()):
                if job.cancelled:
                    if not job.finished:
                        stopped.append(job)
                    if job.finished:
                        self.jobs.pop(job.video, None)
                    continue
                idle = not job.readers and now - job.touched > self.cfg['idle_seconds']
                timeout = self.cfg['first_byte_seconds'] if job.end == 0 else self.cfg['stall_seconds']
                queued = job.readers and not job.source_active
                stalled = not job.done and (
                    (not job.paused and now - job.progress > timeout) or
                    (queued and now - job.progress > timeout))
                if (idle and not job.done) or stalled:
                    self._cancel(job, 'idle' if idle else 'source stalled')
                    stopped.append(job)
        for job in stopped:
            self.stop_processes(job)

    def _watch(self):
        while not self.closed:
            time.sleep(.5)
            if self.parent_pid > 1 and os.getppid() != self.parent_pid:
                self.close()
                if self.on_parent_exit:
                    self.on_parent_exit()
                return
            self.sweep()

    def close(self):
        with self.cv:
            self.closed = True
            jobs = list(self.jobs.values())
            for job in jobs:
                self._cancel(job, 'shutdown')
        for job in jobs:
            self.stop_processes(job)


def serve(handler, cache, video, mime, response_wait=0):
    """Completed files support byte ranges; live responses never invent a size."""
    import re
    requested_at = time.monotonic()
    raw_range = handler.headers.get('Range', '')
    match = re.fullmatch(r'bytes=([0-9]{1,20})-', raw_range) if raw_range else None
    if raw_range and not match:
        handler.send_error(416, 'Only open-ended byte ranges supported')
        return
    start = int(match.group(1)) if match else 0
    sent_headers = False
    try:
        handler.connection.settimeout(15)
        with cache.reader(video, start) as (job, chunks):
            # LMS allows a short window to detect unavailable tracks.
            import math
            try:
                hold = float(response_wait)
                hold = min(20.0, max(0.0, hold)) if math.isfinite(hold) else 0.0
            except (TypeError, ValueError):
                hold = 0.0
            deadline = requested_at + hold
            with cache.cv:
                while ((not job.end or job.end <= start) and not job.done
                       and not job.cancelled and time.monotonic() < deadline):
                    cache.cv.wait(min(.1, max(0, deadline - time.monotonic())))
                if job.cancelled:
                    raise RuntimeError(job.error)
                empty = job.done and not job.end
            if empty:
                handler.send_error(404, 'Track unavailable')
                return
            with cache.cv:
                complete, size = job.done and not job.rolling, job.end
            handler.send_response(206 if start else 200)
            handler.send_header('Content-Type', mime)
            handler.send_header('Connection', 'close')
            handler.send_header('Cache-Control', 'no-cache')
            handler.send_header('Accept-Ranges', 'bytes' if complete else 'none')
            if complete:
                handler.send_header('Content-Length', str(size - start))
                if start:
                    handler.send_header('Content-Range', 'bytes %d-%d/%d' % (start, size-1, size))
            elif start:
                # Length unknown yet; LMS only checks where the range starts.
                handler.send_header('Content-Range', 'bytes %d-' % start)
            handler.end_headers()
            sent_headers = True
            handler.wfile.flush()
            for chunk in chunks:
                handler.wfile.write(chunk)
                handler.wfile.flush()
    except RangeError as exc:
        handler.send_response(416)
        if exc.size is not None:
            handler.send_header('Content-Range', 'bytes */%d' % exc.size)
        handler.send_header('Content-Length', '0')
        handler.send_header('Connection', 'close')
        handler.end_headers()
    except (BrokenPipeError, ConnectionResetError, TimeoutError):
        pass
    except Exception as exc:
        logging.warning('Audio cache HTTP video=%s error=%s', video, exc)
        if not sent_headers:
            handler.send_error(503, 'Audio unavailable; retry shortly')
    finally:
        handler.close_connection = True
