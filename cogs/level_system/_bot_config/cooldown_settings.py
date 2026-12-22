import discord

from cogs.level_system._utils import database
from .base import AdminConfigView, check_modal_admin

_COOLDOWN_FIELDS = {
    "text": ("text_cooldown", "Text Cooldown"),
    "reaction": ("reaction_cooldown", "Reaction Cooldown"),
    "vc": ("vc_cooldown", "VC Cooldown"),
}


class CooldownModal(discord.ui.Modal):
    def __init__(
        self,
        bot: discord.Client,
        action: str,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        title: str = "Set Cooldown",
    ) -> None:
        super().__init__(title=title)
        self.bot = bot
        self.action = action
        self.guild = guild
        self.config = config
        self.invoker_id = invoker_id

        self.cd_input = discord.ui.TextInput(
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
            if cd < 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid non-negative integer.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        field, label = spec
        saved = await database.update_guild_config(self.bot, self.guild.id, {field: cd})
        if not saved:
            await interaction.followup.send(
                f"⚠️ Database unavailable — failed to update {label}.",
                ephemeral=True,
            )
            return

        self.config[field] = cd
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
        parent_view: discord.ui.View,
        invoker_id: int,
    ) -> None:
        super().__init__(invoker_id, timeout=600)
        self.bot = bot
        self.guild = guild
        self.config = config
        self.parent_view = parent_view

    @discord.ui.button(label="Set Text Cooldown", style=discord.ButtonStyle.primary, row=0)
    async def btn_text_cd(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            CooldownModal(
                self.bot,
                "text",
                self.guild,
                self.config,
                self.invoker_id,
                title="Text Cooldown",
            )
        )

    @discord.ui.button(label="Set Reaction Cooldown", style=discord.ButtonStyle.primary, row=0)
    async def btn_reaction_cd(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            CooldownModal(
                self.bot,
                "reaction",
                self.guild,
                self.config,
                self.invoker_id,
                title="Reaction Cooldown",
            )
        )

    @discord.ui.button(label="Set VC Cooldown", style=discord.ButtonStyle.primary, row=0)
    async def btn_vc_cd(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            CooldownModal(
                self.bot,
                "vc",
                self.guild,
                self.config,
                self.invoker_id,
                title="VC Cooldown",
            )
        )

    @discord.ui.button(label="Back to Main Menu", style=discord.ButtonStyle.secondary, row=1)
    async def btn_back(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.edit_message(
            content="🔓 Welcome to the S.I.L.K. Level System Dashboard.",
            view=self.parent_view,
        )
