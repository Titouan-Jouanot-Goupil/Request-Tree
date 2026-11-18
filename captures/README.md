# captures/

Real `.har` captures used by the **tests métiers** (`backend/btests/`).

Nothing in here is committed. A capture of a real session carries live session
cookies, bearer tokens, SAML assertions and — because browsers do not reliably
scrub them — the password that was typed into the login form. `.gitignore`'s
`*.har` rule covers this directory, and `.dockerignore` keeps it out of every
image. The test runner reads it through a read-only bind mount instead.

So a fresh clone has an empty `captures/` directory, and every business case
whose capture is absent **skips** with a message naming the file it wanted. That
is deliberate: the suite still runs, and nothing fails just because the capture
is not on this machine.

## Adding a capture

1. Capture it. The app's own guide covers this properly — open the website and
   click **How to capture a good .har**. In short: clear the site's cache and
   cookies entirely, open the inspector, turn on persistent logs, sign in, then
   click through to the page you care about one request at a time, avoiding
   `target="_blank"` navigations. Then export the whole log.
2. Drop it in here with a short, shell-safe name: `schedule.har`,
   not `example.com_Archive [26-10-20 14-28-28].har`.

   The cases expect these names today:

   | file | case | what it captures |
   | --- | --- | --- |
   | `schedule.har` | `agenda` | sign-in, then the week's schedule on si-etudiants |
   | `notes.har` | `notes` | sign-in, then the grades page (`MesNotes`) on tomcatprod9 |
   | `todo.har` | `moodle-todo` | sign-in to Moodle, then the dashboard's to-do list |
   | `agenda-river.h.minet.net.har` | `river-login`, `river-session` | river's timetable |
3. Copy the closest existing case in `backend/btests/cases/` to a new
   `cases/<nn>_<name>.py` and fill in the measured numbers. `10_agenda.py` is
   the one to copy for a page reached through a redirect chain;
   `30_moodle_todo.py` for an API call that shares its path with others
   (`Target(query=...)` tells them apart);
   `20_river_login.py` for a JSON API; `21_river_session.py` for a flow whose
   requests are linked by a value the page generated itself. The comments in
   each say where every number comes from and how to obtain it for a new
   capture:

       cd backend && python -m app.analyze_cli ../captures/<name>.har \
           --target-match /the/page/you/want

   prints the root label, the hop count and the ancestor count to put in the
   case, and the chain it found.

The unit tests look here too: `test_real_capture.py` picks the capture that
recorded `cas.imtbs-tsp.eu` (by host, not by file order) and skips if none did.
