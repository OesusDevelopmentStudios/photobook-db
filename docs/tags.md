# Tags

Every photo and video in photobook-db is described by its tags. You add them in the Photobook app; the server
arranges the files in folders by some of them and keeps the vocabulary. As the admin, you manage that vocabulary in
the web admin under **Media Tags**: add, rename, merge and delete tags, give tags an owner, and say which tags imply
others. In the auto-tagging edition the server also adds tags by itself, as it learned them: see
[Auto tagging](auto-tagging.md).

## Namespaces

A tag is written `namespace:name`, e.g. `author:sample_artist` or `general:beach`. A tag without a namespace is a
`general` one. Names are lower case, with `_` for spaces.

| Namespace | Tags per photo or video | What it holds |
|---|---|---|
| `category` | one | `photo` or `artwork`; the admin may add values |
| `rating` | always one | who may see it, from most open to strictest: `public`, `private`, then the admin's own |
| `author` | any number | who made it |
| `character` | any number | who is in it |
| `general` | any number | anything else |
| `album` | any number | the albums it is in, with its variants, in their own order |
| `meta` | any number | set by the server: the year it was taken (`meta:2015`) and facts of the file (e.g. `meta:video`) |
| `copyright` | any number | whose it is: set by hand, and by the owners of its other tags (see below) |

Two more `meta` words are for searching only: `meta:in_album` finds what is in an album, `meta:has_variants` what has
variants, and with a `-` before them what is in none or has none. They count only the albums and variants the user may
see, so nobody can be restricted from them. Photos and videos are not searched by the name of an album: `album:` is
refused in their search.

Every photo and video has a rating: without one it gets the most open. Another rating replaces it, but it cannot be
taken off. When the admin deletes a rating, its photos and videos get the next stricter one, or the next more open one
if it was the strictest.

The update to 0.4.0 gives photos and videos that had no rating a new one, `unrated`. It is the most open, so everybody
still sees them. Search for `rating:unrated` to give them other ratings; it can be moved, renamed and deleted like any
other.

The admin orders, adds, renames and deletes them on the **Ratings** page. If a new order would let a user see more, it
asks first and names them.

Each user can have a **highest rating** (under **Users**): they see photos and videos up to it, and the stricter ones do
not exist for them. When that rating is deleted, the user's limit becomes the next more open one, so nobody sees more.

Albums have tags of their own too, on the **Album Tags** page: `category` (one; the admin sets its values), `general`,
`copyright`, `meta` (set by the server: the year of its oldest photo or video) and namespaces you add. They are apart
from the photos' and videos' tags, even where a namespace has the same name, and have no owners or implications. The
`album` tags of photos and videos stay under **Media Tags**.

An album's authors are those of its photos and videos, unless others are chosen for it. `author:sample_artist` finds its
albums among the albums, as it finds its photos and videos among those.

An album is as strict as its strictest photo or video. For a user below that, the album does not exist: not in the
list, not as a tag and not in a search. Its photos and videos they may see are still there, outside of it. An album
can also have a rating of its own; a more open one shows the album, but never a photo or video above the user's highest
rating. With `{album}` in the path template, a file's path still names the album.

An album goes with its last photo or video, and with it its name, rating and tags. What is in Recovery still counts: the
album goes when that is deleted for good. Only an album that a user is restricted from stays, so that it is still hidden
from them if somebody fills it again.

Add namespaces of your own on the Media Tags page, with one tag or any number per photo or video. The library's
folders follow the path template in Settings, by default `{category}/{author}/{year}`: renaming a tag of a namespace
in it moves the files, in a job the page links to.

## A tag's page

In a namespace's list, click a tag to open its page. It shows how many photos and videos have the tag and holds
everything you can do with it: its owner, its implications, Rename and Delete. The list itself keeps a quick rename
(the pencil).

## Owners

Two tags may share a name and still mean different things: the hero of one studio's films is not another studio's.
Such a tag gets an **owner**: `character:hero@studio_a`. Owners are allowed in `character`, `general` and custom
namespaces without fixed values.

