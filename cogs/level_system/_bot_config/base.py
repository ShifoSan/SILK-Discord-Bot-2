import logging
from typing import Any

import discord
from discord import ui

logger = logging.getLogger(__name__)

COLOR_INFO = 0x5865F2
COLOR_SUCCESS = 0x2ECC71
COLOR_WARN = 0xF39C12
COLOR_ERROR = 0xE74C3C

MAX_TEXT_DISPLAY = 4000
MAX_FOOTER_CHARS = 300
MAX_COMPONENTS = 40


def truncate_text(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def guild_icon_url(guild: discord.Guild | None) -> str | None:
    if guild is not None:
        icon = getattr(guild, "icon", None)
        if icon:
            return icon.url
    return None


def count_components(payload: list[dict[str, Any]]) -> int:
    total = 0
    for item in payload:
        if not isinstance(item, dict):
            continue
        total += 1
        children = item.get("components")
        if isinstance(children, list):
            total += count_components(children)
        accessory = item.get("accessory")
        if isinstance(accessory, dict):
            total += count_components([accessory])
    return total


def build_card_container(
    *,
    title: str,
    body: str,
    footer: str,
    accent_color: int = COLOR_INFO,
    thumbnail_url: str | None = None,
    rows: list[ui.ActionRow] | None = None,
) -> ui.Container:
    footer_text = truncate_text(
        footer if footer.startswith("-# ") else f"-# {footer}",
        MAX_FOOTER_CHARS,
    )
    header = f"### {title}" + (f"\n{body}" if body else "")
    header = truncate_text(header, max(1, MAX_TEXT_DISPLAY - len(footer_text)))

    container = ui.Container(accent_color=accent_color)
    clean_thumb = thumbnail_url.strip() if isinstance(thumbnail_url, str) else ""
    if clean_thumb:
        container.add_item(
            ui.Section(
                ui.TextDisplay(header),
                accessory=ui.Thumbnail(clean_thumb),
            )
        )
    else:
        container.add_item(ui.TextDisplay(header))

    container.add_item(ui.Separator())
    container.add_item(ui.TextDisplay(footer_text))

    if rows:
        for row in rows:
            container.add_item(row)
    return container


async def _send_error(interaction: discord.Interaction, description: str) -> None:
    embed = discord.Embed(description=description, color=discord.Color.red())
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        logger.debug("Failed to deliver admin config error embed")


async def check_modal_admin(interaction: discord.Interaction, invoker_id: int) -> bool:
    """Verify guild context, matching invoker, and Administrator permission."""
    if interaction.guild is None:
        await _send_error(
            interaction,
            "⛔ This configuration dashboard can only be used inside a server.",
        )
        return False
    if interaction.user.id != invoker_id:
        await _send_error(
            interaction,
            "⛔ Only the administrator who opened this dashboard can use it.",
        )
        return False
    perms = getattr(interaction.user, "guild_permissions", None)
    if not bool(getattr(perms, "administrator", False)):
        await _send_error(
            interaction,
            "⛔ You need Administrator permissions to use this configuration dashboard.",
        )
        return False
    return True


class AdminConfigView(ui.LayoutView):
    """Base Components V2 view restricting interactions to the invoking guild administrator."""

    def __init__(self, invoker_id: int, *, timeout: float = 600.0) -> None:
        super().__init__(timeout=timeout)
        self.invoker_id = invoker_id
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_modal_admin(interaction, self.invoker_id)

    async def swap_view(
        self,
        interaction: discord.Interaction,
        next_view: "AdminConfigView",
    ) -> None:
        self.stop()
        target_msg = self.message or interaction.message
        next_view.message = target_msg
        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(view=next_view)
            elif next_view.message is not None:
                await next_view.message.edit(view=next_view)
            else:
                await interaction.edit_original_response(view=next_view)
        except (discord.NotFound, discord.HTTPException):
            logger.debug("Failed to swap admin config view")

    async def refresh_view(
        self,
        interaction: discord.Interaction,
        next_view: "AdminConfigView",
    ) -> None:
        if self.is_finished():
            return
        self.stop()
        next_view.message = self.message
        try:
            if self.message is not None:
                await self.message.edit(view=next_view)
            elif interaction.response.is_done():
                await interaction.edit_original_response(view=next_view)
        except (discord.NotFound, discord.HTTPException):
            logger.debug("Failed to refresh admin config view")

    async def on_timeout(self) -> None:
        changed = False
        for child in self.walk_children():
            if hasattr(child, "disabled") and not child.disabled:
                child.disabled = True
                changed = True
        if changed and self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                logger.debug("Failed to disable timed-out admin config view")

