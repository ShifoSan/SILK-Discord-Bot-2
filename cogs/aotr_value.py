import discord
from discord import app_commands
from discord.ext import commands
import difflib
import math
import re

class AoTRValue(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

        # Reuse the centralized MongoDB client managed by SilkBot.
        self.db_client = bot.mongo_client
        if self.db_client:
            self.collection = self.db_client["silk_bot"]["value_list"]
        else:
            self.collection = None
            print("Warning: MONGO_URI not found. AoTRValue module will fail.")

        # Emojis configuration
        self.emperor_key = "<:EmperorKey:1505387099518537918>"
        self.scroll = "<:Scroll:1505387447218077699>"
        self.vizard_mask = "<:VizardMask:1505387338363043880>"

    # --- Structural Formatting Helpers ---
    def format_val(self, val, is_float=False):
        """Mechanically formats database numbers and Min/Max ranges into clean strings."""
        if val is None or isinstance(val, bool):
            return "N/A / O/C"

        # Handle ranges (like Artifact Taxes having Min/Max keys)
        if isinstance(val, dict) and "Min" in val and "Max" in val:
            min_val = val.get("Min")
            max_val = val.get("Max")
            if min_val is None and max_val is None:
                return "N/A / O/C"
            if min_val is None:
                return self.format_val(max_val, is_float=is_float)
            if max_val is None:
                return self.format_val(min_val, is_float=is_float)
            return f"{self.format_val(min_val, is_float=is_float)} - {self.format_val(max_val, is_float=is_float)}"

        # Preserve integer formatting without float precision loss
        if isinstance(val, int) and not is_float:
            return f"{val:,}"

        try:
            fval = float(val)
        except (TypeError, ValueError):
            return "N/A / O/C"

        if not math.isfinite(fval):
            return "N/A / O/C"
        if fval == 0:
            return "0"

        # Handle fractional strings securely (like 0.3 viz) without truncating floats
        if is_float or not fval.is_integer():
            return f"{fval:,.3f}".rstrip("0").rstrip(".") or "0"

        return f"{int(fval):,}"

    def get_lvl(self, data_field, level_key):
        """Safely tunnels into multi-tier perk objects."""
        if isinstance(data_field, dict):
            return data_field.get(level_key)
        return None

    def sanitize_inline_code(self, value) -> str:
        """Prevents mention pings and backtick breaks inside inline code spans."""
        return discord.utils.escape_mentions(str(value)).replace("`", "")

    def select_best_match(self, query: str, candidates: list[dict]) -> dict | None:
        """Case-insensitive exact-first match with difflib tie-breaking."""
        valid = [doc for doc in candidates if isinstance(doc.get("Item"), str) and doc["Item"].strip()]
        if not valid:
            return None

        query_lower = query.strip().lower()
        for doc in valid:
            if doc["Item"].strip().lower() == query_lower:
                return doc

        candidate_lower = [doc["Item"].strip().lower() for doc in valid]
        best_matches = difflib.get_close_matches(query_lower, candidate_lower, n=1, cutoff=0.0)
        if not best_matches:
            return valid[0]
        return valid[candidate_lower.index(best_matches[0])]

    @app_commands.command(name="value", description="Look up the official AoTR value and statistics for an item.")
    @app_commands.describe(item="The exact or partial name of the item to lookup")
    async def value(self, interaction: discord.Interaction, item: str):
        # Critical Defer Protocol
        await interaction.response.defer()
        # Route parameters cleanly to the decoupled search and UI engine
        await self.execute_value_lookup(interaction.followup, interaction.user, interaction.guild, item)

    async def execute_value_lookup(self, destination, user, guild, item: str):
        """Core visual constructor rendering system assets down to target channels."""
        if self.collection is None:
            return await destination.send(
                "❌ System configuration missing (MongoDB URI).",
                allowed_mentions=discord.AllowedMentions.none(),
            )

        query = item.strip()
        if not query:
            return await destination.send(
                "❌ Please provide an item name to look up.",
                allowed_mentions=discord.AllowedMentions.none(),
            )

        try:
            # 1. Zero-API Atlas Search Pipeline (Fuzzy Match Filter)
            pipeline = [
                {
                    "$search": {
                        "index": "default",
                        "text": {
                            "query": query,
                            "path": "Item",
                            "fuzzy": {
                                "maxEdits": 2,
                                "prefixLength": 1
                            }
                        }
                    }
                },
                {"$limit": 5}
            ]

            cursor = self.collection.aggregate(pipeline)
            search_results = await cursor.to_list(length=5)

            # 2. Fallback: Case-insensitive substring lookup (guards against index lag,
            #    prefixLength misses, or tokenization mismatches)
            if not search_results:
                pattern = re.escape(query)
                cursor = self.collection.find(
                    {"Item": {"$regex": pattern, "$options": "i"}}
                ).limit(25)
                search_results = await cursor.to_list(length=25)

            # 3. Extract the Winning Database Object (case-insensitive exact-first tie-breaker)
            data = self.select_best_match(query, search_results)
            if data is None:
                safe_query = self.sanitize_inline_code(query)
                return await destination.send(
                    f"❌ I searched the active index, but couldn't resolve any assets matching `{safe_query}`.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )

            # --- Extract Core Properties ---
            name = data.get("Item", "Unknown Item")
            rarity = data.get("Rarity") or "Unknown"
            raw_demand = data.get("Demand")
            demand = raw_demand if raw_demand is not None else "N/A"
            rate = data.get("Rate Of Change") or "Unknown"
            is_perk = any(
                isinstance(data.get(k), dict) and ("Lvl_0" in data[k] or "Lvl_10" in data[k])
                for k in ("Value_Key", "Value_Scroll", "Value_Viz", "Tax_Gold", "Tax_Gem")
            )

            # Process Rate Changes for Component Board Coloring
            rate_lower = str(rate).lower()
            if "rise" in rate_lower or "rising" in rate_lower or "hyped" in rate_lower:
                embed_color = 0x2ECC71  # Green
                rate_text = f"**{rate}** 📈"
            elif "drop" in rate_lower or "dropping" in rate_lower or "low" in rate_lower:
                embed_color = 0x7F8C8D  # Muted Gray
                rate_text = f"**{rate}** 📉"
            else:
                embed_color = 0xFF4500  # Default Orange
                rate_text = f"**{rate}** 🤝"

            # --- Components V2 Construction (Completely Flattened) ---
            # 1. Instantiate the root Container shell
            container = discord.ui.Container(accent_color=discord.Color(embed_color))

            # Author Attribution
            container.add_item(discord.ui.TextDisplay(
                content=f"-# 🔍 Requested by **{user.display_name}**"
            ))

            # Thumbnail Resolution — item's image_link field takes priority, guild icon is the safety fallback
            thumbnail_url = data.get("image_link") or None
            if not thumbnail_url and guild and guild.icon:
                thumbnail_url = str(guild.icon.url)

            # 2. Title header — Section+Thumbnail when an image resolved, plain TextDisplay otherwise
            title_text = discord.ui.TextDisplay(
                content=f"### 🔮 S.I.L.K. — Asset Valuation Profile\n## **{name}**"
            )
            if thumbnail_url:
                title_section = discord.ui.Section(
                    accessory=discord.ui.Thumbnail(media=discord.UnfurledMediaItem(url=thumbnail_url))
                )
                title_section.add_item(title_text)
                container.add_item(title_section)
            else:
                container.add_item(title_text)
            
            # Spacing Divider
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
            
            # 3. Core market trend statistics
            container.add_item(discord.ui.TextDisplay(
                content=f"### 📈 MARKET PROFILE\n"
                        f"• **Rarity Tier:** `{rarity}`\n"
                        f"• **Public Demand:** `{demand}/10`\n"
                        f"• **Market Rate:** {rate_text}"
            ))

            # --- Render Pricing Structures Mechanically ---
            if is_perk:
                # Level 0 Metrics
                k0 = self.format_val(self.get_lvl(data.get("Value_Key"), "Lvl_0"))
                s0 = self.format_val(self.get_lvl(data.get("Value_Scroll"), "Lvl_0"), is_float=True)
                v0 = self.format_val(self.get_lvl(data.get("Value_Viz"), "Lvl_0"), is_float=True)
                gold0 = self.format_val(self.get_lvl(data.get("Tax_Gold"), "Lvl_0"))

                # Level 10 Metrics
                k10 = self.format_val(self.get_lvl(data.get("Value_Key"), "Lvl_10"))
                s10 = self.format_val(self.get_lvl(data.get("Value_Scroll"), "Lvl_10"), is_float=True)
                v10 = self.format_val(self.get_lvl(data.get("Value_Viz"), "Lvl_10"), is_float=True)
                gold10 = self.format_val(self.get_lvl(data.get("Tax_Gold"), "Lvl_10"))

                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
                
                # Level 0 Text Block
                container.add_item(discord.ui.TextDisplay(
                    content=f"### 🟢 LEVEL 0 VALUATION\n"
                            f"• {self.emperor_key} **Keys:** `{k0} Keys`\n"
                            f"• {self.scroll} **Scrolls:** `{s0}`\n"
                            f"• {self.vizard_mask} **Masks:** `{v0}`\n"
                            f"• 🪙 **Gold Tax:** `{gold0} Gold`"
                ))

                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))

                # Level 10 Text Block
                container.add_item(discord.ui.TextDisplay(
                    content=f"### 🔥 LEVEL 10 (MAX) VALUATION\n"
                            f"• {self.emperor_key} **Keys:** `{k10} Keys`\n"
                            f"• {self.scroll} **Scrolls:** `{s10}`\n"
                            f"• {self.vizard_mask} **Masks:** `{v10}`\n"
                            f"• 🪙 **Gold Tax:** `{gold10} Gold`"
                ))
            else:
                # Standard singular trade item mapping
                keys = self.format_val(data.get("Value_Key"))
                scrolls = self.format_val(data.get("Value_Scroll"), is_float=True)
                vizard = self.format_val(data.get("Value_Viz"), is_float=True)

                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))

                # Base Item Block
                container.add_item(discord.ui.TextDisplay(
                    content=f"### 💰 BASE MARKET VALUATION\n"
                            f"• {self.emperor_key} **Emperor Keys:** `{keys} Keys`\n"
                            f"• {self.scroll} **Prestige Scrolls:** `{scrolls}`\n"
                            f"• {self.vizard_mask} **Vizard Masks:** `{vizard}`"
                ))
                
                # Check properties to cleanly display only the applicable tax fields
                tax_val_str = ""
                if data.get("Tax_Gem") is not None:
                    tax_val_str += f"• 💎 **Gems Cost:** `{self.format_val(data.get('Tax_Gem'))} Gems`\n"
                if data.get("Tax_Gold") is not None:
                    tax_val_str += f"• 🪙 **Gold Cost:** `{self.format_val(data.get('Tax_Gold'))} Gold`\n"
                    
                if not tax_val_str:
                    tax_val_str = "• 🆓 **Cost:** `None / 0`"
                    
                container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))

                # Tax Info Block
                container.add_item(discord.ui.TextDisplay(
                    content=f"### ⚖️ REQUIRED TRANSACTION TAX\n"
                            f"{tax_val_str.strip()}"
                ))

            # Footer element
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
            container.add_item(discord.ui.TextDisplay(content="*The official AoTR values | Mechanically Verified*"))

            # Bind layout tree strictly to LayoutView
            view = discord.ui.LayoutView()
            view.add_item(container)

            # Dispatch transaction
            await destination.send(view=view, allowed_mentions=discord.AllowedMentions.none())

        except discord.NotFound:
            pass 
        except Exception as e:
            safe_error = discord.utils.escape_mentions(str(e))
            await destination.send(
                f"An error occurred during mechanical lookup: {safe_error}",
                allowed_mentions=discord.AllowedMentions.none(),
            )

async def setup(bot):
    await bot.add_cog(AoTRValue(bot))
