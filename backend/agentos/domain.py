from enum import StrEnum


class DomainError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.headers = status, code, message, headers


def missing() -> DomainError:
    return DomainError(404, "not_found", "Resource not found.")


class State(StrEnum):
    CREATED = "CREATED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    RETRY_WAIT = "RETRY_WAIT"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    PAUSE_REQUESTED = "PAUSE_REQUESTED"
    PAUSED = "PAUSED"


TERMINAL = {State.SUCCEEDED, State.FAILED, State.CANCELLED, State.TIMED_OUT}
# A worker owns the run in these states. A pause request lets the current step finish first.
EXECUTING = {State.RUNNING, State.PAUSE_REQUESTED}
TRANSITIONS = {
    State.CREATED: {State.QUEUED},
    State.QUEUED: {State.RUNNING, State.CANCEL_REQUESTED, State.PAUSED},
    State.RUNNING: {State.SUCCEEDED, State.FAILED, State.WAITING_FOR_APPROVAL,
                    State.RETRY_WAIT, State.CANCEL_REQUESTED, State.PAUSE_REQUESTED},
    State.WAITING_FOR_APPROVAL: {State.QUEUED, State.FAILED, State.CANCEL_REQUESTED},
    State.RETRY_WAIT: {State.QUEUED, State.CANCEL_REQUESTED, State.PAUSED},
    State.CANCEL_REQUESTED: {State.CANCELLED},
    # The worker pauses at the next step boundary, unless the run ends, waits for a reviewer or is
    # resumed or cancelled first.
    State.PAUSE_REQUESTED: {State.PAUSED, State.RUNNING, State.SUCCEEDED, State.FAILED,
                            State.WAITING_FOR_APPROVAL, State.CANCEL_REQUESTED},
    State.PAUSED: {State.QUEUED, State.CANCEL_REQUESTED},
}


def validate_transition(current: State, target: State) -> None:
    if target == State.TIMED_OUT and current not in TERMINAL:
        return
    if target not in TRANSITIONS.get(current, set()):
        raise DomainError(409, "invalid_transition", f"Cannot move a run from {current} to {target}.")
