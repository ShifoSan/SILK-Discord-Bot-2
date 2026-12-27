import discord
from discord import ui

from cogs.level_system._utils import database
from .base import (
    COLOR_INFO,
    AdminConfigView,
    build_card_container,
    check_modal_admin,
    guild_icon_url,
)

MAX_COOLDOWN_SECONDS = 604_800  # 7 days; prevents datetime.timedelta OverflowError.

_COOLDOWN_FIELDS = {
    "text": ("text_cooldown", "Text Cooldown"),
    "reaction": ("reaction_cooldown", "Reaction Cooldown"),
}


class CooldownModal(ui.Modal):
    def __init__(
        self,
        bot: discord.Client,
        action: str,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        title: str = "Set Cooldown",
        source_view: "CooldownSettingsView | None" = None,
    ) -> None:
        super().__init__(title=title)
        self.bot = bot
        self.action = action
        self.guild = guild
        self.config = config
        self.invoker_id = invoker_id
        self.source_view = source_view

        self.cd_input = ui.TextInput(
            label="Cooldown in Seconds",
            style=discord.TextStyle.short,
            placeholder="e.g. 60",
            required=True,
        )
        self.add_item(self.cd_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_modal_admin(interaction, self.invoker_id):
            return
        spec = _COOLDOWN_FIELDS.get(self.action)
        if spec is None:
            await interaction.response.send_message("❌ Invalid cooldown setting.", ephemeral=True)
            return
        try:
            cd = int(self.cd_input.value.strip())
            if cd < 0 or cd > MAX_COOLDOWN_SECONDS:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                f"❌ Please enter an integer between 0 and {MAX_COOLDOWN_SECONDS:,} seconds.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        field, label = spec
        ok = await database.update_guild_config(self.bot, self.guild.id, {field: cd})
        if not ok:
            await interaction.followup.send(
                f"⚠️ Database unavailable — failed to update {label}.",
                ephemeral=True,
            )
            return

        self.config[field] = cd
        if self.source_view is not None:
            await self.source_view.refresh_view(
                interaction,
                CooldownSettingsView(self.bot, self.guild, self.config, self.invoker_id),
            )
        await interaction.followup.send(
            f"✅ {label} set to **{cd} seconds**.",
            ephemeral=True,
        )


class CooldownSettingsView(AdminConfigView):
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

        text_cd = config.get("text_cooldown", 60)
        reaction_cd = config.get("reaction_cooldown", 60)

        btn_text = ui.Button(label="Set Text Cooldown", style=discord.ButtonStyle.primary)
        btn_text.callback = self._on_set_text

        btn_reaction = ui.Button(label="Set Reaction Cooldown", style=discord.ButtonStyle.primary)
        btn_reaction.callback = self._on_set_reaction

        btn_back = ui.Button(label="Back", style=discord.ButtonStyle.secondary)
        btn_back.callback = self._on_back

        container = build_card_container(
            title="⏱️ Cooldown Settings",
            body=(
                f"**Text Cooldown:** {text_cd}s\n"
                f"**Reaction Cooldown:** {reaction_cd}s"
            ),
            footer=f"{getattr(guild, 'name', 'Server')} • Adjust message and reaction XP cooldowns.",
            accent_color=COLOR_INFO,
            thumbnail_url=guild_icon_url(guild),
            rows=[ui.ActionRow(btn_text, btn_reaction, btn_back)],
        )
        self.add_item(container)

    async def _on_set_text(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            CooldownModal(
                self.bot,
                "text",
                self.guild,
                self.config,
                self.invoker_id,
                title="Text Cooldown",
                source_view=self,
            )
        )

    async def _on_set_reaction(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            CooldownModal(
                self.bot,
                "reaction",
                self.guild,
                self.config,
                self.invoker_id,
                title="Reaction Cooldown",
                source_view=self,
            )
        )

    async def _on_back(self, interaction: discord.Interaction) -> None:
        from cogs.level_system._bot_config.main_menu import DashboardView

        await self.swap_view(
            interaction,
            DashboardView(self.bot, self.guild, self.config, self.invoker_id),
        )
