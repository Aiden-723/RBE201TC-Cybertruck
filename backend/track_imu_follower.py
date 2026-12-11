"""Four-probe line tracking with both discrete and on-line turn confirmation."""
from dataclasses import dataclass

from basic_line_follower import CENTER, WHITE
from positive_arc_follower import PositiveArcFollower


@dataclass
class _ContactTurn:
    start_mono: float
    entry_heading: float
    last_heading: float
    driven_yaw: float = 0.
    wide_samples: int = 0
    center_since: float | None = None
    center_samples: int = 0


class TrackImuFollower(PositiveArcFollower):
    control_policy = 'line_track20_boost200_20261127'
    decision_errors = PositiveArcFollower.decision_errors | {
        'turn_angle_limit', 'turn_direction_conflict', 'final_sharp_test_start_not_centered',
    }
    autonomy_speeds = (20,)
    white_confirmation_samples = 3
    imu_recovery_wait_s = 1.0
    minimum_widening_samples = 3
    reverse_seconds = 0.0
    minimum_reacquire_angle = 60.0  # Legacy speed mode and independent motion-evidence guards.
    opposite_turn_conflict_angle = 40.0
    maximum_turn_angle = 130.0  # Legacy speed mode, contact count, and powered post-capture guard.
    pwm_maximum_turn_angle = 150.0  # Ordinary PWM turn's search ceiling.
    sharp_minimum_reacquire_angle = 120.0
    sharp_maximum_turn_angle = 260.0
    contact_turn_window_s = 5.0
    contact_center_confirm_s = .25  # Reject the recorded brief center flicker before actual exit.
    correction_outer = 20
    correction_inner = 4
    minimum_running_output = 4
    minimum_turn_output = 20
    max_correction_speed = 20
    turn_power_limit = 20

    def __init__(self, motor, line_source, imu, config, **kwargs):
        self.final_sharp_right = config.get('final_sharp_right', False)
        if type(self.final_sharp_right) is not bool:
            raise ValueError('invalid_final_sharp_right')
        self._final_sharp_test = False
        self._pwm_mode = getattr(motor, 'mode', None) == 'pwm'
        if self._pwm_mode:
            speed = 650
            self.control_policy = f'line_track_pwm{speed}_20261127'
            self.autonomy_speeds = (speed,)
            self.maximum_start_speed = speed
            self.minimum_running_output = self.minimum_turn_output = speed
            self.correction_outer = self.correction_inner = speed
            self.max_correction_speed = self.turn_power_limit = speed
        super().__init__(motor, line_source, imu, config, **kwargs)
        if self.final_sharp_right and self.turns[-1:] != ('right',):
            raise ValueError('final_sharp_turn_requires_right')

    @property
    def supports_final_sharp_test(self):
        return self._pwm_mode and self.final_sharp_right and len(self.turns) == 15

    def start(self, speed=None):
        return self._start_profile(speed, final_sharp_test=False)

    def start_final_sharp_test(self):
        if not self.supports_final_sharp_test:
            raise ValueError('final_sharp_test_unavailable')
        return self._start_profile(None, final_sharp_test=True)

    def _start_profile(self, speed, *, final_sharp_test):
        with self._lock:
            if self._running:
                raise ValueError('autonomy_already_running')
            previous, self._final_sharp_test = self._final_sharp_test, final_sharp_test
            try:
                return super().start(self.autonomy_speeds[0] if speed is None else speed)
            except Exception:
                self._final_sharp_test = previous
                raise

    def _start_turn_index(self):
        # The dedicated test is the only nonzero start; clients cannot choose a turn index.
        return len(self.turns) - 3 if self._final_sharp_test else 0

    def reset_route(self):
        with self._lock:
            super().reset_route()
            self._final_sharp_test = False

    def _snapshot_locked(self):
        return {**super()._snapshot_locked(), 'final_sharp_test_available': self.supports_final_sharp_test,
                'final_sharp_test': self._final_sharp_test}

    def _diagnostic_locked(self):
        state = super()._diagnostic_locked()
        if self._final_sharp_test:
            state['final_sharp_test'] = True
        return state

    def _reset_departure(self):
        super()._reset_departure()
        self._crossed_full_width = False
        self._widening_samples = 0
        self._final_connector_seen = False
        self._final_connector_cleared = False
        self._final_right_connector_seen = False
        self._imu_wait_started = None
        self._sharp_exit_right_seen = False
        self._contact_turn = None
        self._center_observation = None
        self._opposite_wide_samples = 0
        self._opposite_wide_entry = None
        self._opposite_then_full_width = False
        self._align_edge_samples = 0
        self._align_edge_mono = None
        self._align_gap_pivot = self._align_pivot_used = False

    def _is_final_sharp_turn(self):
        return self.final_sharp_right and self.turn_index == len(self.turns) - 1

    def _observe_line(self, values):
        middle_on_line = values[1] == values[2] == 0
        self._departure_kind = 'centered' if middle_on_line else 'side_exit'
        if self.phase == 'follow' and self._is_final_sharp_turn():
            # A right-only widening confirms the fork even if the car leaves
            # the tape directly. Keep the centered exit check for wider masks.
            self._final_right_connector_seen |= values == (1, 0, 0, 0)
            self._final_connector_seen |= middle_on_line and values[3] == 0
            if self._final_connector_seen and not self._final_connector_cleared:
                self._final_connector_cleared = self._confirm_center_locked(values, fresh=True)
        waiting_for_turn = self.phase == 'follow' and self.turn_index < len(self.turns)
        sustained_widening = self._widening_samples >= self.minimum_widening_samples
        previous = self._last_visible_values
        if not waiting_for_turn or values == CENTER:
            # Retain same-side evidence across one centered sample at a bend.
            self._corner_hint = waiting_for_turn and sustained_widening and previous != CENTER
            self._crossed_full_width = False
            if not self._corner_hint:
                self._widening_samples = 0
            return

        direction = -1 if self.turns[self.turn_index] == 'left' else 1
        outer, far_inner, opposite_outer = (0, 2, 3) if direction < 0 else (3, 1, 0)
        # The planned outer probe joins while the far inner probe can still
        # see the incoming line.
        extends_line = (previous is not None and previous[1] == previous[2] == 0
                        and previous[outer] == 1 and values[outer] == values[far_inner] == 0)
        # A full-width crossing after tracking was established also arms a
        # bend, including when the previous reading only saw the outer edge.
        crosses_line = self.seen_line and values == (0, 0, 0, 0)
        still_wide = values[outer] == values[far_inner] == 0
        planned_edge = values[outer] == 0 and values[opposite_outer] == 1
        # Keep strong bend evidence across one narrowing sample immediately
        # before white. A second inconsistent visible sample clears it as usual.
        inner_only = values in ((1, 0, 1, 1), (1, 1, 0, 1))
        opposite_wide = (1, 0, 0, 0) if direction < 0 else (0, 0, 0, 1)
        planned_wide = opposite_wide[::-1]
        outer_only = (0, 1, 1, 1) if direction < 0 else (1, 1, 1, 0)
        hold_narrowing = (self._pwm_mode and not self._is_final_sharp_turn()
                          and not self._opposite_then_full_width
                          and ((sustained_widening and inner_only)
                               or (self._corner_hint and previous == planned_wide and values == outer_only)
                               or (self._crossed_full_width and previous == (0, 0, 0, 0)
                                   and values == opposite_wide)))
        self._crossed_full_width = crosses_line or (
            self._crossed_full_width and (still_wide or planned_edge)
        )
        widening_hint = extends_line or (self._corner_hint and still_wide)
        if widening_hint and planned_edge and middle_on_line:
            self._widening_samples = min(self._widening_samples + 1, self.minimum_widening_samples)
        elif not (sustained_widening and (planned_edge or crosses_line)):
            self._widening_samples = 0
        self._corner_hint = (self._crossed_full_width or widening_hint
                             or self._widening_samples >= self.minimum_widening_samples
                             or (self._is_final_sharp_turn() and self._final_right_connector_seen and planned_edge))
        if hold_narrowing:
            self._crossed_full_width = False
            self._widening_samples = 0
            self._corner_hint = True
        if self._corner_hint:
            self._departure_kind = 'corner_edge'

    def _corner_eligible(self):
        if self._is_final_sharp_turn():
            return (self._final_right_connector_seen or self._final_connector_cleared) and super()._corner_eligible()
        # In an established ordinary PWM approach, a centered line followed
        # by the usual fresh WHITE streak need not also show a widened branch.
        ordinary_center = (self._pwm_mode and self.turn_index < len(self.turns)
                           and self._departure_kind == 'centered')
        return (self._corner_hint or ordinary_center) and super()._corner_eligible()

    def _follow_pair(self, values, heading):
        if self.phase == 'follow' and self._is_final_sharp_turn() and values[1] == values[2] == 0:
            return super()._follow_pair(values, heading)
        error = self._line_error(values)
        speed = self._speed
        if self.phase == 'align' and self._sharp_exit_right_seen and (values[3] == 0 or error > 0):
            # The valid sharp turn already stopped on the tape. Progress onto
            # it instead of restarting the same pivot as it moves inboard.
            if self._left < 0 or self._right < 0:
                return 0, 0, 'corner_offset', 0.0
            return speed, speed, 'corner_offset', 0.0
        if not error:
            return super()._follow_pair(values, heading)

        if (self.phase == 'align' and not self._is_final_sharp_turn()
                and self.turn_sign * (heading - self.turn_entry_heading) >= self.maximum_turn_angle
                and self.turn_sign * error < 0):
            # Coast can take yaw past the turn limit after the probe finds
            # tape. Advance onto the tape without resuming the same pivot.
            return speed, speed, 'corner_offset', 0.0
        if error < 0:
            left, right, label = -speed, speed, 'track_left'
        else:
            left, right, label = speed, -speed, 'track_right'
        if self._left * left < 0 or self._right * right < 0:
            return 0, 0, label, error
        return left, right, label, error

    def _drive_pair_locked(self, left, right):
        limit = self.autonomy_speeds[0]
        left, right = max(-limit, min(limit, left)), max(-limit, min(limit, right))
        return self.motor.drive_sides(
            self._motor_session, self._motor_seq, left, right,
            precision=self._pwm_mode, coalesce_unchanged=True,
        )

    def _turn_pair_locked(self, values, fresh, heading):
        minimum = None if self._pwm_mode else self.minimum_reacquire_angle
        maximum = self.pwm_maximum_turn_angle if self._pwm_mode else self.maximum_turn_angle
        sharp = self._is_final_sharp_turn()
        if sharp:
            minimum, maximum = self.sharp_minimum_reacquire_angle, self.sharp_maximum_turn_angle
            self.target_heading = self.turn_entry_heading + self.turn_sign * maximum
        angle = self.turn_sign * (heading - self.turn_entry_heading)
        if (fresh and values != WHITE and -maximum < angle <= maximum
                and (minimum is None or angle >= minimum)):
            self.phase, self.angle_stage = 'align', 'done'
            self._sharp_exit_right_seen = self._pwm_mode and sharp and values[3] == 0
            self._center_samples = 0
            return 0, 0, 'turn_angle_reached', 0.0
        if abs(angle) >= maximum:
            raise ValueError('turn_angle_limit')
        speed = self._speed
        if self.turn_sign > 0:
            return -speed, speed, 'route_turn_left', -1.0
        return speed, -speed, 'route_turn_right', 1.0

    @staticmethod
    def _pivot_sign(left, right):
        return 1 if left < 0 < right else -1 if right < 0 < left else 0

    def _turn_side_edge(self):
        return (0, 1, 1, 1) if self.turn_sign > 0 else (1, 1, 1, 0)

    def _align_white_pair_locked(self, fresh, mono, now, heading):
        sharp = self._is_final_sharp_turn()
        maximum = self.sharp_maximum_turn_angle if sharp else self.pwm_maximum_turn_angle
        angle = self.turn_sign * (heading - self.turn_entry_heading)
        # The extra search range belongs to the initial turn, not to blind
        # powered recovery after contact. A late catch can wait at zero.
        if abs(angle) >= maximum or (self._align_gap_pivot and abs(angle) >= self.maximum_turn_angle):
            raise ValueError('turn_angle_limit')
        self._confirm_center_locked(WHITE, fresh)
        if self._line_gap_started is None:
            # A single WHITE during alignment is not a terminal decision. Only
            # repeat a proven ordinary-turn edge correction, never start a
            # pivot from rest or from the first probe contact in the turn.
            self._align_gap_pivot = (
                fresh and not sharp and not self._align_pivot_used and self._hold_authorized
                and self.minimum_reacquire_angle <= angle < self.maximum_turn_angle
                and self._align_edge_samples >= self.center_confirmation_samples
                and self._align_edge_mono is not None and 0 <= mono - self._align_edge_mono <= self.max_sensor_age
                and self._last_visible_values == self._turn_side_edge()
                and self._pivot_sign(self._left, self._right) == self.turn_sign
            )
            self._align_pivot_used |= self._align_gap_pivot  # One powered gap per bend, even with flicker.
            self._align_edge_samples, self._align_edge_mono = 0, None
            self._line_gap_started = mono
            self._line_gap_limit_s = (self.white_pivot_hold_limit_s if self._align_gap_pivot
                                      else self.white_correction_hold_limit_s)
        self._gap_deadline_locked(now)
        if self._align_gap_pivot and angle >= self.minimum_reacquire_angle:
            return self._left, self._right, 'align_gap_hold', self._error or 0.0
        self._align_gap_pivot = False
        return 0, 0, 'align_gap_wait', 0.0

    def _observe_contact_turn(self, values, mono, heading, pair):
        """Observe a completed on-line bend; never send a new steering action."""
        sign = 1 if self.turns[self.turn_index] == 'left' else -1
        wide = (0, 0, 0, 1) if sign > 0 else (1, 0, 0, 0)
        proposed = self._pivot_sign(*pair[:2])
        if values == wide[::-1]:
            if proposed == -sign:
                if self._opposite_wide_entry is None:
                    self._opposite_wide_entry = heading
                self._opposite_wide_samples = min(self.minimum_widening_samples, self._opposite_wide_samples + 1)
            else:
                # A neutral interlock tick must not discard a contradiction
                # already confirmed at the preceding full-width crossing.
                self._opposite_wide_samples = 0
                self._opposite_wide_entry = None
        elif values == (0, 0, 0, 0):
            # A contradictory rotation must exceed ordinary steering corrections.
            self._opposite_then_full_width |= (
                self._opposite_wide_samples >= self.minimum_widening_samples
                and self._opposite_wide_entry is not None
                and -sign * (heading - self._opposite_wide_entry) >= self.opposite_turn_conflict_angle
            )
            self._opposite_wide_samples = 0
            self._opposite_wide_entry = None
        elif values != WHITE:
            self._opposite_wide_samples = 0
            self._opposite_wide_entry = None
            self._opposite_then_full_width = False

        pending = self._contact_turn
        if values == WHITE or proposed == -sign:
            self._contact_turn = self._center_observation = None
            return False  # An actual departure is handled by the existing WHITE path.
        if pending is not None and mono - pending.start_mono > self.contact_turn_window_s:
            pending = self._contact_turn = None
        if pending is None and values == wide and self._center_observation is not None:
            anchored_at, entry_heading = self._center_observation
            if 0 <= mono - anchored_at <= self.max_sensor_age:
                pending = self._contact_turn = _ContactTurn(mono, entry_heading, heading)
        if pending is not None:
            actual = self._pivot_sign(self._left, self._right)  # Last successfully dispatched pair.
            if actual == sign:
                pending.driven_yaw += max(0., sign * (heading - pending.last_heading))
                if values == wide and proposed == sign:
                    pending.wide_samples = min(self.minimum_widening_samples, pending.wide_samples + 1)
            pending.last_heading = heading
            if values == CENTER:
                if pending.center_since is None:
                    pending.center_since = mono
                pending.center_samples += 1
                if (pending.center_samples >= self.center_confirmation_samples
                        and mono - pending.center_since >= self.contact_center_confirm_s):
                    yaw = sign * (heading - pending.entry_heading)
                    if (self.minimum_reacquire_angle <= yaw <= self.maximum_turn_angle
                            and pending.driven_yaw >= self.minimum_reacquire_angle
                            and pending.wide_samples >= self.minimum_widening_samples):
                        self.turn_index += 1
                        self._reset_departure()
                        return True
                    self._contact_turn = None  # Recentered, but merely a normal correction.
            else:
                pending.center_since = None
                pending.center_samples = 0
        if values == CENTER:
            self._center_observation = (mono, heading)
        return False

    def _decide_locked(self, values, fresh, mono, now, hold_pattern):
        if self._imu_wait_started is not None and now - self._imu_wait_started >= self.imu_recovery_wait_s:
            raise ValueError('imu_not_live')
        try:
            heading = self._imu_locked(now)['heading_deg']
        except ValueError as exc:
            if str(exc) != 'imu_not_live':
                raise
            if self._imu_wait_started is None:
                self._imu_wait_started = now
            return 0, 0, 'imu_not_live', 0.0
        self._imu_wait_started = None
        if self._final_sharp_test and self.phase == 'follow' and not self.seen_line:
            # At the locally placed test start, never search or pivot from rest.
            if values != CENTER:
                raise ValueError('final_sharp_test_start_not_centered')
            if not self._confirm_center_locked(values, fresh):
                return 0, 0, 'final_sharp_test_confirming_start', 0.0
            self.seen_line = True
        if self._pwm_mode and self.phase == 'align':
            if values == WHITE:
                return self._align_white_pair_locked(fresh, mono, now, heading)
            # A late reappearance must not bypass an expired motion budget.
            self._gap_deadline_locked(now)
            if fresh:
                if self._is_final_sharp_turn() and values[3] == 0:
                    self._sharp_exit_right_seen = True
                self._align_gap_pivot = False
                if values == self._turn_side_edge():
                    self._align_edge_samples = min(self.center_confirmation_samples, self._align_edge_samples + 1)
                    self._align_edge_mono = mono
                else:
                    self._align_edge_samples, self._align_edge_mono = 0, None
        observing = (self._pwm_mode and self.phase == 'follow' and self.seen_line
                     and self.turn_index < len(self.turns) and not self._is_final_sharp_turn())
        # Do not let all-black erase the just-observed opposite approach and
        # launch a conflicting prescribed pivot on the third WHITE sample.
        if (observing and fresh and values == WHITE and self._opposite_then_full_width
                and self._corner_eligible() and self._white_samples + 1 >= self.white_confirmation_samples):
            raise ValueError('turn_direction_conflict')
        if (self.phase == 'follow' and values == WHITE
                and (self.turn_index >= len(self.turns) or not self._corner_eligible())):
            # The inherited corner path already counts fresh samples. Apply the
            # same confirmation threshold before declaring a loss or route end.
            if fresh and self._white_samples < self.white_confirmation_samples:
                self._white_samples += 1
            if self._white_samples < self.white_confirmation_samples:
                return self._left, self._right, 'white_confirmation', self._error or 0.0
            if self.turn_index < len(self.turns) or self._departure_kind == 'side_exit':
                last = self._last_visible_values
                left_edge = last == (0, 1, 1, 1) and self._left < 0 < self._right
                right_edge = last == (1, 1, 1, 0) and self._right < 0 < self._left
                if not (self.seen_line and self._departure_kind == 'side_exit' and (left_edge or right_edge)):
                    raise ValueError('line_lost')
                # Continue the last active correction using the inherited gap timer.
                if self._line_gap_started is None:
                    self._line_gap_started = mono
                    self._line_gap_limit_s = self.white_pivot_hold_limit_s
        pair = self._decide_from_heading_locked(values, fresh, mono, now, heading)
        if pair[2] == 'white_confirmation':
            # Use the inherited three-frame counter for a corner, without
            # commanding a stop while the first two frames are provisional.
            return self._left, self._right, 'white_confirmation', self._error or 0.0
        if observing and fresh and self.phase == 'follow':
            if self._observe_contact_turn(values, mono, self.last_heading, pair):
                return pair[0], pair[1], 'contact_turn_completed', pair[3]
        return pair
