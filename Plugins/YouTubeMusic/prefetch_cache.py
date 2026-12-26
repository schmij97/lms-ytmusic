"""Playback-aware prefetch policy on top of the bounded cache."""
import time
from audio_cache import Cache as BoundedCache


class Cache(BoundedCache):
    def __init__(self, source, config=None, **kwargs):
        settings = dict(ahead_mib=8, max_playback_sources=3)
        settings.update(config or {})
        super().__init__(source, settings, **kwargs)

    def _can_start(self, job):
        if not super()._can_start(job):
            return False
        if job.playback_requested:
            return True
        # Start speculative downloads in request order after waiting playback.
        waiting = [j for j in self.jobs.values()
                   if not j.source_active and not j.done and not j.cancelled]
        return waiting[0] is job and not any(j.playback_requested for j in waiting)

    def plan(self, wanted):
        """LMS heartbeat: union of current/future tracks across all players."""
        stopped = []
        with self.cv:
            now = time.monotonic()
            for job in self.jobs.values():
                if job.video in wanted:
                    job.touched = now
                elif not job.readers and not job.done and not job.cancelled and now - job.touched > 10:
                    self._cancel(job, 'no player needs this track')
                    stopped.append(job)
        for job in stopped:
            self.stop_processes(job)
