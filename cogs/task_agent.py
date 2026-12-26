from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
from typing import Any
from urllib.parse import urlparse

import discord
from discord.ext import commands
from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

MODEL_ID = "gemma-4-31b-it"
CONFIRM_TIMEOUT_SECONDS = 60.0
DISCORD_MESSAGE_LIMIT = 2000

EMBED_TITLE_LIMIT = 256
EMBED_DESCRIPTION_LIMIT = 4096
EMBED_FIELD_NAME_LIMIT = 256
EMBED_FIELD_VALUE_LIMIT = 1024
EMBED_AUTHOR_NAME_LIMIT = 256
EMBED_FOOTER_TEXT_LIMIT = 2048
EMBED_MAX_FIELDS = 25
EMBED_TOTAL_LIMIT = 6000
EMBED_MAX_COLOR = 0xFFFFFF
MAX_URL_LENGTH = 2048

NO_MENTIONS = discord.AllowedMentions.none()

_CLASSIFIER_SYSTEM_PROMPT = (
    "Analyze the user's message. If the user is explicitly commanding you to perform an action, "
    "such as creating something structured (like an embed, a poll, or a script) or completing a specific assignment, "
    "output exactly 'TASK'. You must be strictly triggered ONLY by explicit task commands. "
    "If the user is just having a casual conversation, asking a general knowledge question, greeting you, "
    "or simply referring to an action conversationally (e.g., 'watch him', 'look at that'), "
    "output exactly 'CHAT'."
)

_EXECUTOR_SYSTEM_PROMPT = (
    "You are a helpful AI assistant. Complete the user's task. "
    "If the user explicitly asks for an embed, a poll, or an announcement, you MUST output raw JSON representing a Discord embed. "
    "Do not include any other text if outputting JSON. Make sure the JSON is valid. "
    "If the user asks for anything else (like mentioning a user, repeating text, general text output, etc.), "
    "you MUST output raw text directly into the channel without formatting it as an embed or JSON."
    "\n\nExample Embed JSON (ONLY use if explicitly requested):\n"
    "```json\n"
    "{\n"
    '  "title": "Example Title",\n'
    '  "description": "Example Description",\n'
    '  "color": 16711680\n'
    "}\n"
    "```"
)

_FENCED_JSON_RE = re.compile(
    r"```json[ \t]*(?:\r?\n)?(.*?)(?:\r?\n)?[ \t]*```",
    re.DOTALL | re.IGNORECASE,
)
_FENCED_JSON_OPEN_RE = re.compile(
    r"```json[ \t]*(?:\r?\n)?",
    re.IGNORECASE,
)
_FENCED_ANY_RE = re.compile(
    r"```(?:[a-zA-Z0-9_-]+(?:[ \t]*\r?\n|[ \t]+))?[ \t]*(.*?)[ \t]*```",
    re.DOTALL,
)
_FENCED_ANY_OPEN_RE = re.compile(
    r"```(?:[a-zA-Z0-9_-]+(?:[ \t]*\r?\n|[ \t]+))?",
)
_HEX_HASH_RE = re.compile(r"#([0-9a-fA-F]{6})")
_HEX_PREFIX_RE = re.compile(r"0[xX]([0-9a-fA-F]{6})")
_USER_MESSAGE_CLOSE_RE = re.compile(r"<\s*/\s*user_message\s*>", re.IGNORECASE)
_USER_TASK_CLOSE_RE = re.compile(r"<\s*/\s*user_task\s*>", re.IGNORECASE)

_EMBED_CONTENT_KEYS = frozenset(
    {"title", "description", "fields", "author", "footer", "image", "thumbnail"}
)
_EMBED_KNOWN_KEYS = _EMBED_CONTENT_KEYS | frozenset(
    {"url", "color", "colour", "timestamp", "type"}
)


