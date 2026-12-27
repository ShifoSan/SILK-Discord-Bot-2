import discord
from discord import ui

from cogs.level_system._utils import database
from .base import (
    COLOR_SUCCESS,
    COLOR_WARN,
    AdminConfigView,
    build_card_container,
    check_modal_admin,
    guild_icon_url,
)


MAX_VC_XP_PER_MINUTE = 10_000


class VCRateModal(ui.Modal, title="VC XP Rate"):
    rate_input = ui.TextInput(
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
        source_view: "VCSettingsView | None" = None,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.guild = guild
        self.config = config
        self.invoker_id = invoker_id
        self.source_view = source_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_modal_admin(interaction, self.invoker_id):
            return
        try:
            rate = int(self.rate_input.value.strip())
            if rate < 0 or rate > MAX_VC_XP_PER_MINUTE:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                f"❌ Please enter an integer between 0 and {MAX_VC_XP_PER_MINUTE:,}.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"vc_xp_per_minute": rate},
        )
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update VC XP Rate.",
                ephemeral=True,
            )
            return

        self.config["vc_xp_per_minute"] = rate
        if self.source_view is not None:
            await self.source_view.refresh_view(
                interaction,
                VCSettingsView(self.bot, self.guild, self.config, self.invoker_id),
            )
        await interaction.followup.send(
            f"✅ VC XP Rate set to **{rate} XP/min**.",
            ephemeral=True,
        )


class VCSettingsView(AdminConfigView):
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
    ) -> None:
        super().__init__(invoker_id, timeout=600.0)
        self.bot = bot
        self.guild = guild
        self.config = config

        vc_enabled = bool(config.get("vc_xp_enabled", True))
        vc_rate = config.get("vc_xp_per_minute", 5)

        btn_toggle = ui.Button(label="Toggle VC XP", style=discord.ButtonStyle.primary)
        btn_toggle.callback = self._on_toggle_vc

        btn_rate = ui.Button(label="Set XP per Minute", style=discord.ButtonStyle.primary)
        btn_rate.callback = self._on_set_rate

        btn_back = ui.Button(label="Back", style=discord.ButtonStyle.secondary)
        btn_back.callback = self._on_back

        container = build_card_container(
            title="🔊 Voice Channel XP Settings",
            body=(
                f"**Status:** {'Enabled' if vc_enabled else 'Disabled'}\n"
                f"**Rate:** {vc_rate} XP/min"
            ),
            footer=f"{getattr(guild, 'name', 'Server')} • Toggle voice XP or set the per-minute rate.",
            accent_color=COLOR_SUCCESS if vc_enabled else COLOR_WARN,
            thumbnail_url=guild_icon_url(guild),
            rows=[ui.ActionRow(btn_toggle, btn_rate, btn_back)],
        )
        self.add_item(container)

    async def _on_toggle_vc(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        new_state = not bool(self.config.get("vc_xp_enabled", True))
        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"vc_xp_enabled": new_state},
        )
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to toggle VC XP.",
                ephemeral=True,
            )
            return

        self.config["vc_xp_enabled"] = new_state
        status = "Enabled" if new_state else "Disabled"
        await self.swap_view(
            interaction,
            VCSettingsView(self.bot, self.guild, self.config, self.invoker_id),
        )
        await interaction.followup.send(
            f"✅ VC XP is now **{status}**.",
            ephemeral=True,
        )

    async def _on_set_rate(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            VCRateModal(
                self.bot,
                self.guild,
                self.config,
                self.invoker_id,
                source_view=self,
            )
        )

    async def _on_back(self, interaction: discord.Interaction) -> None:
        from cogs.level_system._bot_config.main_menu import DashboardView

        await self.swap_view(
            interaction,
            DashboardView(self.bot, self.guild, self.config, self.invoker_id),
        )
