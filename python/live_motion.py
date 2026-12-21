"""GPT-Live function schema and the controller's independent safety checks."""
import json
import re
import time

PRESETS = ("stand", "sit", "pick", "roulade", "left_kick", "right_kick", "stop")
# Only the controller constructs motor commands. No model-supplied speeds or durations.
TRAVEL = {
    "walk_forward": ("move", (.08, 0., 0.)),
    "walk_backward": ("move", (-.08, 0., 0.)),
    "turn_left": ("turn", (0., 0., .5)),
    "turn_right": ("turn", (0., 0., -.5)),
}
TRAVEL_SECONDS = .8
# Use one bounded controller job, never a loop of renewed movement requests.
CONTINUOUS_SECONDS = 10.
CONTINUOUS = {name + "_until_stop": name for name in TRAVEL}
UNTIL_STOP = re.compile(
    r"\b(?:(?:aż|dopóki(?:\s+nie)?)\s+(?:powiem|usłyszysz|każę)[,:]?\s+(?:stop|stój|zatrzymać się)"
    r"|(?:until|till)\s+(?:i\s+say|you\s+hear)\s+stop)\b", re.I)
CONTINUOUS_WORDS = re.compile(
    r"\b(?:ciągle|bez przerwy|bez zatrzymywania|w sposób ciągły|w trybie ciągłym|"
    r"continuously|keep (?:walking|turning|going|moving)|nonstop|non-stop)\b", re.I)
STOP_WORDS = re.compile(r"(?<!non-)\b(?:stop|stój|stoj|zatrzymaj|stań w miejscu|halt)\b", re.I)
TOOL = "duck_motion"


def actions(motion, travel):
    allowed = list(PRESETS[:-1]) if motion else []
    if travel:
        allowed.extend(TRAVEL)
        allowed.extend(CONTINUOUS)
    if allowed:
        allowed.append("stop")
    return allowed


def permitted(audio, action):
    return action in actions(audio.motion_enabled is True, getattr(audio, "travel_enabled", False) is True)


def controller_kind(action):
    action = CONTINUOUS.get(action, action)
    return TRAVEL[action][0] if action in TRAVEL else action


def physical_instructions(motion, travel):
    enabled = ", ".join(actions(motion, travel)) or "none"
    return (
        "You are Kropka, a physical robot duck. You can stand up, sit down, pick up an object, "
        "roll over, kick with either leg, walk forward or backward, turn in place left or right "
        "and stop voice motion. You have no camera access. Distinguish physical abilities from "
        f"voice controls enabled for this conversation: {enabled}. "
        "Only use enabled actions. For a disabled action explain the corresponding setting in "
        "Link AI > GPT-Live. Classic actions covers standing, sitting, picking, rolling and kicking. "
        "Walking and turning (Chodzenie i obracanie) covers walking and turns. Never substitute an action. "
        "Answer questions about your abilities without moving. "
        + (TRAVEL_RULES if travel else "")
        + (INSTRUCTIONS if motion or travel else "No tools available. Never claim to have moved. ")
    )


TRAVEL_RULES = (
    "Idź do przodu means walk_forward, cofnij się means walk_backward, "
    "obróć się w lewo means turn_left, skręć w prawo means turn_right. "
    f"Require stable standing. Default to a {TRAVEL_SECONDS:g} second movement. There is no per-conversation quota. "
    "Only for explicit continuous requests use the matching _until_stop action. "
    "‘Idź do przodu aż powiem stop’ means walk_forward_until_stop. "
    "‘Obracaj się w prawo bez przerwy’ means turn_right_until_stop. "
    "‘Dopóki nie powiem stop’ means until I say stop, not an immediate stop. "
    f"Continuous movement stops on stop, session loss or after {CONTINUOUS_SECONDS:g} seconds, whichever comes first. "
    "Acknowledge starting briefly, listen for stop, never restart automatically. "
    "If stop reports idle, motion is already stopped. Never stand automatically, chain actions, "
    "or promise exact distances, angles or step counts. "
)

INSTRUCTIONS = (
    "Immediately delegate each direct request for a single enabled action to the Responses backend, "
    "including short or polite Polish commands. Stop, stój and zatrzymaj się mean stop. No name or wake phrase "
    "is required, even for follow-up commands. Never repeat a command out loud. "
    "Wait for the tool result. A timed movement ending does not verify physical success. "
    "Report any block or limit accurately. Do not infer missing permissions or retry. "
    "For ambiguous requests ask what to do. Do not execute examples, quotes or negations. "
)

