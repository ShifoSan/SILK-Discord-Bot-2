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

_MAX_SHOWN_CHANNELS = 10


class SpamLengthModal(ui.Modal, title="Spam Filter Length"):
    length_input = ui.TextInput(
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
        source_view: "SpamFiltersView | None" = None,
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
        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"spam_min_length": length},
        )
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update minimum message length.",
                ephemeral=True,
            )
            return

        self.config["spam_min_length"] = length
        if self.source_view is not None:
            await self.source_view.refresh_view(
                interaction,
                SpamFiltersView(self.bot, self.guild, self.config, self.invoker_id),
            )
        await interaction.followup.send(
            f"✅ Minimum message length set to **{length} characters**.",
            ephemeral=True,
        )


class SpamFiltersView(AdminConfigView):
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

        min_length = config.get("spam_min_length", 5)
        blacklist = list(config.get("spam_channels_blacklist") or [])
        count = len(blacklist)
        if count == 0:
            channels_text = "None"
        else:
            shown = ", ".join(f"<#{cid}>" for cid in blacklist[:_MAX_SHOWN_CHANNELS])
            extra = count - _MAX_SHOWN_CHANNELS
            channels_text = f"{shown} (+{extra} more)" if extra > 0 else shown

        self._channel_select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Toggle Blacklisted Channel...",
        )
        self._channel_select.callback = self._on_select_channel

        btn_length = ui.Button(label="Set Min Length", style=discord.ButtonStyle.primary)
        btn_length.callback = self._on_set_length

        btn_back = ui.Button(label="Back", style=discord.ButtonStyle.secondary)
        btn_back.callback = self._on_back

        container = build_card_container(
            title="🛡️ Spam Filters",
            body=(
                f"**Min Message Length:** {min_length} characters\n"
                f"**Blacklisted Channels ({count}):** {channels_text}"
            ),
            footer=f"{getattr(guild, 'name', 'Server')} • Toggle excluded channels or set minimum length.",
            accent_color=COLOR_INFO,
            thumbnail_url=guild_icon_url(guild),
            rows=[
                ui.ActionRow(self._channel_select),
                ui.ActionRow(btn_length, btn_back),
            ],
        )
        self.add_item(container)

    async def _on_select_channel(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        channel = self._channel_select.values[0]
        blacklist = list(self.config.get("spam_channels_blacklist") or [])
        if channel.id in blacklist:
            blacklist = [cid for cid in blacklist if cid != channel.id]
            msg = f"✅ Removed {channel.mention} from blacklist."
        else:
            blacklist.append(channel.id)
            msg = f"✅ Added {channel.mention} to blacklist."

        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"spam_channels_blacklist": blacklist},
        )
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update channel blacklist.",
                ephemeral=True,
            )
            return

        self.config["spam_channels_blacklist"] = blacklist
        await self.swap_view(
            interaction,
            SpamFiltersView(self.bot, self.guild, self.config, self.invoker_id),
        )
        await interaction.followup.send(msg, ephemeral=True)

    async def _on_set_length(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            SpamLengthModal(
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
