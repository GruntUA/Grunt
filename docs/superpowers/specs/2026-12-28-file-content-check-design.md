# Checking what an uploaded file really is

## Why

A public form takes a file's type from its name, so a script called
`x.php.jpg` is stored as an image. Files are only ever served as downloads,
never run, but staff open them and mail carries them on.

## Goals

- `store(..., verify=True)` refuses a file whose content is not what its name
  says, before anything is written.
- `x.php.jpg` is refused, `letter.12.2026.pdf` is not.
- Real people's files pass: a photo saved under another image extension, a
  password-protected `.docx`, an RTF called `.doc`.

Not here: antivirus, macros, a script hidden after a valid image's data.

## Approaches

1. **A flag on `store` (chosen)** - forms open to strangers ask for the check.
2. Always check: staff upload `.xls` files from registries that are HTML
   inside, inbound mail and imports carry worse; they would start failing.
3. A type detection library (libmagic): a system dependency for a dozen types.

## Decisions

- Images are opened by Pillow (`verify()`), limited to JPEG, PNG, GIF, WebP.
  One raster image under another's name is stored by its real type and
  extension.
- PDF, Office (old, new, encrypted, OpenDocument), ZIP, text and signatures by
  their leading bytes; new Office files by the parts inside the archive.
- Tried on 9000 files of a real site: an old Word file called `.odt` and an
  OpenDocument one called `.doc` had to be let in. An image of over 179
  megapixels is refused: Pillow will not open it, as it may be a bomb.
- A known extension outweighs the MIME type sent along: the sender picks that,
  and whoever opens the file goes by the name.
- A type nobody described passes unless it starts like a program or a script.
- An inner extension of a program or a web page (`.php.jpg`, `.exe.pdf`) is a
  refusal. Endings that are also domains or initials (`.com`, `.pl`) are not
  in the list.
