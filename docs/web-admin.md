# The web admin

The server's own pages, at `/admin` under its address, e.g. <http://localhost:8737/admin>. Here the admin manages the
accounts, what each person may see, the vocabulary of tags and the server itself. Photos and videos are uploaded,
tagged and put into albums in the Photobook app.

Only the admin account can log in here. A login ends after 12 hours, or when the browser is closed.

| Section | What it is for |
|---|---|
| [Overview](#overview) | what the server holds and does right now |
| [Users](#users) | accounts, and what each may see and do |
| [Media Tags and Album Tags](#media-tags-and-album-tags) | the tags, their namespaces, owners and implications |
| [Ratings](#ratings) | how strict each rating is |
| [Tagging and Duplicates](#tagging-and-duplicates) | only in the auto-tagging edition |
| [Recovery](#recovery) | deleted photos and videos |
| [Settings](#settings) | uploads, folders, updates and the server itself |

## Overview

The number and size of the photos and videos, the server's version, its folders and the free disk space. Below:

- **Running jobs:** work the server does in the background, such as moving files after a change of the path template,
  and the uploads coming in. A click on a job's number shows its progress. A job goes on after a restart.
- **Warnings:** uploads of the last 30 days that the server refused, with the user and the reason. Dismiss them once
  they are settled.
- **Finished jobs:** those that went well disappear after 24 hours. Failed ones stay until you remove them; their page
  says what went wrong.

## Users

The server has one admin account, made at the first start. It sees everything, and it cannot be deleted. Everyone else
gets a standard account with **Add New User**: a username and a password of at least 8 characters.

The admin's password is changed on the admin's page here. If it is forgotten, set a new one in a terminal on the
computer the server runs on, while the server runs:

```sh
podman exec -it photobook-db photobook-db reset-admin-password
```

It also shows the admin's username, and logs the admin out on every device.

What a standard user may do:

- **See** photos, videos and albums within the limits below, and change their tags and albums. Everybody works on the
  same library: there are no private tags or albums.
- **Upload** photos and videos.
- **Delete** what they can see, only with **May delete photos and videos**. Deleted ones go to [Recovery](#recovery).

### What a user may see

Two limits work together. What they hide does not exist for the user: it is in no list, search, count or album, and
nothing says that something is missing. Only an upload can tell: the server refuses a file it already has, also when
that one is hidden from the user. A change of the limits applies at once.

- **Highest rating:** the user sees photos, videos and albums up to this rating, and none that are stricter. **Every
  rating** sets no limit, also for ratings added later.
- **Restricted tags:** the user sees no photo or video with any of these tags, and cannot give the tags. Write one per
  line, e.g. `general:draft`; `*` at the end stands for any ending, e.g. `character:*`. A tag that does not exist yet
  can be named too. Ratings cannot be named here: use the highest rating.
- **Restricted albums** are named there too, e.g. `album:trip`. The restriction is one from the album itself: it stays
  when the album is renamed, and goes over to the other album when the two are merged. `album:trip*` stands for the
  albums there are when you save, and becomes one line for each. An album made later is not restricted.

For example, a guest with the highest rating `public` and the restricted tag `general:draft` sees what is `public` and
no draft.

### Changing and removing an account

- A **new password** logs the user out on every device.
- **Devices** lists where the user is logged in. The app stays logged in until the user logs out or you log the device
  out here, e.g. after a laptop was lost.
- **Remove User** deletes the account. The photos and videos the user uploaded stay in the library.

After 10 failed logins within 15 minutes an account has to wait before the next try.

## Media Tags and Album Tags

**Media Tags** holds the tags of photos and videos, **Album Tags** those of the albums themselves. Both list the
namespaces; the pencil or the eye opens a namespace with its tags. How namespaces, owners, implications, renaming and
merging work is in the [tags guide](tags.md).

- **Add New Namespace** makes one of your own, with one tag or any number per photo, video or album.
- Built-in namespaces cannot be removed, nor one the path template uses. Removing another takes its tags off everything;
  the photos, videos and albums stay.
- Some namespaces have **fixed values**, such as `category`: users choose from the list and only you add to it.
- The server sets `meta` tags itself, so they can only be viewed.

## Ratings

All ratings from the most open to the strictest, with the number of photos and videos and the users whose highest
rating it is.

- **Reorder** them by dragging or with the arrows. If somebody would see more in the new order, the page names them and
  asks first.
- A **new rating** starts as the strictest, so nobody with a highest rating sees it until you move it.
- The **most open** rating is also what an upload without a rating gets.
- **Rename** changes it on every photo and video.
- **Delete** gives its photos and videos the next stricter rating, or the next more open one if it was the strictest;
  those of the strictest can then be seen by more people. The last rating cannot be deleted, nor one that is a user's
  highest while there is no more open one.

A library from before 0.4.0 may have the rating `unrated`: see
[Updating from 0.3 to 0.4](updating-to-0.4.md#what-changes-in-the-library).

## Tagging and Duplicates

Both are there only in the auto-tagging edition of the server. **Tagging** says for each category whether and how the
server adds tags by itself. **Duplicates** shows photos and videos that are at least 98% alike, to merge, link, keep or
remove. Both are described in [Auto tagging](auto-tagging.md).

## Recovery

What users delete disappears for everyone at once, but its file, tags and places in albums are kept for some days: 7 by
default, set in **Settings → Library**. Until then it can be brought back here. What was deleted together stands in one
row, with who deleted it, when, and the time left. A click on a picture opens it in full.

- **Bring Back** returns the whole row, or a single file of it under **Show all files**, with its tags and album places,
  to everyone who could see it before.
- **Delete Permanently** removes the files now. This cannot be undone.

When the days have passed, the server deletes the files for good by itself. Somebody who uploads a deleted file again
while it is still here brings it back too.

## Settings

The field above the sections finds a setting by its name.

- **General:** the accent colour of these pages.
- **Uploads:** the largest image and video the server takes, 200 MiB and 4096 MiB (4 GiB) by default.
- **Library:**
  - **Path template:** the folders the files are sorted into, `{category}/{author}/{year}` by default. It can name any
    namespace, `{year}` and `{month}`. A photo without a tag of the namespace goes into `_unknown`, one with several
    into `_various`. A change moves every file, in a job, so do not move or rename files in the library folder
    yourself: the server looks for them where it put them.
  - **Days in Recovery:** 1 to 365. The change also counts for what is deleted already. If that would delete something
    for good at once, the page asks first.
- **Tagging:** auto tagging for all categories, and how much of the computer it may use: see
  [Auto tagging](auto-tagging.md).
- **Updates:** whether the server asks GitHub once a day for a new version, and the update itself.
- **Server:** the port and the folders. This and the update need the helper that the install script adds:
  see [Server Management](install-guide.md#server-management).
