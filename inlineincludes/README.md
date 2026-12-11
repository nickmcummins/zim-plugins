# Inline Includes - a Zim plugin

A plugin for [Zim Desktop Wiki](https://zim-wiki.org) that shows the content
of other files and of subpages inline in a page:

- **CSV files as tables** - `.csv` and `.tsv` files are shown as a table, the
  delimiter is detected automatically.
- **Source files as code blocks** - any other text file is shown as a code
  block with syntax highlighting, optionally only a range of lines.
- **Subpages** - list the subpages of a page with a button per subpage to show
  or hide its content. Or use the *View > Show Subpages Inline* toggle to
  show the subpages below every page that has them, without changing pages.

Included content is read-only and is never stored in the page itself. The page
only contains a short directive, the content is read again when the page is
shown or exported. When the file changes on disk, or a subpage is saved, the
view is updated.

## Installation

Clone this repository into the zim plugins folder, the folder name must be a
valid Python module name:

```sh
git clone <repository url> ~/.local/share/zim/plugins/inlineincludes
```

Then restart zim and enable *Inline Includes* in *Edit > Preferences > Plugins*.

GtkSourceView is used for syntax highlighting when available (it is also
needed by the *Source View* plugin), without it code is shown as plain text.

## Usage

- *Insert > Included File...* asks for a file, how to show it and optionally
  the syntax and a range of lines.
- *Insert > Subpages* inserts a list of the subpages of the current page.
- *View > Show Subpages Inline* shows the subpages below the text of any page
  that has subpages. This is not part of the page, so it is not saved,
  exported or printed. It is not shown on pages that contain a *Subpages*
  object already.

Right-click an included file to edit the directive, open the file or reload
it. Right-click a list of subpages to expand or collapse all of them. Links in
the content of a subpage work as they do on the subpage itself.

## Page source

In markdown notebooks the directives are fenced blocks with attributes:

```markdown
~~~ {.include src="./data.csv"}
~~~

~~~ {.include src="../src/main.py" lines="10-25"}
~~~

~~~ {.subpages}
~~~
```

In notebooks using the zim wiki format the same directives look like:

```
{{{include: src="./data.csv"
}}}

{{{subpages:
}}}
```

File paths work like file links in zim: they are relative to the folder of the
page, which is also the folder that contains its subpages and attachments.
Paths starting with `../`, `~/` or `/` (document root) work as well.

Attributes for `include`:

| Attribute     | Description                                                       | Default            |
|---------------|-------------------------------------------------------------------|--------------------|
| `src`         | The file to include                                               | (required)         |
| `as`          | Show the file as `table` or `code`                                | based on extension |
| `lang`        | Syntax for code, a GtkSourceView language id like `python`        | based on file name |
| `lines`       | Lines to show for code: `10-25`, `10-` or `-25`                   | all lines          |
| `linenumbers` | Show line numbers for code (`true` or `false`)                    | `true`             |
| `delimiter`   | Delimiter for tables, e.g. `;` or `tab`                           | detected           |
| `header`      | Use the first row of a table as header (`true` or `false`)        | `true`             |
| `maxrows`     | Maximum number of table rows                                      | preference         |

Attributes for `subpages`:

| Attribute  | Description                                         | Default    |
|------------|-----------------------------------------------------|------------|
| `expanded` | Show the content of subpages (`true` or `false`)    | preference |

## Export and copy

When a page is exported, the directives are replaced by the content: tables
become tables and code becomes code blocks in the export format (HTML,
markdown, LaTeX, ...). Subpages become a heading with a link per subpage
followed by its content, links in the content are resolved relative to the
subpage.

Copy and paste within zim keeps the directive. Copying to other applications
depends on the copy format: as HTML or markdown the content is included (if
that text is pasted back into a page, the content becomes part of it), as zim
wiki text the directive is kept, and as plain text included content is left out.

## Preferences

- *Show the content of subpages by default* - initial state when no
  `expanded` attribute is given, also used for *Show Subpages Inline*.
- *Maximum number of table rows to show* - default for `maxrows`, 500.
- *Maximum number of code lines to show* - 2000.

## Limitations

- Included content can not be edited inline, edit the file or the subpage.
- *Find*, search, the task list and backlinks do not see included content.
- Subpage content is shown up to 3 levels deep, deeper levels only show links.
- At most 20 subpages are shown expanded automatically when a page is opened,
  counting nested subpages as well. Others are shown collapsed and can be
  expanded with their button.
- Files larger than 10 MB, or that are not UTF-8 text, are not shown.
- When exporting a single page, images in subpage content point to attachments
  of the subpage, which are only part of the export when the subpage is.
- When the plugin is disabled, zim shows the directives as unknown objects and
  keeps them unchanged. Some zim versions, including 0.77.2, fail to open a
  page containing a directive while the plugin is disabled, because the
  directive has no content.

## Development

The tests use the test framework of zim and need a zim source checkout, by
default `../zim-desktop-wiki` next to this repository, or set `ZIM_SOURCE_DIR`.
The tests need a display, use `xvfb-run` to run them headless:

```sh
xvfb-run -a python3 tests/test_inlineincludes.py
```

## License

GPL v2 or later, see [LICENSE](LICENSE).
