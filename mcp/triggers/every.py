"""The `every` trigger kind: starts a run at fixed times of the day or the week. A time that passes while nothing
looks is not made up for, and a time that comes while `room` is 0 is skipped."""
import re
from datetime import datetime, timedelta
from typing import Mapping

from .base import RunRequest, TriggerError
from .registry import register

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
CLOCK = r"([01]?\d|2[0-3]):([0-5]\d)"
FORMS = "`<n> minutes` (n from 1 to 720), `hour`, `day HH:MM`, `weekdays HH:MM`, `<weekday> HH:MM` (monday to sunday)"


def _parse(value: object) -> tuple | None:
    """The value as (form, argument), or None when it is none of the forms."""
    v = str(value).strip().lower()
    if v == "hour": return ("hour", None)
    m = re.fullmatch(r"(\d+) minutes?", v)
    if m and 1 <= int(m.group(1)) <= 720: return ("minutes", int(m.group(1)))
    m = re.fullmatch(rf"(day|weekdays|{'|'.join(WEEKDAYS)}) {CLOCK}", v)
    if m: return (m.group(1), (int(m.group(2)), int(m.group(3))))
    return None


@register
class EveryTrigger:
    kind = "every"
    at_once = 1

    @classmethod
    def matches(cls, spec: Mapping) -> bool:
        return "every" in spec

    @classmethod
    def problems(cls, spec: Mapping) -> list[str]:
        if _parse(spec["every"]) is None: return [f"`every` must be one of: {FORMS}; got `{spec['every']}`"]
        return []

    def __init__(self, spec: Mapping) -> None:
        self.value = str(spec["every"]).strip().lower()
        self.form, self.arg = _parse(self.value) or (None, None)
        if self.form is None: raise TriggerError(f"`every` must be one of: {FORMS}")

    def text(self) -> str:
        if self.form == "minutes": return f"Every {self.arg} minutes"
        if self.form == "hour": return "Every hour"
        at = "%02d:%02d" % self.arg
        if self.form == "day": return f"Every day at {at}"
        if self.form == "weekdays": return f"Monday to Friday at {at}"
        return f"Every {self.form.capitalize()} at {at}"

    def slot(self, now: datetime) -> datetime:
        """The latest point in time the value names that is at or before `now`."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self.form == "hour": return now.replace(minute=0, second=0, microsecond=0)
        if self.form == "minutes":
            return midnight + timedelta(minutes=(now.hour * 60 + now.minute) // self.arg * self.arg)
        for back in range(8):
            day = midnight - timedelta(days=back)
            if self.form == "weekdays" and day.weekday() > 4: continue
            if self.form in WEEKDAYS and day.weekday() != WEEKDAYS.index(self.form): continue
            at = day.replace(hour=self.arg[0], minute=self.arg[1])
            if at <= now: return at
        raise ValueError("no slot found")   # unreachable: every form has one inside eight days

    def due(self, now: datetime, memory: dict, room: int) -> list[RunRequest]:
        slot = self.slot(now)
        last = memory.get("last")
        if last is not None and slot <= datetime.fromisoformat(last): return []
        memory["last"] = slot.isoformat()
        return [RunRequest({}, f"every {self.value}", skipped=room < 1)] if last is not None else []

    def refused(self, memory: dict, req: RunRequest, now: datetime) -> None:
        """A refused time is not made up for: the next time is the next try."""
