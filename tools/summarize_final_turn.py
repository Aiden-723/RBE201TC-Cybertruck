#!/usr/bin/env python3
"""Read a line-trial export and extract final-turn software event times only."""
import argparse
import json
import math
from pathlib import Path


PHASES = {'follow', 'reverse', 'turn', 'align'}
TERMINALS = {'failure', 'stop'}


def target_turn(route):
    if not isinstance(route, dict) or route.get('controller') != 'track_imu':
        return None
    turns = route.get('turns')
    if (route.get('final_sharp_right') is not True or not isinstance(turns, list)
            or len(turns) not in (1, 15) or any(turn not in ('left', 'right') for turn in turns)
            or turns[-1] != 'right'):
        return None
    return len(turns) - 1


def valid_time(value):
    try:
        return type(value) in (float, int) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def turn_times(samples, target):
    started = sighted = recentered = previous = None
    turning, aligning, completed = (target, 'turn'), (target, 'align'), (target + 1, 'follow')
    for sample in samples:
        mono, index, phase = (sample.get(key) for key in ('monotonic', 'turn_index', 'phase'))
        if (not valid_time(mono) or (previous is not None and mono < previous)
                or type(index) is not int or not 0 <= index <= target + 1
                or not isinstance(phase, str) or phase not in PHASES):
            raise ValueError('invalid_sample')
        previous = mono
        step = (index, phase)
        # The controller increments the index in the same update that exits
        # align. It cannot return to the approach or restart a completed bend.
        if recentered is not None:
            if step != completed:
                raise ValueError('invalid_final_turn_transition')
        elif sighted is not None:
            if step == completed:
                if mono <= sighted:
                    raise ValueError('missing_or_invalid_first_sighting')
                recentered = mono
            elif step != aligning:
                raise ValueError('invalid_final_turn_transition')
        elif step == aligning:
            if started is None or mono <= started or sample.get('reason') != 'turn_angle_reached':
                raise ValueError('missing_or_invalid_turn_start')
            sighted = mono
        elif step == completed:
            raise ValueError('missing_or_invalid_first_sighting')
        elif step == turning:
            if started is None:
                started = mono
        elif started is not None or index == target + 1:
            raise ValueError('invalid_final_turn_transition')
    return started, sighted, recentered


def summarize(document):
    if not isinstance(document, dict) or not isinstance(document.get('trials'), list):
        raise ValueError('expected a line-trial export with a trials array')
    rows, seen = [], set()
    for trial in document['trials']:
        summary = trial.get('summary') if isinstance(trial, dict) else None
        trial_id = summary.get('id') if isinstance(summary, dict) else None
        if not isinstance(trial_id, str) or not trial_id.strip() or trial_id in seen:
            raise ValueError('missing or duplicate trial ID')
        seen.add(trial_id)
        row = dict(trial_id=trial_id, target_turn_index=None, software_status='unusable_log',
                   reason=None, stop_reason=None, turn_started_monotonic_s=None,
                   first_sight_monotonic_s=None, recentered_monotonic_s=None,
                   first_sight_elapsed_s=None, recentered_elapsed_s=None)
        rows.append(row)
        configuration = summary.get('configuration')
        target = target_turn(configuration.get('route')) if isinstance(configuration, dict) else None
        row['target_turn_index'] = target
        if target is None:
            row['reason'] = 'unsupported_route'
            continue
        if summary.get('status') != 'finished':
            row['reason'] = 'trial_not_finished'
            continue
        events = trial.get('events')
        stop_reason = summary.get('stop_reason')
        if (not isinstance(events, list) or len(events) < 2
                or type(summary.get('event_count')) is not int or summary['event_count'] != len(events)
                or any(not isinstance(event, dict) or not isinstance(event.get('event'), str)
                       for event in events)
                or events[0]['event'] != 'start_armed' or events[-1]['event'] not in TERMINALS
                or any(event['event'] in TERMINALS | {'start_armed'} for event in events[1:-1])
                or not isinstance(stop_reason, str) or stop_reason != events[-1].get('reason')):
            row['reason'] = 'incomplete_or_inconsistent_events'
            continue
        row['stop_reason'] = stop_reason
        samples = [event for event in events if event['event'] == 'sample']
        if type(summary.get('sample_count')) is not int or summary['sample_count'] != len(samples):
            row['reason'] = 'sample_count_mismatch'
            continue
        try:
            started, sighted, recentered = turn_times(samples, target)
        except ValueError as exc:
            row['reason'] = str(exc)
            continue
        row.update(
            software_status=('recentered' if recentered is not None else
                             'turn_not_recentered' if started is not None else 'no_target_turn_sample'),
            turn_started_monotonic_s=started,
            first_sight_monotonic_s=sighted,
            recentered_monotonic_s=recentered,
            first_sight_elapsed_s=(sighted - started if sighted is not None else None),
            recentered_elapsed_s=(recentered - started if recentered is not None else None),
        )
    return {'scope': 'software_timing_only', 'trials': rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', type=Path, help='JSON downloaded from the line-trial page')
    args = parser.parse_args(argv)
    try:
        document = json.loads(args.export.read_text(encoding='utf-8-sig'))
        result = summarize(document)
    except (OSError, ValueError) as exc:
        parser.exit(2, f'{exc}\n')
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
