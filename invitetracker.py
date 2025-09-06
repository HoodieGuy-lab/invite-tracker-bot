import discord
from discord.ext import commands, tasks
import discord.app_commands
import json
import asyncio
import logging
from datetime import datetime
import os
from typing import Dict, Optional
import datetime as dt
from dotenv import load_dotenv
from threading import Lock
import signal
import sys

  # Configure logging
logging.basicConfig(
      level=logging.INFO,
      format='%(asctime)s - %(levelname)s - %(message)s',
      handlers=[
          logging.FileHandler('bot.log'),
          logging.StreamHandler()
      ]
  )
logger = logging.getLogger(__name__)

  # Bot configuration
CONFIG = {
      'prefix': '!',  # Prefix for legacy commands
      'announce_channel_id': 123456789012345678,  # Replace with your actual channel ID
      'role_name': '🏆 Underground Legend',
      'leaderboard_file': 'invite_leaderboard.json',
      'check_interval': 60,  # Seconds between invite checks
      'embed_color': 0x800080,  # Purple
      'admin_role': 'Admin',  # Role name for admin-only commands
      'guild_id': None  # Set to your guild ID (e.g., 123456789012345678) for guild-specific commands, or None for global
  }

intents = discord.Intents.default()
intents.members = True
intents.guilds = True
intents.invites = True
intents.message_content = True

  # Initialize bot and remove default help command
bot = commands.Bot(command_prefix=CONFIG['prefix'], intents=intents, help_command=None)

  # Global state
class BotState:
      def __init__(self):
          self.current_legend_id: Optional[int] = None
          self.leaderboard: Dict[str, int] = {}
          self._file_lock = Lock()
          self._load_leaderboard()

      def _load_leaderboard(self):
          with self._file_lock:
              try:
                  if os.path.exists(CONFIG['leaderboard_file']):
                      with open(CONFIG['leaderboard_file'], 'r') as f:
                          self.leaderboard = json.load(f)
                          logger.info("Successfully loaded leaderboard")
                  else:
                      logger.warning("Leaderboard file not found, initializing empty leaderboard")
              except json.JSONDecodeError as e:
                  logger.error(f"Failed to parse leaderboard file: {e}")
                  self.leaderboard = {}

      def save_leaderboard(self):
          with self._file_lock:
              try:
                  with open(CONFIG['leaderboard_file'], 'w') as f:
                      json.dump(self.leaderboard, f, indent=4)
                  logger.info("Leaderboard saved successfully")
              except Exception as e:
                  logger.error(f"Failed to save leaderboard: {e}")

      def reset_leaderboard(self):
          self.leaderboard = {}
          self.current_legend_id = None
          self.save_leaderboard()
          logger.info("Leaderboard reset")

state = BotState()

async def get_invite_counts(guild: discord.Guild) -> Dict[int, int]:
      """Fetch and count invites for each user in the guild."""
      counts = {}
      try:
          invites = await guild.invites()
          for invite in invites:
              if invite.inviter and not invite.revoked and not invite.expires_at:
                  counts[invite.inviter.id] = counts.get(invite.inviter.id, 0) + invite.uses
          return counts
      except discord.errors.Forbidden:
          logger.error(f"Missing permissions to fetch invites in guild {guild.name}")
          return {}
      except discord.errors.HTTPException as e:
          logger.error(f"HTTP error fetching invites: {e}")
          return {}

@bot.event
async def on_ready():
      logger.info(f"Logged in as {bot.user} (ID: {bot.user.id})")
      logger.info(f"Connected to {len(bot.guilds)} guilds")
      
      # Register and sync slash commands
      try:
          bot.tree.add_command(invite_leaderboard)
          bot.tree.add_command(custom_help)
          bot.tree.add_command(reset_leaderboard)
          bot.tree.add_command(sync)

          if CONFIG['guild_id']:
              guild = discord.Object(id=CONFIG['guild_id'])
              bot.tree.copy_global_to(guild=guild)
              synced = await bot.tree.sync(guild=guild)
              logger.info(f"Synced {len(synced)} slash commands to guild {CONFIG['guild_id']}: {', '.join(cmd.name for cmd in synced)}")
          else:
              synced = await bot.tree.sync()
              logger.info(f"Synced {len(synced)} global slash commands: {', '.join(cmd.name for cmd in synced)}")
      except discord.errors.HTTPException as e:
          logger.error(f"Failed to sync slash commands: {e}")

      update_invites.start()

