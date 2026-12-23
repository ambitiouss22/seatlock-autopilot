"""Day names and the order of appointment windows."""
import re

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def day_index(text: str) -> int | None:
    """0 for Monday to 6 for Sunday, from "Thu", "thursday", "Thurs." and the like."""
    words = text.lower().split()
    word = words[0].rstrip(".,") if words else ""
    if len(word) < 3:
        return None
    return next((i for i, day in enumerate(DAYS) if day.startswith(word)), None)


def window_order(name: str) -> tuple[int, int, int]:
    """Sort key for a window name: Monday to Sunday, then time.

    "Next ..." windows follow this week's; names without a day and time go last.
    """
    later = name.startswith("Next ")
    rest = name.removeprefix("Next ")
    day = day_index(rest)
    time = re.search(r"(\d{1,2}):(\d{2}) ([AP])M", rest)
    if day is None or time is None:
        return (2, 0, 0)
    hour, minute, half = time.groups()
    return (int(later), day, (int(hour) % 12 + 12 * (half == "P")) * 60 + int(minute))
