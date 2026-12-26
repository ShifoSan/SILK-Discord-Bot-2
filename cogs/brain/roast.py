import discord
from discord import app_commands
from discord.ext import commands

from cogs.brain._utils.client import get_client, get_response


class Roast(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        get_client()

    @app_commands.command(name="roast", description="Roast a user. brutally.")
    async def roast(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(thinking=True)
        prompt = (
            f"Write a creative, funny, lighthearted but sharp roast targeting a user named {user.display_name}. "
            "Make it specific if you can guess, but mostly generic funny insults."
        )
        response_text = await get_response(prompt)

        embed = discord.Embed(
            title=f"🔥 Roast of {user.display_name}",
            description=response_text,
            color=discord.Color.red(),
        )
        await interaction.followup.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Roast(bot))
