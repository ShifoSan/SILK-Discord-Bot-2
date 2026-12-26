import asyncio
import json
import logging
import os
from pathlib import Path
import tempfile

import discord
from discord import app_commands
from discord.ext import commands

# Logic Modules
from cogs.logs import channels as log_channels_module
from cogs.logs import roles as log_roles_module
from cogs.logs import members as log_members_module
from cogs.logs import messages as log_messages_module
from cogs.logs import voice as log_voice_module

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).resolve().parent.parent
_BOT_LOG_PERMS = {
    "view_channel": True,
    "send_messages": True,
    "embed_links": True,
}


def _format_permissions(permissions: list[str]) -> str:
    return ", ".join(perm.replace("_", " ").title() for perm in permissions)


class Logger(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.log_channels_map = {
            "channel_logs": "📊-channel-logs",
            "role_logs": "📊-role-logs",
            "member_logs": "📊-member-logs",
            "message_edit_logs": "📊-message-edit-logs",
            "message_delete_logs": "📊-message-delete-logs",
            "vc_logs": "📊-vc-logs",
        }
        self._config_cache: dict[str, dict] = {}
        self._setup_locks: dict[str, asyncio.Lock] = {}

    def _get_config_path(self, guild_id: int | str) -> Path:
        return CONFIG_DIR / f"log_config_{guild_id}.json"

    def _get_setup_lock(self, guild_id: str) -> asyncio.Lock:
        return self._setup_locks.setdefault(guild_id, asyncio.Lock())

    def _read_config_file(self, guild_id: int | str) -> dict[str, dict]:
        gid = str(guild_id)
        config_path = self._get_config_path(gid)
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Failed to load log config for guild %s (%s): %s", gid, config_path, exc)
            return {}

        if not isinstance(data, dict) or not isinstance(data.get(gid), dict):
            logger.warning("Invalid log config schema for guild %s (%s); ignoring.", gid, config_path)
            return {}

        return {gid: dict(data[gid])}

    def _write_config_file(self, guild_id: int | str, payload: dict[str, dict]) -> None:
        config_path = self._get_config_path(guild_id)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=config_path.parent,
                prefix=f".{config_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = tmp_file.name
                json.dump(payload, tmp_file, indent=4)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, config_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _copy_config(self, gid: str, config: dict) -> dict[str, dict]:
        guild_entries = config.get(gid)
        if isinstance(guild_entries, dict):
            return {gid: dict(guild_entries)}
        return {}

    def load_config(self, guild_id: int | str) -> dict[str, dict]:
        gid = str(guild_id)
        if gid not in self._config_cache:
            self._config_cache[gid] = self._read_config_file(gid)
        return self._copy_config(gid, self._config_cache[gid])

    def save_config(self, guild_id: int | str, config: dict[str, dict]) -> None:
        gid = str(guild_id)
        guild_entries = config.get(gid, {}) if isinstance(config, dict) else {}
        payload = {gid: dict(guild_entries)} if isinstance(guild_entries, dict) else {gid: {}}
        self._write_config_file(gid, payload)
        self._config_cache[gid] = payload

    async def _ensure_config_loaded(self, guild_id: int | str) -> dict[str, dict]:
        gid = str(guild_id)
        if gid in self._config_cache:
            return self._copy_config(gid, self._config_cache[gid])
        data = await asyncio.to_thread(self._read_config_file, gid)
        # Preserve a newer entry if save_config completed while the read was in flight.
        if gid not in self._config_cache:
            self._config_cache[gid] = data
        return self._copy_config(gid, self._config_cache[gid])

    async def get_log_channel(self, guild_id: int | str, log_type: str) -> discord.TextChannel | None:
        gid = str(guild_id)
        config = await self._ensure_config_loaded(gid)
        guild_config = config.get(gid)
        if not isinstance(guild_config, dict):
            return None
        channel_id = guild_config.get(log_type)
        if not isinstance(channel_id, int) or isinstance(channel_id, bool):
            return None

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None

        if not isinstance(channel, discord.TextChannel):
            return None
        return channel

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
        else:
            logger.exception(
                "Unhandled error in logger command '%s'",
                cmd_name,
                exc_info=(type(err), err, err.__traceback__),
            )
            description = "⚠️ Something went wrong while running this command. Please try again later."

        embed = discord.Embed(description=description, color=discord.Color.red())

        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            logger.debug("Failed to deliver error embed for command '%s'", cmd_name)

    @app_commands.command(name="setup_logs", description="Sets up the logging system (Idempotent).")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_logs(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="⛔ This command can only be used in a server.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True)
        guild_id = str(guild.id)

        bot_member = guild.me
        if bot_member is None:
            await interaction.followup.send(
                "⚠️ Could not resolve my member record in this server. Please try again shortly.",
                ephemeral=True,
            )
            return

        async with self._get_setup_lock(guild_id):
            config = await self._ensure_config_loaded(guild_id)
            updated_guild_config = dict(config.get(guild_id, {}))

            # Create or update category without wiping unrelated role/member overwrites.
            category_name = "『LOGS』"
            category = discord.utils.get(guild.categories, name=category_name)

            if not category:
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    bot_member: discord.PermissionOverwrite(**_BOT_LOG_PERMS),
                }
                try:
                    category = await guild.create_category(category_name, overwrites=overwrites)
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning("Failed to create log category in guild %s: %s", guild_id, exc)
                    await interaction.followup.send(
                        "⚠️ Failed to create the `『LOGS』` category. Please check my permissions (`Manage Channels`) and try again.",
                        ephemeral=True,
                    )
                    return
            else:
                merged_overwrites = dict(category.overwrites)
                changed = False

                default_ow = merged_overwrites.get(guild.default_role)
                if default_ow is None:
                    merged_overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
                    changed = True
                elif default_ow.view_channel is not False:
                    updated_default = discord.PermissionOverwrite.from_pair(*default_ow.pair())
                    updated_default.view_channel = False
                    merged_overwrites[guild.default_role] = updated_default
                    changed = True

                bot_ow = merged_overwrites.get(bot_member)
                if bot_ow is None:
                    merged_overwrites[bot_member] = discord.PermissionOverwrite(**_BOT_LOG_PERMS)
                    changed = True
                elif any(getattr(bot_ow, perm) is not val for perm, val in _BOT_LOG_PERMS.items()):
                    updated_bot = discord.PermissionOverwrite.from_pair(*bot_ow.pair())
                    updated_bot.update(**_BOT_LOG_PERMS)
                    merged_overwrites[bot_member] = updated_bot
                    changed = True

                if changed:
                    try:
                        await category.edit(overwrites=merged_overwrites)
                    except (discord.Forbidden, discord.HTTPException) as exc:
                        logger.warning(
                            "Failed to update log category overwrites in guild %s: %s",
                            guild_id,
                            exc,
                        )
                        await interaction.followup.send(
                            "⚠️ Failed to update permissions for the `『LOGS』` category. Please check my permissions (`Manage Channels`) and try again.",
                            ephemeral=True,
                        )
                        return

            created_channels = []

            # Create Channels (match only text channels inside the category)
            for key, channel_name in self.log_channels_map.items():
                channel = discord.utils.get(category.text_channels, name=channel_name)
                if not channel:
                    try:
                        channel = await guild.create_text_channel(channel_name, category=category)
                    except (discord.Forbidden, discord.HTTPException) as exc:
                        logger.warning(
                            "Failed to create log channel '%s' in guild %s: %s",
                            channel_name,
                            guild_id,
                            exc,
                        )
                        await interaction.followup.send(
                            f"⚠️ Failed to create log channel `{channel_name}`. Please check my permissions (`Manage Channels`) and try again.",
                            ephemeral=True,
                        )
                        return

                updated_guild_config[key] = channel.id
                created_channels.append(channel.mention)

            payload = {guild_id: updated_guild_config}
            try:
                await asyncio.to_thread(self._write_config_file, guild_id, payload)
            except OSError as exc:
                logger.warning("Failed to save log config for guild %s: %s", guild_id, exc)
                await interaction.followup.send(
                    "⚠️ Channels were configured, but saving the logging configuration failed. Please try again.",
                    ephemeral=True,
                )
                return

            self._config_cache[guild_id] = payload

        await interaction.followup.send(f"✅ Logs configured. Linked to: {', '.join(created_channels)}")

    # --- Channel Events ---
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        if getattr(channel, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(channel.guild.id, "channel_logs")
        if log_channel:
            try:
                embed = await log_channels_module.log_channel_create(channel)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send channel_logs (create) for guild %s: %s", channel.guild.id, exc)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if getattr(channel, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(channel.guild.id, "channel_logs")
        if log_channel:
            try:
                embed = await log_channels_module.log_channel_delete(channel)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send channel_logs (delete) for guild %s: %s", channel.guild.id, exc)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        if getattr(after, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(after.guild.id, "channel_logs")
        if log_channel:
            try:
                embed = await log_channels_module.log_channel_update(before, after)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send channel_logs (update) for guild %s: %s", after.guild.id, exc)

    # --- Role Events ---
    @commands.Cog.listener()
    async def on_guild_role_create(self, role):
        if getattr(role, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(role.guild.id, "role_logs")
        if log_channel:
            try:
                embed = await log_roles_module.log_role_create(role)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send role_logs (create) for guild %s: %s", role.guild.id, exc)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        if getattr(role, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(role.guild.id, "role_logs")
        if log_channel:
            try:
                embed = await log_roles_module.log_role_delete(role)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send role_logs (delete) for guild %s: %s", role.guild.id, exc)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        if getattr(after, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(after.guild.id, "role_logs")
        if log_channel:
            try:
                embed = await log_roles_module.log_role_update(before, after)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send role_logs (update) for guild %s: %s", after.guild.id, exc)

    # --- Member Events ---
    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if getattr(after, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(after.guild.id, "member_logs")
        if log_channel:
            try:
                embed = await log_members_module.log_member_update(before, after)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send member_logs (update) for guild %s: %s", after.guild.id, exc)

    # --- Message Events ---
    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if getattr(before, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(before.guild.id, "message_edit_logs")
        if log_channel:
            try:
                embed = log_messages_module.log_message_edit(before, after)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send message_edit_logs for guild %s: %s", before.guild.id, exc)

    @commands.Cog.listener()
    async def on_message_delete(self, message):
        if getattr(message, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(message.guild.id, "message_delete_logs")
        if log_channel:
            try:
                embed = log_messages_module.log_message_delete(message)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send message_delete_logs for guild %s: %s", message.guild.id, exc)

    # --- Voice Events ---
    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if getattr(member, "guild", None) is None:
            return
        log_channel = await self.get_log_channel(member.guild.id, "vc_logs")
        if log_channel:
            try:
                embed = log_voice_module.log_voice_event(member, before, after)
                if embed:
                    await log_channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                logger.warning("Failed to send vc_logs for guild %s: %s", member.guild.id, exc)


async def setup(bot):
    await bot.add_cog(Logger(bot))
