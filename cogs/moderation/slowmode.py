import discord
from discord import app_commands
from discord.ext import commands


class Slowmode(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="slowmode", description="Set the slowmode delay for this channel")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(seconds="Seconds of delay (0 to disable)")
    async def slowmode(self, interaction: discord.Interaction, seconds: int):
        try:
            await interaction.channel.edit(slowmode_delay=seconds)
            await interaction.response.send_message(f"⏱️ Slowmode set to {seconds} seconds.")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to manage channels.", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.response.send_message(f"❌ An error occurred: {e}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Slowmode(bot))
