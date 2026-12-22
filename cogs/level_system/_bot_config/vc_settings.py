import discord

from cogs.level_system._utils import database
from .base import AdminConfigView, check_modal_admin


class VCRateModal(discord.ui.Modal, title="VC XP Rate"):
    rate_input = discord.ui.TextInput(
        label="XP per Minute",
        style=discord.TextStyle.short,
        placeholder="e.g. 5",
        required=True,
    )

    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.config = config
        self.invoker_id = invoker_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_modal_admin(interaction, self.invoker_id):
            return
        try:
            rate = int(self.rate_input.value.strip())
            if rate < 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid non-negative integer.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"vc_xp_per_minute": rate},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update VC XP Rate.",
                ephemeral=True,
            )
            return

        self.config["vc_xp_per_minute"] = rate
        await interaction.followup.send(
            f"✅ VC XP Rate set to **{rate} XP / minute**.",
            ephemeral=True,
        )


class VCSettingsView(AdminConfigView):
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        parent_view: discord.ui.View,
        invoker_id: int,
    ) -> None:
        super().__init__(invoker_id, timeout=600)
        self.bot = bot
        self.guild = guild
        self.config = config
        self.parent_view = parent_view

    @discord.ui.button(label="Toggle VC XP", style=discord.ButtonStyle.primary, row=0)
    async def btn_toggle_vc(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        new_state = not self.config.get("vc_xp_enabled", True)
        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"vc_xp_enabled": new_state},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to toggle VC XP.",
                ephemeral=True,
            )
            return

        self.config["vc_xp_enabled"] = new_state
        status = "Enabled" if new_state else "Disabled"
        await interaction.followup.send(
            f"✅ VC XP is now **{status}**.",
            ephemeral=True,
        )

    @discord.ui.button(label="Set XP per Minute", style=discord.ButtonStyle.secondary, row=1)
    async def btn_set_rate(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            VCRateModal(self.bot, self.guild, self.config, self.invoker_id)
        )

    @discord.ui.button(label="Back to Main Menu", style=discord.ButtonStyle.secondary, row=2)
    async def btn_back(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.edit_message(
            content="🔓 Welcome to the S.I.L.K. Level System Dashboard.",
            view=self.parent_view,
        )
