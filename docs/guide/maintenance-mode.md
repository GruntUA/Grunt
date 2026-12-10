# Maintenance mode and announcements

## Announcements

**System announcement** (`SystemAnnouncement`, System Manager only) puts a
banner at the top of Desk for every user - planned works, news:

- **Message** - shown as is;
- **Level** - Info, Warning or Critical (red, shown first);
- **Show from / Show until** - the period; empty - right away / until disabled.
  The browser checks the period itself, so a banner appears and goes without a
  reload;
- **Can be dismissed** - a user can close the banner; it shows again once the
  announcement is changed;
- **Enabled**.

A change reaches open Desk pages at once (realtime event
`system_announcements`). Public sites show no banners.

## Maintenance mode

While the mode is on, the site is **read-only**: users can sign in and look at
their data, nothing is saved. Desk shows a banner that can't be closed; a save
keeps the edits in the form and says why it did not go through. API clients
get **HTTP 503** with `Retry-After: 60`:

```json
{"success": false, "error": {"code": "MAINTENANCE", "message": "Maintenance in progress, …"}}
```

Turn it on and off:

```bash
grunt maintenance on "Оновлення системи, 10-15 хвилин"   # --site S; no message - a generic text
grunt maintenance status
grunt maintenance off
```

or in Desk: **System Settings → Logs & maintenance → Turn maintenance mode on**
(asks for the message; the same button turns it off). The permission is
`grunt.manage_maintenance`.

### What stops while it is on

- Every INSERT/UPDATE/DELETE/DDL from the web server and the task worker is
  refused by a guard on the site's database engine. `grunt migrate`,
  `grunt db backup/restore` and the other CLI commands are not guarded - they
  are the maintenance.
- Exceptions: sign-in, sign-out, the session refresh, single sign-on and the
  switch itself.
- The scheduler skips its firings (nothing is logged). Tasks of the site wait
  in the worker until the mode ends, then run; nothing is lost or failed.
- Writes that ride along with reads are skipped quietly: an API key's
  "last used", page views, a share link's view count, performance metrics.
  The search index fill waits.

### How it works

The flag is the file `sites/<site>/maintenance.json`, not a database row - it
is readable while a migration holds the database, and every process of the
bench sees it:

```json
{"enabled_at": "2026-12-09T18:00:03+02:00", "message": "…", "source": "manual", "by": "cli"}
```

A process looks at the file at most once a second. A web process tells its
Desk clients within a few seconds when the flag changes (realtime event
`maintenance`); a refused write turns the banner on at once too.

From Python: `grunt.site.maintenance` - `is_active(site)`, `get(site)`,
`enable(site, message, source, by)`, `disable(site)`, and `allow_writes()`
for code that must write while the mode is on.

## `grunt update`

`grunt-cli` with maintenance support (GruntUA/grunt-cli#12) turns the mode on
(`source: update`) when it is about to migrate - before the backup - and off
once the services are restarted. If the backup, the migration or the restart
fails, or the update is interrupted, the mode **stays on**: check the site,
then `grunt maintenance off`. The next successful `grunt update` clears such a
leftover. A mode turned on by hand (`source: manual`) is never turned off by
`grunt update`.

With an older `grunt-cli` nothing happens by itself - wrap the update by hand:

```bash
grunt maintenance on "Оновлення системи"
grunt update
grunt maintenance off
```
