import discord
from datetime import datetime, timezone
from cogs.logs.utils import safe_code


def log_voice_event(member, before, after):
    state_changes = []
    if before.mute != after.mute:
        state_changes.append(f"**Server Muted:** {'No → Yes' if after.mute else 'Yes → No'}")
    if before.deaf != after.deaf:
        state_changes.append(f"**Server Deafened:** {'No → Yes' if after.deaf else 'Yes → No'}")
    if before.suppress != after.suppress:
        state_changes.append(f"**Stage Suppressed:** {'No → Yes' if after.suppress else 'Yes → No'}")

    now = datetime.now(timezone.utc)
    member_name = safe_code(member.name)
    embed = None

    # Join
    if before.channel is None and after.channel is not None:
        embed = discord.Embed(
            title="Voice Channel Join",
            description=f"**User:** {member.mention} (`{member_name}`)\n**Channel:** {after.channel.mention} (`{safe_code(after.channel.name)}`)",
            color=0x2ecc71,
            timestamp=now
        )
        if state_changes:
            embed.add_field(name="State Changes", value="\n".join(state_changes), inline=False)
        embed.add_field(name="Executed by", value=f"{member.mention} (`{member.id}`)", inline=False)

    # Leave
    elif before.channel is not None and after.channel is None:
        embed = discord.Embed(
            title="Voice Channel Leave",
            description=f"**User:** {member.mention} (`{member_name}`)\n**Channel:** {before.channel.mention} (`{safe_code(before.channel.name)}`)",
            color=0xe74c3c,
            timestamp=now
        )
        if state_changes:
            embed.add_field(name="State Changes", value="\n".join(state_changes), inline=False)
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    # Move
    elif before.channel is not None and after.channel is not None and before.channel != after.channel:
        embed = discord.Embed(
            title="Voice Channel Move",
            description=f"**User:** {member.mention} (`{member_name}`)",
            color=0xf1c40f,
            timestamp=now
        )
        embed.add_field(name="From", value=f"{before.channel.mention} (`{safe_code(before.channel.name)}`)", inline=False)
        embed.add_field(name="To", value=f"{after.channel.mention} (`{safe_code(after.channel.name)}`)", inline=False)
        if state_changes:
            embed.add_field(name="State Changes", value="\n".join(state_changes), inline=False)
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    # Moderation / Stage state change without channel change
    elif state_changes:
        channel_info = (
            f"{after.channel.mention} (`{safe_code(after.channel.name)}`)"
            if after.channel is not None
            else "None"
        )
        embed = discord.Embed(
            title="Voice State Updated",
            description=f"**User:** {member.mention} (`{member_name}`)\n**Channel:** {channel_info}",
            color=0xf1c40f,
            timestamp=now
        )
        embed.add_field(name="State Changes", value="\n".join(state_changes), inline=False)
        embed.add_field(name="Executed by", value="Unknown", inline=False)

    if embed:
        embed.add_field(name="Time", value=f"<t:{int(now.timestamp())}:R>", inline=False)
        embed.set_footer(text=f"ID: {member.id}")
        return embed

    return None

