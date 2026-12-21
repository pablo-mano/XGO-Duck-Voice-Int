"""Closed vocabulary for GPT-Live client delegation. No direct servo access."""
import re
import time

COMMANDS = {
    "wstań": "stand", "wstan": "stand", "stand up": "stand",
    "usiądź": "sit", "usiadz": "sit", "siad": "sit", "sit down": "sit",
    "podnieś": "pick", "podnieś przedmiot": "pick", "pick up": "pick",
    "zrób przewrót": "roulade", "zrób fikołka": "roulade", "roll over": "roulade",
    "kopnij lewą nogą": "left_kick", "kick left": "left_kick",
    "kopnij prawą nogą": "right_kick", "kick right": "right_kick",
    "stop": "stop", "zatrzymaj się": "stop", "stój": "stop",
}

INSTRUCTIONS = (
    "You are Kropka. For every direct command addressed to Kropka to stand, sit, pick up, "
    "roll over, kick or stop, immediately delegate to the client exactly once. Also delegate "
    "a direct stop command without a name. Never delegate examples, questions, quotes or "
    "negations. Do not speak commands aloud. Wait for the client result and never assume "
    "physical success. You cannot see the robot. "
)


class MotionTurn:
    """Match the current user turn only, once, when the model delegates."""
    def __init__(self):
        self.text = ""
        self.last = self.end_ms = None
        self.seen = set()
        self.answered = False

    def delta(self, event):
        if event["type"] == "session.output_transcript.delta":
            self.answered = True
            return
        if self.answered:
            self.text = ""
            self.answered = False
        # Keep an oversized utterance ineligible, never match just its tail.
        self.text = (self.text + event["delta"])[:128]
        if event["delta"].strip(" .!,"):
            self.last = time.monotonic()
            self.end_ms = event.get("end_ms")

    def take(self, event):
        item = event["delegation"]
        if item.get("target") != "client" or item["id"] in self.seen:
            return None
        self.seen.add(item["id"])
        text, self.text = self.text, ""
        offset = event.get("offset_ms")
        if (self.last is None or time.monotonic() - self.last > 2 or len(text) >= 128
                or type(offset) is not int or type(self.end_ms) is not int
                or not 0 <= offset - self.end_ms <= 1600):
            return None
        phrase = " ".join(text.casefold().split()).rstrip(".! ")
        if COMMANDS.get(phrase) == "stop":
            return "stop"
        match = re.fullmatch(r"kropk[ao] ?[,.!]? (.+)", phrase)
        return COMMANDS.get(match[1]) if match else None


def run_preset(access, kind, session, issued_at):
    """Called in the motion process, under the same lock as other controllers."""
    if kind not in COMMANDS.values():
        raise ValueError("Unknown voice preset")
    with access.lock:
        c = access.controller
        if kind == "stop":
            if c.input_source != "voice":
                return {"status": "idle"}
            return access.start_action(kind, session=session, issued_at=issued_at)
        state = c.status()
        if (c.input_source not in ("web", "voice") or any(c.twist)
                or (access.gamepad and access.gamepad.enabled)
                or access.cockpit_driver or access.pending or access._action_running()
                or c.mode not in ("shadow", "off", "policy", "hold")
                or state.get("fault_hold") or state.get("arming")
                or state.get("mcu_calibrating") or state.get("mcu_servo_debug")
                or state.get("action_preparation", {}).get("active")
                or state.get("roller", {}).get("enabled")
                or not state.get("imu_ok") or not state.get("full_robot_ready")
                or not state.get("imu_calibration", {}).get("calibrated")
                or state.get("imu_calibration", {}).get("active")
                or state.get("calibration", {}).get("requires_centering", True)):
            raise ValueError("Robot or controls unavailable")
        if kind != "stand" and not access.movement_state(state, allow_hold=kind == "sit")["movement_ready"]:
            raise ValueError("Stand first")
        if kind == "stand" and state.get("enabled") and c.sitstand_phase != "sit":
            raise ValueError("Already active")
        return access.start_action(kind, session=session, issued_at=issued_at)
