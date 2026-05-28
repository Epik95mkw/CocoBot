import datetime
import sys
import time
from dataclasses import dataclass
from typing import Iterable

import discord
from discord.ext import commands, tasks

from src.services import patchnotes, splatoon3ink
from src.core import embeds
from src.core.config import Config
from src.utils.paginator import Paginator
from src.utils.time_utils import to_timestamp, now

class ScheduledTasks(commands.Cog):
    def __init__(self, bot: commands.Bot, config: Config):
        self.bot = bot
        self.config = config
        self.on_map_rotation.start()
        self.on_check_patch.start()

    def cog_unload(self):
        self.on_map_rotation.cancel()
        self.on_check_patch.cancel()


    @tasks.loop(time=[datetime.time(hour=h, second=30) for h in range(0, 24, 2)])
    async def on_map_rotation(self):
        """ Runs 30 seconds after start of each rotation (to account for API delay) """
        await self.update_map_embeds(self.bot.guilds, self.config)
        await self.update_shop_embeds(self.bot.guilds, self.config)

    @tasks.loop(time=[datetime.time(hour=h, minute=m, second=30) for h in (0, 1, 2) for m in range(0, 10)])
    async def on_check_patch(self):
        """ Runs every minute for 10 minutes at 7pm, 8pm, and 9pm EST """
        await self.check_new_patch(self.bot.guilds, self.config)


    @staticmethod
    async def update_map_embeds(guilds: Iterable[discord.Guild], config: Config):
        """ Update all map embeds in every server """
        data = splatoon3ink.get_map_data()
        if data is None:
            return

        try:
            await _handle_announcements(data, guilds, config)
        except Exception as e:
            # TODO: debug message
            print(f'Error handling announcements:\n{e}', file=sys.stderr)

        embed_map = {
            'main': embeds.create_maps_embed(data),
            'sr': embeds.create_sr_embed(data),
            'challenge': embeds.create_challenge_embed(data),
            'eggstra': embeds.create_eggstra_embed(data)
        }

        for guild in guilds:
            for embed_key, embed_cfg in config[guild.id]['embeds']['schedules'].items():
                try:
                    embed_content = embed_map[embed_key]
                    if embed_cfg['ch_id'] is None:
                        # Guild has no target channel set for this embed, so skip
                        continue

                    channel = guild.get_channel(embed_cfg['ch_id'])
                    if channel is None:
                        # Target channel for this embed has been deleted, so skip
                        embed_cfg['ch_id'] = None
                        continue

                    if embed_content is not None:
                        # Embed exists and content exists, so updated embed
                        pager = Paginator(embed_content)
                        try:
                            message = await channel.fetch_message(embed_cfg['msg_id'] or 0)
                            await pager.update_message(message)
                        except (discord.NotFound, discord.HTTPException):
                            # Message containing this embed does not exist, so send new one
                            await pager.send(channel)
                            message = pager.message
                        embed_cfg['msg_id'] = message.id

                    elif embed_cfg['msg_id'] is not None:
                        # Embed exists but content does not exist, so delete embed
                        try:
                            message = await channel.fetch_message(embed_cfg['msg_id'])
                            await message.delete()
                        except (discord.NotFound, discord.HTTPException):
                            # Message containing this embed does not exist, so do nothing
                            pass
                        embed_cfg['msg_id'] = None

                    time.sleep(0.1)  # Avoid rate limit

                except Exception as e:
                    print(f'Error updating [{embed_key}] embed in guild {guild.id}:\n{e}', file=sys.stderr)
                    continue

        config.save()


    @staticmethod
    async def update_shop_embeds(guilds: Iterable[discord.Guild], config: Config):
        """ Update all shop embeds in every server """
        data = splatoon3ink.get_shop_data()
        if data is None:
            return

        embed_content = embeds.create_shop_embed(data)
        embed = discord.Embed.from_dict(embed_content)

        for guild in guilds:
            try:
                embed_cfg = config[guild.id]['embeds']['gear']
                if not embed_cfg:
                    continue
                channel = guild.get_channel(embed_cfg['ch_id'])
                if channel is None:
                    embed_cfg['ch_id'] = None
                    continue

                try:
                    message = await channel.fetch_message(embed_cfg['msg_id'] or 0)
                    await message.edit(embed=embed)
                except (discord.NotFound, discord.HTTPException):
                    message = await channel.send(embed=embed)
                    embed_cfg['msg_id'] = message.id

                time.sleep(0.1)

            except Exception as e:
                print(f'Error updating [gear] embed in guild {guild.id}:\n{e}', file=sys.stderr)
                continue

        config.save()


    @staticmethod
    async def check_new_patch(guilds: Iterable[discord.Guild], config: Config):
        """ Check if patch notes page has been updated. If so, send URL in patch notes channel """
        patch_data = patchnotes.get()
        if patch_data is None:
            return

        for guild in guilds:
            try:
                patch_channel = config[guild.id]['channels']['patch']
                if not patch_channel:
                    continue

                if config[guild.id]['latest_patch'] == patch_data.version:
                    # If latest version on patch notes page matches stored version, skip
                    continue

                channel = guild.get_channel(patch_channel)
                if channel is None:
                    continue

                content = (
                    f'{guild.default_role} New patch notes: {patch_data.version}\n'
                    f'{patchnotes.URL}'
                )
                await channel.send(content)

                config[guild.id]['latest_patch'] = patch_data.version

            except Exception as e:
                print(f'Error checking patch notes in guild {guild.id}:\n{e}', file=sys.stderr)
                continue

        config.save()


