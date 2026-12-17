import math
import traceback

from sound_functions import sound_device, whitenoise_generator

from village.custom_classes.task_base import BpodEvent, BpodOutput, TaskBase, TaskError
from village.devices.chip import motor_box1
from village.scripts.log import log
from village.scripts.time_utils import time_utils

# Lickport (lure) position: settings.lickport_distance, motor 1 angle
START_ANGLE = 100.0  # motor 1 angle closest to the headport
# PLACEHOLDER: degrees that equal 3 mm - 1mm = 7 degrees, 3mm = 21 degrees
STEP_ANGLE = 21.0
FINAL_ANGLE = 50.0  # PLACEHOLDER: degrees that equal 14 mm from the headport
CORRECT_TO_STEP = 20  # rewarded licks (no auto water) to retract the lickport
# Q15: s with no lick before the lickport moves one step closer (Hao: 12 h)
NO_LICK_TIMEOUT = 90

# Port OUT <-> IN within each trial (motor 1). IN = settings.lickport_distance
# (the lure position above); OUT = IN - PORT_OUT_OFFSET. The port arriving IN is
# the GO cue. Also imported by direct_functions.py and the other stage tasks.
# BLANK (Q10): degrees from IN to OUT; OUT = lower angle (further from the
# animal); must put the spouts out of reach at FINAL_ANGLE
PORT_OUT_OFFSET = None
# BLANK (Q10): seconds for motor 1 to move OUT <-> IN; measure on the rig
PORT_TRAVEL_TIME = None
MIN_DELAY = 0.1  # s between sound offset and port IN (Tiffany's "0 s"; T, T24)
# TENTATIVE (Q17): False = Tiffany (OUT at next trial start);
# True = Alexis (OUT 1 s after a reward)
PORT_OUT_AFTER_REWARD = False
# Resting position at the end of every session (park_port, in every task's
# close()): the OUT position of the final lure position, the same for every
# mouse, so the spouts are out of reach for all. BLANK until PORT_OUT_OFFSET is.
PARK_ANGLE = None if PORT_OUT_OFFSET is None else FINAL_ANGLE - PORT_OUT_OFFSET

# Trial timing
# TENTATIVE (Q19): short in training; 2.5 s in the final task (T24)
PRE_STIM_DURATION = 0.5
REWARD_HOLD = 1.0  # TENTATIVE (A-pc): port reachable 1 s after a reward
ITI_DURATION = 3  # TENTATIVE: current 'reward' state; 4 s in the final task (T)

# Stimulus: white noise from the rewarded side
# BLANK (Q3): T24 final task 0.4 s at 72 dB (T); A-pc 0.25 -> 0.4 s
STIMULUS_DURATION = 0.5
STIMULUS_DB = 70

TRIALS_PER_SIDE = 3  # trials before switching side

# Softcodes, Bpod -> Raspberry Pi (direct_functions.py)
PLAY_SOFTCODE = BpodOutput.SoftCode5  # function5: play loaded sound
PORT_IN_SOFTCODE = BpodOutput.SoftCode9  # function9: port IN (lickport_distance)
PORT_OUT_SOFTCODE = BpodOutput.SoftCode13  # function13: port OUT


def park_port(subject: str) -> None:
    """Move motor 1 to PARK_ANGLE. Called from every task's start() and close(),
    and from direct_functions.function14 (GUI button).

    The move does not block: it is queued on the box chip's worker thread,
    which lives as long as the app, so it finishes after the session ends.
    Never raises (close() must not fail): a problem is only logged.
    """
    if PARK_ANGLE is None:
        log.error("Lickport not parked: PORT_OUT_OFFSET is a BLANK (Q10)", subject)
        return
    try:
        motor_box1.move(round(PARK_ANGLE))
    except Exception:
        log.error("Lickport not parked", subject, exception=traceback.format_exc())


