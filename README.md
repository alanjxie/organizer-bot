# Alan’s Organizer Bot

A personal weekly calendar and task list. Direct messages are enabled by default. Your DM agenda is separate from each server agenda. Run one copy of the Python bot on a machine that stays online.

**In optional server mode, channel visibility matters.** Everyone in the channel can see commands, names, dates, times and priorities. Only the owner can use their controls, view descriptions or remove their entries. Use a private text channel for a private agenda. Your agenda follows you across channels in the same server. The latest calendar post can show events added later in other channels.

## First run

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications). Leave Message Content Intent off. To also use server channels, set `SERVER_COMMANDS=true` in `.env` before starting. Leave Presence and Server Members off.
2. For Guild Install, select the **bot** and **applications.commands** scopes with **View Channels**, **Send Messages** and **Attach Files** for the calendar grid. Use the install link to add the bot to a test server you manage. Check the text channel's permission overrides. The bot registers its slash commands at startup.
3. In the project directory, use Python 3.11. The local workspace already has the environment and dependencies. For a fresh checkout run

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   cp -n .env.example .env
   chmod 600 .env
   ```

4. On the Bot page generate the bot token. Paste it **only** into the local `.env` after `DISCORD_TOKEN=`. Keep the file private. Event hours are stored and displayed as entered. The host computer’s date determines today and weekly rollover.
5. Run tests and start the bot from this folder.

   ```sh
   .venv/bin/python -m unittest -v
   .venv/bin/python bot.py
   ```

   Stop with Control+C. Restart after changing configuration. Sleeping the computer takes the bot offline.

## Try it in a DM

Open the bot profile from a shared server and choose Message. Type `/` and select the organizer’s `/help` command. Closing Discord or stopping Python preserves submitted items in the local database. Restart Python to receive commands again.

| Command | Expected result |
| --- | --- |
| `/help` | Show the main commands and priority colors. |
| `/cadd name:Study group` | At **Date-specific event?**, choose **Yes** for a single date. Enter MM/DD, start time, end time and importance. Choose **No** for weekdays, times and importance. Select **Repeat weekly** alongside the days for recurring events. |
| `/cadd name:Read all_days:true` | Opens setup with All preselected. All includes weekends and overrides individual selections. |
| `/cal` | See one Monday–Sunday week at a time. Weekly entries show W. The time axis runs from the earliest start to the latest end across all days and pages of the week. Gaps show free time. Overlapping events share the column side by side. Very small blocks have labels below the grid. **Prev Week** and **Next Week** move seven days. **More events** appears when a day has over five entries. **Refresh** keeps the displayed range. |
| `/tadd name:Write report` | The popup opens directly. Try a description, an optional MM/DD date and Medium. |
| `/todo` | The due date follows the clickable title. Toggle ⬜ to ✅ or back. **Refresh** or a new `/todo` permanently removes checked tasks across all pages. Changing pages preserves checks. Click to see the private description. Dated tasks appear first, earliest first. |
| `/done number:3` | Complete a task immediately using its current list number. Refresh after changes because numbers can shift. |
| `/tedit name:Write report` | Type part of the title and select a suggestion or use `number` instead. Edit the prefilled title, description, due date, importance and checked status. Clearing an optional field removes its value. |
| `/tdel name:Write report` | Use the title suggestions or specify a list number. Confirm **Delete task** or cancel. Duplicate titles open a private picker for both editing and deleting. |
| `/cclear` or `/tclear` | Confirm within 60 seconds to clear your calendar (including repeats) or your tasks in this DM or server. Entries added after the prompt are kept. |
| `/cedit name:Study group` | Type any part of the event name and select a suggestion. Choose the schedule if several match, then **Edit event**. Edit the prefilled name, date, weekdays, weekly repeat, time range and importance. |
| `/cdel name:Study group` | Type part of the name to select a matching event. Choose **Delete next only** to skip the displayed date or **Delete entire schedule** for all dates. Single events have a **Delete event** button. |

Use **Refresh** after edits or run the list command again. Try another member's button to verify access is denied. Restart and check that entries and list buttons still work. Reissue add commands if a setup form expires or the bot restarts.

## Changing a schedule

Match the current name without worrying about capitalization. If multiple schedules match, choose one by date and time first.

- **Yes · all occurrences** is selected by default for repeating and multi-day schedules. This changes the original series, including historical dates. The date is the starting point for the selected weekdays. Clear the weekdays to use just the date. Enter a time range such as `9:05 AM – 10:30 AM`.
- Choose **No** before **Edit event** to change only the displayed date. To choose a different occurrence, use `/cedit name:Study group occurrence:06/15` and select **No**. That occurrence becomes an independent one-time event. It can be moved, renamed, reprioritized or rescheduled.
- The next occurrence is the earliest scheduled start that has not passed on the bot computer. Earlier skips are excluded. Skipped dates stay excluded after edits. Detached events remain independent when the original schedule changes or is deleted.
- Use **Refresh** or run `/cal` again to see the changes.

## Scheduling and storage

The calendar uses Futura Medium on macOS. The renderer falls back to a local font when Futura is unavailable.

- Names can contain spaces and are limited to 40 characters. Both forms offer 🔴 High, 🟡 Medium (default) and 🟢 Low.
- Enter MM/DD for the next matching date (including today) or YYYY-MM-DD for a specific year, including past dates. Use `/cal date:01/04` to show the week containing January 4. The Yes form automatically sets the weekday and never repeats. For a schedule that repeats starting on a specific date, use the optional date argument on `/cadd` to skip the question, then leave days blank or include the matching weekday. Other chosen days follow the first date.
- **More specific?** is optional on both event forms. Choose one Start and/or one End offset in five-minute steps from 5 to 55. For 1:15–2:30 PM, pick 1 PM and 2 PM, then Start +15 min and End +30 min. Leave it blank for whole hours.
- Without a date, events start on the next selected weekdays, counting today even if the time has passed. A weekday earlier this week first appears next week. Without weekly repeat each selected day occurs once. Start time and End time each list all 24 whole hours from 12 AM to 11 PM. The end must be later than the start. Overnight events aren't supported.
- The latest calendar post per member per server updates daily within about five minutes of local midnight while online, including Monday rollover. It catches up after restart. Older posts and task lists refresh manually.
- SQLite stores entries, owner/server IDs and the latest calendar message and channel IDs in `agenda.sqlite3`. Preserve this file across restarts. Expired one-time entries stay stored until deleted by name. Deleting an entry doesn't erase historical Discord messages.
- If commands are silent, check the token and bot connection. For server channels also check SERVER_COMMANDS and channel permissions. If automatic refresh stops after a post is deleted or access is revoked, restore permissions and run `/cal` again. Tests simulate Discord interactions locally.