@tasks.loop(seconds=CONFIG['check_interval'])
async def update_invites():
      """Periodically check invites and update the Underground Legend role."""
      for guild in bot.guilds:
          try:
              if not guild.me.guild_permissions.manage_roles:
                  logger.error(f"Bot lacks manage_roles permission in guild {guild.name}")
                  continue

              counts = await get_invite_counts(guild)
              if not counts:
                  logger.warning(f"No valid invite counts for guild {guild.name}")
                  continue

              # Update historical leaderboard
              for uid, count in counts.items():
                  state.leaderboard[str(uid)] = max(state.leaderboard.get(str(uid), 0), count)
              state.save_leaderboard()

              # Find top inviter(s)
              max_invites = max(counts.values()) if counts else 0
              top_members = [uid for uid, c in counts.items() if c == max_invites]

              channel = guild.get_channel(CONFIG['announce_channel_id'])
              if not channel:
                  logger.error(f"Announcement channel {CONFIG['announce_channel_id']} not found")
                  continue

              role = discord.utils.get(guild.roles, name=CONFIG['role_name'])
              if not role:
                  try:
                      role = await guild.create_role(
                          name=CONFIG['role_name'],
                          colour=discord.Colour(CONFIG['embed_color']),
                          hoist=True,
                          mentionable=True
                      )
                      logger.info(f"Created role {CONFIG['role_name']} in guild {guild.name}")
                  except discord.errors.Forbidden:
                      logger.error(f"Missing permissions to create role in guild {guild.name}")
                      continue

              # Remove role from previous legend if not in top members
              if state.current_legend_id and state.current_legend_id not in top_members:
                  member = guild.get_member(state.current_legend_id)
                  if member and role in member.roles:
                      try:
                          await member.remove_roles(role)
                          embed = discord.Embed(
                              title="👑 Legend Dethroned",
                              description=f"{member.mention} has been surpassed and is no longer the **{CONFIG['role_name']}**.",
                              color=CONFIG['embed_color'],
                              timestamp=datetime.now(dt.UTC)
                          )
                          await channel.send(embed=embed)
                      except discord.errors.Forbidden:
                          logger.error(f"Missing permissions to remove role from {member.display_name}")

              # Handle ties
              if len(top_members) > 1:
                  top_mentions = [guild.get_member(uid).mention for uid in top_members if guild.get_member(uid)]
                  for uid in top_members:
                      member = guild.get_member(uid)
                      if member and role not in member.roles:
                          try:
                              await member.add_roles(role)
                          except discord.errors.Forbidden:
                              logger.error(f"Missing permissions to assign role to {member.display_name}")
                  embed = discord.Embed(
                      title="🏆 Invite Tie!",
                      description=f"It's a tie! {', '.join(top_mentions)} share the **{CONFIG['role_name']}** status with {max_invites} invites!",
                      color=CONFIG['embed_color'],
                      timestamp=datetime.now(dt.UTC)
                  )
                  await channel.send(embed=embed)
                  state.current_legend_id = None  # No single legend in case of a tie
                  continue

              # Assign role to new legend
              new_legend_id = top_members[0] if top_members else None
              if new_legend_id and state.current_legend_id != new_legend_id:
                  member = guild.get_member(new_legend_id)
                  if member:
                      try:
                          await member.add_roles(role)
                          embed = discord.Embed(
                              title="👑 New Underground Legend",
                              description=f"{member.mention} is now the **{CONFIG['role_name']}** with {max_invites} invites! 🎉",
                              color=CONFIG['embed_color'],
                              timestamp=datetime.now(dt.UTC)
                          )
                          await channel.send(embed=embed)
                          state.current_legend_id = new_legend_id
                      except discord.errors.Forbidden:
                          logger.error(f"Missing permissions to assign role to {member.display_name}")

          except (discord.errors.Forbidden, discord.errors.HTTPException) as e:
              logger.error(f"Error in update_invites for guild {guild.name}: {e}")

  # Prefix command implementations
@bot.command(name="inviteleaderboard")
@commands.cooldown(1, 30, commands.BucketType.user)
async def invite_leaderboard_prefix(ctx):
      """Display the top 10 inviters in an embed (prefix command)."""
      logger.info(f"inviteleaderboard command used by {ctx.author} in {ctx.guild.name}")
      try:
          sorted_board = sorted(state.leaderboard.items(), key=lambda x: x[1], reverse=True)[:10]
          embed = discord.Embed(
              title="📊 Invite Leaderboard",
              color=CONFIG['embed_color'],
              timestamp=datetime.now(dt.UTC)
          )
          for i, (uid, count) in enumerate(sorted_board, 1):
              member = ctx.guild.get_member(int(uid))
              name = member.display_name if member else f"User {uid} (Left)"
              embed.add_field(
                  name=f"{i}. {name}",
                  value=f"{count} invites",
                  inline=False
              )
          
          if not sorted_board:
              embed.description = "No invites recorded yet."
          
          await ctx.send(embed=embed)
      except (discord.errors.Forbidden, discord.errors.HTTPException) as e:
          logger.error(f"Error in invite_leaderboard_prefix command: {e}")
          await ctx.send("An error occurred while fetching the leaderboard.")

