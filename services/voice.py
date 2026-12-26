import discord


async def move_member_to_voice(member: discord.Member, channel: discord.VoiceChannel) -> bool:
    if member.voice is None or member.voice.channel is None:
        return False
    try:
        await member.move_to(channel, reason="6-man scrim team assignment")
        return True
    except discord.HTTPException:
        return False


async def move_team_to_voice(
    guild: discord.Guild,
    team_ids: set[int],
    channel: discord.VoiceChannel,
    *,
    lobby_id: int | None,
) -> int:
    moved = 0
    for user_id in team_ids:
        member = guild.get_member(user_id)
        if not member or not member.voice or not member.voice.channel:
            continue
        current_id = member.voice.channel.id
        if current_id == channel.id:
            moved += 1
        elif current_id == lobby_id and await move_member_to_voice(member, channel):
            moved += 1
    return moved
