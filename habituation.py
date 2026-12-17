from lick_headport_teaching import PORT_OUT_OFFSET, park_port

from village.custom_classes.task_base import BpodEvent, TaskBase, TaskError
from village.scripts.time_utils import time_utils

HABITUATION_TRIAL = 10  # s: each trial just waits, nothing happens


class Habituation(TaskBase):

    def __init__(self):
        super().__init__()

        self.info = """
Habituation Task
----------------------------------------------------------------
Habituation to the box: no head fixation, no water, no sound, no LED, and
nothing moves: every trial just waits 10 s. The lickport stays where the last
session's close() parked it (PARK_ANGLE, out of reach for every mouse). No port
moves or sounds without water before lick teaching (latent inhibition).
After one session -> LickHeadportTeaching (see training_protocol.py).
"""

    def start(self):
        """Check the port BLANK, park the port and reset the session
        variables. No required settings."""
        if PORT_OUT_OFFSET is None:
            raise TaskError(
                "PORT_OUT_OFFSET is a BLANK (Q10): set it in lick_headport_teaching.py"
            )
        # A no-op when the last session's close() already parked it; moves
        # the port only after a new setup, a power cut or a manual move.
        park_port(self.subject)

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
        self.bpod.add_state(
            state_name="stay",
            state_timer=HABITUATION_TRIAL,
            state_change_conditions={BpodEvent.Tup: "exit"},
            output_actions=[],
        )

    def after_trial(self):
        self.register_value("water", 0)

        # Switch changes since the previous trial, for the session plot
        new_changes = self.switch_log[self.switch_log_saved :]
        self.switch_log_saved += len(new_changes)
        self.register_value("switch_changes", new_changes)

    def close(self):
        park_port(self.subject)