def _truncate(text: str, limit: int, suffix: str = "...") -> str:
    """Truncate text so the returned string is guaranteed to be <= limit chars."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if len(suffix) >= limit:
        return text[:limit]
    return text[: limit - len(suffix)] + suffix


def _is_task_classification(raw_text: str) -> bool:
    """Return True only when the classifier output is the exact token TASK."""
    if not raw_text:
        return False
    cleaned = raw_text.strip().strip("*_`\"'()[]{}.,!?;: \t\r\n")
    return cleaned.upper() == "TASK"


def _extract_response_text(response: Any) -> str:
    """Safely extract non-thought text from a google-genai response."""
    if response is None:
        return ""

    try:
        text = getattr(response, "text", None)
        if isinstance(text, str) and text:
            return text
    except (ValueError, AttributeError, IndexError, TypeError) as exc:
        logger.debug("response.text unavailable (possibly safety-blocked): %s", exc)

    candidates = getattr(response, "candidates", None)
    if not candidates:
        prompt_feedback = getattr(response, "prompt_feedback", None)
        if prompt_feedback is not None:
            logger.info("GenAI prompt blocked or empty: %s", prompt_feedback)
        return ""

    first_candidate = candidates[0]
    content = getattr(first_candidate, "content", None)
    parts = getattr(content, "parts", None) or ()
    chunks: list[str] = []
    for part in parts:
        if getattr(part, "thought", False):
            continue
        part_text = getattr(part, "text", None)
        if isinstance(part_text, str) and part_text:
            chunks.append(part_text)

    if not chunks:
        finish_reason = getattr(first_candidate, "finish_reason", None)
        if finish_reason is not None:
            logger.info("GenAI candidate contained no text parts (finish_reason=%s)", finish_reason)

    return "".join(chunks)


def _try_parse_json_dict(candidate: str) -> dict[str, Any] | None:
    """Parse candidate as JSON and return it only if it is a dict."""
    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if isinstance(parsed, dict):
        return parsed
    return None


def _strip_delimiter_tag(text: str, pattern: re.Pattern[str]) -> str:
    """Repeatedly strip closing delimiter tags to prevent case/whitespace/nesting breakouts."""
    cleaned = pattern.sub("", text)
    while cleaned != text:
        text = cleaned
        cleaned = pattern.sub("", text)
    return cleaned


def _validate_url(value: object) -> str | None:
    """Allow only clean http/https URLs with a valid hostname, port, and safe length."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > MAX_URL_LENGTH:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return None
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
        username = parsed.username
        password = parsed.password
    except ValueError:
        return None
    if scheme not in ("http", "https") or not hostname:
        return None
    if username is not None or password is not None:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return url


def _parse_embed_color(value: object) -> int | None:
    """Validate/coerce an int or hex color string (#RRGGBB / 0xRRGGBB) to 0..0xFFFFFF."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= EMBED_MAX_COLOR else None
    if isinstance(value, str):
        cleaned = value.strip()
        hash_match = _HEX_HASH_RE.fullmatch(cleaned)
        if hash_match:
            return int(hash_match.group(1), 16)
        prefix_match = _HEX_PREFIX_RE.fullmatch(cleaned)
        if prefix_match:
            return int(prefix_match.group(1), 16)
    return None


def _parse_embed_timestamp(value: object) -> str | None:
    """Validate an ISO 8601 timestamp string and normalize to UTC offset format."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith(("Z", "z")):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _looks_like_embed_dict(data: dict[str, Any]) -> bool:
    """Return True if the JSON dict contains at least one Discord embed key."""
    return any(key in _EMBED_KNOWN_KEYS for key in data)


def _compute_embed_length(clean: dict[str, Any]) -> int:
    """Compute Discord's combined character count for a sanitized embed dict."""
    total = len(clean.get("title", "")) + len(clean.get("description", ""))
    author = clean.get("author")
    if isinstance(author, dict):
        total += len(author.get("name", ""))
    footer = clean.get("footer")
    if isinstance(footer, dict):
        total += len(footer.get("text", ""))
    for field in clean.get("fields", ()):
        total += len(field["name"]) + len(field["value"])
    return total


def _has_visible_embed_content(embed: discord.Embed) -> bool:
    """Return True if an Embed has at least one visible text or media element."""
    return bool(
        embed.title
        or embed.description
        or embed.fields
        or (embed.author and embed.author.name)
        or (embed.footer and embed.footer.text)
        or (embed.image and embed.image.url)
        or (embed.thumbnail and embed.thumbnail.url)
    )


