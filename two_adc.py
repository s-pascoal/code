import math
import random

from headfixation_teaching import (
    MAGNET_KICK_TIME,
    STIMULUS_DURATION,
    HeadFixationTeaching,
)
from lick_headport_teaching import (
    MIN_DELAY,
    PORT_OUT_AFTER_REWARD,
    PORT_TRAVEL_TIME,
    REWARD_HOLD,
)

from village.custom_classes.task_base import BpodEvent, BpodOutput, TaskError
from village.devices.sound_device import sound_device
from village.scripts.time_utils import time_utils

# Error signal: only in "timeout", only with settings.error_led. A list of
# output actions, e.g. [(BpodOutput.PWM2, intensity)].
# BLANK (Q11): output (rig LED 2 = PWM2, to confirm) and dim intensity (Tiffany:
# weak, diffused)
ERROR_LED = None

# Fixation: grows +2 s every 20 time-up releases (as in HeadFixationTeaching).
# Soft deadline: the real fixation can last up to one trial longer.
MAX_FIXATION = 60  # TENTATIVE (Hao: 60 s)

# Side sequence with block_length == 0: random, with mild bias correction
BIAS_MAX = 0.6  # TENTATIVE (T24): at most 60-40
BIAS_WINDOW = 20  # TENTATIVE: last responded trials used to measure the bias

# Delays (T4): classes delay_scale x DELAY_CLASSES, each at least MIN_DELAY
DELAY_CLASSES = (0, 1, 3)  # s at delay_scale = 1 (Tiffany's final delays)
LONG_DELAY = 10  # s: the 4th class, with settings.long_delay (T24)
DELAY_STEP = 0.05  # TENTATIVE (A: 0.05 s steps)
# TENTATIVE (A, Q8): 'last running window (20 trials)'; reset vs sliding not
# stated, to confirm with Alexis. Here the window restarts after each step.
DELAY_WINDOW = 20
DELAY_UP = 0.8  # step up if accuracy >= this on both sides (A)
DELAY_DOWN = 0.6  # step down if accuracy <= this on either side (A)
# Per-session warm-up: ((last trial, fraction of shortest delay), ...); T24 uses
# ((20, 0.8), (40, 0.5)).
# TENTATIVE (T24): off for short TV sessions; revisit in T4 if accuracy is
# lower at session start.
WARMUP = ()

# Softcodes, Raspberry Pi -> Bpod (events the state machine listens to)
HEAD_ENTRY_SOFTCODE = BpodEvent.SoftCode1  # sent by gpio_trigger.py (headport switch)
STRUGGLE_SOFTCODE = BpodEvent.SoftCode2  # scale_trigger.py "Heavy"; BLANK: verify

# Softcodes, Bpod -> Raspberry Pi (direct_functions.py)
PLAY_SOFTCODE = BpodOutput.SoftCode5  # function5: play loaded sound
PORT_IN_SOFTCODE = BpodOutput.SoftCode9  # function9: port IN (lickport_distance)
MAGNET_DOWN_SOFTCODE = BpodOutput.SoftCode11  # function11: magnet on (magnet_power)
PORT_OUT_SOFTCODE = BpodOutput.SoftCode13  # function13: port OUT


