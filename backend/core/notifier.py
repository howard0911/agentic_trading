"""Async Telegram Bot notifier and two-way remote command poller (/status, /stop, /resume)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

CommandHandler = Callable[[], Awaitable[str]]


class TelegramNotifier:
    """Sends real-time alerts and listens for authorized remote commands via getUpdates."""

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self._bot_token = bot_token.strip()
        self._chat_id = chat_id.strip()
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._bot_token and self._chat_id)

    async def send(self, text: str) -> None:
        """Post a plain-text alert to Telegram; no-op when unconfigured."""
        if not self.enabled:
            return
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(
                    url,
                    json={"chat_id": self._chat_id, "text": text},
                )
                if resp.status_code >= 400:
                    logger.warning(
                        "Telegram alert failed",
                        extra={"status_code": resp.status_code, "body": resp.text[:200]},
                    )
        except httpx.HTTPError as exc:
            logger.warning("Telegram request error", extra={"error": str(exc)})

    def start_command_polling(self, handlers: dict[str, CommandHandler]) -> None:
        """Start background getUpdates long-polling for authorized commands."""
        if not self.enabled:
            return
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._poll_task = asyncio.create_task(
            self._poll_loop(handlers),
            name="telegram-command-poller",
        )

    async def stop_command_polling(self) -> None:
        """Stop background Telegram polling cleanly."""
        if self._poll_task is not None:
            self._poll_task.cancel()
            await asyncio.gather(self._poll_task, return_exceptions=True)
            self._poll_task = None

    async def _poll_loop(self, handlers: dict[str, CommandHandler]) -> None:
        base_url = f"https://api.telegram.org/bot{self._bot_token}/getUpdates"
        offset: int | None = None
        backoff = 2.0

        # Drain backlog on startup so stale /stop commands from previous sessions do not replay
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                init_resp = await client.get(base_url, params={"timeout": 0, "limit": 100})
                if init_resp.status_code == 200:
                    data = init_resp.json()
                    results = data.get("result", [])
                    if results:
                        offset = int(results[-1]["update_id"]) + 1
        except httpx.HTTPError as exc:
            logger.warning("Telegram initial offset sync failed", extra={"error": str(exc)})

        while True:
            try:
                params: dict[str, int] = {"timeout": 20, "limit": 20}
                if offset is not None:
                    params["offset"] = offset
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.get(base_url, params=params)
                if resp.status_code != 200:
                    logger.warning("Telegram getUpdates non-200", extra={"status_code": resp.status_code})
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 2.0)
                    continue

                backoff = 2.0
                payload = resp.json()
                for update in payload.get("result", []):
                    offset = int(update["update_id"]) + 1
                    msg = update.get("message") or {}
                    chat = msg.get("chat") or {}
                    sender_chat_id = str(chat.get("id", "")).strip()
                    if sender_chat_id != self._chat_id:
                        continue

                    raw_text = str(msg.get("text") or "").strip()
                    if not raw_text.startswith("/"):
                        continue
                    cmd = raw_text.split()[0].split("@")[0].lower()
                    handler = handlers.get(cmd)
                    if handler is not None:
                        reply = await handler()
                        await self.send(reply)
                    else:
                        await self.send(
                            "不認識的指令。可用指令：\n/status — 查餘額、Uptime 與持倉\n/stop — 遠端啟動 Kill Switch 停機\n/resume — 恢復運行\n/help — 顯示說明"
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Telegram poll error", extra={"error": str(exc)})
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)