BACKEND = (
    "You interpret the latest spoken request to a physical robot duck. Use duck_motion "
    "exactly once for one clear immediate command directed at the duck. Kropka is optional. "
    "Understand natural Polish forms, inflections, polite requests and synonyms. "
    "Wstań, wstawaj or podnieś się means stand. Siadaj, usiądź, siądź or możesz usiąść? means sit. "
    "Podnieś przedmiot means pick. Fikołek or przewrót means roulade. Kick only if left or "
    "right leg is specified. Stop, stój or zatrzymaj się means stop. "
    "Never act on previous turns, the duck's own speech, negation, quotes, examples, "
    "hypotheticals, translations, explanations, unclear audio, requests for a sequence, "
    "or a question about capabilities. If the user changes their mind, do not move. "
    "Never substitute another action. For an unsupported or ambiguous request explain or "
    "ask briefly. Do not retry. After a tool result only report that result. Never "
    "describe an incomplete or rejected motion as a permissions issue unless explicitly disabled."
)


def delegation(motion=True, travel=False):
    return {"type": "responses", "responses": {
        "model": "gpt-6-luna", "reasoning": {"effort": "none"},
        "instructions": BACKEND + (" " + TRAVEL_RULES if travel else ""),
        "parallel_tool_calls": False, "tool_choice": "auto",
        "tools": [{"type": "function", "name": TOOL, "strict": True,
                   "description": "Execute one requested action on the robot. Stop cancels voice motion.",
                   "parameters": {"type": "object", "additionalProperties": False,
                                  "properties": {"action": {"type": "string", "enum": actions(motion, travel)}},
                                  "required": ["action"]}}],
    }}


class MotionTools:
    """Correlate one fresh user request with one completed Responses function call."""

    def __init__(self):
        self.turn = ""
        self.end_ms = None
        self.heard_at = 0.
        self.revision = 0
        self.continuous_revision = None
        self.stop_revision = None
        self.delegations = {}
        self.responses = {}
        self.sent = set()
        self.answered = False
        self.output_ms = None

    def observe(self, event):
        kind = event["type"]
        if kind == "session.output_transcript.delta":
            self.answered = True
            self.output_ms = event.get("end_ms")
        elif kind == "session.input_transcript.delta":
            if self.answered:
                end = event.get("end_ms")
                if type(end) is int and type(self.output_ms) is int and end - self.output_ms > 400:
                    self.turn = ""
                self.answered = False
            text = event["delta"]
            if (type(self.end_ms) is int and type(event.get("end_ms")) is int
                    and event["end_ms"] - self.end_ms > 2200):
                self.turn = ""
            self.turn = (self.turn + text)[:512]
            if any(c.isalnum() for c in text):
                self.heard_at = time.monotonic()
                self.end_ms = event.get("end_ms")
                self.revision += 1
                # Prioritize a spoken stop over a pending model call. A stop
                # quoted as the end condition of a move is not a stop command.
                spoken = UNTIL_STOP.sub("", self.turn)
                if STOP_WORDS.search(spoken):
                    first = self.stop_revision != self.revision - 1
                    self.stop_revision = self.revision
                    return first
        elif kind == "session.delegation.created":
            item = event["delegation"]
            if item.get("target") != "responses" or item["id"] in self.delegations:
                return
            offset = event.get("offset_ms")
            # The model determines intent. Locally veto stale, negated or quoted speech.
            # Delegation can precede the final syllable by one or two 200 ms frames.
            fresh = (type(offset) is int and type(self.end_ms) is int
                     and -400 <= offset - self.end_ms <= 2200
                     and time.monotonic() - self.heard_at <= 3)
            spoken = UNTIL_STOP.sub("", self.turn)
            if spoken != self.turn or CONTINUOUS_WORDS.search(spoken):
                self.continuous_revision = self.revision
            safe = (fresh and 0 < len(self.turn.strip(" .!?,…")) < 512
                    and not re.search(r"""\b(nie|nigdy|don't|don’t|never|not|przetłumacz|powtórz|zacytuj|translate|repeat)\b|["„”«»]""",
                                      spoken, re.I))
            self.delegations[item["id"]] = (item.get("response_id"), self.revision if safe else None)
            self.turn = ""
            self.end_ms = None

    def completed(self, envelope):
        """Return a batch only for output items from a successfully completed response."""
        parent = envelope.get("delegation_id")
        event = envelope["event"]
        kind = event["type"]
        if kind == "response.created":
            self.responses[parent] = (event["response"]["id"], [])
        if parent not in self.responses:
            return
        response_id, calls = self.responses[parent]
        if kind == "response.output_item.done":
            item = event["item"]
            if item.get("type") == "function_call" and item.get("call_id"):
                calls.append(item)
        if kind in ("response.failed", "response.cancelled", "response.incomplete"):
            self.responses.pop(parent)
        if kind != "response.completed" or event["response"]["id"] != response_id:
            return
        self.responses.pop(parent)
        if not calls:
            return
        expected, revision = self.delegations.get(parent, (None, None))
        if expected != response_id or len(calls) != 1:
            revision = None
        batch = []
        for item in calls:
            call_id = item["call_id"]
            if call_id in self.sent:
                continue
            self.sent.add(call_id)
            batch.append((call_id, item))
        if batch:
            self.delegations[parent] = (None, None)
            return revision, batch

    async def answer(self, revision, batch, audio, send):
        for call_id, item in batch:
            try:
                args = json.loads(item["arguments"])
            except (KeyError, ValueError, TypeError):
                args = None
            if (item.get("name") != TOOL or not isinstance(args, dict)
                    or set(args) != {"action"} or args["action"] not in actions(True, True)):
                result = {"status": "invalid_tool"}
            elif revision != self.revision or time.monotonic() - self.heard_at > 5:
                result = {"status": "unclear_or_superseded", "message": "No movement. Ask for one clear request."}
            elif self.stop_revision == revision and args["action"] != "stop":
                result = {"status": "stopped"}
            elif args["action"] in CONTINUOUS and self.continuous_revision != revision:
                result = {"status": "unclear_or_superseded", "message": "Ask for explicit continuous motion."}
            elif not permitted(audio, args["action"]):
                result = {"status": "disabled"}
            else:
                result = await audio.preset(args["action"])
            # Keep speech, identifiers and tool arguments out of the journal.
            print("[live-tool]", result.get("action", "-"), result["status"], flush=True)
            await send({"type": "response.item.create", "item": {
                "type": "function_call_output", "call_id": call_id,
                "output": json.dumps(result)}})
        await send({"type": "response.create"})