@bot.command(name="help")
@commands.cooldown(1, 30, commands.BucketType.user)
async def custom_help_prefix(ctx):
      """Display available commands and their descriptions (prefix command)."""
      logger.info(f"help command used by {ctx.author} in {ctx.guild.name}")
      embed = discord.Embed(
          title="📖 Invite Tracker Help",
          description="List of available commands for the Invite Tracker bot. Use with `/` or `!` prefix.",
          color=CONFIG['embed_color'],
          timestamp=datetime.now(dt.UTC)
      )
      embed.add_field(
          name="/inviteleaderboard or !inviteleaderboard",
          value="Displays the top 10 inviters in the server.",
          inline=False
      )
      embed.add_field(
          name="/resetleaderboard or !resetleaderboard",
          value="Resets the invite leaderboard (Admin only).",
          inline=False
      )
      embed.add_field(
          name="/help or !help",
          value="Shows this help message.",
          inline=False
      )
      embed.add_field(
          name="/sync (Admin only)",
          value="Manually sync slash commands.",
          inline=False
      )
      embed.set_footer(text="Bot created by xAI")
      await ctx.send(embed=embed)

@bot.command(name="resetleaderboard")
@commands.has_role(CONFIG['admin_role'])
@commands.cooldown(1, 60, commands.BucketType.guild)
async def reset_leaderboard_prefix(ctx):
      """Reset the invite leaderboard (admin only, prefix command)."""
      logger.info(f"resetleaderboard command used by {ctx.author} in {ctx.guild.name}")
      try:
          state.reset_leaderboard()
          embed = discord.Embed(
              title="🔄 Leaderboard Reset",
              description="The invite leaderboard has been reset successfully.",
              color=CONFIG['embed_color'],
              timestamp=datetime.now(dt.UTC)
          )
          await ctx.send(embed=embed)
      except (discord.errors.Forbidden, discord.errors.HTTPException) as e:
          logger.error(f"Error in reset_leaderboard_prefix command: {e}")
          await ctx.send("An error occurred while resetting the leaderboard.")

  # Slash command implementations
@discord.app_commands.command(name="inviteleaderboard", description="Display the top 10 inviters in the server")
@discord.app_commands.checks.cooldown(1, 30, key=lambda i: (i.user.id, i.guild_id))
async def invite_leaderboard(interaction: discord.Interaction):
      """Display the top 10 inviters in an embed (slash command)."""
      logger.info(f"inviteleaderboard slash command used by {interaction.user} in {interaction.guild.name}")
      try:
          sorted_board = sorted(state.leaderboard.items(), key=lambda x: x[1], reverse=True)[:10]
          embed = discord.Embed(
              title="📊 Invite Leaderboard",
              color=CONFIG['embed_color'],
              timestamp=datetime.now(dt.UTC)
          )
          for i, (uid, count) in enumerate(sorted_board, 1):
              member = interaction.guild.get_member(int(uid))
              name = member.display_name if member else f"User {uid} (Left)"
              embed.add_field(
                  name=f"{i}. {name}",
                  value=f"{count} invites",
                  inline=False
              )
          
          if not sorted_board:
              embed.description = "No invites recorded yet."
          
          await interaction.response.send_message(embed=embed)
      except (discord.errors.Forbidden, discord.errors.HTTPException) as e:
          logger.error(f"Error in invite_leaderboard slash command: {e}")
          await interaction.response.send_message("An error occurred while fetching the leaderboard.", ephemeral=True)

@discord.app_commands.command(name="help", description="Show available commands")
@discord.app_commands.checks.cooldown(1, 30, key=lambda i: (i.user.id, i.guild_id))
async def custom_help(interaction: discord.Interaction):
      """Display available commands and their descriptions (slash command)."""
      logger.info(f"help slash command used by {interaction.user} in {interaction.guild.name}")
      embed = discord.Embed(
          title="📖 Invite Tracker Help",
          description="List of available commands for the Invite Tracker bot. Use with `/` or `!` prefix.",
          color=CONFIG['embed_color'],
          timestamp=datetime.now(dt.UTC)
      )
      embed.add_field(
          name="/inviteleaderboard or !inviteleaderboard",
          value="Displays the top 10 inviters in the server.",
          inline=False
      )
      embed.add_field(
          name="/resetleaderboard or !resetleaderboard",
          value="Resets the invite leaderboard (Admin only).",
          inline=False
      )
      embed.add_field(
          name="/help or !help",
          value="Shows this help message.",
          inline=False
      )
      embed.add_field(
          name="/sync (Admin only)",
          value="Manually sync slash commands.",
          inline=False
      )
      embed.set_footer(text="Bot created by xAI")
      await interaction.response.send_message(embed=embed)

