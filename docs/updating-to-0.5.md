# Updating from 0.4 to 0.5

## What changes in the library

**Variants** share their authors and their category. A change to one changes them all. Ratings and all other tags stay
each variant's own.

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

**Authors** no longer have an owner: `author:sample_artist@sample_studio` becomes `author:sample_artist`, one with the
author of that name if there is one. The photos and videos keep the tag `copyright:sample_studio`, which can now be
taken off by hand. Restricted tags and the tagger's terms lose the owner too, so they then name everything of that
author.
