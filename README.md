# Alan’s Organizer Bot

A personal weekly calendar and task list. Each Discord account has one agenda across bot DMs and servers using the same database. Server replies are visible only to the caller by default. The bot host can read the local database.

Use `/cal public:true` or `/todo public:true` to post a static page in a server channel. Review the private view first. Use `page:2` to share another page. Shared tasks include titles, importance and due dates. Descriptions stay private. Public posts remain visible until deleted.

## First run

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications). 
2. In the project directory, use Python 3.11. The local workspace already has the environment and dependencies. For a fresh checkout run

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   cp -n .env.example .env
   chmod 600 .env
   ```

3. Under **Installation**, enable **Guild Install** with `bot` and `applications.commands`. Invite the bot to the server. Allow View Channel, Send Messages and Attach Files where you want to share. Members need Use Application Commands. No privileged intents are needed. Server commands are enabled by default. Set `SERVER_COMMANDS=false` for DM-only registration.
4. On the Bot page generate the bot token. Paste it **only** into the local `.env` after `DISCORD_TOKEN=`. Keep the file private. Event hours are stored and displayed as entered. The host computer’s date determines today and weekly rollover.
5. Run tests and start the bot from this folder.

   ```sh
   .venv/bin/python -m unittest -v
   .venv/bin/python bot.py
   ```

   Stop with Control+C. Restart after changing configuration. Sleeping the computer takes the bot offline.

Open the bot profile from a shared personal server and choose Message. Type `/` and select the organizer’s `/help` command. Closing Discord or stopping Python preserves submitted items in the local database. Restart Python to receive commands again.

## Calendar history

By default the bot keeps today and the previous seven calendar days. On startup and on the first five-minute refresh after local midnight, it permanently deletes one-time schedules whose last unskipped date is older than that window. Weekly schedules and tasks are unaffected. SQLite can reuse the freed space without shrinking the file.

Set `EVENT_RETENTION_DAYS` in `.env` before starting the updated bot. Use `0` to clear yesterday and earlier, `7` for the default, `30` for a longer history, or `-1` to disable cleanup. The setting applies to all users. Back up `agenda.sqlite3` while the bot is stopped if you want to preserve older history.

## Server reminders

Use `/notify settings:high` in a server text channel to receive public @mentions for your high-priority items. Choose `medium` or `low` for just that level, `all` for every level, or `off` to stop. Reminders start disabled. Each account has one destination across all servers. Selecting a priority or confirming public alerts elsewhere moves future reminders there. DMs have no reminder command.

The bot needs **View Channel** and **Send Messages** in that channel. The confirmation is private. People in the channel can see your mention and whether you have an upcoming event or a task due tomorrow. By default, titles and descriptions stay private. Use `/cal` or `/todo` for details.

Use `/notify settings:public` and confirm the warning to include titles, priorities, event times and due dates in every channel alert, including items you created in DMs. Task descriptions stay hidden. This keeps your priority filter or defaults to all priorities if alerts are off. Public details stay enabled across restarts, priority changes and channel moves. Use `/notify settings:private` to return to generic channel mentions, or `/notify settings:off` to stop alerts and reset sharing. Neither removes previous posts.

The bot checks once a minute using the host computer's clock. It mentions you one hour before each calendar occurrence and at 9 AM the day before a task is due. Checked and undated tasks are excluded. If the bot comes online late, it can still send a reminder until the event starts or the task's due date begins. Items due for a reminder together appear in one message. The database remembers sent reminders by item and occurrence date across restarts.

## Commands

| Command | Expected result |
| --- | --- |
| `/help` | Show the main commands and priority colors. |
| `/notify settings:all` | Enable public @mentions in this server text channel. Choose `public` to include details after confirmation, `private` to hide them, or `off` to stop. |
| `/cadd name:Study group` | Pick a date, select importance (Medium by default), then choose **Once** or **Repeat weekly**. The form preselects the matching weekday. |
| `/cadd name:Read all_days:true` | Opens setup with All preselected. All includes weekends and overrides individual selections. |
| `/cal` | See one Monday–Sunday week at a time. Weekly entries show W. The time axis runs from the earliest start to the latest end across all days and pages of the week. Gaps show free time. Overlapping events share the column side by side. Very small blocks have labels below the grid. **Prev Week** and **Next Week** move seven days. **More events** appears when a day has over five entries. **Refresh** keeps the displayed range. |
| `/tadd name:Write report` | The popup opens directly. Try a description, an optional MM/DD date and Medium. |
| `/todo` | The due date follows the clickable title. Toggle ⬜ to ✅ or back. **Refresh** or a new `/todo` permanently removes checked tasks across all pages. Changing pages preserves checks. Click to see the private description. Dated tasks appear first, earliest first. |
| `/done number:3` | Complete a task immediately using its current list number. Refresh after changes because numbers can shift. |
| `/tedit name:Write report` | Type part of the title and select a suggestion or use `number` instead. Edit the prefilled title, description, due date, importance and checked status. Clearing an optional field removes its value. |
| `/tdel name:Write report` | Use the title suggestions or specify a list number. Confirm **Delete task** or cancel. Duplicate titles open a private picker for both editing and deleting. |
| `/cclear` or `/tclear` | Confirm within 60 seconds to clear your calendar (including repeats) or your tasks across DMs and servers. Entries added after the prompt are kept. |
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
- Enter MM/DD for the next matching date (including today) or YYYY-MM-DD for a specific year, including past dates. Use `/cal date:01/04` to show the week containing January 4. Use **Jump to date** or the optional `date` argument on `/cadd` for distant dates.
- Start minutes and End minutes are separate optional dropdowns. Each accepts one offset from 5 to 55 minutes in five-minute steps. Leave either blank for the exact hour.
- Without a date, events start on the next selected weekdays, counting today even if the time has passed. A weekday earlier this week first appears next week. Without weekly repeat each selected day occurs once. Start time and End time each list all 24 whole hours from 12 AM to 11 PM. The end must be later than the start. Overnight events aren't supported.
- Each user’s latest DM calendar updates daily within about five minutes of local midnight while online, including Monday rollover. It catches up after restart. Private server views refresh manually. Shared snapshots never update.
- On startup, existing server entries join their owner’s personal agenda and old server refresh targets are removed. SQLite stores entries, Discord account IDs and the latest DM calendar message and channel IDs in `agenda.sqlite3`. Preserve this file across restarts. Deleting an entry doesn't erase historical Discord messages.
- If commands are silent, check the token and bot connection. For server channels also check SERVER_COMMANDS and channel permissions. If automatic refresh stops after a post is deleted or access is revoked, restore permissions and run `/cal` again. Tests simulate Discord interactions locally.
