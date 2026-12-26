import discord
from discord import app_commands
from discord.ext import commands

from cogs.brain._utils.client import get_client, get_response


class Translate(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        get_client()

    @app_commands.command(name="translate", description="Translate text into a target language.")
    async def translate(self, interaction: discord.Interaction, language: str, text: str):
        await interaction.response.defer(thinking=True)
        prompt = f"Translate the following text into {language}:\n\n{text}"
        response_text = await get_response(prompt)

        embed = discord.Embed(
            title=f"🌐 Translate to {language}",
            description=response_text,
            color=discord.Color.teal(),
        )
        await interaction.followup.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Translate(bot))
