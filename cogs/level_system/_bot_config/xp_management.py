import discord
from discord import ui

from cogs.level_system._utils import database
from cogs.level_system._utils.math import MAX_LEVEL, MAX_XP, level_from_xp, xp_for_level
from .base import (
    COLOR_INFO,
    AdminConfigView,
    build_card_container,
    check_modal_admin,
    guild_icon_url,
)


class XPModal(ui.Modal):
    def __init__(
        self,
        bot: discord.Client,
        action: str,
        guild: discord.Guild,
        user: discord.abc.User,
        invoker_id: int,
        title: str = "Manage XP",
        config: dict | None = None,
        source_view: "XPManagementView | None" = None,
    ) -> None:
        super().__init__(title=title)
        self.bot = bot
        self.action = action
        self.guild = guild
        self.user = user
        self.invoker_id = invoker_id
        self.config = config
        self.source_view = source_view

        self.input_val = ui.TextInput(
            label="Enter Amount",
            style=discord.TextStyle.short,
            placeholder="e.g. 500",
            required=True,
        )
        self.add_item(self.input_val)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await check_modal_admin(interaction, self.invoker_id):
            return
        if self.action not in {"add_xp", "rem_xp", "set_xp", "set_level"}:
            await interaction.response.send_message("❌ Invalid XP action.", ephemeral=True)
            return

        try:
            val = int(self.input_val.value.strip())
            if val < 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid non-negative integer.",
                ephemeral=True,
            )
            return

        if self.action == "set_level":
            if val > MAX_LEVEL:
                await interaction.response.send_message(
                    f"❌ Level must be between 0 and {MAX_LEVEL:,}.",
                    ephemeral=True,
                )
                return
        elif val > MAX_XP:
            await interaction.response.send_message(
                f"❌ XP amount must be between 0 and {MAX_XP:,}.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        if self.action == "set_level":
            new_xp = xp_for_level(val)
            new_level = val
            msg = f"✅ Set {self.user.mention} to Level {new_level} (XP: {new_xp:,})."
        elif self.action == "set_xp":
            new_xp = max(0, val)
            new_level = level_from_xp(new_xp)
            msg = f"✅ Set {self.user.mention}'s total XP to {new_xp:,} (Level {new_level})."
        else:
            user_data = await database.get_user_data(self.bot, self.guild.id, self.user.id)
            current_xp = user_data.get("xp", 0)
            if self.action == "add_xp":
                upper_bound = MAX_XP if current_xp <= MAX_XP else xp_for_level(MAX_LEVEL)
                new_xp = min(upper_bound, max(0, current_xp + val))
                new_level = level_from_xp(new_xp)
                msg = f"✅ Added {val:,} XP to {self.user.mention} (Total: {new_xp:,}, Level {new_level})."
            else:
                new_xp = max(0, current_xp - val)
                new_level = level_from_xp(new_xp)
                msg = f"✅ Removed {val:,} XP from {self.user.mention} (Total: {new_xp:,}, Level {new_level})."

        ok = await database.save_user_data(
            self.bot,
            self.guild.id,
            self.user.id,
            {"xp": new_xp, "level": new_level},
        )
        if not ok:
            await interaction.followup.send(
                f"⚠️ Database unavailable — failed to update data for {self.user.mention}.",
                ephemeral=True,
            )
            return

        if self.source_view is not None:
            cfg = self.config if self.config is not None else self.source_view.config
            await self.source_view.refresh_view(
                interaction,
                XPManagementView(
                    self.bot,
                    self.guild,
                    cfg,
                    self.invoker_id,
                    selected_user=self.user,
                ),
            )
        await interaction.followup.send(msg, ephemeral=True)


class XPManagementView(AdminConfigView):
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        selected_user: discord.abc.User | None = None,
    ) -> None:
        super().__init__(invoker_id, timeout=600.0)
        self.bot = bot
        self.guild = guild
        self.config = config
        self.selected_user = selected_user

        if selected_user is not None:
            body = (
                f"Selected User: {selected_user.mention} (`{selected_user.id}`)\n"
                "Use the buttons below to modify their XP or level."
            )
        else:
            body = (
                "Selected User: *None*\n"
                "Select a non-bot user below to manage their XP or level."
            )

        self.user_select = ui.UserSelect(placeholder="Select User...")
        self.user_select.callback = self._on_user_select

        add_btn = ui.Button(label="Add XP", style=discord.ButtonStyle.success)
        add_btn.callback = self._on_add_xp

        rem_btn = ui.Button(label="Remove XP", style=discord.ButtonStyle.danger)
        rem_btn.callback = self._on_rem_xp

        set_xp_btn = ui.Button(label="Set XP", style=discord.ButtonStyle.primary)
        set_xp_btn.callback = self._on_set_xp

        set_lvl_btn = ui.Button(label="Set Level", style=discord.ButtonStyle.primary)
        set_lvl_btn.callback = self._on_set_level

        reset_btn = ui.Button(label="Reset User", style=discord.ButtonStyle.danger)
        reset_btn.callback = self._on_reset

        back_btn = ui.Button(label="Back", style=discord.ButtonStyle.secondary)
        back_btn.callback = self._on_back

        self.add_item(
            build_card_container(
                title="XP Management",
                body=body,
                footer="Level System Config • XP Management",
                accent_color=COLOR_INFO,
                thumbnail_url=guild_icon_url(guild),
                rows=[
                    ui.ActionRow(self.user_select),
                    ui.ActionRow(add_btn, rem_btn, set_xp_btn, set_lvl_btn),
                    ui.ActionRow(reset_btn, back_btn),
                ],
            )
        )

    async def _on_user_select(self, interaction: discord.Interaction) -> None:
        selected = self.user_select.values[0]
        if selected.bot:
            await interaction.response.send_message(
                "❌ Bots do not earn XP and cannot be managed here.",
                ephemeral=True,
            )
            return

        self.selected_user = selected
        await self.swap_view(
            interaction,
            XPManagementView(
                self.bot,
                self.guild,
                self.config,
                self.invoker_id,
                selected_user=selected,
            ),
        )

    async def _open_modal(
        self,
        interaction: discord.Interaction,
        action: str,
        title: str,
    ) -> None:
        if self.selected_user is None:
            await interaction.response.send_message(
                "❌ Please select a user first.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            XPModal(
                self.bot,
                action,
                self.guild,
                self.selected_user,
                self.invoker_id,
                title=title,
                config=self.config,
                source_view=self,
            )
        )

    async def _on_add_xp(self, interaction: discord.Interaction) -> None:
        await self._open_modal(interaction, "add_xp", "Add XP")

    async def _on_rem_xp(self, interaction: discord.Interaction) -> None:
        await self._open_modal(interaction, "rem_xp", "Remove XP")

    async def _on_set_xp(self, interaction: discord.Interaction) -> None:
        await self._open_modal(interaction, "set_xp", "Set Total XP")

    async def _on_set_level(self, interaction: discord.Interaction) -> None:
        await self._open_modal(interaction, "set_level", "Set Custom Level")

    async def _on_reset(self, interaction: discord.Interaction) -> None:
        if self.selected_user is None:
            await interaction.response.send_message(
                "❌ Please select a user first.",
                ephemeral=True,
            )
            return

        user = self.selected_user
        await interaction.response.defer(ephemeral=True)
        ok = await database.save_user_data(
            self.bot,
            self.guild.id,
            user.id,
            {
                "xp": 0,
                "vc_xp": 0,
                "level": 0,
                "last_text_xp": None,
                "last_reaction_xp": None,
                "last_vc_join": None,
            },
        )
        if not ok:
            await interaction.followup.send(
                f"⚠️ Database unavailable — failed to reset data for {user.mention}.",
                ephemeral=True,
            )
            return

        core_cog = self.bot.get_cog("LevelSystemCore")
        if core_cog is not None and hasattr(core_cog, "clear_user_cooldowns"):
            core_cog.clear_user_cooldowns(self.guild.id, user.id)

        await self.swap_view(
            interaction,
            XPManagementView(
                self.bot,
                self.guild,
                self.config,
                self.invoker_id,
                selected_user=user,
            ),
        )
        await interaction.followup.send(
            f"✅ Reset data for {user.mention}.",
            ephemeral=True,
        )

    async def _on_back(self, interaction: discord.Interaction) -> None:
        from cogs.level_system._bot_config.main_menu import DashboardView

        await self.swap_view(
            interaction,
            DashboardView(self.bot, self.guild, self.config, self.invoker_id),
        )
