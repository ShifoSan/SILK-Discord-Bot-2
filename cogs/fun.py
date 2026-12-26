import logging

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 2000
_THREAD_TYPES = (
    discord.ChannelType.public_thread,
    discord.ChannelType.private_thread,
    discord.ChannelType.news_thread,
)


def _format_permissions(permissions: list[str]) -> str:
    return ", ".join(perm.replace("_", " ").title() for perm in permissions)


async def _send_ephemeral_error(
    interaction: discord.Interaction,
    description: str,
) -> None:
    embed = discord.Embed(description=description, color=discord.Color.red())
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                embed=embed,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
    except (discord.NotFound, discord.HTTPException):
        cmd_name = interaction.command.qualified_name if interaction.command else "unknown"
        logger.debug("Failed to deliver error embed for command '%s'", cmd_name)


class Fun(commands.Cog):
    """Text manipulation and entertainment slash commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        err: BaseException = (
            error.original if isinstance(error, app_commands.CommandInvokeError) else error
        )
        cmd_name = interaction.command.qualified_name if interaction.command else "unknown"

        if isinstance(err, app_commands.MissingPermissions):
            perms = _format_permissions(err.missing_permissions)
            description = f"⛔ You are missing the required permission(s): **{perms}**."
        elif isinstance(err, app_commands.BotMissingPermissions):
            perms = _format_permissions(err.missing_permissions)
            description = f"⛔ I am missing the required permission(s): **{perms}**."
        elif isinstance(err, app_commands.CommandOnCooldown):
            description = (
                f"⏳ This command is on cooldown. Try again in **{err.retry_after:.1f}s**."
            )
        elif isinstance(err, app_commands.NoPrivateMessage):
            description = "⛔ This command can only be used in a server."
        elif isinstance(err, app_commands.CheckFailure):
            description = "⛔ You do not have permission to use this command here."
        else:
            logger.exception(
                "Unhandled error in fun command '%s'",
                cmd_name,
                exc_info=(type(err), err, err.__traceback__),
            )
            description = (
                "⚠️ Something went wrong while running this command. Please try again later."
            )

        await _send_ephemeral_error(interaction, description)

    @app_commands.command(name="say", description="Repeats what you say")
    @app_commands.describe(text="The message to send (1-2000 characters)")
    async def say(
        self,
        interaction: discord.Interaction,
        text: app_commands.Range[str, 1, MAX_MESSAGE_LENGTH],
    ) -> None:
        if not text.strip():
            await _send_ephemeral_error(
                interaction,
                "❌ Message cannot be empty or whitespace only.",
            )
            return
        if len(text) > MAX_MESSAGE_LENGTH:
            await _send_ephemeral_error(
                interaction,
                f"❌ Message cannot exceed {MAX_MESSAGE_LENGTH} characters.",
            )
            return

        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            await _send_ephemeral_error(
                interaction,
                "❌ I cannot send messages in this channel.",
            )
            return

        guild = interaction.guild
        if guild is not None:
            if (
                isinstance(channel, (discord.abc.GuildChannel, discord.Thread))
                and guild.me is not None
            ):
                bot_perms = channel.permissions_for(guild.me)
            else:
                bot_perms = interaction.app_permissions

            is_thread = isinstance(channel, discord.Thread) or (
                isinstance(channel, discord.PartialMessageable)
                and channel.type in _THREAD_TYPES
            )
            send_perm_label = (
                "Send Messages in Threads" if is_thread else "Send Messages"
            )
            bot_can_send = (
                bot_perms.send_messages_in_threads
                if is_thread
                else bot_perms.send_messages
            )

            missing_bot_perms: list[str] = []
            if not bot_perms.view_channel:
                missing_bot_perms.append("View Channel")
            if not bot_can_send:
                missing_bot_perms.append(send_perm_label)

            if missing_bot_perms:
                await _send_ephemeral_error(
                    interaction,
                    f"⛔ I am missing the required permission(s) here: **{', '.join(missing_bot_perms)}**.",
                )
                return

            if (
                isinstance(channel, discord.Thread)
                and channel.locked
                and not bot_perms.manage_threads
            ):
                await _send_ephemeral_error(
                    interaction,
                    "❌ This thread is locked, so I cannot send messages here.",
                )
                return

            invoker_perms = interaction.permissions
            invoker_can_send = (
                invoker_perms.send_messages_in_threads
                if is_thread
                else invoker_perms.send_messages
            )
            if not invoker_can_send:
                await _send_ephemeral_error(
                    interaction,
                    f"⛔ You need the **{send_perm_label}** permission to use `/say` here.",
                )
                return

            if (
                isinstance(channel, discord.Thread)
                and channel.locked
                and not invoker_perms.manage_threads
            ):
                await _send_ephemeral_error(
                    interaction,
                    "⛔ This thread is locked; you need **Manage Threads** to send messages here.",
                )
                return

        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await _send_ephemeral_error(
                interaction,
                "❌ I do not have permission to send messages in this channel.",
            )
            return
        except discord.NotFound:
            await _send_ephemeral_error(
                interaction,
                "❌ This channel is no longer available.",
            )
            return
        except discord.HTTPException as exc:
            logger.warning(
                "Failed to send /say message in channel %s (status=%s, code=%s)",
                getattr(channel, "id", "unknown"),
                exc.status,
                exc.code,
            )
            await _send_ephemeral_error(
                interaction,
                "⚠️ Failed to send the message. Please try again later.",
            )
            return

        try:
            await interaction.followup.send(
                "Message sent!",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.NotFound, discord.HTTPException):
            logger.debug(
                "Failed to deliver /say confirmation for user %s",
                interaction.user.id,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Fun(bot))
