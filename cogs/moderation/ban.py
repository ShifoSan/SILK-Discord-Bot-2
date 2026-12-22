import discord
from discord import app_commands
from discord.ext import commands

from cogs.moderation._utils.helpers import check_hierarchy


class Ban(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ban", description="Ban a user from the server")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.describe(user="The user to ban", reason="The reason for the ban")
    async def ban(self, interaction: discord.Interaction, user: discord.Member, reason: str = None):
        if not await check_hierarchy(interaction, user):
            return

        try:
            await user.ban(reason=reason)

            embed = discord.Embed(
                title="🔨 User Banned",
                description=f"{user.mention} has been banned.",
                color=discord.Color.red()
            )
            if reason:
                embed.add_field(name="Reason", value=reason)

            await interaction.response.send_message(embed=embed)

        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to ban this user.", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.response.send_message(f"❌ An error occurred: {e}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Ban(bot))