MAX_ANNOUNCE_TIME = 600  # seconds

async def _handle_announcements(
    data: splatoon3ink.ScheduleData,
    guilds: Iterable[discord.Guild],
    config: Config
):
    @dataclass
    class AnnouncementInfo:
        timestamp: int
        message: str
        role_key: str

    announcements = []

    fest = data['currentFest']
    sr = data['coopGroupingSchedule']['regularSchedules']['nodes']
    bigrun = data['coopGroupingSchedule']['bigRunSchedules']['nodes']
    eggstra = data['coopGroupingSchedule']['teamContestSchedules']['nodes']
    challenges = data['eventSchedules']['nodes']

    if fest is not None:
        fest_start = to_timestamp(fest['startTime'])
        fest_start_msg = f'Splatfest has started: {fest['title']}'

        fest_midterm = to_timestamp(fest['midtermTime'])
        fest_midterm_msg = (
            'Splatfest halftime: Tricolor battles are now available to play on '
            + ' and '.join([stage['name'] for stage in fest['tricolorStages']])
        )

        announcements.extend([
            AnnouncementInfo(fest_start, fest_start_msg, 'everyone'),
            AnnouncementInfo(fest_midterm, fest_midterm_msg, 'everyone'),
        ])

    if sr and all(weapon['name'] == 'Random' for weapon in sr[0]['setting']['weapons']):
        wildcard_start = to_timestamp(sr[0]['startTime'])
        wildcard_msg = f'A wildcard shift on {sr[0]["setting"]["coopStage"]["name"]} has started.'
        announcements.append(
            (wildcard_start, wildcard_msg, 'sr')
        )

    if bigrun:
        bigrun_start = to_timestamp(bigrun[0]['startTime'])
        bigrun_msg = f'A Big Run on {bigrun[0]["setting"]["coopStage"]["name"]} has started.'
        announcements.append(
            (bigrun_start, bigrun_msg, 'sr')
        )

    if challenges:
        challenge_start = to_timestamp(challenges[0]['timePeriods'][0]['startTime'])
        challenges_msg = f'The {challenges[0]["leagueMatchSetting"]["leagueMatchEvent"]["name"]} event is now open.'
        announcements.append(
            (challenge_start, challenges_msg, 'main')
        )

    if eggstra:
        eggstra_start = to_timestamp(eggstra[0]['startTime'])
        eggstra_msg = f'Eggstra Work on {eggstra[0]["setting"]["coopStage"]["name"]} has started.'
        announcements.append(
            (eggstra_start, eggstra_msg, 'sr')
        )

    for guild in guilds:
        channel = guild.get_channel(config[guild.id]['channels']['announcements'] or 0)
        if channel is None:
            continue

        for timestamp, message, role_key in announcements:
            if role_key == 'everyone':
                message = f'{guild.default_role} {message}'
            elif role_key is not None:
                role_id = dict(config[guild.id]['roles'])[role_key]
                if role_id is not None:
                    role = guild.get_role(role_id)
                    if role is not None:
                        message = f'{role.mention} {message}'

            if 0 < now() - timestamp < MAX_ANNOUNCE_TIME:
                await channel.send(message)
