# Schedule runs and pause them

A schedule starts an agent's run at set times, such as every weekday at 09:00 in Asia/Kolkata. Any run can also be paused and resumed. A running one pauses between steps and continues from its last checkpoint.

## Create a schedule

Open **Schedules** and choose **New schedule**, or **Schedule runs** on an agent's page. Pick the agent and when it should run, and the form shows the next times before you save. Developers and administrators manage schedules; every member can see them and what they did. Through the API:

```json
POST /schedules
{"name": "Morning digest", "agent_id": "400cdcdb-…", "cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata",
 "input": {"text": "Summarize yesterday's tickets."}}
```

| Field | Rules |
| --- | --- |
| `name` | Unique in the workspace, up to 128 characters. |
| `agent_id` | The agent to run. |
| `agent_version_id` | Optional. Leave it out to follow the agent's newest published version at each run, or pin one published version. |
| `cron` | Five fields: minute, hour, day of month, month, day of week. See below. |
| `timezone` | An IANA name such as `Europe/Berlin` or `Asia/Kolkata`. Default `UTC`. |
| `input` | The run input, a JSON object up to 256 KiB. Default `{}`. |
| `priority` | 0 to 9, as for a submitted run. Default 0. |
| `overlap` | `skip` (default) leaves out a time while the schedule's previous run is still active. `allow` starts it anyway. |
| `enabled` | `false` creates the schedule paused. |

A workspace can have 50 schedules. Each scheduled run is submitted as the member who last saved the schedule.

### Cron expressions

Each field takes a value, a range (`1-5`), a step (`*/15`, `8-18/2`), a list (`1,15`) or `*`. Months and weekdays also take names (`JAN`, `MON-FRI`), and Sunday is 0 or 7. `@hourly`, `@daily`, `@weekly`, `@monthly` and `@yearly` are shorthands.

| Expression | Runs |
| --- | --- |
| `0 9 * * 1-5` | Weekdays at 09:00 |
| `*/15 * * * *` | Every 15 minutes |
| `30 8 1 * *` | On the 1st of every month at 08:30 |
| `0 9,17 * * *` | Every day at 09:00 and 17:00 |
| `0 0 13 * 5` | On the 13th and on every Friday, as in classic cron when both day fields are set |

Times follow the schedule's time zone, including daylight saving time. A time skipped when clocks go forward runs just after the gap. A time that happens twice when clocks go back runs once, unless the hour field is `*`, so that every-15-minutes schedules keep their rhythm.

`GET /schedules/preview?cron=0+9+*+*+1-5&timezone=Asia/Kolkata` describes an expression and returns its next five times. `agentos schedules preview "0 9 * * 1-5" --tz Asia/Kolkata` does the same from a terminal.

## What happens at each time

Workers check for due schedules every two seconds. Starting the run, recording the time and moving the schedule to its next time commit together, and the run's submission key names the schedule and the time, so a time never starts two runs.

A time can also start no run. The schedule's **History** shows why:

| Result | Meaning |
| --- | --- |
| Started | The run started. It links to its schedule, and the run page names the schedule. |
| Skipped: the previous run was still active | `overlap` is `skip` and the schedule's last run had not ended. |
| Skipped: no published version to run | The pinned version was deactivated, or the agent has no published version. |
| Skipped: the monthly budget was used up | A stopping budget refuses real-model runs. [Set a monthly budget](budgets.md) |
| Skipped: the pending run limit was reached | The workspace has as many unfinished runs as it may hold. |
| Missed | The time passed more than an hour ago, for example while AgentOS was stopped. |

After an outage, a schedule handles only the first time it missed. That time starts its run late if it is less than an hour old and is recorded as missed otherwise. The schedule then continues from now, so an outage never causes a burst of runs.

**Run now** starts one run at once with the schedule's agent, input and priority, without changing its next time. It does not check overlap. **Pause** stops a schedule; **Resume** continues from now, so times missed while it was paused do not run. Deleting a schedule removes its history, and its runs remain.

## Pause and resume a run

**Pause** on a run's page, `POST /runs/{id}/pause` or `agentos pause RUN`:

- A **queued** or **retrying** run pauses at once.
- A **running** run answers 202 with `PAUSE_REQUESTED`. Its worker finishes the step in progress and pauses before the next one, so no model or tool call is cut off. The run then releases its slot.
- A run **waiting for a reviewer** is already stopped and cannot be paused. Decide on the tool call or cancel the run.

**Resume** queues a paused run again. A worker continues from its last checkpoint: completed steps are not repeated and their model calls are not paid for twice. Resuming before the worker reached its pause point withdraws the request, and the run keeps running.

A paused run keeps its place in the workspace's pending run limit, and its deadline still applies: a run paused past its deadline times out. A paused run can be cancelled.

| Route | Answer |
| --- | --- |
| `POST /runs/{id}/pause` | 200 with the run `PAUSED`, or 202 with `PAUSE_REQUESTED` while the current step finishes. 409 `run_not_pausable` for a run waiting for a reviewer or one that has ended. |
| `POST /runs/{id}/resume` | 200 with the run `QUEUED`, or `RUNNING` when the pause had not taken effect. 409 `run_ended` for a run that has ended. |

## API

All routes use the tenant prefix.

| Route | Who | Purpose |
| --- | --- | --- |
| `GET /schedules?agent_id=` | Any member | Schedules with their description, next time and last result. |
| `GET /schedules/preview?cron=&timezone=` | Any member | An expression in words and its next five times. 422 explains a mistake. |
| `GET /schedules/{id}`, `GET /schedules/{id}/fires` | Any member | One schedule, and what happened at each of its times, newest first. |
| `POST /schedules` | Developer or administrator | Create a schedule. 201. |
| `PATCH /schedules/{id}` | Developer or administrator | Change any field but the agent. `"agent_version_id": null` follows the newest version again, and `enabled` pauses or resumes. |
| `POST /schedules/{id}/run` | Developer or administrator | Start one run now. 201 with the run. 409 `version_unavailable` when there is no published version. |
| `DELETE /schedules/{id}` | Developer or administrator | Delete the schedule and its history. 204. |

Creating, changing, deleting and running a schedule are recorded in the audit log.
