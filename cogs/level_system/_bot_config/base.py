import logging

import discord

logger = logging.getLogger(__name__)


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


class AdminConfigView(discord.ui.View):
    """Base view restricting interactions to the invoking guild administrator."""

    def __init__(self, invoker_id: int, *, timeout: float = 600) -> None:
        super().__init__(timeout=timeout)
        self.invoker_id = invoker_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_modal_admin(interaction, self.invoker_id)
