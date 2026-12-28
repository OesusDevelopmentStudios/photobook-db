# Auto tagging

photobook-db can tag photos and videos by itself. It learns from the tags people give: once enough
photos of a category have a tag, it adds that tag to the others that look the same, and keeps learning as people
correct it. You turn it on per category, in the web admin's **Tagging** page.

It needs the **auto-tagging edition** of the server and a faster computer than the standard edition: see
[What it needs](#what-it-needs). Everything happens on the server's computer. The picture models run there, without
any network access, and nothing about your photos leaves it.

## The two editions

The auto-tagging edition is the standard server with the picture models added: a larger image (about 620 MB instead
of 230 MB) whose tags end in `-autotag`, e.g. `0.4.0-autotag` or `latest-autotag`. The install script asks which one
you want, or takes it as an option:

```sh
curl -fsSL https://github.com/OesusDevelopmentStudios/photobook-db/releases/latest/download/install.sh | sh -s -- --auto-tagging
```

- `--auto-tagging` installs the auto-tagging edition, `--no-auto-tagging` the standard one. Running the script again
  with the other option switches the edition; the library, the database, the tags and the tagging settings stay.
- Updates, also from the web admin, keep the edition.
- Below 2 GB of memory auto tagging is not possible, and the script refuses it. `--force-auto-tagging` installs it
  anyway and tells the server to let you turn it on (`PHOTOBOOK_AUTO_TAGGING_FORCE=1` in the unit file).

In the standard edition, the automatic tags the server added before stay as they are, and so does everything people
did with them.

## What it needs

The [install guide](install-guide.md#what-you-need) lists what each edition needs.

**Not recommended:** a Raspberry Pi and similar small boards. It may work, but each picture takes many seconds and
the first reading days. Use the standard edition there.

When the server starts, it checks the computer: the processor, cores, memory and free disk space, and how long three
pictures take with each model. **Settings → Tagging → This computer** shows the seconds per picture. If the computer
falls short of something, the page also says:

- **Not recommended**, with what the computer lacks. You can turn auto tagging on and see how it goes.
- **Not possible**, e.g. below 2 GB of memory or when the models do not load. Auto tagging cannot be turned on; the
  page says why.

## Turning it on

1. In the web admin, open **Tagging** and choose a category, e.g. `artwork`.
2. Set its **Mode**:
   - **Off**: the tagger leaves the category alone. Every category starts off.
   - **Preview**: it learns and shows what it would add, but adds nothing.
   - **On**: it adds the tags it learned, and keeps learning.
3. **Save.**

Starting with Preview shows what the tagger would do before it does it. The main switch in **Settings → Tagging**
turns auto tagging off and on for all categories at once.

## What it learns

The tagger first reads every photo and video of the category once, with its picture model, and keeps what it read in
`autotag.sqlite3` in the database folder. That first reading takes a while ([What it needs](#what-it-needs)); the
page shows "Analysing 1,200 of 10,000 items" meanwhile. After it, only new items and changed files are read.

It then learns each tag of the category from the items people gave it:

- A tag needs enough **human examples**: by default 60 for the drawings model and 100 for the photos model.
- The tagger tests what it learned on examples it did not learn from. A tag is **ready** when the tagger is right at
  least as often as **Right at least** asks (by default 90% of the items it would add the tag to).
- The page lists each tag with its examples, how often it was right and how many items have it from the tagger (in
  Preview: how many it would add it to), and **Ready** or **Not accurate enough**. A tag with at least a third of the
  examples it needs shows how many more it lacks: tag a few more items by hand, and it may become ready.

Both numbers are in **Settings → Tagging**, per picture model, as are the **CPU cores** the tagger may use (1 by
default, at most half of the computer's). The tagger works at the lowest priority: with one core, searches took 2%
longer while it read.

It never learns categories, albums, `meta` and `copyright` tags, nor the namespaces of the path template, as those
would move files. Tags the tagger added itself count as examples only once someone keeps them.

It learns again 10 minutes after people last changed the category's tags, at most once an hour, and at once after a
saved setting. New photos and videos get the learned tags within about a minute.

## Each category's settings

- **Picture model:**
  - **Drawings** (WD ViT Tagger v3) was trained on drawings and illustrations.
  - **Photos** (DINOv2 small) was trained mostly on photos, and is faster.
  - **Automatic**, the default, compares both on the category's tagged items and uses the better one, shown as "now:
    …". It compares them again when the number of tagged items has doubled.
- **Skip items with:** the tagger leaves items with these tags alone, e.g. `general:sketch`.
- **Never add:** tags it never adds, e.g. `general:*`. It never adds or learns ratings, whatever stands here.

The terms are written as restricted tags are (under **Users**): one per line, `*` for any name. **Restore Defaults**
sets the picture model and the terms back; the mode stays. The settings follow a renamed category; a deleted one takes
its settings with it.

## Automatic tags

In the app, a tag the server added is marked with a wand. Editing the tags:

- **Keep This Automatic Tag** makes it the user's: the mark goes when you save. Typing the tag again in a field of tags
  does the same.
- **Remove This Tag** takes it off, and the tagger never adds it to that item again.
- **Restore This Tag** brings back a removed tag, as automatic.

The tagger only ever takes back its own tags, never one a person gave or kept, and never one that a restricted tag
names. It never adds a tag a person removed from that item. In a namespace with one tag per item, it never replaces a
person's value, nor one that a restricted tag names. So a restricted user never sees more because of the tagger. A tag
it adds may imply others, as any tag does.

## Duplicates

The tagger also finds photos and videos that are nearly the same, such as a smaller copy of a photo, in the categories
it reads (**Preview** or **On**). A video is compared by a single picture of it. The web admin's **Duplicates** page
lists them, the most alike first; a click on a row opens it side by side in full. Under each
one are its buttons:

- **Open File**.
- **Merge into This One** gives this one the tags of all others shown there and their places in albums, and moves the
  others to **Recovery**. Where a photo or video has only one tag, such as its rating, and theirs differ, it asks which
  one to keep. Bringing the others back does not take the tags off again.
- **Link as Variants, This One First** links all that are shown there: the library then shows this one for them.
- **Not a Duplicate**: this one is different from the others, and is not listed with them again.
- **Remove** moves this one to **Recovery** at once.

After each decision the next duplicates open. Photos and videos that are linked as variants of each other are not
listed.

It looks for them once after the server starts, when everything is read and learned, and later 10 minutes after it last
read something new, at most once an hour.

## Turning it off

Turning a category off, or auto tagging as a whole, asks what to do with the automatic tags, if there are any:

- **Keep the automatic tags:** they stay, with their marks, and the tagger adds no more.
- **Remove them:** every tag the tagger added goes, restricted tags too. Tags a person kept stay, and so
  does what people removed.

## The fingerprints file

`autotag.sqlite3`, beside the database, holds what the tagger read of each picture, what it learned, and which pictures
are nearly the same. It is in no backup: the tagger can make it again, if it is lost or damaged, by reading every
picture again. Copy it along with the library to save that time.

## The picture models

Both models are used under the Apache License 2.0; the image has the licence and a notice beside them, in
`/opt/photobook-models`.

- **WD ViT Tagger v3** by SmilingWolf, <https://huggingface.co/SmilingWolf/wd-vit-tagger-v3>. Changed for
  photobook-db: its last layer (its own tag names) is removed and its weights are compressed to 8 bits.
- **DINOv2 small** by Meta AI, <https://huggingface.co/facebook/dinov2-small>, converted and compressed to 8 bits by
  onnx-community; not changed here.
