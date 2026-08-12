"""Provider-neutral control values for a fixed agent loop."""

from enum import StrEnum


class LoopControl(StrEnum):
    CONTINUE = "continue"
    SUSPEND = "suspend"
    STOP = "stop"
