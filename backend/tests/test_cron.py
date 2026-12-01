from datetime import UTC, datetime

import pytest

from agentos.cron import describe, next_after, parse, upcoming, zone

NEW_YORK, KOLKATA = zone("America/New_York"), zone("Asia/Kolkata")


def utc(*parts):
    return datetime(*parts, tzinfo=UTC)


def test_fields_take_values_ranges_steps_lists_and_names():
    cron = parse("*/15 9-17/4 1,15 JAN-mar mon-FRI")
    assert cron.minutes == (0, 15, 30, 45) and cron.hours == (9, 13, 17)
    assert cron.days == {1, 15} and cron.months == {1, 2, 3} and cron.weekdays == {1, 2, 3, 4, 5}
    assert parse("0 0 * * 7").weekdays == {0} and parse("  @daily ").expression == "@daily"
    assert parse("@weekly").weekdays == {0} and parse("5/20 * * * *").minutes == (5, 25, 45)


@pytest.mark.parametrize("expression,message", [
    ("* * * *", "five fields"),
    ("60 * * * *", "minute must be from 0 to 59"),
    ("0 24 * * *", "hour must be from 0 to 23"),
    ("0 0 0 * *", "day of month must be from 1 to 31"),
    ("0 0 * 13 *", "month must be from 1 to 12"),
    ("0 0 * * 8", "day of week must be from 0 to 7"),
    ("0 17-9 * * *", "runs backwards"),
    ("*/0 * * * *", "step must be a positive number"),
    ("1,,2 * * * *", "empty list item"),
    ("0 0 * * FUNDAY", "not a valid day of week"),
])
def test_mistakes_are_explained(expression, message):
    with pytest.raises(ValueError, match=message):
        parse(expression)


def test_weekdays_in_a_zone_without_daylight_saving():
    # Friday 10:00 in Kolkata: the next weekday run is Monday 09:00 there, 03:30 UTC.
    assert next_after(parse("0 9 * * 1-5"), utc(2026, 12, 4, 4, 30), KOLKATA) == utc(2026, 12, 7, 3, 30)
    assert upcoming(parse("0 9 * * 1-5"), utc(2026, 12, 7, 3, 30), KOLKATA, 2) == [utc(2026, 12, 8, 3, 30),
                                                                                  utc(2026, 12, 9, 3, 30)]


def test_restricted_day_fields_match_either_day():
    cron = parse("0 0 13 * 5")  # The 13th, or any Friday.
    assert upcoming(cron, utc(2026, 12, 1), zone("UTC"), 4) == [
        utc(2026, 12, 4), utc(2026, 12, 11), utc(2026, 12, 13), utc(2026, 12, 18)]
    # A day field starting with * does not widen the other one: odd days that are Mondays.
    assert upcoming(parse("0 0 */2 * 1"), utc(2026, 12, 1), zone("UTC"), 2) == [utc(2026, 12, 7), utc(2026, 12, 21)]


def test_rare_and_impossible_dates():
    assert next_after(parse("0 0 29 2 *"), utc(2026, 12, 1), zone("UTC")) == utc(2028, 2, 29)
    with pytest.raises(ValueError, match="never runs"):
        next_after(parse("0 0 31 2 *"), utc(2026, 12, 1), zone("UTC"))


def test_a_time_skipped_by_spring_forward_runs_after_the_gap():
    # New York skips 02:00-03:00 on 14 March 2027. A daily 02:30 run happens at 03:30 EDT that day.
    daily = parse("30 2 * * *")
    assert upcoming(daily, utc(2027, 3, 13, 8), NEW_YORK, 2) == [utc(2027, 3, 14, 7, 30), utc(2027, 3, 15, 6, 30)]
    # An hourly run keeps one run per real hour across the gap.
    assert upcoming(parse("30 * * * *"), utc(2027, 3, 14, 6), NEW_YORK, 3) == [
        utc(2027, 3, 14, 6, 30), utc(2027, 3, 14, 7, 30), utc(2027, 3, 14, 8, 30)]


def test_a_repeated_hour_runs_once_unless_the_hour_is_any():
    # New York repeats 01:00-02:00 on 7 November 2027: 01:30 EDT is 05:30 UTC and 01:30 EST is 06:30 UTC.
    assert upcoming(parse("30 1 * * *"), utc(2027, 11, 7, 4), NEW_YORK, 2) == [
        utc(2027, 11, 7, 5, 30), utc(2027, 11, 8, 6, 30)]
    assert upcoming(parse("*/30 * * * *"), utc(2027, 11, 7, 5), NEW_YORK, 4) == [
        utc(2027, 11, 7, 5, 30), utc(2027, 11, 7, 6), utc(2027, 11, 7, 6, 30), utc(2027, 11, 7, 7)]


@pytest.mark.parametrize("expression,words", [
    ("* * * * *", "Every minute"),
    ("*/15 * * * *", "Every 15 minutes"),
    ("20 * * * *", "Every hour at :20"),
    ("0 9 * * *", "Every day at 09:00"),
    ("0 9,17 * * *", "Every day at 09:00 and 17:00"),
    ("30 8 * * 1-5", "Weekdays at 08:30"),
    ("0 10 * * 6,0", "Weekends at 10:00"),
    ("0 9 * * 0,1,4", "Mondays, Thursdays and Sundays at 09:00"),
    ("0 6 1 * *", "On the 1st of every month at 06:00"),
    ("0 6 22 * *", "On the 22nd of every month at 06:00"),
    ("@monthly", "On the 1st of every month at 00:00"),
    ("0 6 29 2 *", "Every year on 29 February at 06:00"),
    ("@yearly", "Every year on 1 January at 00:00"),
    ("5-59/15 * * * *", "Cron 5-59/15 * * * *"),
    ("0 9 * 6 *", "Cron 0 9 * 6 *"),
])
def test_common_schedules_are_described_in_words(expression, words):
    assert describe(parse(expression)) == words


def test_only_iana_zone_names_are_accepted():
    assert str(zone("Europe/Berlin")) == "Europe/Berlin" and str(zone("UTC")) == "UTC"
    for name in ("Mars/Olympus_Mons", "../etc/passwd", "localtime", "", "asia/kolkata"):
        with pytest.raises(ValueError, match="IANA"):
            zone(name)
