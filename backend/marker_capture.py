"""Passively record transverse tape crossings from autonomous line events."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from queue import Empty, SimpleQueue
import time

from basic_line_follower import CENTER
from experiment_log import Station, number


ALL_BLACK = (0, 0, 0, 0)
MARKER_CONFIRMATION_SAMPLES = 3


@dataclass(frozen=True)
class MarkerHit:
    monotonic: float
    triggered_at: datetime
    turn_index: int


@dataclass(frozen=True)
class RouteEnd:
    monotonic: float
    reason: str


class MarkerCapture:
    """Offer line events in the controller thread and record them in one worker."""

    def __init__(self, now=None, *, clock=time.monotonic):
        self.now = now or (lambda: datetime.now().astimezone())
        self.clock = clock
        self.events = SimpleQueue()
        self.started = self.ended = False
        self.detector_segment = None
        self.last_frame = self.last_sample_count = None
        self.center_frames = self.black_frames = 0
        self.marker_latched = False
        self.crossing = None
        self.last_outcome = 0.0

    def observe(self, entry):
        """Process fresh physical-order samples without I/O or motor calls."""
        event = entry['event']
        if self.ended:
            return
        if event == 'start_armed':
            self.started = True
        if not self.started:
            return
        if event in ('stop', 'failure'):
            self.ended = True
            self.events.put(RouteEnd(self.clock(), entry['reason']))
            return
        if event != 'sample':
            return
        frame = entry.get('sample_monotonic')
        count = entry.get('sample_count')
        if frame is None or type(count) is not int or count < 1:
            return
        if self.last_frame is not None and (frame <= self.last_frame or count <= self.last_sample_count):
            return  # Cached reads do not count as new probe samples.
        contiguous = self.last_sample_count is None or count == self.last_sample_count + 1
        self.last_frame, self.last_sample_count = frame, count
        segment = entry.get('turn_index')
        following = entry.get('phase') == 'follow'
        if not following or segment != self.detector_segment or not contiguous:
            # A skipped acquisition or phase/segment change breaks a streak.
            self.detector_segment = segment
            self.center_frames = self.black_frames = 0
            self.crossing = None
        if not following or segment is None:
            return

        values = tuple(entry['values'])
        if values != ALL_BLACK:
            self.black_frames = 0
            self.crossing = None
            self.center_frames = self.center_frames + 1 if values == CENTER else 0
            if self.center_frames >= 2:
                self.center_frames = 2
                self.marker_latched = False
            return

        self.center_frames = 0
        if self.marker_latched:
            return
        if self.black_frames == 0:
            # Keep the crossing time at entry, even though we confirm on frame 3.
            wall_time = self.now() - timedelta(seconds=max(0.0, self.clock() - frame))
            self.crossing = MarkerHit(frame, wall_time, segment)
        self.black_frames += 1
        if self.black_frames == MARKER_CONFIRMATION_SAMPLES:
            self.events.put(self.crossing)
            self.marker_latched = True  # Re-arm only after two centered samples.
            self.crossing = None
            self.black_frames = 0

    def _record_outcome(self, log, pending, read_dht, cutoff):
        point, hit = pending
        source = read_dht()
        if source.get('status') not in ('live', 'error'):
            return False
        try:
            published = number(source.get('monotonic'), low=0)
            if not max(hit.monotonic, self.last_outcome) < published <= cutoff:
                return False
            self.last_outcome = published
            sampled_at = datetime.fromisoformat(source['sampled_at'])
            if sampled_at.tzinfo is None or sampled_at < hit.triggered_at:
                raise ValueError('DHT publication time is inconsistent with the marker')
            if source['status'] == 'error':
                log.finish(point, 'sensor_failure', explanation=source.get('error') or 'DHT sampler failure', source=source)
                return True
            value = source['value']
            number(value['temperature_c'], -20, 80)
            number(value['humidity_pct'], 0, 100)
        except (KeyError, TypeError, ValueError) as exc:
            log.finish(point, 'sensor_failure', explanation=str(exc), source=source)
            return True
        log.finish(point, 'success', value=value, source=source,
                   explanation='New DHT publication after the transverse marker; coordinates locate the marker')
        return True

    def run(self, log, stations, read_dht, cancelled, *, timeout, limit):
        """Save one event per crossing and use each DHT publication at most once."""
        formal = log.purpose == 'room_moving'
        expected = len(stations) if formal else None
        detected = 0
        pending = None
        while True:
            if cancelled.is_set():
                self.ended = True
                try:
                    event = self.events.get_nowait()
                except Empty:
                    event = RouteEnd(self.clock(), 'operator_closed')
            else:
                try:
                    event = self.events.get(timeout=0.1)
                except Empty:
                    event = None

            if pending is not None:
                point, hit = pending
                deadline = hit.monotonic + timeout
                now = self.clock()
                cutoff = event.monotonic if event is not None else now
                if self._record_outcome(log, pending, read_dht, min(deadline, cutoff)):
                    pending = None
                elif isinstance(event, RouteEnd):
                    log.finish(point, 'cancelled', explanation='Run ended before a new DHT publication')
                    pending = None
                elif isinstance(event, MarkerHit) or now >= deadline:
                    explanation = ('Next marker arrived before a distinct DHT publication' if event is not None
                                   else 'No new DHT publication before the capture deadline')
                    log.finish(point, 'timeout', explanation=explanation)
                    pending = None

            if isinstance(event, RouteEnd):
                stop_reason = event.reason
                break
            if isinstance(event, MarkerHit):
                detected += 1
                if detected > limit:
                    stop_reason = 'record_limit'
                    break
                station = (stations[detected - 1] if detected <= expected else None) if formal else Station(f'MARKER_{detected:02}')
                point = log.begin(station, triggered_at=event.triggered_at, turn_index=event.turn_index)
                if station is None:
                    log.finish(point, 'request_failure', explanation='More markers detected than measured stations supplied')
                else:
                    pending = (point, event)

        self.ended = True
        log.manifest['marker_capture'] = {
            'detected': detected, 'expected': expected, 'stop_reason': stop_reason,
            'station_count_matched': formal and detected == expected and stop_reason != 'record_limit',
        }
        log.close()
