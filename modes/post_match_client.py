"""
Post-Match Social Client for Cafe Fekr Bots (Case 4).

Maintains a /social Socket.IO connection for non-bot human personas so bots can
receive and respond to Rematch & Switch-Game-Together offers, initiate them,
and seamlessly transition into the next GameSession or private Lobby.
"""

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional

import socketio

if __package__ is None or __package__ == "":
    import os
    import sys

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from bots.config import SERVER_WS_URL, BOT_USER_ID
else:
    from ..config import SERVER_WS_URL, BOT_USER_ID


BOT_PREFIXES = ("bot_", "test_bot", "ai_")
BOT_EXACT_IDS = {"3gobru", "0", ""}


def is_bot_persona_id(user_id: str) -> bool:
    low = str(user_id or "").strip().lower()
    if low in BOT_EXACT_IDS:
        return True
    return any(low.startswith(pref) for pref in BOT_PREFIXES)


class PostMatchSocialClient:
    """Handles /social Socket.IO post-match Rematch & Switch-Game events for a bot."""

    def __init__(
        self,
        token: str,
        my_user_id: str,
        bot_label: str = "Bot",
        post_match_mode: str = "auto_accept",
        response_delay_sec: float = 1.5,
        on_rematch_accepted: Optional[Callable[[Dict[str, Any]], Awaitable[None] | None]] = None,
        on_switch_game_accepted: Optional[Callable[[Dict[str, Any]], Awaitable[None] | None]] = None,
        on_post_match_ended: Optional[Callable[[str, Dict[str, Any]], Awaitable[None] | None]] = None,
    ):
        self.token = token
        self.my_user_id = str(my_user_id or "")
        self.bot_label = bot_label
        # "auto_accept" | "auto_decline" | "manual" | "off"
        self.post_match_mode = str(post_match_mode or "auto_accept").lower()
        self.response_delay_sec = max(0.2, float(response_delay_sec))

        self.on_rematch_accepted = on_rematch_accepted
        self.on_switch_game_accepted = on_switch_game_accepted
        self.on_post_match_ended = on_post_match_ended

        self.sio: Optional[socketio.AsyncClient] = None
        self.is_connected: bool = False
        self.last_game_id: str = ""
        self.last_post_match_info: Dict[str, Any] = {}
        self.pending_offer: Optional[Dict[str, Any]] = None  # {"kind": "rematch"|"switch_game", ...}
        self._auto_respond_task: Optional[asyncio.Task] = None

    @property
    def is_eligible_persona(self) -> bool:
        return not is_bot_persona_id(self.my_user_id)

    async def connect(self) -> bool:
        if self.post_match_mode == "off":
            return False
        if not self.is_eligible_persona:
            print(
                f"[{self.bot_label}] [PostMatch] Persona '{self.my_user_id}' is flagged as a bot account; "
                "Case 4 (Rematch / Rivals) requires a real user persona (e.g. 'akbari' or 'Niliii22')."
            )
            return False
        if self.is_connected and self.sio and self.sio.connected:
            return True

        self.sio = socketio.AsyncClient()
        self._setup_handlers()

        try:
            await self.sio.connect(
                SERVER_WS_URL,
                namespaces=["/social"],
                auth={"token": self.token},
            )
            self.is_connected = True
            return True
        except Exception as e:
            print(f"[{self.bot_label}] [PostMatch] Failed to connect /social: {e}")
            self.is_connected = False
            return False

    def _cancel_auto_respond(self) -> None:
        if self._auto_respond_task and not self._auto_respond_task.done():
            self._auto_respond_task.cancel()
        self._auto_respond_task = None

    async def _auto_respond(self, kind: str, gid: str, action: str) -> None:
        try:
            await asyncio.sleep(self.response_delay_sec)
            if not self.pending_offer or self.pending_offer.get("game_id") != gid:
                return
            if self.pending_offer.get("kind") != kind:
                return
            if kind == "rematch":
                await self.respond_rematch(gid, action)
            elif kind == "switch_game":
                await self.respond_switch_game(gid, action)
        except asyncio.CancelledError:
            return

    async def disconnect(self) -> None:
        self._cancel_auto_respond()
        self.pending_offer = None
        self.is_connected = False
        if self.sio and self.sio.connected:
            try:
                await self.sio.disconnect()
            except Exception:
                pass
        self.sio = None

    def _setup_handlers(self) -> None:
        assert self.sio is not None

        @self.sio.on("connect", namespace="/social")
        async def on_connect():
            self.is_connected = True
            print(f"[{self.bot_label}] [PostMatch] Connected to /social namespace (mode={self.post_match_mode}).")

        @self.sio.on("disconnect", namespace="/social")
        async def on_disconnect():
            self.is_connected = False
            print(f"[{self.bot_label}] [PostMatch] Disconnected from /social namespace.")

        @self.sio.on("command", namespace="/social")
        async def on_command(data):
            await self._handle_command(data)

    async def emit_social(self, cmd_id: str, payload: Dict[str, Any]) -> bool:
        if not self.sio or not self.sio.connected or "/social" not in self.sio.namespaces:
            ok = await self.connect()
            if not ok:
                return False
            for _ in range(30):
                if self.sio and "/social" in self.sio.namespaces:
                    break
                await asyncio.sleep(0.05)

        try:
            if self.sio and "/social" in self.sio.namespaces:
                await self.sio.emit("user_command", {"id": cmd_id, "data": payload}, namespace="/social")
                return True
        except Exception as e:
            print(f"[{self.bot_label}] [PostMatch] Emit '{cmd_id}' error: {e}")
        return False

    async def _invoke_cb(self, cb: Optional[Callable], *args) -> None:
        if cb is None:
            return
        try:
            res = cb(*args)
            if asyncio.iscoroutine(res):
                await res
        except Exception as e:
            print(f"[{self.bot_label}] [PostMatch] Callback error: {e}")

    async def _handle_command(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        cmd_id = str(data.get("id", ""))
        payload = data.get("data", {}) or {}
        if not isinstance(payload, dict):
            payload = {}

        if cmd_id == "RematchOffered":
            gid = str(payload.get("game_id", "") or self.last_game_id)
            from_user = str(payload.get("from_username", payload.get("from_user_id", "Opponent")))
            gt = str(payload.get("game_type", ""))
            timeout = payload.get("timeout", 15)
            self._cancel_auto_respond()
            self.pending_offer = {"kind": "rematch", "game_id": gid, **payload}
            print(f"[{self.bot_label}] [PostMatch] RematchOffered from '{from_user}' ({gt}, game={gid}, timeout={timeout}s)")

            if self.post_match_mode == "auto_accept":
                self._auto_respond_task = asyncio.create_task(self._auto_respond("rematch", gid, "accept"))
            elif self.post_match_mode == "auto_decline":
                self._auto_respond_task = asyncio.create_task(self._auto_respond("rematch", gid, "decline"))

        elif cmd_id == "RematchState":
            print(
                f"[{self.bot_label}] [PostMatch] RematchState: status={payload.get('status')} "
                f"timeout={payload.get('timeout')}s"
            )

        elif cmd_id == "RematchAccepted":
            self._cancel_auto_respond()
            self.pending_offer = None
            new_gid = str(payload.get("new_game_id", payload.get("game_id", "")))
            gt = str(payload.get("game_type", ""))
            print(
                f"[{self.bot_label}] [PostMatch] RematchAccepted! new_game_id={new_gid}, "
                f"game_type={gt}, swapped_roles={payload.get('swapped_roles')}"
            )
            await self._invoke_cb(self.on_rematch_accepted, payload)

        elif cmd_id == "RematchDeclined":
            self._cancel_auto_respond()
            self.pending_offer = None
            print(
                f"[{self.bot_label}] [PostMatch] RematchDeclined: reason={payload.get('reason')} "
                f"msg={payload.get('message', '')}"
            )
            await self._invoke_cb(self.on_post_match_ended, "rematch_declined", payload)

        elif cmd_id == "SwitchGameOffered":
            gid = str(payload.get("game_id", "") or self.last_game_id)
            from_user = str(payload.get("from_username", payload.get("from_user_id", "Opponent")))
            target_gt = str(payload.get("target_game_type", ""))
            open_lobby = bool(payload.get("open_lobby", False))
            timeout = payload.get("timeout", 20)
            self._cancel_auto_respond()
            self.pending_offer = {"kind": "switch_game", "game_id": gid, **payload}
            print(
                f"[{self.bot_label}] [PostMatch] SwitchGameOffered from '{from_user}' -> {target_gt} "
                f"(open_lobby={open_lobby}, game={gid}, timeout={timeout}s)"
            )

            if self.post_match_mode == "auto_accept":
                self._auto_respond_task = asyncio.create_task(self._auto_respond("switch_game", gid, "accept"))
            elif self.post_match_mode == "auto_decline":
                self._auto_respond_task = asyncio.create_task(self._auto_respond("switch_game", gid, "decline"))

        elif cmd_id == "SwitchGameState":
            print(
                f"[{self.bot_label}] [PostMatch] SwitchGameState: status={payload.get('status')} "
                f"target={payload.get('target_game_type')} timeout={payload.get('timeout')}s"
            )

        elif cmd_id == "SwitchGameAccepted":
            self._cancel_auto_respond()
            self.pending_offer = None
            mode = str(payload.get("mode", "direct"))
            gt = str(payload.get("game_type", ""))
            print(
                f"[{self.bot_label}] [PostMatch] SwitchGameAccepted! mode={mode}, game_type={gt}, "
                f"new_game_id={payload.get('new_game_id', '')}, lobby_id={payload.get('lobby_id', '')}"
            )
            await self._invoke_cb(self.on_switch_game_accepted, payload)

        elif cmd_id == "SwitchGameDeclined":
            self._cancel_auto_respond()
            self.pending_offer = None
            print(
                f"[{self.bot_label}] [PostMatch] SwitchGameDeclined: reason={payload.get('reason')} "
                f"msg={payload.get('message', '')}"
            )
            await self._invoke_cb(self.on_post_match_ended, "switch_game_declined", payload)

        elif cmd_id == "SocialError":
            print(f"[{self.bot_label}] [PostMatch] SocialError: {payload.get('message', payload)}")

    # ------------------------------------------------------------------
    # Outgoing Actions
    # ------------------------------------------------------------------

    async def request_rematch(self, game_id: Optional[str] = None) -> bool:
        gid = str(game_id or self.last_game_id or "").strip()
        if not gid:
            print(f"[{self.bot_label}] [PostMatch] Cannot request rematch: no game_id.")
            return False
        print(f"[{self.bot_label}] [PostMatch] Sending RematchRequest for game {gid}...")
        return await self.emit_social("RematchRequest", {"game_id": gid})

    async def respond_rematch(self, game_id: Optional[str] = None, action: str = "accept") -> bool:
        gid = str(game_id or (self.pending_offer or {}).get("game_id") or self.last_game_id or "").strip()
        if not gid:
            return False
        print(f"[{self.bot_label}] [PostMatch] Sending RematchRespond ({action}) for game {gid}...")
        self.pending_offer = None
        return await self.emit_social("RematchRespond", {"game_id": gid, "action": action})

    async def request_switch_game(
        self,
        target_game_type: str,
        game_id: Optional[str] = None,
        open_lobby: bool = False,
    ) -> bool:
        gid = str(game_id or self.last_game_id or "").strip()
        if not gid:
            print(f"[{self.bot_label}] [PostMatch] Cannot request switch game: no game_id.")
            return False
        print(
            f"[{self.bot_label}] [PostMatch] Sending SwitchGameRequest -> {target_game_type} "
            f"(open_lobby={open_lobby}, game={gid})..."
        )
        return await self.emit_social(
            "SwitchGameRequest",
            {"game_id": gid, "target_game_type": target_game_type, "open_lobby": bool(open_lobby)},
        )

    async def respond_switch_game(self, game_id: Optional[str] = None, action: str = "accept") -> bool:
        gid = str(game_id or (self.pending_offer or {}).get("game_id") or self.last_game_id or "").strip()
        if not gid:
            return False
        print(f"[{self.bot_label}] [PostMatch] Sending SwitchGameRespond ({action}) for game {gid}...")
        self.pending_offer = None
        return await self.emit_social("SwitchGameRespond", {"game_id": gid, "action": action})

    async def leave_post_match(self, game_id: Optional[str] = None) -> bool:
        gid = str(game_id or self.last_game_id or "").strip()
        if not gid:
            return False
        self.pending_offer = None
        print(f"[{self.bot_label}] [PostMatch] Sending PostMatchLeave for game {gid}...")
        return await self.emit_social("PostMatchLeave", {"game_id": gid})
