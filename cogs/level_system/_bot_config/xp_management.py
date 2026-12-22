import discord

from cogs.level_system._utils import database
from cogs.level_system._utils.math import MAX_LEVEL, MAX_XP, level_from_xp, xp_for_level
from .base import AdminConfigView, check_modal_admin


class XPModal(discord.ui.Modal):
    def __init__(
        self,
        bot: discord.Client,
        action: str,
        guild: discord.Guild,
        user: discord.abc.User,
        invoker_id: int,
        title: str = "Manage XP",
    ) -> None:
        super().__init__(title=title)
        self.bot = bot
        self.action = action
        self.guild = guild
        self.user = user
        self.invoker_id = invoker_id

        self.input_val = discord.ui.TextInput(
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
        except ValueError:
            await interaction.response.send_message(
                "❌ Please enter a valid non-negative integer.",
                ephemeral=True,
            )
            return

        if self.action == "set_level":
            if not (0 <= val <= MAX_LEVEL):
                await interaction.response.send_message(
                    f"❌ Level must be between 0 and {MAX_LEVEL:,}.",
                    ephemeral=True,
                )
                return
        elif not (0 <= val <= MAX_XP):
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
                new_xp = max(0, current_xp + val)
                msg = f"✅ Added {val:,} XP to {self.user.mention} (Total: {new_xp:,}, Level {level_from_xp(new_xp)})."
            else:
                new_xp = max(0, current_xp - val)
                msg = f"✅ Removed {val:,} XP from {self.user.mention} (Total: {new_xp:,}, Level {level_from_xp(new_xp)})."
            new_level = level_from_xp(new_xp)

        saved = await database.save_user_data(
            self.bot,
            self.guild.id,
            self.user.id,
            {"xp": new_xp, "level": new_level},
        )
        if not saved:
            await interaction.followup.send(
                f"⚠️ Database unavailable — failed to update data for {self.user.mention}.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(msg, ephemeral=True)


class XPManagementView(AdminConfigView):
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
        self.selected_user: discord.abc.User | None = None

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select User...", row=0)
    async def select_user(
        self,
        interaction: discord.Interaction,
        select: discord.ui.UserSelect,
    ) -> None:
        self.selected_user = select.values[0]
        await interaction.response.send_message(
            f"Selected {self.selected_user.mention}. Use buttons below to modify their data.",
            ephemeral=True,
        )

    @discord.ui.button(label="Add XP", style=discord.ButtonStyle.success, row=1)
    async def btn_add_xp(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self.selected_user:
            await interaction.response.send_message("Please select a user first.", ephemeral=True)
            return
        await interaction.response.send_modal(
            XPModal(
                self.bot,
                "add_xp",
                self.guild,
                self.selected_user,
                self.invoker_id,
                title="Add XP",
            )
        )

    @discord.ui.button(label="Remove XP", style=discord.ButtonStyle.danger, row=1)
    async def btn_rem_xp(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self.selected_user:
            await interaction.response.send_message("Please select a user first.", ephemeral=True)
            return
        await interaction.response.send_modal(
            XPModal(
                self.bot,
                "rem_xp",
                self.guild,
                self.selected_user,
                self.invoker_id,
                title="Remove XP",
            )
        )

    @discord.ui.button(label="Set Total XP", style=discord.ButtonStyle.primary, row=1)
    async def btn_set_xp(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self.selected_user:
            await interaction.response.send_message("Please select a user first.", ephemeral=True)
            return
        await interaction.response.send_modal(
            XPModal(
                self.bot,
                "set_xp",
                self.guild,
                self.selected_user,
                self.invoker_id,
                title="Set Total XP",
            )
        )

    @discord.ui.button(label="Set Custom Level", style=discord.ButtonStyle.primary, row=1)
    async def btn_set_level(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self.selected_user:
            await interaction.response.send_message("Please select a user first.", ephemeral=True)
            return
        await interaction.response.send_modal(
            XPModal(
                self.bot,
                "set_level",
                self.guild,
                self.selected_user,
                self.invoker_id,
                title="Set Custom Level",
            )
        )

    @discord.ui.button(label="Reset User Data", style=discord.ButtonStyle.danger, row=2)
    async def btn_reset(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self.selected_user:
            await interaction.response.send_message("Please select a user first.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        saved = await database.save_user_data(
            self.bot,
            self.guild.id,
            self.selected_user.id,
            {
                "xp": 0,
                "vc_xp": 0,
                "level": 0,
                "last_text_xp": None,
                "last_reaction_xp": None,
                "last_vc_join": None,
            },
        )
        if not saved:
            await interaction.followup.send(
                f"⚠️ Database unavailable — failed to reset data for {self.selected_user.mention}.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"✅ Reset data for {self.selected_user.mention}.",
            ephemeral=True,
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
