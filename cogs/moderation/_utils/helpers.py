import discord


async def check_hierarchy(interaction: discord.Interaction, target: discord.Member) -> bool:
    """Return True if both the invoker and bot outrank target; otherwise send an error embed."""
    user_ok = interaction.user.top_role > target.top_role
    bot_ok = interaction.guild.me.top_role > target.top_role

    if user_ok and bot_ok:
        return True

    embed = discord.Embed(
        description="⛔ You cannot punish this user (Role Hierarchy).",
        color=discord.Color.red()
    )
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)

    return False