@discord.app_commands.command(name="resetleaderboard", description="Reset the invite leaderboard (Admin only)")
@discord.app_commands.checks.has_role(CONFIG['admin_role'])
@discord.app_commands.checks.cooldown(1, 60, key=lambda i: i.guild_id)
async def reset_leaderboard(interaction: discord.Interaction):
      """Reset the invite leaderboard (admin only, slash command)."""
      logger.info(f"resetleaderboard slash command used by {interaction.user} in {interaction.guild.name}")
      try:
          state.reset_leaderboard()
          embed = discord.Embed(
              title="🔄 Leaderboard Reset",
              description="The invite leaderboard has been reset successfully.",
              color=CONFIG['embed_color'],
              timestamp=datetime.now(dt.UTC)
          )
          await interaction.response.send_message(embed=embed)
      except (discord.errors.Forbidden, discord.errors.HTTPException) as e:
          logger.error(f"Error in reset_leaderboard slash command: {e}")
          await interaction.response.send_message("An error occurred while resetting the leaderboard.", ephemeral=True)

@discord.app_commands.command(name="sync", description="Sync slash commands (Admin only)")
@discord.app_commands.checks.has_role(CONFIG['admin_role'])
@discord.app_commands.checks.cooldown(1, 60, key=lambda i: i.guild_id)
async def sync(interaction: discord.Interaction):
      """Manually sync slash commands (admin only)."""
      logger.info(f"sync slash command used by {interaction.user} in {interaction.guild.name}")
      try:
          if CONFIG['guild_id']:
              guild = discord.Object(id=CONFIG['guild_id'])
              bot.tree.copy_global_to(guild=guild)
              synced = await bot.tree.sync(guild=guild)
              logger.info(f"Manually synced {len(synced)} slash commands to guild {CONFIG['guild_id']}: {', '.join(cmd.name for cmd in synced)}")
          else:
              synced = await bot.tree.sync()
              logger.info(f"Manually synced {len(synced)} global slash commands: {', '.join(cmd.name for cmd in synced)}")
          await interaction.response.send_message(f"Synced {len(synced)} slash commands successfully!", ephemeral=True)
      except (discord.errors.Forbidden, discord.errors.HTTPException) as e:
          logger.error(f"Failed to sync slash commands manually: {e}")
          await interaction.response.send_message("Failed to sync slash commands.", ephemeral=True)

@bot.event
async def on_command_error(ctx, error):
      if isinstance(error, commands.CommandNotFound):
          await ctx.send("Command not found. Use !help or /help for available commands.")
      elif isinstance(error, (commands.MissingPermissions, commands.MissingRole)):
          await ctx.send("You don't have permission to use this command.")
      elif isinstance(error, commands.CommandOnCooldown):
          await ctx.send(f"This command is on cooldown. Try again in {error.retry_after:.2f} seconds.")
      elif isinstance(error, commands.CommandRegistrationError):
          logger.error(f"Command registration error: {error}")
          await ctx.send("An error occurred while registering a command.")
      else:
          logger.error(f"Command error: {error}")
          await ctx.send("An error occurred while processing your command.")

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
      if isinstance(error, discord.app_commands.CommandNotFound):
          await interaction.response.send_message("Command not found. Use /help for available commands.", ephemeral=True)
      elif isinstance(error, discord.app_commands.MissingRole):
          await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
      elif isinstance(error, discord.app_commands.CommandOnCooldown):
          await interaction.response.send_message(f"This command is on cooldown. Try again in {error.retry_after:.2f} seconds.", ephemeral=True)
      else:
          logger.error(f"Slash command error: {error}")
          await interaction.response.send_message("An error occurred while processing your command.", ephemeral=True)

def handle_shutdown(signal, frame):
      """Handle shutdown signals for graceful exit."""
      logger.info("Received shutdown signal, stopping bot...")
      asyncio.create_task(bot.close())
      sys.exit(0)

if __name__ == "__main__":
      # Register signal handlers for graceful shutdown
      signal.signal(signal.SIGINT, handle_shutdown)
      signal.signal(signal.SIGTERM, handle_shutdown)

      load_dotenv()
      token = os.getenv("DISCORD_BOT_TOKEN")
      if not token:
          logger.error("DISCORD_BOT_TOKEN environment variable not set")
          raise ValueError("Bot token not found")
      
      bot.run(token)