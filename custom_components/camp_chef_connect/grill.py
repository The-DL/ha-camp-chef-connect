"""Per-grill runtime object shared by the entities."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Any

import aiohttp

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .connection import GrillConnection
from .const import DEFAULT_MAX_TEMP_F, DEFAULT_MIN_TEMP_F, DOMAIN
from .protocol import (
    ADJUSTABLE_MODES,
    LIT_MODES,
    UNLIT_MODES,
    GrillState,
    WsId,
    encode_run_mode,
    encode_standby_mode,
    write_frame,
)

_LOGGER = logging.getLogger(__name__)

# How long the grill gets to answer one read, and to carry out a change.
READ_TIMEOUT = 5
CONFIRM_TIMEOUT = 8
CONFIRM_RETRY = 0.5


class CampChefGrill:
    """One grill: cloud metadata plus a live websocket relay."""

    def __init__(
        self,
        hass: HomeAssistant,
        session: aiohttp.ClientSession,
        info: dict[str, Any],
        get_token: Callable[[], Awaitable[str]],
        on_auth_failed: Callable[[], None],
        read_only: bool = True,
    ) -> None:
        self.hass = hass
        self.info = info
        self.grill_id: str = info["_id"]
        self._listeners: list[CALLBACK_TYPE] = []
        self._read_only = read_only
        # The grill only reports a code such as CDLX; this is the user's name for it.
        self.model_name: str | None = None
        self._run_lock = asyncio.Lock()
        self._shutdowns = 0
        self.connection = GrillConnection(
            session, self.grill_id, get_token, self._notify, on_auth_failed
        )
        # Until the grill reports its own model, use the cloud's record so the
        # probe count is right even when the grill is off.
        if isinstance(model := info.get("model"), str) and len(model) == 4:
            self.connection.state.model_code = model

    @property
    def cloud_reports_online(self) -> bool:
        """The cloud's online flag from setup; False only if it says offline."""
        return info_online if (info_online := self.info.get("isOnline")) is not None else True

    @property
    def state(self) -> GrillState:
        return self.connection.state

    @property
    def available(self) -> bool:
        return self.connection.available

    @property
    def name(self) -> str:
        return self.info.get("name") or f"Camp Chef {self.model or 'grill'}"

    @property
    def model(self) -> str | None:
        return self.state.model_code or self.info.get("model")

    @property
    def min_temp_f(self) -> int:
        return self.state.min_temp_f or DEFAULT_MIN_TEMP_F

    @property
    def max_temp_f(self) -> int:
        return self.state.max_temp_f or DEFAULT_MAX_TEMP_F

    @property
    def is_lit(self) -> bool:
        return self.state.mode in LIT_MODES

    def start(self) -> None:
        self.connection.start(
            lambda coro: self.hass.async_create_background_task(
                coro, f"{DOMAIN} grill {self.grill_id}"
            )
        )

    async def stop(self) -> None:
        await self.connection.stop()

    async def async_wait_for_first_report(self, timeout: float) -> None:
        """Wait until the grill reports in, or give up after ``timeout``.

        Skipped when the cloud already says the grill is off, which is most
        of the time, so startup is not held up waiting for it.
        """
        if self.available or not self.cloud_reports_online:
            return
        reported = asyncio.Event()
        remove = self.async_add_listener(
            lambda: reported.set() if self.available or self.connection.reported_offline else None
        )
        waiter = asyncio.ensure_future(reported.wait())
        # Stop waiting early if the connection gives up (e.g. rejected token).
        pending = {waiter, self.connection.task} - {None}
        try:
            await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            remove()

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        self._listeners.append(update)

        @callback
        def remove() -> None:
            self._listeners.remove(update)

        return remove

    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    async def async_set_run(
        self, set_temp_f: int, smoke_level: int, requested_by: str = "unknown"
    ) -> None:
        """Change set temperature and smoke on a grill that is already running."""
        if not self.min_temp_f <= set_temp_f <= self.max_temp_f:
            raise HomeAssistantError(
                f"Temperature must be between {self.min_temp_f} and {self.max_temp_f} °F"
            )
        async with self._run_lock:
            # Writing RUN to a grill that is off might light it, so never rely
            # on the last known mode: ask, and refuse if there is no answer.
            try:
                await self.connection.read_mode(READ_TIMEOUT)
            except TimeoutError as err:
                raise HomeAssistantError(
                    "The grill did not confirm that it is running, so nothing was changed"
                ) from err
            except (ConnectionError, aiohttp.ClientError) as err:
                raise HomeAssistantError(f"Could not reach the grill: {err}") from err
            # Nothing may be awaited between these checks and the write.
            if self._shutdowns:
                raise HomeAssistantError("The grill is being shut down")
            if self.state.mode not in ADJUSTABLE_MODES:
                self._notify()
                raise HomeAssistantError(
                    "The grill must already be lit and running to change its temperature; "
                    "start it at the controller"
                )
            _LOGGER.debug(
                "Grill %s: %s requested set %s°F smoke %s (was %s°F smoke %s)",
                self.grill_id,
                requested_by,
                set_temp_f,
                smoke_level,
                self.state.set_temp_f,
                self.state.smoke_level,
            )
            wanted = (set_temp_f, smoke_level)
            before = (self.state.set_temp_f, self.state.smoke_level)
            payload = encode_run_mode(set_temp_f, smoke_level, self.state.run_mode_trailer)
            await self._write(write_frame(WsId.MODE, payload))
            # Show the new values while waiting; dashboard controls otherwise
            # snap back and resend the old value. The mode is never assumed.
            self.state.set_temp_f, self.state.smoke_level = wanted
            self._notify()
            if await self._confirm(
                lambda: (self.state.set_temp_f, self.state.smoke_level) == wanted
            ):
                return
            if (self.state.set_temp_f, self.state.smoke_level) == wanted:
                self.state.set_temp_f, self.state.smoke_level = before
            self._notify()
            raise HomeAssistantError("The grill did not confirm the new temperature or smoke level")

    async def async_shutdown(self, requested_by: str = "unknown") -> None:
        """Put the grill into its shutdown (standby) cycle and check that it did.

        Raises unless the grill itself reports that it is off or cooling down.
        """
        _LOGGER.debug("Grill %s: %s requested shutdown", self.grill_id, requested_by)
        # Blocks temperature changes, which could otherwise restart the grill.
        self._shutdowns += 1
        try:
            try:
                await self.connection.read_mode(READ_TIMEOUT)
            except TimeoutError as err:
                # Still try, unless that could interrupt a cooldown.
                if self.state.mode in UNLIT_MODES:
                    raise HomeAssistantError(
                        "The grill is not answering; check that it is off"
                    ) from err
            except (ConnectionError, aiohttp.ClientError) as err:
                raise HomeAssistantError(
                    f"Could not reach the grill, so it was not shut down: {err}"
                ) from err
            for _ in range(2):
                if self.state.mode in UNLIT_MODES:
                    return
                await self._write(write_frame(WsId.MODE, encode_standby_mode()))
                if await self._confirm(lambda: self.state.mode in UNLIT_MODES):
                    return
            raise HomeAssistantError(
                "The grill did not confirm the shutdown and may still be lit; check it"
            )
        finally:
            self._shutdowns -= 1
            self._notify()

    async def _confirm(self, done: Callable[[], bool]) -> bool:
        """Read the mode back until the grill reports what ``done`` looks for."""
        deadline = time.monotonic() + CONFIRM_TIMEOUT
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                await self.connection.read_mode(remaining)
            except (TimeoutError, ConnectionError, aiohttp.ClientError):
                return False
            if done():
                return True
            await asyncio.sleep(CONFIRM_RETRY)
        return False

    async def _write(self, frame: bytes) -> None:
        if self._read_only:
            raise HomeAssistantError("Camp Chef Connect is set to read-only")
        try:
            await self.connection.send_frames([frame])
        except (ConnectionError, aiohttp.ClientError) as err:
            raise HomeAssistantError(f"Could not reach the grill: {err}") from err
