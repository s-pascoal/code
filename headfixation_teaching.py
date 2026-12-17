import math

from lick_headport_teaching import (
    MIN_DELAY,
    PORT_OUT_AFTER_REWARD,
    PORT_OUT_OFFSET,
    PORT_TRAVEL_TIME,
    PRE_STIM_DURATION,
    REWARD_HOLD,
    park_port,
)
from sound_functions import whitenoise_generator

from village.custom_classes.task_base import BpodEvent, BpodOutput, TaskBase, TaskError
from village.devices.sound_device import sound_device
from village.scripts.time_utils import time_utils

# Head clamp: the electromagnet of the head-fixed board, switched by the Pi
# (direct functions 11/12). Off = a spring releases the headbar.
MAGNET_KICK_TIME = 0.2  # s: the board's kick that pulls the headbar in

# Fixation duration
START_FIXATION = 1  # first fixation duration (same as default_training_settings)
FIXATION_STEP = 2  # seconds added to the fixation duration
TIME_UPS_TO_STEP = 20  # time-up releases needed for each step
FINAL_FIXATION = 30  # fixation duration that ends this stage

# Trial structure (the port constants are in lick_headport_teaching.py)
# White noise from the rewarded side. BLANK (Q3): T24 final task 0.4 s at 72 dB
STIMULUS_DURATION = 0.5
STIMULUS_DB = 70
TRIALS_PER_SIDE = 3  # trials before switching side (as in LickHeadportTeaching)
ITI_DURATION = 3  # TENTATIVE: no ITI now; Hao 2.5 s
# TENTATIVE (Q30): fallback if head entries drop: port IN right after fix (the
# first trial of each fixation skips port_out and the stimulus)
PORT_IN_AT_FIXATION_START = False

# Softcodes, Raspberry Pi -> Bpod (events the state machine listens to)
HEAD_ENTRY_SOFTCODE = BpodEvent.SoftCode1  # sent by gpio_trigger.py (headport switch)
STRUGGLE_SOFTCODE = BpodEvent.SoftCode2  # scale_trigger.py "Heavy"; BLANK: verify

# Softcodes, Bpod -> Raspberry Pi (direct_functions.py)
PLAY_SOFTCODE = BpodOutput.SoftCode5  # function5: play loaded sound
PORT_IN_SOFTCODE = BpodOutput.SoftCode9  # function9: port IN (lickport_distance)
MAGNET_DOWN_SOFTCODE = BpodOutput.SoftCode11  # function11: magnet on (magnet_power)
MAGNET_UP_SOFTCODE = BpodOutput.SoftCode12  # function12: magnet off
PORT_OUT_SOFTCODE = BpodOutput.SoftCode13  # function13: port OUT


