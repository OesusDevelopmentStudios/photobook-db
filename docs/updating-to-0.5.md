# Updating from 0.4 to 0.5

## What changes in the library

**Variants** share their authors, their category and their albums. A change to one changes them all. Ratings and all
other tags stay each variant's own.

Photos and videos that are linked as variants stay linked, in the same order, if their authors and categories agree:

| Before the update | After it |
|---|---|
| The same authors and the same category | They stay together |
| Some have no authors, or no category | They stay together, and those get the others' |
| Different authors or categories | Those that agree with the first one stay together. Each of the others stands alone, with the authors and the category it had |

- "The same authors" means all of them: one by `author:sample_artist` and one by `author:sample_artist` and
  `author:other_artist` differ.
- Each one that leaves stands alone, even if it agrees with another one that leaves: if the first is by
  `author:sample_artist` and two more are by `author:other_artist`, there are three separate ones afterwards.
- Variants in Recovery do not decide who stays, unless all of them are there.
- No file, author or category is lost, and nobody sees more than before. Some may see less: a variant that gets an
  author or a category is hidden from users restricted from it.

If any were split, the server's log has a line with the number of groups, but not which ones they were:

> Variants share their authors and category now: 1 group(s) of variants that differ in them were split.

To put them together again, give them the same authors and the same category, then link them as variants. Variants that
differ in these can no longer be linked.

**Albums** hold whole media, with all variants. Those that stay together are in every album that one of them was in, at
the first of their places there; different albums do not split them. The order of an album and all that was set for it
stay. This can change how an album looks:

- It shows the first variant, even if only another one was put into it before.
- An album without a rating of its own is as strict as its strictest variant. If one that is stricter than the rest of
  the album joins it this way, the album disappears for users limited to a lower rating. Their photos and videos are
  still there. To show the album to them again, give it a rating.

Variants that stand alone after the update are only in the albums they were in themselves.

**Empty albums** no longer stay: an album goes with its last photo or video, and with it its name, rating and tags. Before,
it was only hidden, and came back with the next photo. What is in Recovery still counts as being in the album.

**Searching by album:** photos and videos are no longer searched by album, and `album:trip` is an error there. Look for
the album among the albums instead: a word finds its tags, text in quotes its name, e.g. `"summer trip"`. In place of
`album:*` and `-album:*` write `meta:in_album` and `-meta:in_album`, also in the filters of tabs.

**Restricted albums:** a user restricted from `album:trip` stays restricted from that album, also when it is renamed.
`album:trip*` becomes a restriction from each album whose tag starts so at the update. Albums made later are not among
them, and a restriction from an album that does not exist goes. If a user has such a line, look at it under **Users**
after the update, and restrict them from new albums as you make them, or by a tag or a rating.

**Authors** no longer have an owner: `author:sample_artist@sample_studio` becomes `author:sample_artist`, one with the
author of that name if there is one. The photos and videos keep the tag `copyright:sample_studio`, which can now be
taken off by hand. Restricted tags and the tagger's terms lose the owner too, so they then name everything of that
author.