- Users give a tag an owner by typing `hero@studio_a` like any tag; a new owner is made by using it.
- A photo or video gets a `copyright:` tag for each owner of its tags, by itself: `character:hero@studio_a` brings
  `copyright:studio_a`. It cannot be taken off while a tag of that owner is there, and goes with the last of them.
- Users can also set `copyright:studio_a` by hand, with or without such tags. Then it stays until someone takes it off.
- Searching for `hero` finds every owner's hero and the one without an owner; `hero@studio_a` finds only that one;
  `copyright:studio_a` finds everything of that owner's.
- An owner can have an owner of its own, one level up: a game of a studio is `copyright:game_a@studio_a`, typed so when
  the game's tag is new. Then `hero@game_a` brings both `copyright:game_a` and `copyright:studio_a`, and a search for
  `hero@studio_a` finds `hero@game_a` too, as do restrictions and the tagger's terms; typing `hero@stu` suggests it. A
  copyright name is one tag: typed without its owner, it is still the game of that studio, and typing another owner is
  refused. An owner that has an owner owns no other owner, so there are two levels at most.
- On an owner's page, **Owner** sets, changes or removes the owner of the owner itself (the game's studio); its photos
  and videos and those of its tags follow, and restricted tags keep hiding what they hid. A studio renamed, merged
  into another or deleted takes its games along, or leaves them without an owner.
- On a tag's page, **Owner** sets, changes or removes the owner of every photo and video with the tag at once. It asks
  first; if `hero@studio_a` exists already, the two merge.
- An owner's own page (`copyright:studio_a`) lists the tags it owns. Renaming the owner renames all of them
  (`hero@studio_b`); deleting it leaves them without an owner (`hero`, merged into `hero` if that exists).

## Implications

A tag can **imply** others: every photo and video with `house` also gets `building`, and if `building` implies
`structure`, that too. Set them on a tag's page under **Implies**; **Implied by** lists the tags that imply it.

- An implication applies at once to the photos and videos that have the tag, and to every one that gets it later,
  whoever adds it: an upload, a user in the app, a rename.
- Implied tags are ordinary tags. While `house` is on a photo, `building` cannot be taken off it: it comes back. When
  the implication or `house` goes, the photo keeps `building`.
- In a namespace with one tag per photo or video, an implied value replaces the photo's value: if `sketch` implies
  `medium:pencil`, a photo tagged `sketch` gets that instead of `medium:ink`.
- Refused: a tag implying itself, also through others (a cycle); author, category, album, meta and copyright tags on
  either side; a tag that would imply two values of a one-tag namespace (`medium:pencil` and `medium:ink`), or give
  that to any photo or video that has it. The page says why.
- An implied tag that a user may not see (a restricted tag) makes the user's change fail, as if they had added that
  tag themselves.

## Renaming, merging, deleting

- **Rename** changes the tag on every photo and video. A tag stays in its namespace.
- Renaming a tag to one that exists **merges** them, after asking: the photos and videos of both end up with one tag.
  An album keeps its order; the merged album's photos and videos come after the other's.
- Implications follow a rename. In a merge, the tag you merge into keeps its implications and gets those of the tag
  you merge, except any that would repeat one or go round in a circle; if together they would imply two values of a
  one-tag namespace, it gets none of them. Another tag's implication that would give the same photos and videos
  another value of such a namespace is dropped. The question before the merge lists everything that goes.
- **Delete** takes a tag off every photo and video, after asking, and deletes its implications both ways.
- Restricted tags (under **Users**) follow renames, merges and deletions. A restriction is never loosened: where a
  rename leaves other tags of the old name (another owner's), the restriction keeps them too.

## Tags from before 0.3.2

Owners came with 0.3.2, and with them a meaning for `@` and the namespace `copyright`. The update changes the tags that
used either:

- A name with one `@` in it is read as a tag and its owner, where owners are allowed: `character:hero@studio_a` is now
  `hero`, owned by `studio_a`.
- Any other `@` becomes `_`: `album:trip@home` is now `album:trip_home`. If that tag exists already, the two merge.
- A namespace of your own called `copyright` is now `old_copyright`, with all its tags, also in the path template.

Restricted tags follow these changes, so nobody sees more than before. The update moves no files.
