"""Read-only route positioning and one monotonic clock for map + sampling.

No scheduled event steers the car. The IDs describe the plan, not a measured
position or an observation of a painted marker.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import math
import time
import uuid


LAYOUT_ID = 'rbe201-sketch-20261202-v2'
MAX_LAYOUT_BYTES = 65536
FRESH_FOR_S = .5
POINT_WINDOW_S = .5  # Late event/white at the slot: do not backfill old positions.
PHASES = frozenset(('follow', 'reverse', 'turn', 'align'))
WHITE = (1, 1, 1, 1)


def finite_time(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


@dataclass(frozen=True)
class RouteView:
    state: str = 'waiting'
    final_sharp_test: bool = False
    initial_turn_index: int = 0
    turn_index: int | None = None
    phase: str | None = None
    sample: float | None = None
    run_key: str | None = None
    leg_started: float | None = None
    leg_sealed: bool = False
    next_slot: int = 0
    marker_count: int = 0
    leg_marker_count: int = 0
    last_point: tuple | None = None  # station_id, slot (1 based), actual monotonic, offset_s
    mismatched_legs: tuple[int, ...] = ()
    reason: str | None = None


class RouteProgress:
    """One writer under the follower's existing lock. No disk/hardware calls."""

    def __init__(self, schedule, *, clock=time.monotonic, now=None):
        self.schedule = tuple(tuple(leg) for leg in schedule)
        self.station_ids = tuple(point for leg in self.schedule for point, _ in leg)
        self.turn_count = len(self.schedule) - 1
        self.clock = clock
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._active = False
        self._triggered = set()
        self._view = RouteView()

    @classmethod
    def load(cls, layout_file, turns, *, final_sharp_right, clock=time.monotonic, now=None):
        """Missing/incompatible optional layout must not prevent the monitor from starting."""
        if not final_sharp_right:
            return None
        try:
            if layout_file.is_symlink():
                return None
            with layout_file.open('rb') as f:
                raw = f.read(MAX_LAYOUT_BYTES + 1)
            if len(raw) > MAX_LAYOUT_BYTES:
                return None
            doc = json.loads(raw)
            if (doc['layout_id'] != LAYOUT_ID or doc['schema_version'] != '1.0'
                    or doc['sampling_method'] != 'timed_route' or doc['safety']['executable_route'] is not False):
                return None
            if tuple(t['direction'] for t in doc['turns']) != tuple(turns):
                return None
            if len(doc['turns']) != 15 or doc['turns'][-1]['kind'] != 'sharp_right':
                return None
            groups = [[] for _ in range(16)]
            for order, station in enumerate(doc['stations'], 1):
                point, index, offset = station['id'], station['expected_turn_index'], station['scheduled_offset_s']
                if (order > 34 or point != f'S{order:02}' or type(index) is not int or not 0 <= index <= 15
                        or station['order'] != order or type(offset) is not int
                        or station['x_m'] is not None or station['y_m'] is not None):
                    return None
                groups[index].append((point, offset))
            if sum(map(len, groups)) != 34 or len(doc['segments']) != 16:
                return None
            for index, segment in enumerate(doc['segments']):
                expected_offsets = [1, 5] if index == 0 else [4, 8, 12, 16] if index % 2 == 0 or index == 15 else []
                if (segment['expected_turn_index'] != index or segment['station_ids'] != [p for p, _ in groups[index]]
                        or segment['sample_offsets_s'] != expected_offsets or [s for _, s in groups[index]] != expected_offsets):
                    return None
            if tuple(point for leg in groups for point, _ in leg) != tuple(f'S{i:02}' for i in range(1, 35)):
                return None
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None
        return cls(groups, clock=clock, now=now)

    @staticmethod
    def unavailable():
        return {'enabled': False, 'layout_id': None, 'state': 'unavailable', 'turn_index': None,
                'turn_count': 0, 'phase': None, 'marker_count': 0, 'leg_marker_count': 0,
                'expected_in_leg': None, 'last_marker': None, 'sample_age_s': None, 'run_key': None,
                'sampling_method': None, 'leg_elapsed_s': None, 'next_offset_s': None,
                'mapping': 'unavailable', 'mismatched_legs': [], 'reason': 'route_layout_not_active'}

    def _seal_leg(self, view):
        mismatches = view.mismatched_legs
        if (view.turn_index is not None and view.turn_index not in mismatches
                and view.leg_marker_count < len(self.schedule[view.turn_index])):
            mismatches = (*mismatches, view.turn_index)
        return replace(view, leg_sealed=True, mismatched_legs=mismatches)

    def _finish(self, reason, mono, state='stopped'):
        view = self._view
        if not self._active:
            return ()
        self._active = False
        self._view = replace(view if view.final_sharp_test else self._seal_leg(view), state=state, reason=reason)
        if view.run_key is None:
            return ()  # Arm/stop before real forward motion is not a sampling run.
        return ({'kind': 'end', 'run_key': view.run_key, 'monotonic': mono, 'reason': reason,
                 'missed_station_ids': [p for p in self.station_ids if p not in self._triggered]},)

    def disable_run(self):
        return self._finish('observation_failed', self.clock(), state='unavailable')

    def observe(self, entry):
        event = entry.get('event')
        if event == 'start_armed':
            ended = self._finish('route_restarted', self.clock())
            self._triggered = set()
            final_test = entry.get('final_sharp_test') is True
            start_index = entry.get('turn_index') if final_test else 0
            if final_test and (type(start_index) is not int or not 0 <= start_index < self.turn_count):
                self._view = RouteView(state='unavailable', final_sharp_test=final_test, reason='observation_failed')
                return ended
            self._active = True
            self._view = RouteView(final_sharp_test=final_test, initial_turn_index=start_index)
            return ended
        if not self._active:
            return ()
        if event in ('stop', 'failure'):
            mono = entry.get('monotonic')
            return self._finish(entry.get('reason') or 'route_stopped', mono if finite_time(mono) else self.clock())
        if event != 'sample':
            return ()

        view = self._view
        index, phase = entry.get('turn_index'), entry.get('phase')
        sample, applied = entry.get('sample_monotonic'), entry.get('monotonic')
        if (type(index) is not int or not 0 <= index <= self.turn_count or phase not in PHASES
                or not finite_time(sample) or not finite_time(applied) or not 0 <= applied - sample <= FRESH_FOR_S):
            return self.disable_run()
        if view.sample is not None and sample <= view.sample:
            return ()  # Cached reads cannot progress or renew the display.
        if (index != view.initial_turn_index if view.turn_index is None else index not in (view.turn_index, view.turn_index + 1)):
            return self.disable_run()
        if view.final_sharp_test:
            # Show the observed leg/corner but never start a timed acquisition run.
            state = 'turning' if phase != 'follow' else 'following'
            self._view = replace(view, state=state, turn_index=index, phase=phase, sample=sample)
            return ()
        if index != view.turn_index:
            view = replace(self._seal_leg(view), turn_index=index, leg_started=None, leg_sealed=False,
                           leg_marker_count=0, next_slot=0, last_point=None)
        following = phase == 'follow'
        if not following:
            view = self._seal_leg(view)
        else:
            # White/no line does not yield a timed measurement even while the
            # driving controller is still in its pre-turn `follow` phase.
            line = tuple(entry['values'])
            if len(line) != 4 or any(bit not in (0, 1) for bit in line):
                return self.disable_run()
            usable = line != WHITE
            issued = []
            if not view.leg_sealed and view.leg_started is None and usable and entry['left'] > 0 and entry['right'] > 0:
                view = replace(view, leg_started=applied)
                if view.run_key is None:
                    view = replace(view, run_key=uuid.uuid4().hex)
                    issued.append({'kind': 'start', 'run_key': view.run_key, 'monotonic': applied})
            if view.leg_started is not None and not view.leg_sealed:
                leg = self.schedule[index]
                slot = view.next_slot
                while slot < len(leg):
                    point, offset = leg[slot]
                    due = view.leg_started + offset
                    late = applied - due
                    if late < 0 or (not usable and late <= POINT_WINDOW_S):
                        break
                    slot += 1
                    if late <= POINT_WINDOW_S and usable:
                        triggered_at = self.now() - timedelta(seconds=max(0.0, self.clock() - due))
                        issued.append({'kind': 'point', 'run_key': view.run_key, 'station_id': point,
                                       'turn_index': index, 'offset_s': offset, 'scheduled_monotonic': due,
                                       'monotonic': applied, 'triggered_at': triggered_at})
                        self._triggered.add(point)
                        view = replace(view, marker_count=view.marker_count + 1,
                                       leg_marker_count=view.leg_marker_count + 1,
                                       last_point=(point, slot, applied, offset))
                view = replace(view, next_slot=slot)
            self._view = replace(view, state='following' if view.run_key is not None else 'waiting',
                                 phase=phase, sample=sample)
            return tuple(issued)
        self._view = replace(view, state='turning' if view.run_key is not None else 'waiting', phase=phase, sample=sample)
        return ()

    def snapshot(self, mode):
        view = self._view  # Immutable reference; no locks or hardware snapshots.
        result = self.unavailable()
        result.update(enabled=True, layout_id=LAYOUT_ID, turn_count=self.turn_count, reason=None,
                      sampling_method='diagnostic_only' if view.final_sharp_test else 'timed_route', run_key=view.run_key)
        if view.final_sharp_test:
            result['final_sharp_test'] = True
        if mode != 'automatic':
            return {**result, 'state': 'manual'}
        now = self.clock()
        age = max(0.0, now - view.sample) if view.sample is not None else None
        state = view.state
        if state in ('following', 'turning') and (age is None or age >= FRESH_FOR_S):
            state = 'stale'
        result.update(state=state, turn_index=view.turn_index, phase=view.phase,
                      marker_count=view.marker_count, leg_marker_count=view.leg_marker_count,
                      sample_age_s=round(age, 3) if age is not None else None,
                      mismatched_legs=list(view.mismatched_legs), reason=view.reason)
        if view.turn_index is not None:
            leg = self.schedule[view.turn_index]
            if not view.final_sharp_test:
                result['expected_in_leg'] = len(leg)
            if state in ('following', 'turning'):
                result['mapping'] = 'provisional'
            if state == 'following' and view.leg_started is not None and not view.leg_sealed:
                result['leg_elapsed_s'] = round(max(0.0, view.sample - view.leg_started), 3)
                if view.next_slot < len(leg):
                    result['next_offset_s'] = leg[view.next_slot][1]
                if view.last_point is not None:
                    point, ordinal, actual, offset = view.last_point
                    result['last_marker'] = {'turn_index': view.turn_index, 'sequence_in_leg': ordinal,
                                             'station_id': point, 'age_s': round(max(0.0, now - actual), 3),
                                             'offset_s': offset}
        return result
