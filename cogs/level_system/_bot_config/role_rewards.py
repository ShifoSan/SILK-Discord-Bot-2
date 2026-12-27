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

MAX_REWARDS_BODY_CHARS = 3000


def _sorted_role_rewards(config: dict) -> list[tuple[int, int]]:
    raw = config.get("role_rewards") or {}
    entries: list[tuple[int, int]] = []
    for key, role_id in raw.items():
        if isinstance(key, bool):
            continue
        try:
            level = int(key)
        except (TypeError, ValueError):
            continue
        if level >= 1:
            entries.append((level, role_id))
    entries.sort(key=lambda item: item[0])
    return entries


def _format_rewards_body(config: dict) -> str:
    entries = _sorted_role_rewards(config)
    if not entries:
        return "No role rewards configured yet."

    lines: list[str] = []
    used = 0
    for idx, (level, role_id) in enumerate(entries):
        line = f"• Level {level} -> <@&{role_id}>"
        extra = len(line) + (1 if lines else 0)
        if lines and used + extra > MAX_REWARDS_BODY_CHARS:
            remaining = len(entries) - idx
            lines.append(f"… and {remaining} more")
            break
        lines.append(line)
        used += extra
    return "\n".join(lines)


class MapRoleModal(ui.Modal, title="Map Role Reward"):
    level_input = ui.TextInput(
        label="Enter Level",
        style=discord.TextStyle.short,
        placeholder="e.g. 15",
        required=True,
    )

    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        source_view: "RoleRewardsView | None" = None,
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
            level = int(self.level_input.value.strip())
            if level < 1:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid positive integer for the level.",
                ephemeral=True,
            )
            return

        view = RoleSelectView(self.bot, self.guild, self.config, self.invoker_id, level)
        if self.source_view is not None and not self.source_view.is_finished():
            await self.source_view.swap_view(interaction, view)
            return

        await interaction.response.defer(ephemeral=True)
        msg = await interaction.followup.send(view=view, ephemeral=True, wait=True)
        view.message = msg


class RoleSelectView(AdminConfigView):
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        level: int,
    ) -> None:
        super().__init__(invoker_id, timeout=600.0)
        self.bot = bot
        self.guild = guild
        self.config = config
        self.level = level

        self.role_select = ui.RoleSelect(placeholder="Select Role to award...")
        self.role_select.callback = self._on_role_select

        back_btn = ui.Button(label="Back to Rewards", style=discord.ButtonStyle.secondary)
        back_btn.callback = self._on_back

        self.add_item(
            build_card_container(
                title="Select Role Reward",
                body=f"Select the role to award at **Level {level}**.",
                footer="Level System Config • Role Rewards",
                accent_color=COLOR_INFO,
                thumbnail_url=guild_icon_url(guild),
                rows=[ui.ActionRow(self.role_select), ui.ActionRow(back_btn)],
            )
        )

    async def _on_role_select(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        role = self.role_select.values[0]

        bot_member = self.guild.me
        if bot_member is None:
            await interaction.followup.send(
                "❌ Could not verify my role hierarchy in this server.",
                ephemeral=True,
            )
            return

        if role.is_default():
            await interaction.followup.send(
                "❌ You cannot assign the @everyone role as a reward.",
                ephemeral=True,
            )
            return

        if role.managed:
            await interaction.followup.send(
                "❌ I cannot assign a managed or integration role as a reward.",
                ephemeral=True,
            )
            return

        if role >= bot_member.top_role:
            await interaction.followup.send(
                "❌ I cannot assign that role because it is higher than or equal to my top role.",
                ephemeral=True,
            )
            return

        existing = dict(self.config.get("role_rewards") or {})
        updated_rewards = {**existing, str(self.level): role.id}
        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"role_rewards": updated_rewards},
        )
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to save role reward.",
                ephemeral=True,
            )
            return

        self.config["role_rewards"] = updated_rewards
        await self.swap_view(
            interaction,
            RoleRewardsView(self.bot, self.guild, self.config, self.invoker_id),
        )
        await interaction.followup.send(
            f"✅ Mapped Level {self.level} to {role.mention}.",
            ephemeral=True,
        )

    async def _on_back(self, interaction: discord.Interaction) -> None:
        await self.swap_view(
            interaction,
            RoleRewardsView(self.bot, self.guild, self.config, self.invoker_id),
        )


class RemoveRoleModal(ui.Modal, title="Remove Role Reward"):
    level_input = ui.TextInput(
        label="Enter Level to Remove",
        style=discord.TextStyle.short,
        placeholder="e.g. 15",
        required=True,
    )

    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        invoker_id: int,
        source_view: "RoleRewardsView | None" = None,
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

        level_str = self.level_input.value.strip()
        try:
            level = int(level_str)
            if level < 1:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid positive integer for the level.",
                ephemeral=True,
            )
            return

        updated_rewards = dict(self.config.get("role_rewards") or {})
        removed = False
        for candidate in (str(level), level_str):
            if candidate in updated_rewards:
                del updated_rewards[candidate]
                removed = True
        if not removed:
            await interaction.response.send_message(
                f"❌ No role reward found for Level {level}.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        ok = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"role_rewards": updated_rewards},
        )
        if not ok:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to remove role reward.",
                ephemeral=True,
            )
            return

        self.config["role_rewards"] = updated_rewards
        if self.source_view is not None:
            await self.source_view.refresh_view(
                interaction,
                RoleRewardsView(self.bot, self.guild, self.config, self.invoker_id),
            )
        await interaction.followup.send(
            f"✅ Removed role reward for Level {level}.",
            ephemeral=True,
        )


class RoleRewardsView(AdminConfigView):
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

        add_btn = ui.Button(label="Add Reward", style=discord.ButtonStyle.success)
        add_btn.callback = self._on_add

        remove_btn = ui.Button(label="Remove Reward", style=discord.ButtonStyle.danger)
        remove_btn.callback = self._on_remove

        back_btn = ui.Button(label="Back", style=discord.ButtonStyle.secondary)
        back_btn.callback = self._on_back

        self.add_item(
            build_card_container(
                title="Role Rewards",
                body=_format_rewards_body(config),
                footer="Level System Config • Role Rewards",
                accent_color=COLOR_INFO,
                thumbnail_url=guild_icon_url(guild),
                rows=[ui.ActionRow(add_btn, remove_btn, back_btn)],
            )
        )

    async def _on_add(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            MapRoleModal(self.bot, self.guild, self.config, self.invoker_id, source_view=self)
        )

    async def _on_remove(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            RemoveRoleModal(self.bot, self.guild, self.config, self.invoker_id, source_view=self)
        )

    async def _on_back(self, interaction: discord.Interaction) -> None:
        from cogs.level_system._bot_config.main_menu import DashboardView

        await self.swap_view(
            interaction,
            DashboardView(self.bot, self.guild, self.config, self.invoker_id),
        )
