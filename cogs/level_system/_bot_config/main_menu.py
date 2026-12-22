import hmac
import os

import discord

from cogs.level_system._utils import database
from .base import AdminConfigView, check_modal_admin


class DashboardView(AdminConfigView):
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
    ) -> None:
        super().__init__(invoker_id, timeout=600)
        self.bot = bot
        self.guild = guild
        self.config = config

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Select Level-Up Channel...",
        row=2,
    )
    async def select_level_channel(
        self,
        interaction: discord.Interaction,
        select: discord.ui.ChannelSelect,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel = select.values[0]
        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"level_up_channel": channel.id},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update Level-Up Channel.",
                ephemeral=True,
            )
            return
        self.config["level_up_channel"] = channel.id
        await interaction.followup.send(
            f"✅ Level-up messages will now be sent to {channel.mention}.",
            ephemeral=True,
        )

    @discord.ui.button(label="Set Thread Name", style=discord.ButtonStyle.secondary, row=3)
    async def btn_thread_name(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self.config.get("level_up_channel"):
            await interaction.response.send_message(
                "❌ Please select a Level-Up Channel first!",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            ThreadNameModal(self.bot, self.guild, self.config, self.invoker_id)
        )

    @discord.ui.button(label="Role Rewards", style=discord.ButtonStyle.primary, row=0)
    async def btn_roles(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        from .role_rewards import RoleRewardsView

        await interaction.response.edit_message(
            content="Select a level and role to map.",
            view=RoleRewardsView(self.bot, self.guild, self.config, self, self.invoker_id),
            embed=None,
        )

    @discord.ui.button(label="XP Management", style=discord.ButtonStyle.primary, row=0)
    async def btn_xp(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        from .xp_management import XPManagementView

        await interaction.response.edit_message(
            content="Manage user XP and levels.",
            view=XPManagementView(self.bot, self.guild, self.config, self, self.invoker_id),
            embed=None,
        )

    @discord.ui.button(label="VC Settings", style=discord.ButtonStyle.primary, row=0)
    async def btn_vc(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        from .vc_settings import VCSettingsView

        await interaction.response.edit_message(
            content="Configure Voice Channel XP.",
            view=VCSettingsView(self.bot, self.guild, self.config, self, self.invoker_id),
            embed=None,
        )

    @discord.ui.button(label="Spam Filters", style=discord.ButtonStyle.primary, row=1)
    async def btn_spam(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        from .spam_filters import SpamFiltersView

        await interaction.response.edit_message(
            content="Configure Spam Filters and Blacklists.",
            view=SpamFiltersView(self.bot, self.guild, self.config, self, self.invoker_id),
            embed=None,
        )

    @discord.ui.button(label="Cooldown Settings", style=discord.ButtonStyle.primary, row=1)
    async def btn_cooldowns(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        from .cooldown_settings import CooldownSettingsView

        await interaction.response.edit_message(
            content="Configure XP Cooldowns.",
            view=CooldownSettingsView(self.bot, self.guild, self.config, self, self.invoker_id),
            embed=None,
        )


class ThreadNameModal(discord.ui.Modal, title="Set Level-Up Thread"):
    thread_name = discord.ui.TextInput(
        label="Thread Name",
        style=discord.TextStyle.short,
        placeholder="e.g. Level Ups!",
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
        await interaction.response.defer(ephemeral=True)

        channel_id = self.config.get("level_up_channel")
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if not channel:
            await interaction.followup.send(
                "❌ The configured Level-Up Channel no longer exists.",
                ephemeral=True,
            )
            return

        try:
            thread = await channel.create_thread(
                name=self.thread_name.value,
                type=discord.ChannelType.public_thread,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I do not have permission to create threads in that channel.",
                ephemeral=True,
            )
            return
        except discord.HTTPException as e:
            await interaction.followup.send(
                f"❌ Failed to create thread: {e}",
                ephemeral=True,
            )
            return

        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"level_up_thread_id": thread.id},
        )
        if not saved:
            await interaction.followup.send(
                f"⚠️ Created {thread.mention}, but database is unavailable so the setting was not saved.",
                ephemeral=True,
            )
            return

        self.config["level_up_thread_id"] = thread.id
        await interaction.followup.send(
            f"✅ Level-up messages will now be sent to {thread.mention}.",
            ephemeral=True,
        )


class ConfigPasswordModal(discord.ui.Modal, title="Admin Authentication"):
    password = discord.ui.TextInput(
        label="Enter CONFIG_PASS",
        style=discord.TextStyle.short,
        placeholder="Master Dashboard Password",
        required=True,
    )

    def __init__(self, bot: discord.Client, invoker_id: int) -> None:
        super().__init__()
        self.bot = bot
        self.invoker_id = invoker_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_modal_admin(interaction, self.invoker_id):
            return

        correct_pass = (os.getenv("CONFIG_PASS") or "").strip()
        if not correct_pass:
            await interaction.response.send_message(
                "❌ CONFIG_PASS is not configured. Set it in .env before using the dashboard.",
                ephemeral=True,
            )
            return

        if not hmac.compare_digest(
            self.password.value.encode("utf-8"),
            correct_pass.encode("utf-8"),
        ):
            await interaction.response.send_message("❌ Incorrect password.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        config = await database.get_guild_config(self.bot, interaction.guild_id)
        view = DashboardView(self.bot, interaction.guild, config, self.invoker_id)
        await interaction.followup.send(
            "🔓 Welcome to the S.I.L.K. Level System Dashboard.",
            view=view,
            ephemeral=True,
        )