class TwoADC(HeadFixationTeaching):
    """Task training: Tiffany Oña-Jodar's 2-ADC delayed-response task.

    Subclass of HeadFixationTeaching (import_all registers indirect TaskBase
    subclasses): it reuses start(), the release states, close() and the
    fixation bookkeeping (update_fixation, register_fixation), and replaces
    create_trial and after_trial.

    Trial, inside a fixation (the first one starts with wait_head_entry, fix):
        port_out -> pre_stim -> play_stim -> delay -> port_in (= GO)
        -> choice (settings.response_window) ->
            correct first lick: water -> reward_hold -> iti
            wrong first lick:   corrections_allowed: ignored, the mouse can
                                still lick the correct port in the window;
                                otherwise timeout (settings.timeout_duration,
                                ERROR_LED if settings.error_led; port stays IN)
                                -> iti
            no lick:            miss -> iti
        -> exit

    Time-up is a soft deadline, decided between trials: there is no Global
    Timer. A new trial starts only if the time since the fixation began is
    below fixation_duration; otherwise this "trial" is just time_up_release ->
    release_port_out (outcome "no_trial"). A trial that has started always
    runs to the end, so a fixation can last up to one trial longer than
    fixation_duration: the real length of each fixation is registered
    (fixation_length, on the trial where it ends). A struggle (SoftCode2)
    releases from any state; a trial cut before its outcome is registered
    as outcome "aborted".

    HeadFixationTeaching keeps the hard limit (Global Timer 1), because its
    choice has no time limit.
    """

    def __init__(self):
        super().__init__()

        self.info = """
        2-ADC task training (TwoADC)
        ----------------------------------------------------------------
        Head-fixed. Each trial: port OUT -> pre-stimulus -> stimulus (white
        noise from the rewarded side) -> delay (at least 0.1 s) -> port IN
        (= GO) -> lick within the response window. Correct first lick:
        water. Wrong first lick: ignored if corrections are allowed,
        otherwise timeout (with the dim error LED from stage T2). No lick:
        miss. Then ITI.

        A trial starts only if it fits in the fixation time left; otherwise
        the head is released (time-up). A struggle releases at any time.
        Fixation: +2 s every 20 time-up releases, up to 60 s.

        Stages (settings, stepped by training_protocol.py):
        T1 blocks 3 -> 2 -> 0 (random), corrections allowed;
        T2 no corrections, timeout + error LED;
        T3 response window 10 -> 5 -> 2 s, ITI 4 s, pre-stimulus 2.5 s;
        T4 delays 0 -> 0/1/3 s (delay_scale grows within sessions), then 10 s.

        Softcodes (direct_functions):
        5 = play loaded sound, 9 = port IN, 13 = port OUT
        11 = magnet down, 12 = magnet up
        """

    def start(self):
        """HeadFixationTeaching.start() (BLANK check, park, valve times,
        stimuli, fixation warm-up), then the task-training checks and
        session variables.

        Required settings (defined in training_protocol.py):
        - self.settings.water_volume, lickport_distance, fixation_duration,
          magnet_power: as in HeadFixationTeaching
        - self.settings.block_length: trials per side block; 0 = random
        - self.settings.corrections_allowed: a wrong first lick is ignored
        - self.settings.timeout_duration: s of timeout after a wrong lick
        - self.settings.error_led: ERROR_LED on during the timeout
        - self.settings.response_window: s to lick after GO
        - self.settings.iti_duration: s of ITI
        - self.settings.pre_stim_duration: s between port OUT and stimulus
        - self.settings.delay_scale: delays = delay_scale x (0, 1, 3) s
        - self.settings.delay_growth: delay_scale steps within sessions (T4)
        - self.settings.long_delay: add the 10 s delay class
        - self.settings.task_stage: "T1" .. "T4", "final" (only registered;
          stepped by training_protocol.py)
        """
        super().start()
        if self.settings.error_led and ERROR_LED is None:
            raise TaskError("ERROR_LED is a BLANK: set it in two_adc.py")

        self.trials_started = 0  # trials that ran (not bare releases)
        self.response_sides = []  # first-lick side of responded trials
        self.delay_window = []  # (side, correct) since the last delay step

    # ------------------------------------------------------------------
    # Trial
    # ------------------------------------------------------------------

    def create_trial(self):
        # Soft deadline: once fixation_duration has passed (including the
        # pause between trials), release instead of starting a new trial.
        if self.fixed:
            elapsed = time_utils.now_timestamp() - self.fixation_start
            if elapsed >= float(self.settings.fixation_duration):
                self.side = None  # no trial: after_trial registers "no_trial"
                # time_up_release is the first state added: the trial starts there
                self.add_release_states()
                return

        # Draw first: next_side and next_delay number this trial
        # trials_started + 1
        self.side = self.next_side()
        self.delay = self.next_delay()
        self.trials_started += 1
        self.add_trial_states()

    def add_trial_states(self):
        settings = self.settings
        correct_port = BpodEvent.Port1In if self.side == "left" else BpodEvent.Port2In
        wrong_port = BpodEvent.Port2In if self.side == "left" else BpodEvent.Port1In
        valve = BpodOutput.Valve1 if self.side == "left" else BpodOutput.Valve2

        # Load this trial's stimulus now; play_stim only sends the play softcode
        if self.side == "left":
            sound_device.load(left=self.stimulus["left"], right=None)
        else:
            sound_device.load(left=None, right=self.stimulus["right"])

        # A struggle releases from any state while fixed. No Global Timer:
        # the time-up was decided before the trial started.
        release = {STRUGGLE_SOFTCODE: "self_release"}

        if not self.fixed:
            # Wait as long as it takes for the head entry (no Tup)
            self.bpod.add_state(
                state_name="wait_head_entry",
                state_timer=0,
                state_change_conditions={HEAD_ENTRY_SOFTCODE: "fix"},
                output_actions=[],
            )
            self.bpod.add_state(
                state_name="fix",
                state_timer=MAGNET_KICK_TIME,
                state_change_conditions={BpodEvent.Tup: "port_out", **release},
                output_actions=[MAGNET_DOWN_SOFTCODE],
            )

        self.bpod.add_state(
            state_name="port_out",
            state_timer=PORT_TRAVEL_TIME,
            state_change_conditions={BpodEvent.Tup: "pre_stim", **release},
            output_actions=[PORT_OUT_SOFTCODE],
        )
        self.bpod.add_state(
            state_name="pre_stim",
            state_timer=float(settings.pre_stim_duration),
            state_change_conditions={BpodEvent.Tup: "play_stim", **release},
            output_actions=[],
        )
        self.bpod.add_state(
            state_name="play_stim",
            state_timer=STIMULUS_DURATION,
            state_change_conditions={BpodEvent.Tup: "delay", **release},
            output_actions=[PLAY_SOFTCODE],
        )
        # The delay is at least MIN_DELAY: the motor never moves during the sound
        self.bpod.add_state(
            state_name="delay",
            state_timer=self.delay,
            state_change_conditions={BpodEvent.Tup: "port_in", **release},
            output_actions=[],
        )
        # GO cue = the port arriving
        self.bpod.add_state(
            state_name="port_in",
            state_timer=PORT_TRAVEL_TIME,
            state_change_conditions={BpodEvent.Tup: "choice", **release},
            output_actions=[PORT_IN_SOFTCODE],
        )

        # With corrections, wrong-port licks are not listed: they are ignored
        # and the window keeps running (no transition, so no timer restart).
        choice = {correct_port: "water", BpodEvent.Tup: "miss", **release}
        if not settings.corrections_allowed:
            choice[wrong_port] = "timeout"
        self.bpod.add_state(
            state_name="choice",
            state_timer=float(settings.response_window),
            state_change_conditions=choice,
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

        # The only state with the LED; the port stays IN
        self.bpod.add_state(
            state_name="timeout",
            state_timer=float(settings.timeout_duration),
            state_change_conditions={BpodEvent.Tup: "iti", **release},
            output_actions=list(ERROR_LED) if settings.error_led else [],
        )
        self.bpod.add_state(
            state_name="miss",
            state_timer=0,
            state_change_conditions={BpodEvent.Tup: "iti", **release},
            output_actions=[],
        )
        self.bpod.add_state(
            state_name="iti",
            state_timer=float(settings.iti_duration),
            state_change_conditions={BpodEvent.Tup: "exit", **release},
            output_actions=[],
        )

        self.add_release_states()

    # ------------------------------------------------------------------
    # Side and delay
    # ------------------------------------------------------------------

    def next_side(self):
        """Blocks of block_length trials (by trial number, starting left), or
        with block_length == 0 a random side, biased against the mouse's side
        bias, at most BIAS_MAX."""
        n = self.trials_started + 1
        block_length = int(self.settings.block_length)
        if block_length > 0:
            return "left" if ((n - 1) // block_length) % 2 == 0 else "right"

        recent = self.response_sides[-BIAS_WINDOW:]
        bias_right = recent.count("right") / len(recent) - 0.5 if recent else 0.0
        # All right responses (bias 0.5) -> p_left = BIAS_MAX
        p_left = 0.5 + 2 * bias_right * (BIAS_MAX - 0.5)
        return "left" if random.random() < p_left else "right"

    def next_delay(self):
        """A delay class at random (equal probability), except in the
        per-session warm-up, where the shortest class is more frequent."""
        scale = float(self.settings.delay_scale)
        classes = [max(MIN_DELAY, scale * c) for c in DELAY_CLASSES]
        if self.settings.long_delay:
            classes.append(LONG_DELAY)

        n = self.trials_started + 1
        p_shortest = next((p for last, p in WARMUP if n <= last), None)
        self.warmup = p_shortest is not None  # registered per trial
        if p_shortest is None or len(set(classes)) == 1:
            return random.choice(classes)
        if random.random() < p_shortest:
            return classes[0]  # DELAY_CLASSES[0] = 0: the shortest
        return random.choice(classes[1:])

    # ------------------------------------------------------------------
    # After the trial
    # ------------------------------------------------------------------

    def after_trial(self):
        """Register the outcome, step delay_scale (T4), and track the
        fixation."""
        if self.side is None:
            # Bare release: fixation_duration had passed, no trial ran
            self.register_value("rewarded_side", "none")
            self.register_value("water", 0)
            self.register_value("outcome", "no_trial")
        else:
            self.register_trial()

        release, fixation_during_trial = self.update_fixation(MAX_FIXATION)
        self.register_fixation(release, fixation_during_trial)

        # Real length of the fixation that ended in this trial: release time
        # minus fixation_start (end of "fix"), both in Raspberry time
        if release == "none":
            fixation_length = math.nan
        else:
            state = "time_up_release" if release == "time_up" else "self_release"
            t_release = self.times(f"STATE_{state}_START")[0]
            fixation_length = t_release - self.fixation_start
        self.register_value("fixation_length", fixation_length)

    def register_trial(self):
        s = self.settings

        # First lick in the response window (from GO = the port arriving)
        if self.visited("choice"):
            t_go = self.times("STATE_choice_START")[0]
            t_end = self.times("STATE_choice_END")[0]
            response_side, response_latency = self.first_response(t_go)
            if response_latency > t_end - t_go:  # after the window: no response
                response_side, response_latency = "none", math.nan
        else:
            response_side, response_latency = "none", math.nan

        reached = any(self.visited(x) for x in ("water", "timeout", "miss"))
        if not reached:
            outcome = "aborted"  # released (struggle) before the outcome
        elif response_side == "none":
            outcome = "miss"
        elif response_side == self.side:
            outcome = "correct"
        else:
            outcome = "incorrect"  # also with corrections, if then rewarded

        rewarded = self.visited("water")
        delay_scale = float(s.delay_scale)

        if outcome in ("correct", "incorrect"):
            self.response_sides.append(response_side)
            if s.delay_growth:
                self.delay_window.append((self.side, outcome == "correct"))
                self.step_delay_scale()

        self.register_value("rewarded_side", self.side)
        self.register_value("water", s.water_volume if rewarded else 0)
        self.register_value("rewarded", rewarded)
        self.register_value("outcome", outcome)
        self.register_value("response_side", response_side)
        self.register_value("response_latency", response_latency)
        self.register_value("delay", self.delay)
        self.register_value("warmup", self.warmup)
        self.register_value("delay_scale", delay_scale)
        self.register_value("delay_scale_next", float(s.delay_scale))
        self.register_value("long_delay", bool(s.long_delay))
        self.register_value("task_stage", str(s.task_stage))
        self.register_value("block_length", int(s.block_length))
        # Position in the side block (1 = first trial of a block; 0 = random)
        block_length = int(s.block_length)
        block_position = (
            (self.trials_started - 1) % block_length + 1 if block_length > 0 else 0
        )
        self.register_value("block_position", block_position)
        self.register_value("corrections_allowed", bool(s.corrections_allowed))
        self.register_value("timeout_duration", float(s.timeout_duration))
        self.register_value("error_led", bool(s.error_led))
        self.register_value("response_window", float(s.response_window))
        self.register_value("iti_duration", float(s.iti_duration))
        self.register_value("pre_stim_duration", float(s.pre_stim_duration))

    def step_delay_scale(self):
        """Alexis's rule (A), on the last DELAY_WINDOW responded trials: up if
        accuracy >= DELAY_UP on both sides, down if <= DELAY_DOWN on either.
        The window restarts after a step."""
        self.delay_window = self.delay_window[-DELAY_WINDOW:]
        if len(self.delay_window) < DELAY_WINDOW:
            return
        window = self.delay_window
        accuracy = {}
        for side in ("left", "right"):
            results = [correct for s, correct in window if s == side]
            if not results:
                return  # one side missing: no decision
            accuracy[side] = sum(results) / len(results)

        scale = float(self.settings.delay_scale)
        if min(accuracy.values()) >= DELAY_UP:
            new_scale = min(scale + DELAY_STEP, 1.0)
        elif min(accuracy.values()) <= DELAY_DOWN:
            new_scale = max(scale - DELAY_STEP, 0.0)
        else:
            return
        self.settings.delay_scale = round(new_scale, 2)
        self.delay_window = []
