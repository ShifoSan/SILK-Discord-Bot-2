import discord
from discord import app_commands
from discord.ext import commands


class Unban(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="unban", description="Unban a user by their ID")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.describe(user_id="The ID of the user to unban")
    async def unban(self, interaction: discord.Interaction, user_id: str):
        try:
            try:
                user_int = int(user_id)
            except ValueError:
                await interaction.response.send_message("❌ Invalid User ID format.", ephemeral=True)
                return

            user_obj = discord.Object(id=user_int)

            user_name = user_id
            try:
                fetched_user = await self.bot.fetch_user(user_int)
                user_name = f"{fetched_user.name} ({fetched_user.id})"
            except:
                pass

            await interaction.guild.unban(user_obj)

            embed = discord.Embed(
                title="✅ User Unbanned",
                description=f"**{user_name}** has been unbanned.",
                color=discord.Color.green()
            )
            await interaction.response.send_message(embed=embed)

        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to unban users.", ephemeral=True)
        except discord.HTTPException as e:
            await interaction.response.send_message(f"❌ An error occurred (User might not be banned): {e}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Unban(bot))
