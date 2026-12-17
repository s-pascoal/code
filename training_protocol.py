import numpy as np
import pandas as pd
from headfixation_teaching import FINAL_FIXATION
from lick_headport_teaching import FINAL_ANGLE

from village.custom_classes.training_protocol_base import TrainingProtocolBase
from village.scripts.log import log

SWITCHES_TO_HEAD_FIXATION = 30  # head entries in one session needed for stage 3
TASK_TRAINING = "TwoADC"  # task after pre-training (two_adc.py)
# TENTATIVE (Q13, Q12): AW off until discussed with Sofia. Options: 20 trials in
# the first lick-teaching session(s) (Tiffany's and Alexis's theses), or
# [40, 20, 10, 4, 0] across sessions (Alexis, personal communication).
# Entry n = auto_water_trials in the (n+1)th LickHeadportTeaching session; the
# last entry is kept after that.
AUTO_WATER_SCHEDULE = [0]

# TwoADC stages (task_stage): T1 -> T2 -> T3 -> T4 -> final. Criteria use the
# last CRITERION_WINDOW trials across sessions at the current stage and step,
# counting only correct / incorrect trials (no auto water, aborted, no_trial,
# miss; T24: a miss is an invalid trial). Accuracy is per rewarded side. No
# miss criterion (Q22) and no moving back a stage (Q26) yet.
CRITERION_WINDOW = 100  # TENTATIVE
BLOCK_STEPS = [3, 2, 0]  # T1 block_length; 0 = random order (A)
TIMEOUT_STEPS = [0.0, 0.5, 1.0, 2.0]  # T2 timeout_duration, s (Q23)
WINDOW_STEPS = [10.0, 5.0, 2.0]  # T3 response_window, s; final 2 (T) or 1 (A)? (Q24)
T1_ACCURACY = 0.75  # A: both sides, and on the first trial of each block
# BLANK (Q22, Q23): T2 accuracy on both sides for each timeout step.
# Sources: T24 > 90% for 2 days; A >= 75% on both sides.
T2_ACCURACY = None
T3_ACCURACY = None  # BLANK (Q9): T3 accuracy on both sides for each window step
# T2 -> T3 (at timeout 2 s) and T3 -> T4 (at window 2 s): each of the last
# GOOD_DAYS days with trials at that step has accuracy > GOOD_DAY_ACCURACY on
# both sides and fewer than GOOD_DAY_MISSES misses (of correct + incorrect +
# miss trials).
GOOD_DAYS = 2  # TENTATIVE (Q22): T24 "2 days in a row"; A-pc 2 days at T3's end
GOOD_DAY_ACCURACY = 0.8  # TENTATIVE (Q22): Tiffany's notes, > 80% on both sides
GOOD_DAY_MISSES = 0.2  # TENTATIVE (Q22): Tiffany's notes, misses < 20%
# BLANK: calendar days at delay_scale 1 (stable 0/1/3 s) before the 10 s delay
# (T24: > 2 weeks of robust performance)
T4_STABLE_DAYS = None


