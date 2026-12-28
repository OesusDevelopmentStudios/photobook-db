# Updating from 0.3 to 0.4

Photobook and photobook-db go together by their 0.x line: the app 0.4 needs a server 0.4, and the app 0.3 cannot connect
to one. Update the server first, then the app on every computer.

A server of any older version can be updated straight to 0.4. The library, the tags, the accounts and the settings
stay.

**If the server updates by itself** (`podman-auto-update.timer` is on and the unit names `latest`), it goes to 0.4
within a day of the release, without a backup of the database. To choose the time yourself, turn the timer off until
you have updated: `systemctl --user disable --now podman-auto-update.timer`.

## The server

**In the web admin**, if the server was installed with the install script: **Settings → Updates**, tick that the apps must
be updated too, enter your password and choose **Update**. The database is backed up to `backups/` in the database
folder first. If the new version does not start, the old one comes back with its database.

**By hand**, on the computer the server runs on:

1. Stop the server and copy the database, here from the default folder:
   ```sh
   systemctl --user stop photobook-db
   mkdir -p ~/photobook-before-0.4
   cp ~/Pictures/photobook-library/.photobook/photobook.sqlite3* ~/photobook-before-0.4/
   ```
2. If the `Image=` line of `~/.config/containers/systemd/photobook-db.container` names a version, e.g. `:0.3.3` or
   `:0.3.3-autotag`, change it to the new one. `latest` and `latest-autotag` stay as they are.
3. Download the new image, the one the `Image=` line names, and start the server:
   ```sh
   podman pull ghcr.io/oesusdevelopmentstudios/photobook-db:latest
   systemctl --user daemon-reload
   systemctl --user start photobook-db
   ```

The first start changes the database, which takes seconds. Afterwards a job reads the camera of the images stored
before, in the background: about ten minutes for 25,000 images on a desktop computer. The library can be used meanwhile.

## The app

Download the new Flatpak and install it over the old one, as
[Photobook's README](https://github.com/OesusDevelopmentStudios/photobook#install) describes. The login and the
settings stay.

## What changes in the library

**Ratings** now have an order, from the most open to the strictest, and every photo and video has one.

- The order is `public`, `private`, then your own ratings by the date you added them. Check it on the **Ratings** page.
- Photos and videos without a rating get a new one, `unrated`, the most open: everybody sees them as before. Give them
  other ratings in the app (search for `rating:unrated`), or move, rename or delete `unrated` on the Ratings page. As
  long as it is the most open, uploads without a rating get it too.
- If the path template names `{rating}`, a job moves the files that had none.

**Users** have a highest rating in place of restricted ratings. Nobody sees more than before, but some may see less:
whoever was restricted from a rating no longer sees the ratings after it in the new order. Check each user under **Users**
once the ratings are in the order you want.

**Albums** have a name apart from their tag: `vacation_2015` becomes "vacation 2015". They can have a rating and tags of
their own.

**Tags:**

- Every photo and video gets the year it was taken, e.g. `meta:2015`.
- `copyright` tags can also be set by hand. Those there are still follow from the owners of the other tags.
- Ratings the auto tagger gave become ordinary ones; it no longer adds or learns any.

**Hidden filters** from apps before 0.3.2 are gone. Tabs with a search of their own replaced them.

**Programs of your own** that use the API: `/preferences`, `include_hidden` and `effective_query` are gone. The API is
described at `/api/docs` on your server.

## Going back

The old version cannot read the new database, so going back needs the copy from before the update. What was changed
since is lost: tags, ratings and albums. Photos and videos uploaded since stay in the library folder, but the old
database does not know them. If a job has moved files since, e.g. for a new path template, the old database looks for
them in their old places: go back only if none has.

1. `systemctl --user stop photobook-db`
2. In the database folder, delete `photobook.sqlite3`, `photobook.sqlite3-wal` and `photobook.sqlite3-shm`, as far as
   they are there, and put the copy in their place as `photobook.sqlite3`. The web admin's backups are in `backups/`
   there, named after the version that made them, e.g. `photobook-0.3.3-….sqlite3`.
3. In the unit file, name the old version, e.g. `Image=ghcr.io/oesusdevelopmentstudios/photobook-db:0.3.3`, or
   `:0.3.3-autotag`.
4. `systemctl --user daemon-reload`, then `systemctl --user start photobook-db`
