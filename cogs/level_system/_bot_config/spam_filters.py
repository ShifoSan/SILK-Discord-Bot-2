import discord

from cogs.level_system._utils import database
from .base import AdminConfigView, check_modal_admin


class SpamLengthModal(discord.ui.Modal, title="Spam Filter Length"):
    length_input = discord.ui.TextInput(
        label="Minimum Message Length",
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
            length = int(self.length_input.value.strip())
            if length < 0:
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
            {"spam_min_length": length},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update minimum message length.",
                ephemeral=True,
            )
            return

        self.config["spam_min_length"] = length
        await interaction.followup.send(
            f"✅ Minimum message length for XP set to **{length} characters**.",
            ephemeral=True,
        )


class SpamFiltersView(AdminConfigView):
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

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Select Channel to Blacklist...",
        row=0,
    )
    async def select_channel(
        self,
        interaction: discord.Interaction,
        select: discord.ui.ChannelSelect,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel = select.values[0]
        blacklist = list(self.config.get("spam_channels_blacklist", []))

        if channel.id in blacklist:
            blacklist.remove(channel.id)
            msg = f"✅ Removed {channel.mention} from blacklist."
        else:
            blacklist.append(channel.id)
            msg = f"✅ Added {channel.mention} to blacklist."

        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"spam_channels_blacklist": blacklist},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update channel blacklist.",
                ephemeral=True,
            )
            return

        self.config["spam_channels_blacklist"] = blacklist
        await interaction.followup.send(msg, ephemeral=True)

    @discord.ui.button(label="Set Min Message Length", style=discord.ButtonStyle.primary, row=1)
    async def btn_set_length(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            SpamLengthModal(self.bot, self.guild, self.config, self.invoker_id)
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
