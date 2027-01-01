"""Countdown execution using a monotonic clock."""
import math
import os
import shutil
import sys
import time

from .events import TICK, EventHandler
from .keys import ENTER_KEYS, PAUSE_KEYS, QUIT_KEYS, SKIP_KEYS, Keyboard
from .output import write
from .pretty import Bar, Colors, Pretty, render


def format_duration(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}'


class Screen:
    """Draws one timer's status as an in-place line or as plain lines."""

    def __init__(self, label: str, total: int, *, live: bool, pretty: Pretty | None,
                 silent: bool, finish_line: bool, enabled: bool = True):
        self.label, self.total, self.enabled = label, total, enabled
        self.silent, self.finish_line = silent, finish_line
        self.interactive = (enabled and (live or (sys.stdout is not None and sys.stdout.isatty()))
                            and os.environ.get('TERM') != 'dumb')
        self.settings = (pretty if pretty is not None and pretty.enabled
                         else Pretty(bar=Bar(enabled=False), colors=Colors(enabled=False)))

    def show(self, status: str, remaining: float, *, state: str = 'remaining',
             final: bool = False, end_line: bool | None = None) -> None:
        if not self.enabled:
            return
        interactive = self.interactive
        prefix = '\r\033[2K' if interactive else ''
        if end_line is None:
            end_line = final and self.finish_line
        ending = '\n' if not interactive or end_line else ''
        text = (render(self.label, status, remaining, self.total, self.settings, state,
                       columns=shutil.get_terminal_size().columns)
                if interactive
                else f'{self.label} · {status}')
        bell = '\a' if final and state == 'complete' and interactive and not self.silent else ''
        write(f'{prefix}{text}{bell}', end=ending)

    def cancelled(self, status: str, remaining: float) -> None:
        try:
            self.show(status, remaining, state='cancelled', final=True, end_line=True)
        except KeyboardInterrupt:
            pass  # A second cancellation must not escape the CLI as a traceback.


def _wait_for(keys: Keyboard, wanted: frozenset[str]) -> str:
    """Block until a key in `wanted` is pressed; a quit key cancels."""
    while True:
        key = keys.read(None)
        if key in QUIT_KEYS:
            raise KeyboardInterrupt
        if key in wanted:
            return key


def run_timer(seconds: int, label: str, *, live: bool = False, pretty: Pretty | None = None,
              finish_line: bool = True, completion: str = 'complete', silent: bool = False,
              keys: Keyboard | None = None, on_event: EventHandler | None = None,
              display: bool = True, ticks: bool = False, allow_skip: bool = False) -> None:
    """Count down `seconds`. With `keys`, p/space pauses and resumes, q cancels, and
    with `allow_skip`, s skips the current phase.

    `on_event(name, remaining)` is called for start, pause, resume, skip, cancel and end,
    and with `ticks` also for each whole second counted down while running.
    With `display=False` nothing is drawn, leaving stdout to event output.
    """
    def emit(event: str, remaining: int) -> None:
        if on_event is not None:
            on_event(event, remaining)

    screen = Screen(label, seconds, live=live, pretty=pretty, silent=silent, finish_line=finish_line,
                    enabled=display)
    deadline = time.monotonic() + seconds
    paused: float | None = None  # Remaining seconds while paused.
    try:
        screen.show(f'{format_duration(seconds)} remaining', seconds)
        emit('start', seconds)
        last_shown: int | None = seconds
        last_tick = seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            shown = math.ceil(remaining)
            if screen.interactive and shown != last_shown:
                screen.show(f'{format_duration(shown)} remaining', remaining)
                last_shown = shown
            if ticks and shown != last_tick:
                emit(TICK, shown)
                last_tick = shown
            # Schedule against the deadline, so ordinary oversleep does not accumulate.
            delay = min(remaining, remaining - (shown - 1))
            if keys is None:
                time.sleep(delay)
                continue
            key = keys.read(delay)
            if key in QUIT_KEYS:
                raise KeyboardInterrupt
            if allow_skip and key in SKIP_KEYS:
                left = max(0.0, deadline - time.monotonic())
                shown_left = math.ceil(left)
                screen.show(f'skipped at {format_duration(shown_left)} remaining', left,
                            state='cancelled', final=True)
                emit('skip', shown_left)
                return
            if key in PAUSE_KEYS:
                paused = max(0.0, deadline - time.monotonic())
                text = format_duration(math.ceil(paused))
                screen.show(f'paused at {text} remaining · press p to resume', paused, state='paused')
                emit('pause', math.ceil(paused))
                resume_key = _wait_for(keys, PAUSE_KEYS | SKIP_KEYS if allow_skip else PAUSE_KEYS)
                if resume_key in SKIP_KEYS:
                    screen.show(f'skipped at {text} remaining', paused, state='cancelled', final=True)
                    emit('skip', math.ceil(paused))
                    return
                if not screen.interactive:
                    screen.show(f'resumed at {text} remaining', paused)
                emit('resume', math.ceil(paused))
                deadline = time.monotonic() + paused
                last_tick = math.ceil(paused)
                paused, last_shown = None, None
    except KeyboardInterrupt:
        if paused is not None:
            remaining = math.ceil(paused)
        else:
            remaining = max(0, math.ceil(deadline - time.monotonic()))
        screen.cancelled(f'cancelled at {format_duration(remaining)} remaining', remaining)
        try:
            emit('cancel', remaining)
        except KeyboardInterrupt:
            pass
        raise
    screen.show(completion, 0, state='complete', final=True)
    emit('end', 0)


def wait_for_start(seconds: int, label: str, *, live: bool = False, pretty: Pretty | None = None,
                   finish_line: bool = False, keys: Keyboard | None = None,
                   on_event: EventHandler | None = None, display: bool = True,
                   allow_skip: bool = False) -> bool:
    """Show a ready line and wait for Enter before a phase starts.

    Returns True to start the phase, or False if skipped (when `allow_skip` is set).
    Without a keyboard, a line is read from stdin; a closed or exhausted stdin
    starts the phase immediately, so unattended runs never block forever.
    """
    if keys is None and sys.stdin is None:
        return True
    if on_event is not None:
        on_event('wait', seconds)
    screen = Screen(label, seconds, live=live, pretty=pretty, silent=True, finish_line=finish_line,
                    enabled=display)
    try:
        screen.show('ready · press Enter to start', seconds, state='paused')
        if keys is not None:
            wanted = ENTER_KEYS | SKIP_KEYS if allow_skip else ENTER_KEYS
            if _wait_for(keys, wanted) in SKIP_KEYS:
                screen.show('skipped before start', seconds, state='cancelled', final=True)
                if on_event is not None:
                    on_event('skip', seconds)
                return False
        else:
            try:
                sys.stdin.readline()
            except (OSError, ValueError):
                pass
    except KeyboardInterrupt:
        screen.cancelled('cancelled before start', seconds)
        if on_event is not None:
            try:
                on_event('cancel', seconds)
            except KeyboardInterrupt:
                pass
        raise
    return True
