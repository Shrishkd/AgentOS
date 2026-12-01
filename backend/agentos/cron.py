"""Five-field cron expressions evaluated in an IANA time zone.

Fields are minute, hour, day of month, month and day of week, each a value, a range, a step, a list of
those or *. Months and weekdays also take names (JAN, MON), and Sunday is 0 or 7. As in classic cron,
when both day fields are restricted a day matches either one. @hourly, @daily, @weekly, @monthly and
@yearly are shorthands.

Daylight saving time follows the usual cron rules. A time that does not exist because clocks went
forward runs at the same moment as the first time after the gap. A time that happens twice because
clocks went back runs once, at its first occurrence, unless the hour field is *, in which case both
occurrences run so that a schedule like every 15 minutes keeps its rhythm.
"""
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
WEEKDAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
MACROS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
          "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
FIELDS = (("minute", 0, 59, None), ("hour", 0, 23, None), ("day of month", 1, 31, None),
          ("month", 1, 12, MONTHS), ("day of week", 0, 7, WEEKDAYS))
# A schedule must run within five years, which covers February 29.
LOOKAHEAD_DAYS = 366 * 5 + 1
DAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December")


@dataclass(frozen=True)
class Cron:
    expression: str
    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool

    def runs_on(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        in_month, in_week = day.day in self.days, (day.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:
            return in_month and in_week
        return in_month or in_week


def _value(text: str, low: int, high: int, names, label: str) -> int:
    if names and text.upper() in names:
        return names.index(text.upper()) + (1 if label == "month" else 0)
    if not text.isdecimal():
        raise ValueError(f"{text!r} is not a valid {label}")
    value = int(text)
    if not low <= value <= high:
        raise ValueError(f"The {label} must be from {low} to {high}, not {value}")
    return value


def _field(text: str, low: int, high: int, names, label: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise ValueError(f"The {label} field has an empty list item")
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            if not step_text.isdecimal() or int(step_text) < 1:
                raise ValueError(f"The {label} step must be a positive number")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start, end = _value(first, low, high, names, label), _value(last, low, high, names, label)
            if start > end:
                raise ValueError(f"The {label} range {base} runs backwards")
        else:
            start = _value(base, low, high, names, label)
            end = high if slash else start
        values.update(range(start, end + 1, step))
    return values


def parse(expression: str) -> Cron:
    """Parse an expression. ValueError explains what is wrong in plain words."""
    normalized = " ".join(expression.split())
    fields = MACROS.get(normalized.lower(), normalized).split(" ")
    if len(fields) != 5:
        raise ValueError("A cron expression has five fields: minute, hour, day of month, month and day of week")
    minutes, hours, days, months, weekdays = (_field(text, low, high, names, label)
                                              for text, (label, low, high, names) in zip(fields, FIELDS))
    if 7 in weekdays:
        weekdays = (weekdays - {7}) | {0}
    # As in classic cron, a day field that starts with * does not narrow the other day field.
    return Cron(normalized, tuple(sorted(minutes)), tuple(sorted(hours)), frozenset(days), frozenset(months),
                frozenset(weekdays), fields[2].startswith("*"), fields[4].startswith("*"))


@cache
def zone_names() -> frozenset[str]:
    return frozenset(available_timezones())


def zone(name: str) -> ZoneInfo:
    """An IANA time zone such as Asia/Kolkata. ValueError for anything else, including host files."""
    if name not in zone_names():
        raise ValueError(f"{name!r} is not an IANA time zone name, such as Europe/Berlin or Asia/Kolkata")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"The time zone {name!r} cannot be loaded") from None


def next_after(cron: Cron, after: datetime, tz: ZoneInfo) -> datetime:
    """The first time the schedule runs strictly after `after`, in UTC."""
    after = after.astimezone(UTC)
    local = after.astimezone(tz)
    # Clocks never jump by more than a few hours, so earlier wall times on the first day cannot qualify.
    floor = local.replace(tzinfo=None) - timedelta(hours=3)
    folds = (0, 1) if len(cron.hours) == 24 else (0,)
    day = local.date() - timedelta(days=1)
    for _ in range(LOOKAHEAD_DAYS + 2):
        if cron.runs_on(day):
            best = limit = None
            for hour in cron.hours:
                if datetime(day.year, day.month, day.day, hour, 59) < floor:
                    continue
                for minute in cron.minutes:
                    wall = datetime(day.year, day.month, day.day, hour, minute)
                    if wall < floor:
                        continue
                    if limit is not None and wall > limit:
                        return best  # Later wall times cannot map to an earlier moment.
                    for fold in folds:
                        instant = wall.replace(tzinfo=tz, fold=fold).astimezone(UTC)
                        if instant > after and (best is None or instant < best):
                            best = instant
                            limit = best.astimezone(tz).replace(tzinfo=None) + timedelta(hours=3)
            if best is not None:
                return best
        day += timedelta(days=1)
    raise ValueError("This schedule never runs, for example because it names a date that does not exist")


def upcoming(cron: Cron, after: datetime, tz: ZoneInfo, count: int = 5) -> list[datetime]:
    times = []
    for _ in range(count):
        after = next_after(cron, after, tz)
        times.append(after)
    return times


def _clock(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def describe(cron: Cron) -> str:
    """The schedule in words for the common shapes, otherwise the expression itself."""
    every_month = len(cron.months) == 12
    minutes, hours = cron.minutes, cron.hours
    if not (every_month and cron.any_day and cron.any_weekday):
        if len(minutes) != 1 or len(hours) > 4:
            return f"Cron {cron.expression}"
        times = _join([_clock(h, minutes[0]) for h in hours])
        if len(cron.months) == 1 and len(cron.days) == 1 and cron.any_weekday:
            return f"Every year on {next(iter(cron.days))} {MONTH_NAMES[next(iter(cron.months)) - 1]} at {times}"
        if not every_month:
            return f"Cron {cron.expression}"
        if not cron.any_day and cron.any_weekday and len(cron.days) == 1:
            return f"On the {_ordinal(next(iter(cron.days)))} of every month at {times}"
        if cron.any_day and not cron.any_weekday:
            if cron.weekdays == frozenset({1, 2, 3, 4, 5}):
                return f"Weekdays at {times}"
            if cron.weekdays == frozenset({0, 6}):
                return f"Weekends at {times}"
            names = [DAY_NAMES[d] + "s" for d in sorted(cron.weekdays, key=lambda d: (d == 0, d))]
            return f"{_join(names)} at {times}"
        return f"Cron {cron.expression}"
    if len(hours) == 24 and len(minutes) == 60:
        return "Every minute"
    if len(hours) == 24 and len(minutes) > 1:
        step = minutes[1] - minutes[0]
        if minutes[0] == 0 and all(b - a == step for a, b in zip(minutes, minutes[1:])) and 60 % step == 0:
            return f"Every {step} minutes"
        return f"Cron {cron.expression}"
    if len(hours) == 24:
        return f"Every hour at :{minutes[0]:02d}"
    if len(minutes) == 1 and len(hours) <= 4:
        return f"Every day at {_join([_clock(h, minutes[0]) for h in hours])}"
    return f"Cron {cron.expression}"