class TrainingProtocol(TrainingProtocolBase):
    """
    This class defines how the training protocol is going to be.
    This is, how variables change depending on different conditions (e.g. performance),
    and/or which tasks are going to be run.

    In this class 3 methods need to be implemented:
    - __init__
    - default_training_settings
    - update_training_settings

    In default_training_settings all the variables that can modify the state of
    the training protocol must be defined.
    In update_training_settings the variables are updated depeding on the
    performance of the animal.
    When a new subject is created, a new row is added to the data/subjects.csv file,
    with these variables and its values.

    The following variables are needed:
        - next_task (str): Name of the first task the subject will run.
        - refractory_period (int): Seconds the subject must wait between sessions.
        - minimum_duration (int): Seconds before door 2 opens (subject may leave).
        - maximum_duration (int): Seconds before the task stops automatically.

    In addition to these variables, all the necessary variables to modify the state
    of the tasks can be included.

    When a task is run the values of the variables are read from the json file.
    When the task ends, the values of the variables are updated in the json file,
    following the logic in the update method."""

    def __init__(self) -> None:
        super().__init__()

    def default_training_settings(self) -> None:
        # Mandatory settings
        self.settings.next_task = "Habituation"
        self.settings.refractory_period = 240 * 60  # 4 hours between sessions
        self.settings.minimum_duration = 10 * 60  # 10 min minimum session length
        self.settings.maximum_duration = 15 * 60  # 15 min max session length

        # Task-dependent settings (persist across sessions)
        self.settings.water_volume = 5  # µl; Q14: 5 or 2.5 (T, A)? With Sofia
        # Initial lickport distance from headport for the first session
        self.settings.lickport_start_distance = 100.0  # BLANK: confirm
        self.settings.lickport_distance = 100.0  # BLANK: confirm (= start)
        # TENTATIVE (Q13, Q12): automatic-water trials at the start of each
        # LickHeadportTeaching session; stepped through AUTO_WATER_SCHEDULE
        # after each session
        self.settings.auto_water_trials = AUTO_WATER_SCHEDULE[0]

        # HeadFixationTeaching (persist across sessions)
        self.settings.fixation_duration = 1  # s; +2 per 20 time-ups, -2 per session
        self.settings.magnet_power = 40  # % electromagnet holding power (max 40)

        # TwoADC, task training (persist across sessions). Defaults = stage T1;
        # update_training_settings steps them (T1 -> T2 -> T3 -> T4 -> final).
        self.settings.block_length = 3  # trials per side block: 3 -> 2 -> 0 (random)
        self.settings.corrections_allowed = True  # T1 only
        self.settings.timeout_duration = 0.0  # s; T2: 0 -> 0.5 -> 1 -> 2 (Q23)
        self.settings.error_led = False  # True from T2 (ERROR_LED in two_adc.py)
        self.settings.response_window = 10.0  # s; T3: 10 -> 5 -> 2 (Q24)
        self.settings.iti_duration = 3.0  # s; 4 from T3 (Tiffany)
        self.settings.pre_stim_duration = 0.5  # s; -> 2.5 in T3 (Q19)
        # delays = delay_scale x (0, 1, 3) s; T4: 0 -> 1 (Q5, Q6)
        self.settings.delay_scale = 0.0
        self.settings.delay_growth = False  # T4: delay_scale steps within sessions
        self.settings.long_delay = False  # T4: add the 10 s delay class
        self.settings.task_stage = "T1"  # "T1" .. "T4", "final"

    def update_training_settings(self) -> None:
        if self.last_task == "Habituation":
            df_habituation = self.df[self.df["task"] == "Habituation"]

            if len(df_habituation) >= 1:
                self.settings.next_task = "LickHeadportTeaching"
                self.settings.minimum_duration = 25 * 60  # 25 min for lick teaching
                self.settings.maximum_duration = 45 * 60  # 45 min for lick teaching

        elif self.last_task == "LickHeadportTeaching":
            df_lht = self.df[self.df["task"] == "LickHeadportTeaching"]
            if "lickport_distance_next" in df_lht.columns:
                last = df_lht["lickport_distance_next"].dropna()
                if len(last) > 0:
                    self.settings.lickport_distance = float(last.iloc[-1])

            # Automatic water for the next session: one schedule entry per
            # LickHeadportTeaching session done
            sessions_done = df_lht["session"].nunique()
            step = min(sessions_done, len(AUTO_WATER_SCHEDULE) - 1)
            self.settings.auto_water_trials = AUTO_WATER_SCHEDULE[step]

            self.settings.next_task = "LickHeadportTeaching"
            self.settings.minimum_duration = 25 * 60
            self.settings.maximum_duration = 45 * 60

            # Stage 3 once the lickport reached 14 mm (FINAL_ANGLE) and the
            # mouse pressed the headbar switches > 30 times in the last session
            last_session = df_lht[df_lht["session"] == df_lht["session"].max()]
            switches = last_session["number_of_switches"].max()
            if (
                self.settings.lickport_distance <= FINAL_ANGLE
                and switches > SWITCHES_TO_HEAD_FIXATION
            ):
                self.settings.next_task = "HeadFixationTeaching"

        elif self.last_task == "HeadFixationTeaching":
            # fixation_duration was already updated by the task (it persists)
            self.settings.next_task = "HeadFixationTeaching"
            if (
                self.settings.fixation_duration > FINAL_FIXATION
                and TASK_TRAINING is not None
            ):
                self.settings.next_task = TASK_TRAINING

        elif self.last_task == TASK_TRAINING:
            # fixation_duration and delay_scale were updated by the task
            self.settings.next_task = TASK_TRAINING
            self.update_task_stage()

    # ------------------------------------------------------------------
    # TwoADC stages
    # ------------------------------------------------------------------

    def update_task_stage(self) -> None:
        """Step the TwoADC settings through T1 -> T2 -> T3 -> T4 -> final."""
        s = self.settings
        if s.task_stage == "T1":
            self.update_t1()
        elif s.task_stage == "T2":
            self.update_t2()
        elif s.task_stage == "T3":
            self.update_t3()
        elif s.task_stage == "T4":
            self.update_t4()

    def update_t1(self) -> None:
        # Blocks 3 -> 2 -> 0 (random): >= 75% on both sides and on the first
        # trial of each block. At 0: >= 75% on both sides -> T2.
        s = self.settings
        window = self.stage_window("block_length", s.block_length)
        accuracy = self.side_accuracy(window)
        if accuracy is None:
            return
        if s.block_length > 0:
            first = window[pd.to_numeric(window["block_position"]) == 1]
            first_accuracy = (first["outcome"] == "correct").mean()
            if min(accuracy) >= T1_ACCURACY and first_accuracy >= T1_ACCURACY:
                s.block_length = self.next_step(BLOCK_STEPS, s.block_length)
        elif min(accuracy) >= T1_ACCURACY:  # TENTATIVE (A)
            self.enter_stage("T2")

    def update_t2(self) -> None:
        # Timeout 0 -> 0.5 -> 1 -> 2 s (step criterion BLANK, Q22, Q23). At 2 s:
        # GOOD_DAYS good days in a row -> T3 (TENTATIVE, Q22).
        s = self.settings
        if s.timeout_duration >= TIMEOUT_STEPS[-1]:
            if self.good_days(self.stage_rows("timeout_duration", s.timeout_duration)):
                self.enter_stage("T3")
            return
        window = self.stage_window("timeout_duration", s.timeout_duration)
        accuracy = self.side_accuracy(window)
        if accuracy is None:
            return
        if T2_ACCURACY is None:
            self.alarm_blank(
                "T2_ACCURACY (Q22, Q23)", f"timeout {s.timeout_duration} s"
            )
            return
        if min(accuracy) >= T2_ACCURACY:
            s.timeout_duration = self.next_step(TIMEOUT_STEPS, s.timeout_duration)

    def update_t3(self) -> None:
        # Response window 10 -> 5 -> 2 s (criterion BLANK, Q9), then
        # GOOD_DAYS good days in a row at 2 s -> T4 (TENTATIVE, Q22).
        s = self.settings
        if s.response_window > WINDOW_STEPS[-1]:
            window = self.stage_window("response_window", s.response_window)
            accuracy = self.side_accuracy(window)
            if accuracy is None:
                return
            if T3_ACCURACY is None:
                self.alarm_blank("T3_ACCURACY (Q9)", f"window {s.response_window} s")
                return
            if min(accuracy) >= T3_ACCURACY:
                s.response_window = self.next_step(WINDOW_STEPS, s.response_window)
        else:
            final = self.stage_rows("response_window", s.response_window)
            if self.good_days(final):
                self.enter_stage("T4")

    def update_t4(self) -> None:
        # delay_scale grows within sessions (TwoADC.step_delay_scale). Once
        # stable at 1 (0/1/3 s) for T4_STABLE_DAYS days (BLANK) -> final (10 s).
        s = self.settings
        if s.delay_scale < 1:
            return
        if T4_STABLE_DAYS is None:
            self.alarm_blank("T4_STABLE_DAYS", "delay_scale 1")
            return
        stable = self.stage_rows("delay_scale", 1.0)
        if self.calendar_days(stable) >= T4_STABLE_DAYS:
            self.enter_stage("final")

    def enter_stage(self, stage: str) -> None:
        """Set the settings that change when a stage starts."""
        s = self.settings
        s.task_stage = stage
        if stage == "T2":
            s.block_length = 0
            s.corrections_allowed = False
            s.error_led = True
            s.timeout_duration = TIMEOUT_STEPS[0]
        elif stage == "T3":
            s.response_window = WINDOW_STEPS[0]
            s.iti_duration = 4.0  # Tiffany
            s.pre_stim_duration = 2.5  # TENTATIVE (Q19): in one step
        elif stage == "T4":
            s.delay_scale = 0.0
            s.delay_growth = True
        elif stage == "final":
            s.long_delay = True

    def stage_rows(self, column: str, value: float) -> pd.DataFrame:
        """TwoADC trials at the current stage with `column` == value."""
        df = self.df[self.df["task"] == TASK_TRAINING]
        if df.empty or "task_stage" not in df.columns or column not in df.columns:
            return df.iloc[0:0]
        df = df[df["task_stage"].astype(str) == str(self.settings.task_stage)]
        return df[np.isclose(pd.to_numeric(df[column], errors="coerce"), value)]

    def stage_window(self, column: str, value: float) -> pd.DataFrame:
        """The last CRITERION_WINDOW correct / incorrect trials of stage_rows,
        or an empty frame if there are fewer."""
        df = self.stage_rows(column, value)
        df = df[df["outcome"].isin(["correct", "incorrect"])].tail(CRITERION_WINDOW)
        return df if len(df) == CRITERION_WINDOW else df.iloc[0:0]

    @staticmethod
    def side_accuracy(window: pd.DataFrame) -> tuple[float, float] | None:
        """(left, right) fraction correct, or None if the window is empty or
        one side has no trials."""
        result = []
        for side in ("left", "right"):
            trials = window[window["rewarded_side"] == side]
            if trials.empty:
                return None
            result.append((trials["outcome"] == "correct").mean())
        return result[0], result[1]

    def good_days(self, df: pd.DataFrame) -> bool:
        """Whether each of the last GOOD_DAYS calendar days of these trials
        has accuracy > GOOD_DAY_ACCURACY on both sides and a miss fraction below
        GOOD_DAY_MISSES. Days without trials don't break the run."""
        df = df[df["outcome"].isin(["correct", "incorrect", "miss"])]
        if df.empty:
            return False
        days = pd.to_datetime(df["date"]).dt.date
        last_days = sorted(days.unique())[-GOOD_DAYS:]
        if len(last_days) < GOOD_DAYS:
            return False
        for day in last_days:
            trials = df[days == day]
            accuracy = self.side_accuracy(trials[trials["outcome"] != "miss"])
            if accuracy is None or min(accuracy) <= GOOD_DAY_ACCURACY:
                return False
            if (trials["outcome"] == "miss").mean() >= GOOD_DAY_MISSES:
                return False
        return True

    @staticmethod
    def calendar_days(df: pd.DataFrame) -> int:
        """Number of different dates in these trials."""
        if df.empty:
            return 0
        return pd.to_datetime(df["date"]).dt.date.nunique()

    @staticmethod
    def next_step(steps: list, value: float):
        """The step after `value` in `steps` (the last one stays)."""
        index = int(np.argmin([abs(step - value) for step in steps]))
        return steps[min(index + 1, len(steps) - 1)]

    def alarm_blank(self, name: str, where: str) -> None:
        # A BLANK criterion is reached. Not raised: an error here would make
        # village drop this session's next_settings (fixation_duration,
        # delay_scale). The mouse stays at its current step.
        log.alarm(
            f"{TASK_TRAINING} criterion {name} is a BLANK: the mouse stays at "
            f"stage {self.settings.task_stage}, {where}",
            subject=str(getattr(self, "subject", "system")),
        )

    def define_gui_tabs(self) -> None:
        pass
