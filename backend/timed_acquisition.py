"""Queued time-triggered DHT recording. No sensor, motor or HTTP ownership.

Only the worker performs validation, snapshot reads and durable RunLog writes.
observe() is a queue offer, safe to call from the driving observer. Reports are
replaced atomically and copied for GET; GET never asks the sampler for data.
"""
import copy
from datetime import datetime
from queue import Empty, SimpleQueue
import threading
import time

from experiment_log import RunLog, Station, number, timestamp

RECENT_GOOD_MAX_AGE_S = 5.0


class TimedAcquisition:
    def __init__(self, root, station_ids, read_dht, remember, *, now=None, timeout=3,
                 clock=time.monotonic):
        self.root, self.station_ids = root, tuple(station_ids)
        self.read_dht, self.remember, self.now, self.clock = read_dht, remember, now, clock
        self.timeout = min(3.0, number(timeout, low=.01))
        self.events = SimpleQueue()
        self.stopping = threading.Event()
        self._reservation = threading.Lock()  # HTTP preparation only; never observe().
        self._reserved = False
        self.prepared = self.log = self.pending = None
        self.key = None
        self.seen = {}
        self.last_outcome = -1.0
        self._report = None
        self._state = {'timed_ready': True, 'timed_running': False,
                       'timed_preparing': False, 'timed_prepared_run_id': None,
                       'timed_run_id': None, 'timed_error': None}
        self.thread = threading.Thread(target=self._run, name='timed-station-log', daemon=True)
        self.thread.start()

    def observe(self, event):
        self.events.put(event)

    def snapshot(self):
        return dict(self._state)

    def measurements(self, run_key):
        report = self._report
        return copy.deepcopy(report) if report and report['run_key'] == run_key else None

    def prepare(self, config):
        with self._reservation:
            if self.stopping.is_set() or self._reserved or self._state['timed_running']:
                raise ValueError('timed_run_already_open')
            self._reserved = True
            self._state = {**self._state, 'timed_preparing': True, 'timed_error': None}
            self.events.put({'kind': '_prepare', 'config': config})

    def cancel(self):
        self.events.put({'kind': '_cancel'})

    def _new_log(self, config):
        purpose = config.get('purpose', 'bench_diagnostic')
        parent = self.root / purpose
        if parent.is_symlink():
            raise ValueError('invalid_output_directory')
        stations = config.get('stations') or {key: Station(key) for key in self.station_ids}
        metadata = {'source': 'existing sampler snapshot; no extra hardware reader',
                    'notes': config.get('notes', ''),
                    'stations': [stations[key].__dict__ for key in self.station_ids]}
        if 'calibration' in config:
            metadata['calibration'] = config['calibration']
        log = RunLog(parent, purpose=purpose, group_id=config.get('group_id', ''),
                     room_id=config.get('room_id', ''), now=self.now, metadata=metadata,
                     transport='in_process_snapshot', association_mode='automatic_timed',
                     motion_policy='timed_route')
        log.manifest['timed_capture'] = {'expected': len(self.station_ids), 'run_key': None,
                                        'recorded': 0, 'successful': 0, 'points': [],
                                        'station_ids': list(self.station_ids),
                                        'sample_timeout_s': self.timeout}
        self.remember(log)
        return log, stations

    def _publish(self):
        if self.log is None:
            return
        points = []
        for station_id, event in self.seen.items():
            row = self.log.records[event['_point']]
            points.append({'station_id': station_id, 'status': row['Status'],
                           'temperature_c': row['Temperature_°C'] if row['Status'] == 'success' else None,
                           'humidity_pct': row['Humidity_%RH'] if row['Status'] == 'success' else None,
                           'triggered_at': row['Trigger time'], 'sampled_at': row['Sampled_at'] or None,
                           'offset_s': event['offset_s'], 'turn_index': event['turn_index']})
            if '_cached_age_s' in event and row['Status'] == 'success':
                points[-1].update(sample_source='recent_good_fallback', cache_age_s=event['_cached_age_s'])
        report = {'run_key': self.key, 'run_id': self.log.run_id,
                        'expected': len(self.station_ids), 'recorded': len(points),
                        'successful': sum(p['status'] == 'success' for p in points),
                        'recording': not self.log.closed, 'points': points,
                        'error': self._state['timed_error']}
        self.log.manifest['timed_capture'] = {
            **self.log.manifest['timed_capture'],
            **{key: value for key, value in report.items() if key not in ('run_id', 'recording', 'error')},
        }
        self.remember(self.log)
        self._report = report  # Export cache must precede the public observation.

    def _finish(self, status, explanation, **fields):
        if self.pending:
            point, _ = self.pending
            self.log.finish(point, status, explanation=explanation, **fields)
            self.pending = None
            self._publish()

    def _poll(self, cutoff, *, ending=False, next_point=False):
        if self.pending is None:
            return
        _, event = self.pending
        deadline = event['scheduled_monotonic'] + self.timeout
        cutoff = min(cutoff, deadline, self.clock())
        source = self.read_dht()
        if isinstance(source, dict) and source.get('status') in ('live', 'error'):
            try:
                published = number(source.get('monotonic'), low=0)
            except ValueError:
                published = -1
            if max(event['scheduled_monotonic'], self.last_outcome) < published <= cutoff:
                self.last_outcome = published  # Reject each distinct publication at most once.
                diagnostics = None
                try:
                    sampled = datetime.fromisoformat(source['sampled_at'])
                    if sampled.tzinfo is None or sampled.utcoffset() is None or sampled < event['triggered_at']:
                        raise ValueError('DHT timestamp precedes scheduled trigger or has no timezone')
                    diagnostics = {k: source[k] for k in ('sampled_at', 'monotonic', 'successes', 'failures')
                                   if k in source}
                    if source['status'] == 'error':
                        raise ValueError(str(source.get('error') or 'DHT sampler failure'))
                    value = source['value']
                    number(value['temperature_c'], -20, 80)
                    number(value['humidity_pct'], 0, 100)
                except (KeyError, TypeError, ValueError) as exc:
                    # A bad frame consumes itself, not the station's remaining window.
                    event['_rejected_count'] = event.get('_rejected_count', 0) + 1
                    event['_last_rejection'] = (str(exc)[:300], diagnostics)
                else:
                    note = self._retry_note(event)
                    self._finish('success', 'Distinct DHT publication after planned route time; actual position unverified' + note,
                                 value=value, source=source)
                    return
        if ending:
            self._finish('cancelled', 'Route ended before an eligible distinct DHT publication' + self._retry_note(event))
        elif next_point or self.clock() >= deadline:
            # Formal station exports require a distinct post-trigger publication.
            cached = self._recent_good(source, event, cutoff) if self.log.purpose == 'bench_diagnostic' else None
            if cached is not None:
                frame, age = cached
                self.last_outcome = max(self.last_outcome, frame['monotonic'])
                event['_cached_age_s'] = round(age, 3)
                self._finish('success', f'备用：最近 5 秒有效读数（距本点采集截止 {age:.2f} 秒，非本站新读数），'
                             '保留原发布时间' + self._retry_note(event), value=frame['value'], source=frame)
            elif '_last_rejection' in event:
                error, diagnostics = event['_last_rejection']
                self._finish('sensor_failure', 'No valid DHT publication before the capture cutoff' +
                             self._retry_note(event) + '; last error: ' + error, source=diagnostics)
            else:
                self._finish('timeout', 'Next scheduled point or short capture deadline arrived without a distinct DHT publication')

    @staticmethod
    def _recent_good(source, event, cutoff):
        if not isinstance(source, dict):
            return None
        best = None
        for frame in (source if source.get('status') == 'live' else None, source.get('last_good')):
            if not isinstance(frame, dict):
                continue
            try:
                age = cutoff - number(frame['monotonic'], low=0)
                if not 0 <= age <= RECENT_GOOD_MAX_AGE_S:
                    continue
                sampled = datetime.fromisoformat(frame['sampled_at'])
                if sampled.tzinfo is None or sampled.utcoffset() is None:
                    continue
                if abs((sampled - event['triggered_at']).total_seconds()) > RECENT_GOOD_MAX_AGE_S:
                    continue
                number(frame['value']['temperature_c'], -20, 80)
                number(frame['value']['humidity_pct'], 0, 100)
            except (KeyError, TypeError, ValueError):
                continue
            if best is None or age < best[1]:
                best = (frame, age)
        return best

    @staticmethod
    def _retry_note(event):
        rejected = event.get('_rejected_count', 0)
        return f'; rejected {rejected} invalid DHT publication(s) in the same window' if rejected else ''

    def _end(self, reason, missed=()):
        if not self.log or self.log.closed:
            return
        self._finish('cancelled', 'Recording ended: ' + reason)
        omitted = [key for key in self.station_ids if key not in self.seen]
        self.log.manifest['timed_capture'].update(
            stop_reason=reason, missed_station_ids=omitted,
            scheduler_missed_station_ids=[key for key in missed if key in self.station_ids],
            station_count_matched=not omitted)
        self.log.close()
        self._publish()
        self._state = {**self._state, 'timed_running': False}

    @staticmethod
    def _validate(event):
        if not isinstance(event, dict) or event.get('kind') not in ('start', 'point', 'end'):
            raise ValueError('invalid_timing_event')
        if not isinstance(event.get('run_key'), str) or not 1 <= len(event['run_key']) <= 200:
            raise ValueError('invalid_timing_run_key')
        number(event.get('monotonic'), low=0)
        if event['kind'] == 'point':
            number(event.get('scheduled_monotonic'), low=0)
            if event['scheduled_monotonic'] > event['monotonic']:
                raise ValueError('timing_point_before_schedule')
            timestamp(event.get('triggered_at'))
            if (type(event.get('turn_index')) is not int or event['turn_index'] < 0 or
                    type(event.get('offset_s')) is not int or event['offset_s'] < 0):
                raise ValueError('invalid_timing_offset')
        elif event['kind'] == 'end':
            if (not isinstance(event.get('reason'), str) or
                    not isinstance(event.get('missed_station_ids'), list) or
                    any(not isinstance(key, str) for key in event['missed_station_ids'])):
                raise ValueError('invalid_timing_end')

    def _event(self, event):
        self._validate(event)
        kind, key = event['kind'], event['run_key']
        if kind == 'start':
            if key == self.key:
                return  # Duplicate start cannot create a second log or reset evidence.
            self._end('superseded_by_new_start')
            if self.prepared:
                self.log, self.stations = self.prepared
                self.prepared = None
            else:
                self.log, self.stations = self._new_log({})
            with self._reservation:
                self._reserved = False
            self.key, self.pending, self.seen, self.last_outcome = key, None, {}, -1.0
            self._state = {**self._state, 'timed_running': True, 'timed_error': None,
                           'timed_run_id': self.log.run_id, 'timed_prepared_run_id': None}
            self._publish()
        elif key == self.key and self.log and not self.log.closed:
            if kind == 'end':
                self._poll(event['monotonic'], ending=True)
                self._end(event['reason'], event['missed_station_ids'])
            else:
                station_id = event.get('station_id')
                if station_id not in self.station_ids:
                    raise ValueError('unknown_timed_station')
                if station_id in self.seen:
                    return  # Duplicate notification never reuses a slot or sample.
                self._poll(event['scheduled_monotonic'], next_point=True)
                point = self.log.begin(self.stations[station_id], triggered_at=event['triggered_at'],
                                       turn_index=event['turn_index'], offset_s=event['offset_s'])
                hit = dict(event, _point=point)
                self.seen[station_id], self.pending = hit, (point, hit)
                self._publish()  # Durable pending precedes read_dht().

    def _error(self, exc):
        self._state = {**self._state, 'timed_error': str(exc)[:500], 'timed_preparing': False}
        try:
            self._end('recorder_error')
        except Exception:
            self._state = {**self._state, 'timed_running': False}
        if self._report:
            self._report = {**self._report, 'recording': False, 'error': str(exc)[:500]}
        with self._reservation:
            self._reserved = self.prepared is not None

    def _cancel(self):
        self._end('operator_closed')
        if self.prepared:
            log, _ = self.prepared
            log.manifest['timed_capture']['stop_reason'] = 'closed_before_route_start'
            log.close()
            self.remember(log)
            self.prepared = None
        with self._reservation:
            self._reserved = False
        self._state = {**self._state, 'timed_preparing': False, 'timed_prepared_run_id': None}

    def _run(self):
        while not self.stopping.is_set():
            try:
                try:
                    event = self.events.get(timeout=.05)
                except Empty:
                    if self.pending:
                        self._poll(self.clock())
                    continue
                if isinstance(event, dict) and event.get('kind') == '_prepare':
                    self.prepared = self._new_log(event['config'])
                    self._state = {**self._state, 'timed_preparing': False,
                                   'timed_prepared_run_id': self.prepared[0].run_id}
                elif isinstance(event, dict) and event.get('kind') == '_cancel':
                    self._cancel()
                else:
                    self._event(event)
            except Exception as exc:
                self._error(exc)
        try:
            self._cancel()
        except Exception as exc:
            self._error(exc)
        self._state = {**self._state, 'timed_ready': False}

    def close(self):
        self.stopping.set()
        self.thread.join(timeout=2)