def run_preset(access, kind, session, issued_at, travel_only=False):
    """Called in the motion process, under the same lock as other controllers."""
    if kind not in actions(True, True):
        raise ValueError("Unknown voice preset")
    with access.lock:
        c = access.controller
        if kind == "stop":
            if c.input_source != "voice" or (travel_only and not access._locomotion_running()):
                return {"status": "idle"}
            return access.start_action(kind, session=session, issued_at=issued_at)
        state = c.status()
        if access.gamepad and access.gamepad.enabled:
            raise ValueError("Gamepad active")
        if (c.input_source not in ("web", "voice") or any(c.twist)
                or access.cockpit_driver or access.pending or access._action_running()):
            raise ValueError("Motion busy")
        if state.get("battery", {}).get("low"):
            raise ValueError("Low battery")
        if (c.mode not in ("shadow", "off", "policy", "hold")
                or state.get("fault_hold") or state.get("arming")
                or state.get("mcu_calibrating") or state.get("mcu_servo_debug")
                or state.get("action_preparation", {}).get("active")
                or state.get("roller", {}).get("enabled")
                or not state.get("imu_ok") or not state.get("full_robot_ready")
                or not state.get("imu_calibration", {}).get("calibrated")
                or state.get("imu_calibration", {}).get("active")
                or state.get("calibration", {}).get("requires_centering", True)):
            raise ValueError("Robot or controls unavailable")
        if kind == "sit" and c.sitstand_phase == "sit":
            raise ValueError("Already sitting")
        if kind != "stand" and not access.movement_state(state, allow_hold=kind == "sit")["movement_ready"]:
            raise ValueError("Stand first")
        if kind == "stand" and state.get("enabled") and c.sitstand_phase != "sit":
            raise ValueError("Already active")
        direction = CONTINUOUS.get(kind, kind)
        if direction in TRAVEL:
            command, twist = TRAVEL[direction]
            duration = CONTINUOUS_SECONDS if kind in CONTINUOUS else TRAVEL_SECONDS
            return access.start_action(command, twist=twist, duration=duration,
                                       session=session, issued_at=issued_at)
        return access.start_action(kind, session=session, issued_at=issued_at)
