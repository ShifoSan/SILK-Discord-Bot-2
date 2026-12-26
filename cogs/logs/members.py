import discord
from datetime import datetime, timezone

from cogs.logs.utils import get_executor, safe_code


async def log_member_update(before, after):
    if before.nick == after.nick:
        return None

    now = datetime.now(timezone.utc)
    executor = await get_executor(
        after.guild,
        discord.AuditLogAction.member_update,
        after.id,
        change_keys=("nick",),
    )

    before_nick = f"`{safe_code(before.nick)}`" if before.nick else "None"
    after_nick = f"`{safe_code(after.nick)}`" if after.nick else "None"

    embed = discord.Embed(
        title="Member Updated",
        description=f"**Member:** {after.mention} (`{safe_code(after.name)}`)",
        color=0xf1c40f,
        timestamp=now
    )

    embed.add_field(name="Changes", value=f"**Nickname:** {before_nick} -> {after_nick}", inline=False)

    if executor:
        embed.add_field(name="Executed by", value=f"{executor.mention} (`{executor.id}`)", inline=False)
    else:
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
    embed.set_footer(text=f"ID: {after.id}")
    return embed

