import discord
from discord import app_commands
from discord.ext import commands

from cogs.moderation._utils.helpers import check_hierarchy


class Kick(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="kick", description="Kick a user from the server")
    @app_commands.checks.has_permissions(kick_members=True)
    @app_commands.describe(user="The user to kick", reason="The reason for the kick")
    async def kick(self, interaction: discord.Interaction, user: discord.Member, reason: str = None):
        if not await check_hierarchy(interaction, user):
            return

        try:
            await user.kick(reason=reason)

            embed = discord.Embed(
                title="👢 User Kicked",
                description=f"{user.mention} has been kicked.",
                color=discord.Color.red()
            )
            if reason:
                embed.add_field(name="Reason", value=reason)

            await interaction.response.send_message(embed=embed)

        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to kick this user.", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.response.send_message(f"❌ An error occurred: {e}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Kick(bot))