class HeadFixationTeaching(TaskBase):
    """Stage 3 of pre-training

    One Bpod trial = at most one reward, like LickHeadportTeaching. A fixation
    lasts several trials: the head stays fixed between them and the fixation
    time is tracked in Python (self.fixed, self.fixation_start).

    The trial inside a fixation is the one of LickHeadportTeaching, with
    IN = settings.lickport_distance (FINAL_ANGLE at this stage):
        port_out -> pre_stim -> play_stim -> pre_go -> port_in (= GO) -> choice
        -> water -> reward_hold -> iti -> exit
    First trial of a fixation: wait_head_entry --SoftCode1 (head entry)-->
        fix (SoftCode11: the Pi switches the magnet on; the fixation time starts
        after the board's 200 ms kick) -> port_out -> ...
    Next trials, while still fixed: they start at port_out.
    "choice" has no Tup: the fixation bounds it. Wrong licks are ignored
    (correction is okay).

    As in LickHeadportTeaching, the stimulus is built once per side in
    start() and loaded into the sound device in create_trial, before the
    trial runs; the Bpod only sends the play softcode.

    In every trial, Global Timer 1 is set to the time left in the fixation
    and started in the trial's first state after the head is fixed: when it
    ends -> time_up_release; a struggle -> self_release, from any state while
    fixed. Both switch the magnet off (SoftCode12), then send the port OUT
    (SoftCode13, in its own state: a Bpod state sends one softcode), and end
    the fixation. So the port is OUT between fixations.
    A new fixation needs a new press of the switches (a new SoftCode1), so a
    mouse that keeps its headbar on them after a release is not fixed again
    (Q16: refixation after a time-up release).

    The magnet is also switched off in close() and by TaskBase at the end of
    every session, so a session cut off mid-fixation releases the mouse.
    close() then parks the port (park_port), as every task does in start()
    and close().

    Precision: the fixation clock keeps running in the short gaps between
    trials (after_trial + create_trial + sending the next state machine, a few
    tens of ms), and licks in those gaps are not detected. So a fixation can
    last slightly longer than fixation_duration.

    Board limit: the firmware never keeps the magnet on more than 10 minutes,
    and an off-on less than 5 s apart does not restart that count. If a mouse
    re-enters within 5 s again and again, the board switches the magnet off
    after 10 min in total and refuses to switch it on for 30 s (TIMEOUT and
    ERR LOCKOUT in the events log); this task would not notice.
    """

    def __init__(self):
        super().__init__()

        self.info = """
        Head-Fixation Teaching Task
        ----------------------------------------------------------------
        The mouse presses its headbar against the two switches (-> SoftCode1)
        and the electromagnet of the head-fixed board fixes its head. While
        fixed, the trials of LickHeadportTeaching: port OUT -> stimulus (white
        noise from the rewarded side) -> 0.1 s -> port IN (= GO cue) -> a lick
        on the rewarded port gives water -> 1 s -> ITI. Left and right
        alternate every 3 trials. Wrong licks are ignored (correction is okay,
        no punishment).

        Release (the magnet goes off, then the port goes OUT):
        - Time-up release: fixation_duration has elapsed (starts at 1 s).
        - Self release: the mouse struggles (SoftCode2 from the Pi).

        Every 20 time-up releases, fixation_duration increases by 2 s.
        When fixation_duration > 30 s -> task training.

        Softcodes (direct_functions):
        5 = play loaded sound (stimulus)
        9 = port IN (lickport_distance), 13 = port OUT
        11 = magnet down (power = magnet_power), 12 = magnet up
        - The trial sound is built once per side in start (calibrated), and
          loaded in every trial depending on side
        """

    def start(self):
        """Check the port BLANKs, park the port, look up valve times, step the
        fixation back for warm-up, and reset the session variables.

        Required settings (defined in training_protocol.py):
        - self.settings.water_volume: reward volume per correct lick
        - self.settings.lickport_distance: port IN angle (FINAL_ANGLE at this
          stage); read by direct_functions.function9 and 13
        - self.settings.fixation_duration: seconds the head stays fixed
          (starts at 1, +2 s every 20 time-ups, -2 s at each session start)
        - self.settings.magnet_power: electromagnet holding power in %
          (read by direct_functions.function11)
        """
        if PORT_OUT_OFFSET is None or PORT_TRAVEL_TIME is None:
            raise TaskError(
                "PORT_OUT_OFFSET and PORT_TRAVEL_TIME are BLANKs (Q10): "
                "set them in lick_headport_teaching.py"
            )
        # A no-op when the last session's close() already parked it; moves
        # the port only after a new setup, a power cut or a manual move.
        park_port(self.subject)

        self.valve_time = {
            "left": self.calibrations.water_calibration.get_valve_time(
                port=1, volume=self.settings.water_volume
            ),
            "right": self.calibrations.water_calibration.get_valve_time(
                port=2, volume=self.settings.water_volume
            ),
        }

        # Stimuli, built once per session (calibrated white noise, one side)
        cal = self.calibrations.sound_calibration
        self.stimulus = {
            "left": whitenoise_generator(
                duration=STIMULUS_DURATION,
                gain=cal.get_sound_gain(
                    speaker=0, dB=STIMULUS_DB, sound_name="whitenoise"
                ),
            ),
            "right": whitenoise_generator(
                duration=STIMULUS_DURATION,
                gain=cal.get_sound_gain(
                    speaker=1, dB=STIMULUS_DB, sound_name="whitenoise"
                ),
            ),
        }

        # Warm-up: each session starts one step below where the last one ended,
        # never below the first duration.
        self.settings.fixation_duration = max(
            float(self.settings.fixation_duration) - FIXATION_STEP, START_FIXATION
        )

        # Session-only variables (reset every session)
        self.fixed = False  # True while the head is fixed (across trials)
        self.fixation_start = 0.0  # Raspberry time the magnet kick ended
        self.time_up_count = 0  # time-up releases since the last +2 s step

        # Used by gpio_trigger.py, scale_trigger.py and online_plot.py
        self.start_timestamp = time_utils.now_timestamp()
        self.number_of_switches = 0
        self.switch_on = False
        self.state_weight = "Normal"
        self.scale_weight = 0.0
        self.switch_log = []  # (timestamp, "on" / "off")
        self.switch_log_saved = 0  # switch_log entries already registered
        self.weight_log = []  # (timestamp, weight in g)
        self.state_log = []  # (timestamp, "Jumping" / "Normal" / "Heavy")
        self.lickport_log = []  # (timestamp, motor 1 angle), direct_functions.py

    def create_trial(self):
        # Rewarded side starts always left, switches every 3 trials
        block = (self.current_trial - 1) // TRIALS_PER_SIDE
        self.side = "left" if block % 2 == 0 else "right"
        correct_port = BpodEvent.Port1In if self.side == "left" else BpodEvent.Port2In
        valve = BpodOutput.Valve1 if self.side == "left" else BpodOutput.Valve2

        fixation = float(self.settings.fixation_duration)
        if self.fixed:
            # Time left in this fixation. `elapsed` includes the pause between trials
            elapsed = time_utils.now_timestamp() - self.fixation_start
            remaining = fixation - elapsed
        else:
            remaining = fixation

        # The fixation already ran out during the gap: just release
        # (time_up_release is the first state added, so the trial starts there).
        if self.fixed and remaining <= 0:
            self.add_release_states()
            return

        # Load this trial's stimulus now, before the trial runs; play_stim only
        # sends the play softcode.
        if self.side == "left":
            sound_device.load(left=self.stimulus["left"], right=None)
        else:
            sound_device.load(left=None, right=self.stimulus["right"])

        # Ways out of a fixation, valid in every state while the head is fixed.
        release = {
            BpodEvent.GlobalTimer1End: "time_up_release",
            STRUGGLE_SOFTCODE: "self_release",
        }

        # Global Timer 1 = time left in the fixation. Configured here, started
        # by GlobalTimer1Trig in the first state after the head is fixed:
        # right after "fix" (once the magnet holds) or as the first state of
        # an ongoing fixation.
        self.bpod.set_global_timer(timer_id=1, timer_duration=remaining)

        # Fallback (Q30): on the first trial of a fixation, the port comes IN
        # right after "fix", with no stimulus.
        skip_to_port_in = PORT_IN_AT_FIXATION_START and not self.fixed
        first_state = "port_in" if skip_to_port_in else "port_out"

        def outputs(state, actions):
            # The trial's first state also starts the fixation clock
            if state == first_state:
                return [*actions, BpodOutput.GlobalTimer1Trig]
            return actions

        if not self.fixed:
            # Wait as long as it takes for the head entry (no Tup)
            self.bpod.add_state(
                state_name="wait_head_entry",
                state_timer=0,
                state_change_conditions={HEAD_ENTRY_SOFTCODE: "fix"},
                output_actions=[],
            )

            # The Pi switches the magnet on (function11); wait for the kick
            # that pulls the headbar in.
            self.bpod.add_state(
                state_name="fix",
                state_timer=MAGNET_KICK_TIME,
                state_change_conditions={BpodEvent.Tup: first_state, **release},
                output_actions=[MAGNET_DOWN_SOFTCODE],
            )

        # The same trial as LickHeadportTeaching (see there for the reasons)
        if not skip_to_port_in:
            self.bpod.add_state(
                state_name="port_out",
                state_timer=PORT_TRAVEL_TIME,
                state_change_conditions={BpodEvent.Tup: "pre_stim", **release},
                output_actions=outputs("port_out", [PORT_OUT_SOFTCODE]),
            )

            self.bpod.add_state(
                state_name="pre_stim",
                state_timer=PRE_STIM_DURATION,
                state_change_conditions={BpodEvent.Tup: "play_stim", **release},
                output_actions=[],
            )

            self.bpod.add_state(
                state_name="play_stim",
                state_timer=STIMULUS_DURATION,
                state_change_conditions={BpodEvent.Tup: "pre_go", **release},
                output_actions=[PLAY_SOFTCODE],
            )

            # The motor never moves during the sound
            self.bpod.add_state(
                state_name="pre_go",
                state_timer=MIN_DELAY,
                state_change_conditions={BpodEvent.Tup: "port_in", **release},
                output_actions=[],
            )

        # GO cue = the port arriving
        self.bpod.add_state(
            state_name="port_in",
            state_timer=PORT_TRAVEL_TIME,
            state_change_conditions={BpodEvent.Tup: "choice", **release},
            output_actions=outputs("port_in", [PORT_IN_SOFTCODE]),
        )

        # No Tup: Global Timer 1 (or a struggle) bounds this wait. Wrong-port
        # licks are not listed, so they are ignored (correction is okay).
        self.bpod.add_state(
            state_name="choice",
            state_timer=0,
            state_change_conditions={correct_port: "water", **release},
            output_actions=[],
        )

        self.bpod.add_state(
            state_name="water",
            state_timer=self.valve_time[self.side],
            state_change_conditions={BpodEvent.Tup: "reward_hold", **release},
            output_actions=[valve],
        )

        after_hold = "port_out_end" if PORT_OUT_AFTER_REWARD else "iti"
        self.bpod.add_state(
            state_name="reward_hold",
            state_timer=REWARD_HOLD,
            state_change_conditions={BpodEvent.Tup: after_hold, **release},
            output_actions=[],
        )

        if PORT_OUT_AFTER_REWARD:
            self.bpod.add_state(
                state_name="port_out_end",
                state_timer=PORT_TRAVEL_TIME,
                state_change_conditions={BpodEvent.Tup: "iti", **release},
                output_actions=[PORT_OUT_SOFTCODE],
            )

        # Still fixed after the ITI: the trial ends here and the next one
        # continues the same fixation.
        self.bpod.add_state(
            state_name="iti",
            state_timer=ITI_DURATION,
            state_change_conditions={BpodEvent.Tup: "exit", **release},
            output_actions=[],
        )

        self.add_release_states()

    def add_release_states(self):
        """Switch the magnet off (function12), send the port OUT (function13)
        and end the trial. One softcode per state, so the port OUT has its own
        state. No need to wait for the spring or the motor: the next fixation
        needs a new head entry."""

        self.bpod.add_state(
            state_name="time_up_release",
            state_timer=0,
            state_change_conditions={BpodEvent.Tup: "release_port_out"},
            output_actions=[MAGNET_UP_SOFTCODE],
        )

        self.bpod.add_state(
            state_name="self_release",
            state_timer=0,
            state_change_conditions={BpodEvent.Tup: "release_port_out"},
            output_actions=[MAGNET_UP_SOFTCODE],
        )

        self.bpod.add_state(
            state_name="release_port_out",
            state_timer=0,
            state_change_conditions={BpodEvent.Tup: "exit"},
            output_actions=[PORT_OUT_SOFTCODE],
        )

    def after_trial(self):
        """Work out the outcome and whether the fixation ended, and update
        fixation_duration."""

        # GO = the port arriving = start of "choice" (port_in can also end by
        # a release, so its end is not enough).
        if self.visited("choice"):
            t_go = self.times("STATE_choice_START")[0]
        else:
            t_go = math.nan
        response_side, response_latency = self.first_response(t_go)

        if not self.visited("choice"):
            outcome = "aborted"  # released before GO: no chance to respond
        elif response_side == "none":
            outcome = "miss"
        elif response_side == self.side:
            outcome = "correct"
        else:
            outcome = "incorrect"

        rewarded = self.visited("water")
        release, fixation_during_trial = self.update_fixation()

        self.register_value("rewarded_side", self.side)
        self.register_value("water", self.settings.water_volume if rewarded else 0)
        self.register_value("rewarded", rewarded)
        self.register_value("outcome", outcome)
        self.register_value("response_side", response_side)
        self.register_value("response_latency", response_latency)
        self.register_value("pre_stim_duration", PRE_STIM_DURATION)
        self.register_fixation(release, fixation_during_trial)

    # Helpers for after_trial, shared with TwoADC (two_adc.py)

    def visited(self, state):
        """True if the state ran in this trial. With Bpod, a state that was not
        visited is still in trial_data, as [nan]: check the time, not the key."""
        return not math.isnan(
            self.trial_data.get(f"STATE_{state}_START", [math.nan])[0]
        )

    def times(self, key):
        """Valid timestamps of a trial_data field (no licks = no times)."""
        values = self.trial_data.get(key, [])
        if not isinstance(values, (list, tuple)):
            values = [values]
        return [float(t) for t in values if not math.isnan(float(t))]

    def first_response(self, t_go):
        """Side ("left" / "right" / "none") and latency of the first lick at or
        after t_go (nan: no GO in this trial, so no response)."""
        licks = sorted(
            [(t, "left") for t in self.times("Port1In") if t >= t_go]
            + [(t, "right") for t in self.times("Port2In") if t >= t_go]
        )
        if not licks:
            return "none", math.nan
        return licks[0][1], licks[0][0] - t_go

    def update_fixation(self, max_fixation=math.inf):
        """Track the fixation across trials and grow fixation_duration (+2 s
        every 20 time-up releases, up to max_fixation).

        Returns:
            (release, fixation_during_trial): "time_up" / "self_release" /
            "none" (still fixed), and the fixation duration this trial used.
        """
        # A new fixation started in this trial: remember when the magnet held
        # the headbar (end of "fix"), the moment the fixation clock started.
        if self.visited("fix"):
            self.fixed = True
            self.fixation_start = self.trial_data["STATE_fix_END"][0]

        fixation_during_trial = float(self.settings.fixation_duration)

        if self.visited("time_up_release"):
            release = "time_up"
            self.fixed = False
            self.time_up_count += 1
            if self.time_up_count >= TIME_UPS_TO_STEP:
                self.settings.fixation_duration = min(
                    fixation_during_trial + FIXATION_STEP, max_fixation
                )
                self.time_up_count = 0
        elif self.visited("self_release"):
            release = "self_release"
            self.fixed = False
        else:
            release = "none"  # still fixed, the next trial continues
        return release, fixation_during_trial

    def register_fixation(self, release, fixation_during_trial):
        """Register the fixation and switch values of this trial."""
        self.register_value("release", release)
        self.register_value("fixation_duration", fixation_during_trial)
        self.register_value(
            "fixation_duration_next", float(self.settings.fixation_duration)
        )
        self.register_value("time_up_count", self.time_up_count)
        self.register_value("number_of_switches", self.number_of_switches)

        # Switch changes since the previous trial, for the session plot
        new_changes = self.switch_log[self.switch_log_saved :]
        self.switch_log_saved += len(new_changes)
        self.register_value("switch_changes", new_changes)

    def close(self):
        # Release the mouse even if the session was cut off mid-fixation (no
        # release state ran). TaskBase does it too after close(), as a backup.
        # Before parking: the port moves away from a mouse that is already free.
        self.head_fixed.magnet_off()
        park_port(self.subject)