class LickHeadportTeaching(TaskBase):

    def __init__(self):
        super().__init__()

        self.info = """
Lick and Headport Teaching Task
----------------------------------------------------------------
No head fixation. Left and right alternate in blocks of 3 trials. Each trial:
port OUT -> pre-stimulus -> stimulus (white noise, 0.5 s, from the rewarded
side) -> 0.1 s -> port IN to the lure position (= GO cue) -> lick the rewarded
port -> water -> 1 s -> ITI. The motor never moves during the sound.
Licks count from the port's arrival. Wrong licks are ignored (correction is
okay, no punishment), but they restart the 90 s no-lick timeout.

Automatic water: the first settings.auto_water_trials trials of each session
give water when the port arrives, with no lick needed (off for now).

Lure: after 20 rewarded licks (auto water not counted) the IN position moves
back 3 mm, down to 14 mm. After 90 s with no lick it moves one step closer.
At 14 mm, with > 30 switch presses in the session -> HeadFixationTeaching.

Softcodes (direct_functions):
5 = play loaded stimulus (loaded in create_trial, depending on the side)
9 = port IN (settings.lickport_distance, updated in after_trial)
13 = port OUT (lickport_distance - PORT_OUT_OFFSET)
"""

    def start(self):
        """Check the port BLANKs, park the port, look up valve times, build the
        stimuli and reset the session variables.

        Required settings (defined in training_protocol.py):
        - self.settings.water_volume: reward volume per rewarded trial
        - self.settings.lickport_distance: port IN angle (lure position);
          stepped in after_trial, read by direct_functions.function9 and 13
        - self.settings.auto_water_trials: first trials of the session with
          automatic water (stepped by training_protocol.py)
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
                STIMULUS_DURATION,
                cal.get_sound_gain(speaker=0, dB=STIMULUS_DB, sound_name="whitenoise"),
            ),
            "right": whitenoise_generator(
                STIMULUS_DURATION,
                cal.get_sound_gain(speaker=1, dB=STIMULUS_DB, sound_name="whitenoise"),
            ),
        }

        self.correct_count = 0  # rewarded licks at the current lickport distance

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
        wrong_port = BpodEvent.Port2In if self.side == "left" else BpodEvent.Port1In
        valve = BpodOutput.Valve1 if self.side == "left" else BpodOutput.Valve2

        # Automatic water: the first auto_water_trials trials of the session
        self.auto_water = self.current_trial <= int(self.settings.auto_water_trials)

        # Load this trial's stimulus now; play_stim only sends the play softcode
        if self.side == "left":
            sound_device.load(left=self.stimulus["left"], right=None)
        else:
            sound_device.load(left=None, right=self.stimulus["right"])

        # The motor calls do not block: the port_* states last the travel time.
        # port_in goes to the current lickport_distance, so a lure step only
        # needs after_trial to change the setting.
        self.bpod.add_state(
            state_name="port_out",
            state_timer=PORT_TRAVEL_TIME,
            state_change_conditions={BpodEvent.Tup: "pre_stim"},
            output_actions=[PORT_OUT_SOFTCODE],
        )

        self.bpod.add_state(
            state_name="pre_stim",
            state_timer=PRE_STIM_DURATION,
            state_change_conditions={BpodEvent.Tup: "play_stim"},
            output_actions=[],
        )

        self.bpod.add_state(
            state_name="play_stim",
            state_timer=STIMULUS_DURATION,
            state_change_conditions={BpodEvent.Tup: "pre_go"},
            output_actions=[PLAY_SOFTCODE],
        )

        # The motor never moves during the sound: port IN at least MIN_DELAY
        # after sound offset
        self.bpod.add_state(
            state_name="pre_go",
            state_timer=MIN_DELAY,
            state_change_conditions={BpodEvent.Tup: "port_in"},
            output_actions=[],
        )

        # GO cue = the port arriving
        self.bpod.add_state(
            state_name="port_in",
            state_timer=PORT_TRAVEL_TIME,
            state_change_conditions={
                BpodEvent.Tup: "auto_water" if self.auto_water else "choice"
            },
            output_actions=[PORT_IN_SOFTCODE],
        )

        self.bpod.add_state(
            state_name="choice",
            state_timer=NO_LICK_TIMEOUT,
            state_change_conditions={
                correct_port: "deliver_water",
                wrong_port: "wrong_lick",
                BpodEvent.Tup: "no_lick_timeout",
            },
            output_actions=[],
        )

        # A state pointing to itself does not restart its timer in Bpod (it is
        # not a transition), so the wrong lick goes through this 0 s state and
        # back to "choice", which is entered again with a new timer.
        self.bpod.add_state(
            state_name="wrong_lick",
            state_timer=0,
            state_change_conditions={BpodEvent.Tup: "choice"},
            output_actions=[],
        )

        self.bpod.add_state(
            state_name="deliver_water",
            state_timer=self.valve_time[self.side],
            state_change_conditions={BpodEvent.Tup: "reward_hold"},
            output_actions=[valve],
        )

        # Water on the rewarded side with no lick needed
        self.bpod.add_state(
            state_name="auto_water",
            state_timer=self.valve_time[self.side],
            state_change_conditions={BpodEvent.Tup: "reward_hold"},
            output_actions=[valve],
        )

        # The port stays reachable to drink. Then, by default (Tiffany), it
        # stays IN through the ITI and goes OUT at the next trial's port_out.
        after_hold = "port_out_end" if PORT_OUT_AFTER_REWARD else "iti"
        self.bpod.add_state(
            state_name="reward_hold",
            state_timer=REWARD_HOLD,
            state_change_conditions={BpodEvent.Tup: after_hold},
            output_actions=[],
        )

        if PORT_OUT_AFTER_REWARD:
            self.bpod.add_state(
                state_name="port_out_end",
                state_timer=PORT_TRAVEL_TIME,
                state_change_conditions={BpodEvent.Tup: "iti"},
                output_actions=[PORT_OUT_SOFTCODE],
            )

        self.bpod.add_state(
            state_name="iti",
            state_timer=ITI_DURATION,
            state_change_conditions={BpodEvent.Tup: "exit"},
            output_actions=[],
        )

        self.bpod.add_state(
            state_name="no_lick_timeout",
            state_timer=0,
            state_change_conditions={BpodEvent.Tup: "exit"},
            output_actions=[],
        )

    def after_trial(self):
        """Register the outcome, licks and response latency, and step the
        lickport (lure) position."""

        def visited(state):
            # With Bpod, a state not visited in this trial is still in
            # trial_data, as [nan]: check the time, not just the key.
            return not math.isnan(
                self.trial_data.get(f"STATE_{state}_START", [math.nan])[0]
            )

        def times(key):
            # Valid timestamps of a trial_data field (no licks = no times)
            values = self.trial_data.get(key, [])
            if not isinstance(values, (list, tuple)):
                values = [values]
            return [float(t) for t in values if not math.isnan(float(t))]

        # GO = the port arriving (end of port_in). Licks before it give no
        # water and do not count for the outcome.
        t_go = times("STATE_port_in_END")[0] if visited("port_in") else math.nan
        left_licks = times("Port1In")
        right_licks = times("Port2In")
        licks_after_go = sorted(
            [(t, "left") for t in left_licks if t >= t_go]
            + [(t, "right") for t in right_licks if t >= t_go]
        )

        # Outcome from the first lick after GO
        if licks_after_go:
            response_side = licks_after_go[0][1]
            response_latency = licks_after_go[0][0] - t_go
        else:
            response_side = "none"
            response_latency = math.nan

        if self.auto_water:
            outcome = "auto_water"  # left out of accuracy
        elif response_side == "none":
            outcome = "miss"
        elif response_side == self.side:
            outcome = "correct"
        else:
            outcome = "incorrect"

        # Licks while in "choice" (each entry has its own start and end)
        choice_intervals = list(
            zip(times("STATE_choice_START"), times("STATE_choice_END"), strict=False)
        )

        def count_choice_licks(licks):
            return sum(
                1 for t in licks if any(s <= t <= e for s, e in choice_intervals)
            )

        rewarded = visited("deliver_water")  # a lick on the rewarded port
        water_given = rewarded or visited("auto_water")

        self.register_value("rewarded_side", self.side)
        self.register_value("water", self.settings.water_volume if water_given else 0)
        self.register_value("auto_water", self.auto_water)
        self.register_value("outcome", outcome)
        self.register_value("response_side", response_side)
        self.register_value("response_latency", response_latency)
        self.register_value("choice_left_licks", count_choice_licks(left_licks))
        self.register_value("choice_right_licks", count_choice_licks(right_licks))
        self.register_value("pre_stim_duration", PRE_STIM_DURATION)

        # Lure progression. The next trial's port_in (and port_out) use the new
        # lickport_distance.
        distance_during_trial = float(self.settings.lickport_distance)

        if visited("no_lick_timeout"):
            # No lick for NO_LICK_TIMEOUT: one step closer to the headport
            self.settings.lickport_distance = min(
                distance_during_trial + STEP_ANGLE, START_ANGLE
            )
            # Option (off): reset correct_count after a timeout, so the animal
            # needs 20 rewarded licks again to retract the lickport
            # self.correct_count = 0
        elif rewarded:
            # Auto water does not count: only rewarded licks (as in Hao)
            self.correct_count += 1
            if (
                self.correct_count >= CORRECT_TO_STEP
                and distance_during_trial > FINAL_ANGLE
            ):
                self.settings.lickport_distance = max(
                    distance_during_trial - STEP_ANGLE, FINAL_ANGLE
                )
                self.correct_count = 0

        self.register_value("lickport_distance", distance_during_trial)
        self.register_value(
            "lickport_distance_next", float(self.settings.lickport_distance)
        )
        self.register_value("number_of_switches", self.number_of_switches)
        self.register_value("switch_on", bool(self.switch_on))

        # Switch changes since the previous trial, for the session plot
        new_changes = self.switch_log[self.switch_log_saved :]
        self.switch_log_saved += len(new_changes)
        self.register_value("switch_changes", new_changes)

    def close(self):
        park_port(self.subject)