def _sanitize_embed_dict(raw: object) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and sanitize an AI-generated Discord embed dict before from_dict()."""
    if not isinstance(raw, dict):
        return None, "Embed JSON must be an object."

    clean: dict[str, Any] = {"type": "rich"}

    title = raw.get("title")
    if isinstance(title, str) and title.strip():
        clean["title"] = _truncate(title.strip(), EMBED_TITLE_LIMIT)

    description = raw.get("description")
    if isinstance(description, str) and description.strip():
        clean["description"] = _truncate(description, EMBED_DESCRIPTION_LIMIT)

    # Discord only applies the title URL when a title is present.
    if "title" in clean:
        validated_url = _validate_url(raw.get("url"))
        if validated_url is not None:
            clean["url"] = validated_url

    color_raw = raw.get("color") if raw.get("color") is not None else raw.get("colour")
    parsed_color = _parse_embed_color(color_raw)
    if parsed_color is not None:
        clean["color"] = parsed_color

    parsed_timestamp = _parse_embed_timestamp(raw.get("timestamp"))
    if parsed_timestamp is not None:
        clean["timestamp"] = parsed_timestamp

    author = raw.get("author")
    if isinstance(author, dict):
        author_name = author.get("name")
        if isinstance(author_name, str) and author_name.strip():
            author_clean: dict[str, str] = {
                "name": _truncate(author_name.strip(), EMBED_AUTHOR_NAME_LIMIT)
            }
            author_url = _validate_url(author.get("url"))
            if author_url is not None:
                author_clean["url"] = author_url
            author_icon = _validate_url(author.get("icon_url"))
            if author_icon is not None:
                author_clean["icon_url"] = author_icon
            clean["author"] = author_clean

    footer = raw.get("footer")
    if isinstance(footer, dict):
        footer_text = footer.get("text")
        if isinstance(footer_text, str) and footer_text.strip():
            footer_clean: dict[str, str] = {
                "text": _truncate(footer_text.strip(), EMBED_FOOTER_TEXT_LIMIT)
            }
            footer_icon = _validate_url(footer.get("icon_url"))
            if footer_icon is not None:
                footer_clean["icon_url"] = footer_icon
            clean["footer"] = footer_clean

    thumbnail = raw.get("thumbnail")
    if isinstance(thumbnail, dict):
        thumb_url = _validate_url(thumbnail.get("url"))
        if thumb_url is not None:
            clean["thumbnail"] = {"url": thumb_url}

    image = raw.get("image")
    if isinstance(image, dict):
        image_url = _validate_url(image.get("url"))
        if image_url is not None:
            clean["image"] = {"url": image_url}

    raw_fields = raw.get("fields")
    if isinstance(raw_fields, list):
        clean_fields: list[dict[str, Any]] = []
        for item in raw_fields:
            if len(clean_fields) >= EMBED_MAX_FIELDS:
                break
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            value = item.get("value")
            if not (isinstance(name, str) and name.strip()):
                continue
            if not (isinstance(value, str) and value.strip()):
                continue
            inline = item.get("inline", False)
            clean_fields.append(
                {
                    "name": _truncate(name.strip(), EMBED_FIELD_NAME_LIMIT),
                    "value": _truncate(value, EMBED_FIELD_VALUE_LIMIT),
                    "inline": inline if isinstance(inline, bool) else False,
                }
            )
        if clean_fields:
            clean["fields"] = clean_fields

    if not any(key in clean for key in _EMBED_CONTENT_KEYS):
        return None, "Embed has no displayable content."

    if _compute_embed_length(clean) > EMBED_TOTAL_LIMIT:
        return None, f"Embed exceeds Discord's {EMBED_TOTAL_LIMIT}-character total limit."

    return clean, None


class TaskConfirmView(discord.ui.View):
    """Confirmation UI for executing or cancelling an intercepted task."""

    def __init__(self, task_cog: TaskAgent, original_message: discord.Message) -> None:
        super().__init__(timeout=CONFIRM_TIMEOUT_SECONDS)
        self.task_cog = task_cog
        self.original_message = original_message
        self.author_id = original_message.author.id
        self._handled = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            try:
                await interaction.response.send_message(
                    "❌ This is not your task to confirm or cancel.",
                    ephemeral=True,
                )
            except (discord.NotFound, discord.HTTPException):
                logger.debug(
                    "Failed to send unauthorized view notice for message %s",
                    self.original_message.id,
                )
            return False

        if self._handled:
            try:
                await interaction.response.send_message(
                    "⏳ This task request has already been handled.",
                    ephemeral=True,
                )
            except (discord.NotFound, discord.HTTPException):
                logger.debug(
                    "Failed to send already-handled notice for message %s",
                    self.original_message.id,
                )
            return False

        return True

    async def on_timeout(self) -> None:
        if self._handled:
            return
        self._handled = True
        self.stop()

        entry = self.task_cog._pop_pending_task(self.original_message.id)
        if entry is not None:
            await self.task_cog._safe_edit_message(
                entry["confirm_message"],
                "⏳ Request timed out!",
                view=None,
            )

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Any],
    ) -> None:
        logger.exception(
            "Unhandled error in TaskConfirmView item '%s' for message %s",
            getattr(item, "custom_id", type(item).__name__),
            self.original_message.id,
            exc_info=(type(error), error, error.__traceback__),
        )
        notice = "⚠️ Something went wrong while handling this task confirmation."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(notice, ephemeral=True)
            else:
                await interaction.response.send_message(notice, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            logger.debug("Failed to deliver TaskConfirmView error response.")

    @discord.ui.button(label="✅ Confirm", style=discord.ButtonStyle.green)
    async def confirm_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button[TaskConfirmView],
    ) -> None:
        if self._handled:
            try:
                await interaction.response.send_message(
                    "⏳ This task request has already been handled.",
                    ephemeral=True,
                )
            except (discord.NotFound, discord.HTTPException):
                logger.debug("Failed to send duplicate confirm notice.")
            return

        # Claim synchronously before the first await to prevent double-click/timeout races.
        self._handled = True
        self.stop()
        entry = self.task_cog._pop_pending_task(self.original_message.id)
        confirm_message = entry["confirm_message"] if entry is not None else interaction.message

        prefix = "⏳ Working on: **"
        suffix = "**"
        preview = _truncate(
            self.original_message.content.strip(),
            DISCORD_MESSAGE_LIMIT - len(prefix) - len(suffix),
        )
        working_text = f"{prefix}{preview}{suffix}"

        try:
            await interaction.response.edit_message(
                content=working_text,
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "Failed to acknowledge task confirmation for message %s: %s",
                self.original_message.id,
                exc,
            )
            if confirm_message is not None:
                await self.task_cog._safe_edit_message(
                    confirm_message,
                    "⏳ Confirmation could not be processed in time. Please try again.",
                    view=None,
                )
            return

        if confirm_message is None:
            logger.warning(
                "Missing confirmation message for task %s; skipping execution.",
                self.original_message.id,
            )
            return

        self.task_cog._spawn_task(self.original_message, confirm_message)

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.red)
    async def cancel_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button[TaskConfirmView],
    ) -> None:
        if self._handled:
            try:
                await interaction.response.send_message(
                    "⏳ This task request has already been handled.",
                    ephemeral=True,
                )
            except (discord.NotFound, discord.HTTPException):
                logger.debug("Failed to send duplicate cancel notice.")
            return

        self._handled = True
        self.stop()
        entry = self.task_cog._pop_pending_task(self.original_message.id)
        confirm_message = entry["confirm_message"] if entry is not None else interaction.message

        try:
            await interaction.response.edit_message(
                content="❌ Task cancelled.",
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.debug(
                "Failed to acknowledge task cancellation for message %s: %s",
                self.original_message.id,
                exc,
            )
            if confirm_message is not None:
                await self.task_cog._safe_edit_message(
                    confirm_message,
                    "❌ Task cancelled.",
                    view=None,
                )


class TaskAgent(commands.Cog):
    """Intercepts explicit task mentions, confirms them, and executes them safely."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.pending_tasks: dict[int, dict[str, Any]] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()

        api_key = os.getenv("GEMINI_API_KEY")
        if api_key:
            self.client: genai.Client | None = genai.Client(api_key=api_key)
        else:
            logger.warning("GEMINI_API_KEY not found. TaskAgent will not function.")
            self.client = None

    async def cog_unload(self) -> None:
        """Stop pending confirmation views and cancel active task executions."""
        entries = list(self.pending_tasks.values())
        self.pending_tasks.clear()
        for entry in entries:
            view = entry.get("view")
            if isinstance(view, TaskConfirmView):
                view._handled = True
                view.stop()

        tasks = list(self._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()

    def _pop_pending_task(self, message_id: int) -> dict[str, Any] | None:
        return self.pending_tasks.pop(message_id, None)

    def _spawn_task(
        self,
        original_message: discord.Message,
        confirm_message: discord.Message,
    ) -> None:
        task = asyncio.create_task(self.execute_task(original_message, confirm_message))
        self._background_tasks.add(task)
        task.add_done_callback(self._on_background_task_done)

    def _on_background_task_done(self, task: asyncio.Task[None]) -> None:
        self._background_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Unhandled exception in TaskAgent background task",
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    def _strip_bot_mention(self, content: str) -> str:
        if not self.bot.user:
            return content.strip()
        return re.sub(rf"<@!?{self.bot.user.id}>", "", content).strip()

    async def _safe_edit_message(
        self,
        message: discord.Message | None,
        content: str,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
    ) -> bool:
        if message is None:
            return False
        kwargs: dict[str, Any] = {
            "content": _truncate(content, DISCORD_MESSAGE_LIMIT),
            "view": view,
            "allowed_mentions": NO_MENTIONS,
        }
        if embed is not None:
            kwargs["embed"] = embed
        try:
            await message.edit(**kwargs)
            return True
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("Failed to edit task status message %s: %s", message.id, exc)
            return False

    async def _safe_send_result(
        self,
        original_message: discord.Message,
        confirm_message: discord.Message,
        *,
        content: str | None = None,
        embed: discord.Embed | None = None,
        done_status: str = "✅ Done!",
    ) -> None:
        if embed is not None:
            try:
                await original_message.reply(embed=embed, allowed_mentions=NO_MENTIONS)
            except discord.NotFound:
                logger.debug(
                    "Original message %s deleted before embed reply; updating confirmation message.",
                    original_message.id,
                )
                await self._safe_edit_message(
                    confirm_message,
                    "✅ Done! (Original message was deleted.)",
                    embed=embed,
                    view=None,
                )
                return
            except discord.Forbidden:
                logger.warning(
                    "Missing permission to send task embed reply for message %s",
                    original_message.id,
                )
                await self._safe_edit_message(
                    confirm_message,
                    "⚠️ I don't have permission to send that embed in this channel.",
                    view=None,
                )
                return
            except discord.HTTPException as exc:
                logger.warning(
                    "Discord rejected task embed reply for message %s: %s",
                    original_message.id,
                    exc,
                )
                await self._safe_edit_message(
                    confirm_message,
                    "⚠️ Discord rejected the generated embed.",
                    view=None,
                )
                return

            await self._safe_edit_message(confirm_message, done_status, view=None)
            return

        if content is None:
            return

        safe_content = _truncate(content, DISCORD_MESSAGE_LIMIT)
        if not safe_content.strip():
            await self._safe_edit_message(
                confirm_message,
                "❌ AI returned an empty response.",
                view=None,
            )
            return

        try:
            await original_message.reply(content=safe_content, allowed_mentions=NO_MENTIONS)
        except discord.NotFound:
            logger.debug(
                "Original message %s deleted before text reply; updating confirmation message.",
                original_message.id,
            )
            fallback = _truncate(
                f"✅ Done! (Original message was deleted.)\n{safe_content}",
                DISCORD_MESSAGE_LIMIT,
            )
            await self._safe_edit_message(confirm_message, fallback, view=None)
            return
        except discord.Forbidden:
            logger.warning(
                "Missing permission to send task text reply for message %s",
                original_message.id,
            )
            await self._safe_edit_message(
                confirm_message,
                "⚠️ I don't have permission to reply in this channel.",
                view=None,
            )
            return
        except discord.HTTPException as exc:
            logger.warning(
                "Discord rejected task text reply for message %s: %s",
                original_message.id,
                exc,
            )
            await self._safe_edit_message(
                confirm_message,
                "⚠️ Failed to send the task output to Discord.",
                view=None,
            )
            return

        await self._safe_edit_message(confirm_message, done_status, view=None)

    async def analyze_and_intercept(self, message: discord.Message) -> bool:
        """Classify a mentioned message as TASK or CHAT and prompt for confirmation on TASK."""
        if message.author.bot or not self.client:
            return False

        if not message.content or not self._strip_bot_mention(message.content):
            return False

        sanitized_input = _strip_delimiter_tag(message.content, _USER_MESSAGE_CLOSE_RE)
        # gemma-4-31b-it uses prepended system instructions consistently with chat.py / brain client.
        prompt = (
            f"{_CLASSIFIER_SYSTEM_PROMPT}\n\n"
            "Classify only the text inside the tags below as a single word: TASK or CHAT.\n"
            f"<user_message>\n{sanitized_input}\n</user_message>"
        )

        try:
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=MODEL_ID,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.0),
            )
        except Exception:
            logger.exception("Error in task intent analyzer for message %s", message.id)
            return False

        classification = _extract_response_text(response)
        if not _is_task_classification(classification):
            return False

        view = TaskConfirmView(self, message)
        prefix = (
            f"Hey {message.author.mention}! Just wanna confirm if you want me to execute this task: **"
        )
        suffix = "**..."
        preview = _truncate(
            message.content.strip(),
            DISCORD_MESSAGE_LIMIT - len(prefix) - len(suffix),
        )
        confirmation_text = f"{prefix}{preview}{suffix}"

        try:
            confirm_message = await message.reply(
                confirmation_text,
                view=view,
                allowed_mentions=NO_MENTIONS,
            )
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            view._handled = True
            view.stop()
            logger.warning(
                "Task classified for message %s, but confirmation reply failed: %s",
                message.id,
                exc,
            )
            # Return True so chat.py does not make a duplicate LLM call or treat a
            # deleted/unrepliable task command as casual conversation.
            return True

        self.pending_tasks[message.id] = {
            "confirm_message": confirm_message,
            "view": view,
        }
        return True

    def _extract_json_candidate(self, text: str) -> tuple[str, bool]:
        """Extract a JSON object candidate and whether it came from a fenced code block."""
        first_json_fence: str | None = None

        # 1. Prefer explicitly tagged ```json ... ``` blocks that parse as a dict.
        for match in _FENCED_JSON_RE.finditer(text):
            body = match.group(1).strip()
            if first_json_fence is None:
                first_json_fence = body
            if _try_parse_json_dict(body) is not None:
                return body, True

        # 2. Handle inner triple backticks inside a ```json ... ``` string value.
        open_json = _FENCED_JSON_OPEN_RE.search(text)
        if open_json is not None:
            last_close = text.rfind("```")
            if last_close > open_json.end():
                greedy_body = text[open_json.end() : last_close].strip()
                if _try_parse_json_dict(greedy_body) is not None:
                    return greedy_body, True

        # 3. Fall back to generic fenced blocks that parse as a JSON dict.
        for match in _FENCED_ANY_RE.finditer(text):
            body = match.group(1).strip()
            if _try_parse_json_dict(body) is not None:
                return body, True

        # 4. Handle inner triple backticks inside an untagged fenced JSON block.
        open_any = _FENCED_ANY_OPEN_RE.search(text)
        if open_any is not None:
            last_close = text.rfind("```")
            if last_close > open_any.end():
                greedy_any = text[open_any.end() : last_close].strip()
                if _try_parse_json_dict(greedy_any) is not None:
                    return greedy_any, True

        # 5. Bare trimmed JSON object.
        stripped = text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            if _try_parse_json_dict(stripped) is not None:
                return stripped, False

        # 6. Preserve failed ```json block body so callers can report invalid embed JSON.
        if first_json_fence is not None:
            return first_json_fence, True

        return stripped, False

    def extract_json_from_markdown(self, text: str) -> str:
        """Extract a JSON object string from markdown fences or return trimmed text."""
        candidate, _ = self._extract_json_candidate(text)
        return candidate

    async def execute_task(
        self,
        original_message: discord.Message,
        confirm_message: discord.Message,
    ) -> None:
        """Execute a confirmed task and reply safely with an embed or raw text."""
        if not self.client:
            await self._safe_edit_message(
                confirm_message,
                "❌ API key missing. Cannot execute task.",
                view=None,
            )
            return

        sanitized_task = _strip_delimiter_tag(original_message.content, _USER_TASK_CLOSE_RE)
        prompt = (
            f"{_EXECUTOR_SYSTEM_PROMPT}\n\n"
            f"<user_task>\n{sanitized_task}\n</user_task>"
        )

        try:
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=MODEL_ID,
                contents=prompt,
            )
        except Exception:
            logger.exception("Task execution API error for message %s", original_message.id)
            await self._safe_edit_message(
                confirm_message,
                "❌ An error occurred while executing the task. Please try again later.",
                view=None,
            )
            return

        output_text = _extract_response_text(response)
        if not output_text.strip():
            await self._safe_edit_message(
                confirm_message,
                "❌ AI returned an empty or safety-blocked response.",
                view=None,
            )
            return

        json_candidate, has_json_fence = self._extract_json_candidate(output_text)
        stripped_output = output_text.strip()
        looks_like_json_object = (
            (has_json_fence and json_candidate.startswith("{"))
            or (stripped_output.startswith("{") and stripped_output.endswith("}"))
        )

        if looks_like_json_object:
            try:
                parsed = json.loads(json_candidate)
            except json.JSONDecodeError:
                fallback_text = _truncate(
                    f"⚠️ Failed to parse embed JSON. Raw output:\n{output_text}",
                    DISCORD_MESSAGE_LIMIT,
                )
                await self._safe_send_result(
                    original_message,
                    confirm_message,
                    content=fallback_text,
                    done_status="✅ Done! (Failed to parse embed JSON.)",
                )
                return

            if isinstance(parsed, dict):
                if not _looks_like_embed_dict(parsed):
                    # Valid non-embed JSON (e.g., user asked for a config snippet); send as raw text.
                    await self._safe_send_result(
                        original_message,
                        confirm_message,
                        content=output_text,
                    )
                    return

                clean_embed_dict, validation_error = _sanitize_embed_dict(parsed)
                if clean_embed_dict is None:
                    reason = validation_error or "Invalid embed structure."
                    fallback_text = _truncate(
                        f"⚠️ Could not create embed ({reason}). Raw output:\n{output_text}",
                        DISCORD_MESSAGE_LIMIT,
                    )
                    await self._safe_send_result(
                        original_message,
                        confirm_message,
                        content=fallback_text,
                        done_status="✅ Done! (Invalid embed JSON.)",
                    )
                    return

                try:
                    embed = discord.Embed.from_dict(clean_embed_dict)
                    if not _has_visible_embed_content(embed):
                        raise ValueError("Embed has no displayable content.")
                    if len(embed) > EMBED_TOTAL_LIMIT:
                        raise ValueError(
                            f"Embed exceeds Discord's {EMBED_TOTAL_LIMIT}-character total limit."
                        )
                except (ValueError, TypeError, KeyError) as exc:
                    logger.warning(
                        "Embed.from_dict failed after sanitization for message %s: %s",
                        original_message.id,
                        exc,
                    )
                    fallback_text = _truncate(
                        f"⚠️ Could not create embed. Raw output:\n{output_text}",
                        DISCORD_MESSAGE_LIMIT,
                    )
                    await self._safe_send_result(
                        original_message,
                        confirm_message,
                        content=fallback_text,
                        done_status="✅ Done! (Error creating embed.)",
                    )
                    return

                await self._safe_send_result(
                    original_message,
                    confirm_message,
                    embed=embed,
                )
                return

        await self._safe_send_result(
            original_message,
            confirm_message,
            content=output_text,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TaskAgent(bot))
