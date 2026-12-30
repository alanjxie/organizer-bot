# Alan’s Organizer Bot

A personal weekly calendar and task list for each Discord member in each server. Run one copy of the Python bot on a machine that stays online.

**Channel visibility matters.** Everyone in the channel can see commands, names, dates, times and priorities. Only the owner can use their controls, view descriptions or remove their entries. Use a private text channel for a private agenda. Your agenda follows you across channels in the same server. The latest calendar post can show events added later in other channels.

## First run

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications). On the Bot page enable **Message Content Intent** so the bot can read commands beginning with `!`. Leave Presence and Server Members off.
2. For Guild Install, select the **bot** scope with **View Channels** and **Send Messages**. Use the install link to add the bot to a test server you manage. Check the text channel's permission overrides. No administrator permission, interactions endpoint or command registration is needed.
3. In the project directory, use Python 3.11. The local workspace already has the environment and dependencies. For a fresh checkout run

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   cp -n .env.example .env
   chmod 600 .env
   ```

4. On the Bot page generate the bot token. Paste it **only** into the local `.env` after `DISCORD_TOKEN=`. Keep the file private. Set `AGENDA_TIMEZONE` to the desired IANA timezone. The default is America/Los_Angeles for all members.
5. Run tests and start the bot from this folder.

   ```sh
   .venv/bin/python -m unittest -v
   .venv/bin/python bot.py
   ```

   Stop with Control+C. Restart after changing configuration. Sleeping the computer takes the bot offline.

## Try it in a test channel

| Command | Expected result |
| --- | --- |
| `!help` | Show the main commands and priority colors. |
| `!cadd Study group` | Click **Set schedule**. Select today and another day, enter 9 AM and 10:30 AM, choose weekly and High, then submit. Keep the returned ID. |
| `!cadd Read --all` | Opens setup with All preselected. All includes weekends and overrides individual selections. |
| `!cal` | Check Monday through Sunday, sorted by start time. Weekly entries show ↻. |
| `!tadd Write report` | Click **Add details**. Try a description, an optional YYYY-MM-DD date and Medium. |
| `!todo` | Check the due date beside the clickable name. Click to see the private description. Dated tasks appear first, earliest first. |
| `!done 3` or `!tdel 3` | Substitute the actual task ID. Both remove the task permanently. |
| `!cdel 1` | Substitute the actual event ID. Removes all days and repeats for that ID. |

Use **Refresh** after edits or run the list command again. Try another member's button to verify access is denied. Restart and check that entries and list buttons still work. Reissue add commands if a setup form expires or the bot restarts.

## Scheduling and storage

- Names can contain spaces and are limited to 40 characters. Both forms offer 🔴 High, 🟡 Medium (default) and 🟢 Low.
- Events start on the next selected weekdays, counting today even if the time has passed. A weekday earlier this week first appears next week. Without weekly repeat each selected day occurs once. Use same-day times such as 14:00 or 2 PM. Overnight events aren't supported.
- The latest calendar post per member per server updates daily within about five minutes of local midnight while online, including Monday rollover. It catches up after restart. Older posts and task lists refresh manually.
- SQLite stores entries, owner/server IDs and the latest calendar message and channel IDs in `agenda.sqlite3`. Preserve this file across restarts. Expired one-time entries stay stored until deleted by ID. Deleting an entry doesn't erase historical Discord messages.
- If commands are silent, check the token, bot connection, Message Content Intent and channel permissions. If automatic refresh stops after a post is deleted or access is revoked, restore permissions and run `!cal` again. Tests simulate Discord interactions locally.
# organizer-bot
