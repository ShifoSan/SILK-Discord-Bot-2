import time
from collections.abc import Awaitable, Callable

import discord
from discord import ui

COLOR_BAN = 0xE74C3C
COLOR_WARN = 0xF39C12
COLOR_UNBAN = 0x2ECC71
COLOR_INFO = 0x5865F2

_MAX_TEXT_DISPLAY = 4000
_MAX_FOOTER_CHARS = 300


def _truncate(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


class _UndoButton(ui.Button["ModActionCard"]):
    def __init__(
        self,
        *,
        label: str,
        emoji: str | None,
        moderator_id: int | None,
        required_permission: str | None,
        callback: Callable[[discord.Interaction], Awaitable[None]],
    ) -> None:
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label=label,
            emoji=emoji or None,
        )
        self._moderator_id = moderator_id
        self._required_permission = required_permission
        self._undo_callback = callback

    async def callback(self, interaction: discord.Interaction) -> None:
        perms = getattr(interaction.user, "guild_permissions", None)
        is_admin = bool(getattr(perms, "administrator", False))
        has_perm = (
            True
            if self._required_permission is None
            else bool(getattr(perms, self._required_permission, False))
        )
        is_mod = self._moderator_id is not None and interaction.user.id == self._moderator_id and has_perm
        if not (is_mod or is_admin):
            embed = discord.Embed(
                description="⛔ Only the authorized moderator who issued this action or an administrator can undo it.",
                color=discord.Color.red(),
            )
            try:
                if interaction.response.is_done():
                    await interaction.followup.send(embed=embed, ephemeral=True)
                else:
                    await interaction.response.send_message(embed=embed, ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass
            return

        view = self.view
        buttons = (
            [child for child in view.walk_children() if isinstance(child, ui.Button)]
            if view is not None
            else [self]
        )
        previous_states = [(btn, btn.disabled) for btn in buttons]
        for btn in buttons:
            btn.disabled = True

        try:
            await self._undo_callback(interaction)
        except BaseException:
            for btn, was_disabled in previous_states:
                btn.disabled = was_disabled
            raise

        if view is not None and view.message is not None:
            try:
                await view.message.edit(view=view)
            except (discord.NotFound, discord.HTTPException):
                pass
        if view is not None:
            view.stop()


class ModActionCard(ui.LayoutView):
    def __init__(
        self,
        *,
        title: str,
        description: str,
        accent_color: int,
        thumbnail_url: str | None = None,
        reason: str | None = None,
        reason_prefix: str = "",
        dm_status: str | None = None,
        case_id: int | None = None,
        timestamp: int | None = None,
        extra_footer: list[str] | None = None,
        moderator_id: int | None = None,
        undo_label: str = "Undo",
        undo_emoji: str | None = None,
        undo_permission: str | None = None,
        undo_callback: Callable[[discord.Interaction], Awaitable[None]] | None = None,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.message: discord.Message | None = None

        parts: list[str] = []
        if dm_status:
            parts.append(dm_status)
        parts.append(f"<t:{timestamp or int(time.time())}:R>")
        if case_id is not None:
            parts.append(f"Case #{case_id}")
        if extra_footer:
            parts.extend(part for part in extra_footer if part)
        footer_text = _truncate(f"-# {' • '.join(parts)}", _MAX_FOOTER_CHARS)

        body = f"### {title}\n{description}"
        if reason is not None:
            body += f"\n{reason_prefix}**Reason:** {reason}"
        body = _truncate(body, max(1, _MAX_TEXT_DISPLAY - len(footer_text)))

        container = ui.Container(accent_color=accent_color)
        clean_thumb = thumbnail_url.strip() if isinstance(thumbnail_url, str) else ""
        if clean_thumb:
            container.add_item(
                ui.Section(
                    ui.TextDisplay(body),
                    accessory=ui.Thumbnail(clean_thumb),
                )
            )
        else:
            container.add_item(ui.TextDisplay(body))

        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(footer_text))

        if undo_callback is not None:
            undo_button = _UndoButton(
                label=undo_label,
                emoji=undo_emoji,
                moderator_id=moderator_id,
                required_permission=undo_permission,
                callback=undo_callback,
            )
            container.add_item(ui.ActionRow(undo_button))

        self.add_item(container)

    async def on_timeout(self) -> None:
        changed = False
        for child in self.walk_children():
            if isinstance(child, ui.Button) and not child.disabled:
                child.disabled = True
                changed = True
        if changed and self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
