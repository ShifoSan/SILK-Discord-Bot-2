import hmac
import os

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


def _build_dashboard_summary(config: dict) -> str:
    min_xp = config.get("text_min_xp", 15)
    max_xp = config.get("text_max_xp", 25)
    text_cd = config.get("text_cooldown", 60)
    reaction_cd = config.get("reaction_cooldown", 60)
    vc_enabled = "Enabled" if config.get("vc_xp_enabled", True) else "Disabled"
    vc_rate = config.get("vc_xp_per_minute", 5)
    min_len = config.get("spam_min_length", 5)
    blacklisted = len(config.get("spam_channels_blacklist") or [])
    roles_count = len(config.get("role_rewards") or {})
    channel_id = config.get("level_up_channel")
    thread_id = config.get("level_up_thread_id")
    channel_label = f"<#{channel_id}>" if channel_id else "Not set"
    thread_label = f"<#{thread_id}>" if thread_id else "None"

    return (
        f"**Text XP:** `{min_xp}–{max_xp}` · **Cooldown:** `{text_cd}s`\n"
        f"**Reaction Cooldown:** `{reaction_cd}s`\n"
        f"**Voice XP:** {vc_enabled} (`{vc_rate}` XP/min)\n"
        f"**Spam Filters:** Min length `{min_len}` · Blacklisted channels: `{blacklisted}`\n"
        f"**Role Rewards:** `{roles_count}` configured\n"
        f"**Level-Up Channel:** {channel_label}\n"
        f"**Level-Up Thread:** {thread_label}"
    )


class DashboardView(AdminConfigView):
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

        self.channel_select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Select Level-Up Channel...",
        )
        self.channel_select.callback = self._on_channel_select

        cooldowns_btn = ui.Button(label="Cooldowns", style=discord.ButtonStyle.primary)
        cooldowns_btn.callback = self._on_cooldowns
        vc_btn = ui.Button(label="VC Settings", style=discord.ButtonStyle.primary)
        vc_btn.callback = self._on_vc
        spam_btn = ui.Button(label="Spam Filters", style=discord.ButtonStyle.primary)
        spam_btn.callback = self._on_spam
        roles_btn = ui.Button(label="Role Rewards", style=discord.ButtonStyle.primary)
        roles_btn.callback = self._on_roles

        xp_btn = ui.Button(label="XP Management", style=discord.ButtonStyle.primary)
        xp_btn.callback = self._on_xp
        thread_btn = ui.Button(label="Set Thread", style=discord.ButtonStyle.secondary)
        thread_btn.callback = self._on_set_thread

        self.add_item(
            build_card_container(
                title="S.I.L.K. Level System Dashboard",
                body=_build_dashboard_summary(config),
                footer="Select a channel or open a settings module below · Times out after 10 minutes",
                accent_color=COLOR_INFO,
                thumbnail_url=guild_icon_url(guild),
                rows=[
                    ui.ActionRow(self.channel_select),
                    ui.ActionRow(cooldowns_btn, vc_btn, spam_btn, roles_btn),
                    ui.ActionRow(xp_btn, thread_btn),
                ],
            )
        )

    async def _on_channel_select(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        channel = self.channel_select.values[0]
        updates = {"level_up_channel": channel.id, "level_up_thread_id": None}
        ok = await database.update_guild_config(self.bot, self.guild.id, updates)
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to update Level-Up Channel.",
                ephemeral=True,
            )
            return

        had_thread = bool(self.config.get("level_up_thread_id"))
        self.config["level_up_channel"] = channel.id
        self.config["level_up_thread_id"] = None
        await self.swap_view(
            interaction,
            DashboardView(self.bot, self.guild, self.config, self.invoker_id),
        )
        suffix = " Previous thread override cleared." if had_thread else ""
        await interaction.followup.send(
            f"✅ Level-up messages will now be sent to {channel.mention}.{suffix}",
            ephemeral=True,
        )

    async def _on_set_thread(self, interaction: discord.Interaction) -> None:
        if not self.config.get("level_up_channel"):
            await interaction.response.send_message(
                "❌ Please select a Level-Up Channel first!",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            ThreadNameModal(
                self.bot,
                self.guild,
                self.config,
                self.invoker_id,
                source_view=self,
            )
        )

    async def _on_cooldowns(self, interaction: discord.Interaction) -> None:
        from .cooldown_settings import CooldownSettingsView

        await self.swap_view(
            interaction,
            CooldownSettingsView(self.bot, self.guild, self.config, self.invoker_id),
        )

    async def _on_vc(self, interaction: discord.Interaction) -> None:
        from .vc_settings import VCSettingsView

        await self.swap_view(
            interaction,
            VCSettingsView(self.bot, self.guild, self.config, self.invoker_id),
        )

    async def _on_spam(self, interaction: discord.Interaction) -> None:
        from .spam_filters import SpamFiltersView

        await self.swap_view(
            interaction,
            SpamFiltersView(self.bot, self.guild, self.config, self.invoker_id),
        )

    async def _on_roles(self, interaction: discord.Interaction) -> None:
        from .role_rewards import RoleRewardsView

        await self.swap_view(
            interaction,
            RoleRewardsView(self.bot, self.guild, self.config, self.invoker_id),
        )

    async def _on_xp(self, interaction: discord.Interaction) -> None:
        from .xp_management import XPManagementView

        await self.swap_view(
            interaction,
            XPManagementView(self.bot, self.guild, self.config, self.invoker_id),
        )


class ThreadNameModal(ui.Modal, title="Set Level-Up Thread"):
    thread_name = ui.TextInput(
        label="Thread Name",
        style=discord.TextStyle.short,
        placeholder="e.g. Level Ups!",
        required=True,
        max_length=100,
    )

    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        source_view: DashboardView | None = None,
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

        channel_id = self.config.get("level_up_channel")
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "❌ The configured Level-Up Channel is missing or is not a text channel.",
                ephemeral=True,
            )
            return

        bot_member = self.guild.me
        if bot_member is None or not channel.permissions_for(bot_member).create_public_threads:
            await interaction.response.send_message(
                "❌ I do not have permission to create public threads in that channel.",
                ephemeral=True,
            )
            return

        clean_name = self.thread_name.value.strip()
        if not clean_name:
            await interaction.response.send_message(
                "❌ Thread name cannot be empty.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            thread = await channel.create_thread(
                name=clean_name,
                type=discord.ChannelType.public_thread,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I do not have permission to create threads in that channel.",
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                f"❌ Failed to create thread: {exc}",
                ephemeral=True,
            )
            return

        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"level_up_thread_id": thread.id},
        )
        if not ok:
            await interaction.followup.send(
                f"⚠️ Created {thread.mention}, but the database failed to save the setting.",
                ephemeral=True,
            )
            return

        self.config["level_up_thread_id"] = thread.id
        if self.source_view is not None:
            await self.source_view.refresh_view(
                interaction,
                DashboardView(self.bot, self.guild, self.config, self.invoker_id),
            )
        await interaction.followup.send(
            f"✅ Level-up messages will now be sent to {thread.mention}.",
            ephemeral=True,
        )


class ConfigPasswordModal(ui.Modal, title="Admin Authentication"):
    password = ui.TextInput(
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
        msg = await interaction.followup.send(view=view, ephemeral=True, wait=True)
        view.message = msg
