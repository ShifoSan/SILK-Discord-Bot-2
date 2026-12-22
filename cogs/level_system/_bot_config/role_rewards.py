import discord

from cogs.level_system._utils import database
from .base import AdminConfigView, check_modal_admin


class MapRoleModal(discord.ui.Modal, title="Map Role Reward"):
    level_input = discord.ui.TextInput(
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
            level = int(self.level_input.value.strip())
            if level <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid positive integer for the level.",
                ephemeral=True,
            )
            return

        view = RoleSelectView(self.bot, self.guild, self.config, level, self.invoker_id)
        await interaction.response.send_message(
            f"Selected Level {level}. Please select the role to map to it.",
            view=view,
            ephemeral=True,
        )


class RoleSelectView(AdminConfigView):
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        config: dict,
        level: int,
        invoker_id: int,
    ) -> None:
        super().__init__(invoker_id, timeout=600)
        self.bot = bot
        self.guild = guild
        self.config = config
        self.level = level

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Select Role to award...", row=0)
    async def select_role(
        self,
        interaction: discord.Interaction,
        select: discord.ui.RoleSelect,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        role = select.values[0]

        bot_member = self.guild.me
        if bot_member is None and self.bot.user is not None:
            bot_member = self.guild.get_member(self.bot.user.id)
        if bot_member is None:
            await interaction.followup.send(
                "❌ Could not verify my role hierarchy in this server.",
                ephemeral=True,
            )
            return

        if role.position >= bot_member.top_role.position:
            await interaction.followup.send(
                "❌ I cannot assign that role because it is higher or equal to my own top role.",
                ephemeral=True,
            )
            return

        updated = dict(self.config.setdefault("role_rewards", {}))
        updated[str(self.level)] = role.id
        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"role_rewards": updated},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to save role reward.",
                ephemeral=True,
            )
            return

        self.config["role_rewards"] = updated
        await interaction.followup.send(
            f"✅ Mapped Level {self.level} to {role.mention}.",
            ephemeral=True,
        )


class RemoveRoleModal(discord.ui.Modal, title="Remove Role Reward"):
    level_input = discord.ui.TextInput(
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
        level_str = self.level_input.value.strip()

        role_rewards = self.config.setdefault("role_rewards", {})
        if level_str not in role_rewards:
            await interaction.followup.send(
                f"❌ No role reward found for Level {level_str}.",
                ephemeral=True,
            )
            return

        updated = dict(role_rewards)
        del updated[level_str]
        saved = await database.update_guild_config(
            self.bot,
            self.guild.id,
            {"role_rewards": updated},
        )
        if not saved:
            await interaction.followup.send(
                "⚠️ Database unavailable — failed to remove role reward.",
                ephemeral=True,
            )
            return

        self.config["role_rewards"] = updated
        await interaction.followup.send(
            f"✅ Removed role reward for Level {level_str}.",
            ephemeral=True,
        )


class RoleRewardsView(AdminConfigView):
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

    @discord.ui.button(label="Add Role Reward", style=discord.ButtonStyle.success, row=0)
    async def btn_add_reward(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            MapRoleModal(self.bot, self.guild, self.config, self.invoker_id)
        )

    @discord.ui.button(label="Remove Role Reward", style=discord.ButtonStyle.danger, row=0)
    async def btn_remove_reward(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(
            RemoveRoleModal(self.bot, self.guild, self.config, self.invoker_id)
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
