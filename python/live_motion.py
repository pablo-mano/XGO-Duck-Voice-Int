"""GPT-Live function schema and the controller's independent safety checks."""
import json
import re
import time

PRESETS = ("stand", "sit", "pick", "roulade", "left_kick", "right_kick", "stop")
TOOL = "duck_motion"
INSTRUCTIONS = (
    "You are a real robot with a movement tool. Immediately delegate every direct request "
    "to move to the Responses backend, including short or polite Polish commands such as "
    "‘usiądź proszę’, ‘wstań’, ‘możesz już wstać?’ and ‘stop’. No name or special phrase "
    "is required, even for follow-up commands. Never repeat a command out loud. "
    "Wait for the tool result before reporting success. Only say motion is disabled if "
    "the tool explicitly reports that. Do not infer missing permissions. "
    "For ambiguous requests ask what to do. Do not execute examples, quotes or negations. "
)

BACKEND = (
    "You interpret the latest spoken request to a physical robot duck. Use duck_motion "
    "exactly once for one clear immediate command directed at the duck. Kropka is optional. "
    "Understand natural Polish forms, inflections, polite requests and synonyms. "
    "Wstawaj or podnieś się means stand. Siadaj, usiądź, siądź or możesz usiąść? means sit. "
    "Podnieś przedmiot means pick. Fikołek or przewrót means roulade. Kick only if left or "
    "right leg is specified. Stop, stój or zatrzymaj się means stop. "
    "Never act on previous turns, the duck's own speech, negation, quotes, examples, "
    "hypotheticals, translations, explanations, unclear audio, requests for a sequence, "
    "or a question about capabilities. If the user changes their mind, do not move. "
    "Never substitute another action. For an unsupported or ambiguous request explain or "
    "ask briefly. Do not retry. After a tool result only report that result. Never "
    "describe an incomplete or rejected motion as a permissions issue unless explicitly disabled."
)


def delegation():
    return {"type": "responses", "responses": {
        "model": "gpt-6-luna", "reasoning": {"effort": "none"}, "instructions": BACKEND,
        "parallel_tool_calls": False, "tool_choice": "auto",
        "tools": [{"type": "function", "name": TOOL, "strict": True,
                   "description": "Execute one requested preset on the robot. Stop cancels voice motion.",
                   "parameters": {"type": "object", "additionalProperties": False,
                                  "properties": {"action": {"type": "string", "enum": list(PRESETS)}},
                                  "required": ["action"]}}],
    }}


class MotionTools:
    """Correlate one fresh user request with one completed Responses function call."""

    def __init__(self):
        self.turn = ""
        self.end_ms = None
        self.heard_at = 0.
        self.revision = 0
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
            self.turn = (self.turn + text)[:512]
            if any(c.isalnum() for c in text):
                self.heard_at = time.monotonic()
                self.end_ms = event.get("end_ms")
                self.revision += 1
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
            safe = (fresh and 0 < len(self.turn.strip(" .!?,…")) < 512
                    and not re.search(r"""\b(nie|nigdy|don't|don’t|never|not|przetłumacz|powtórz|zacytuj|translate|repeat)\b|["„”«»]""",
                                      self.turn, re.I))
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
                    or set(args) != {"action"} or args["action"] not in PRESETS):
                result = {"status": "invalid_tool"}
            elif revision != self.revision or time.monotonic() - self.heard_at > 5:
                result = {"status": "unclear_or_superseded", "message": "No movement. Ask for one clear request."}
            elif audio.motion_enabled is not True:
                result = {"status": "disabled"}
            else:
                result = await audio.preset(args["action"])
            # Keep speech, identifiers and tool arguments out of the journal.
            print("[live-tool]", result.get("action", "-"), result["status"], flush=True)
            await send({"type": "response.item.create", "item": {
                "type": "function_call_output", "call_id": call_id,
                "output": json.dumps(result)}})
        await send({"type": "response.create"})


def run_preset(access, kind, session, issued_at):
    """Called in the motion process, under the same lock as other controllers."""
    if kind not in PRESETS:
        raise ValueError("Unknown voice preset")
    with access.lock:
        c = access.controller
        if kind == "stop":
            if c.input_source != "voice":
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
        return access.start_action(kind, session=session, issued_at=issued_at)
