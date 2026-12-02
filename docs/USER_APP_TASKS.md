# Task list for the user app

Owner order, 3 Dec 2026: "small things on this platform is heavy to run, u can
make one list on repo for such things, when the App will be published for users
in real n put this and other if I add there in Task list for User app".

Items here are NOT built in the paper app. Each one waits for the day the app is
published for real users. The owner adds to this list; each entry keeps the
owner's words, why it was parked, and what building it would involve.

| # | From | What | Why it is parked | What building it involves |
|---|------|------|------------------|---------------------------|
| 1 | Upgrade Table row D3 (3 Dec) | An outside check of the app every 5 minutes in market hours that tells the owner's phone when the app stops answering or no exit pass has run for more than 35 minutes; plus two missing phone alerts: a rotation stopped on a failed save, and a 15:25 square-off that could not run. | Owner: "Not needed, small things on this platform is heavy to run". Today the phone alerts run inside the app, so when the app sleeps or crashes nothing tells the phone (the 58-hour outage in September went unseen). | A small watcher outside Render (a scheduled job elsewhere) that reads `/healthz` and pushes to the phone; two new push lines inside the app. |
| 2 | Upgrade Table row S8 (3 Dec) | A second, independent record of every sale, written before the sale counts as done, and replayed at boot. | Owner: "keep as open in restart, but the second record work, put in pending for user app list". Today, when the database refuses saves, a sale lives only in memory and the position comes back as open after a restart; that stays as it is in the paper app. | A second store (separate from the main database) for sale records; at boot, re-apply any sale that the main book does not show; journal and push which positions came back after a reload. |
