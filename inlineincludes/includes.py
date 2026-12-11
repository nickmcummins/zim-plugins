# Copyright 2026 nickmcummins
# License: GPL v2 or later, see the LICENSE file

'''Non-GUI helpers for the "Inline Includes" plugin

Reading and parsing included files, the object model and conversion of
included content to parse trees for export.
'''

import csv
import io
import re

from zim.newfs import File, FileUnicodeError
from zim.signals import SignalEmitter, SIGNAL_RUN_LAST
from zim.notebook import Path
from zim.notebook.index import IndexNotFoundError
from zim.formats import ParseTreeBuilder, FORMATTEDTEXT, PARAGRAPH, EMPHASIS, \
	OBJECT, TABLE, HEADROW, HEADDATA, TABLEROW, TABLEDATA, HEADING, LINK

try:
	import gi
	try:
		gi.require_version('GtkSource', '3.0')
	except ValueError:
		gi.require_version('GtkSource', '4')
	from gi.repository import GtkSource
except (ImportError, ValueError):
	GtkSource = None



KIND_TABLE = 'table'
KIND_CODE = 'code'
KINDS = (KIND_TABLE, KIND_CODE)

TABLE_EXTENSIONS = ('csv', 'tsv', 'tab')
TAB_SEPARATED_EXTENSIONS = ('tsv', 'tab')
SNIFF_DELIMITERS = ',;\t|'

MAX_FILE_SIZE = 10 * 1024 * 1024 #: larger files are not rendered
MAX_DEPTH = 3 #: maximum nesting depth when rendering subpage content


class IncludeError(Exception):
	'''Error with a message that can be shown to the user'''
	pass


class IncludeModel(SignalEmitter):
	'''Model for the "include" and "subpages" objects

	The model only holds the attributes of the directive in the page source.
	Content is read from disk whenever a widget is rendered or the page is
	exported, it never ends up in the page source.
	'''

	__signals__ = {
		'changed': (SIGNAL_RUN_LAST, None, ()),
	}

	def __init__(self, notebook, page, attrib):
		self.notebook = notebook
		self.page = page
		self.attrib = attrib

	def update(self, **attrib):
		'''Update attributes and emit "changed", which marks the page modified'''
		for key, value in attrib.items():
			self.attrib[key] = value
		self.emit('changed')

	def resolve_file(self):
		'''Resolve the "src" attribute relative to the page
		@returns: a L{File} object, it does not need to exist
		@raises IncludeError: if no file is given or the path is a folder
		'''
		src = self.attrib['src']
		if not src:
			raise IncludeError(_('No file given')) # T: error for included file
		try:
			file = self.notebook.resolve_file(src, self.page)
		except ValueError:
			raise IncludeError(_('Invalid file path: %s') % src) # T: error for included file
		if not isinstance(file, File):
			raise IncludeError(_('Not a file: %s') % src) # T: error for included file
		return file


def non_default_attrib(name, object_attr, attrib):
	'''Returns a dict with only the attributes that differ from the default
	to keep the directive in the page source short
	'''
	result = {'type': name}
	for key, definition in object_attr.items():
		if key == 'type':
			continue
		value = attrib.get(key)
		if value is not None and value != definition.default:
			result[key] = value
	return result


def file_extension(basename):
	return basename.rsplit('.', 1)[-1].lower() if '.' in basename else ''


def guess_kind(kind, basename):
	'''Determine how to render a file, either as "table" or "code"
	@param kind: value of the "as" attribute, can be C{None}
	@param basename: file name used to guess the kind
	'''
	if kind in KINDS:
		return kind
	elif file_extension(basename) in TABLE_EXTENSIONS:
		return KIND_TABLE
	else:
		return KIND_CODE


def guess_language(basename, lang=None):
	'''Returns a GtkSourceView language id, or C{None} if not known'''
	if lang:
		return lang
	elif GtkSource is not None:
		language = GtkSource.LanguageManager.get_default().guess_language(basename, None)
		if language is not None:
			return language.get_id()
	return None


def read_file(file):
	'''Read the text of an included file
	@raises IncludeError: if the file does not exist or can not be read
	'''
	if not file.exists():
		raise IncludeError(_('File not found: %s') % file.basename) # T: error for included file
	elif file.size() > MAX_FILE_SIZE:
		raise IncludeError(_('File is too large to include: %s') % file.basename) # T: error for included file

	try:
		return file.read()
	except FileUnicodeError:
		raise IncludeError(_('Not a UTF-8 text file: %s') % file.basename) # T: error for included file
	except OSError as error:
		raise IncludeError(str(error))


class TableData(object):
	'''Table content read from a CSV file

	@ivar headers: list of column headers, empty strings if the file has no header
	@ivar rows: list of rows, each a list of strings with the same length as C{headers}
	@ivar n_rows: total number of rows in the file, can be more than C{len(rows)}
	@ivar has_header: C{True} if the first line of the file is used as header
	'''

	def __init__(self, headers, rows, n_rows, has_header):
		self.headers = headers
		self.rows = rows
		self.n_rows = n_rows
		self.has_header = has_header

	@property
	def truncated(self):
		return self.n_rows > len(self.rows)

	def get_aligns(self):
		'''Returns a list with "right" for numeric columns, "normal" for others'''
		aligns = []
		for i in range(len(self.headers)):
			values = [row[i] for row in self.rows if row[i]]
			numeric = values and all(_number_re.match(v) for v in values)
			aligns.append('right' if numeric else 'normal')
		return aligns


_number_re = re.compile(r'^[-+]?(?=[\d.,]*\d)[\d.,]+%?$')


def parse_delimiter(value):
	'''Parse the "delimiter" attribute, "tab" and "\\t" both mean a tab'''
	if not value:
		return None
	elif value.lower() in ('tab', '\\t', '\t'):
		return '\t'
	elif len(value) == 1:
		return value
	else:
		raise IncludeError(_('Invalid delimiter: %s') % value) # T: error for included file


def read_table(text, delimiter=None, header=True, maxrows=None, extension=None):
	'''Parse CSV text
	@param text: the file content
	@param delimiter: the delimiter or C{None} to detect it automatically
	@param header: if C{True} the first row is used as header row
	@param maxrows: maximum number of rows to return, or C{None} for all
	@param extension: file extension, "tsv" files default to tab delimiter
	@returns: a L{TableData} object
	'''
	if delimiter is None and extension in TAB_SEPARATED_EXTENSIONS:
		delimiter = '\t'

	try:
		if delimiter is None:
			try:
				dialect = csv.Sniffer().sniff(text[:8192], delimiters=SNIFF_DELIMITERS)
			except csv.Error:
				dialect = csv.excel
			reader = csv.reader(io.StringIO(text), dialect)
		else:
			reader = csv.reader(io.StringIO(text), csv.excel, delimiter=delimiter)
		rows = [[cell.strip() for cell in row] for row in reader if any(cell.strip() for cell in row)]
	except (csv.Error, TypeError, ValueError) as error: # e.g. invalid delimiter
		raise IncludeError(_('Could not parse CSV file: %s') % error) # T: error for included file

	if not rows:
		raise IncludeError(_('File is empty')) # T: error for included file

	n_columns = max(len(row) for row in rows)
	pad = lambda row: row + [''] * (n_columns - len(row))
	if header:
		headers, rows = pad(rows[0]), rows[1:]
	else:
		headers = [''] * n_columns

	n_rows = len(rows)
	if maxrows is not None:
		rows = rows[:maxrows]
	return TableData(headers, [pad(row) for row in rows], n_rows, header)


class CodeData(object):
	'''Code content read from a source file

	@ivar text: the text to show, ends with a newline
	@ivar first_line: line number of the first line of C{text} in the file
	@ivar n_lines: number of lines in C{text}
	@ivar total_lines: number of lines in the selected range, can be more than C{n_lines}
	'''

	def __init__(self, text, first_line, n_lines, total_lines):
		self.text = text
		self.first_line = first_line
		self.n_lines = n_lines
		self.total_lines = total_lines

	@property
	def last_line(self):
		return self.first_line + self.n_lines - 1

	@property
	def truncated(self):
		return self.total_lines > self.n_lines


_lines_re = re.compile(r'^\s*(?:(\d+)|(\d*)\s*-\s*(\d*))\s*$')


def parse_lines(spec):
	'''Parse a line range like "10-20", "10-", "-20" or "15"
	@returns: a 2-tuple of the first and last line number (1-based, inclusive),
	the last line number is C{None} for "until the end of the file"
	@raises IncludeError: if the range is invalid
	'''
	m = _lines_re.match(spec or '')
	if m and m.group(1):
		first = last = int(m.group(1))
	elif m and (m.group(2) or m.group(3)):
		first = int(m.group(2)) if m.group(2) else 1
		last = int(m.group(3)) if m.group(3) else None
	else:
		first, last = 0, None # invalid

	if first >= 1 and (last is None or last >= first):
		return first, last
	else:
		raise IncludeError(_('Invalid line range: %s') % spec) # T: error for included file


def is_valid_lines(spec):
	try:
		parse_lines(spec)
	except IncludeError:
		return False
	else:
		return True


def split_lines(text):
	'''Split text in lines, keeping the line ends

	Unlike C{str.splitlines()} only splits on newlines, not on characters like
	form feed that do not start a new line in editors. Other line ends
	are converted to newlines already when reading the file.
	'''
	lines = [line + '\n' for line in text.split('\n')]
	lines[-1] = lines[-1][:-1]
	return lines if lines[-1] else lines[:-1]


def read_code(text, lines=None, maxlines=None):
	'''Select the lines to show from a source file
	@param text: the file content
	@param lines: optional line range, see L{parse_lines()}
	@param maxlines: maximum number of lines to return, or C{None} for all
	@returns: a L{CodeData} object
	'''
	all_lines = split_lines(text)
	first = 1
	if lines:
		first, last = parse_lines(lines)
		selected = all_lines[first - 1:last]
		if not selected:
			raise IncludeError(_('Line range %s is outside the file') % lines) # T: error for included file
	else:
		selected = all_lines

	total = len(selected)
	if maxlines is not None:
		selected = selected[:maxlines]

	text = ''.join(selected)
	if text and not text.endswith('\n'):
		text += '\n'
	return CodeData(text, first, len(selected), total)


def list_subpages(notebook, path):
	'''Returns a list of L{Path} objects for the subpages of C{path}
	Placeholder pages (links to pages that do not exist) are skipped.
	'''
	try:
		records = list(notebook.pages.list_pages(path))
	except IndexNotFoundError:
		return []
	return [Path(r.name) for r in records if r.hascontent or r.haschildren]


_render_stack = [] # page names of nested content currently being rendered


class render_context(object):
	'''Context manager to keep track of nested rendering of page content

	Widgets created while rendering nested content can use
	L{current_ancestry()} to find out how deep they are nested.

	@param ancestry: list of names of pages being rendered, outer first
	'''

	def __init__(self, ancestry):
		self.ancestry = list(ancestry)

	def __enter__(self):
		self._saved = list(_render_stack)
		_render_stack[:] = self.ancestry
		return self

	def __exit__(self, *exc_info):
		_render_stack[:] = self._saved


def current_ancestry():
	'''Returns the list of page names being rendered, see L{render_context}'''
	return list(_render_stack)


MAX_AUTO_EXPAND = 20 #: maximum number of subpages shown expanded automatically
_auto_expand_budget = [None] # remaining automatic expansions, None outside a budget


class auto_expand_budget(object):
	'''Context manager to limit how many subpages are expanded automatically

	Each subpage that is shown expanded creates a view for its content, which
	can contain more subpages. Nested uses share the budget of the outermost
	one, so the work to show a page is limited, regardless of the number and
	depth of subpages. Subpages beyond the budget are shown collapsed.
	'''

	def __enter__(self):
		self._outermost = _auto_expand_budget[0] is None
		if self._outermost:
			_auto_expand_budget[0] = MAX_AUTO_EXPAND
		return self

	def __exit__(self, *exc_info):
		if self._outermost:
			_auto_expand_budget[0] = None


def take_auto_expand():
	'''Returns C{True} if one more subpage may be expanded automatically,
	see L{auto_expand_budget}
	'''
	if _auto_expand_budget[0]:
		_auto_expand_budget[0] -= 1
		return True
	else:
		return False


# Parse trees used when exporting included content

def _build_tree(func):
	builder = ParseTreeBuilder()
	builder.start(FORMATTEDTEXT)
	func(builder)
	builder.end(FORMATTEDTEXT)
	return builder.get_parsetree()


def table_parsetree(table):
	aligns = table.get_aligns()

	def build(builder):
		builder.start(TABLE, {
			'aligns': ','.join(aligns),
			'wraps': ','.join('0' for a in aligns),
		})
		builder.start(HEADROW)
		for cell in table.headers:
			builder.append(HEADDATA, {}, cell or ' ')
		builder.end(HEADROW)
		for row in table.rows:
			builder.start(TABLEROW)
			for cell in row:
				builder.append(TABLEDATA, {}, cell or ' ')
			builder.end(TABLEROW)
		builder.end(TABLE)

	return _build_tree(build)


def code_parsetree(code, lang, linenumbers):
	attrib = {'type': 'code', 'linenumbers': bool(linenumbers)}
	if lang:
		attrib['lang'] = lang
	return _build_tree(lambda builder: builder.append(OBJECT, attrib, code.text))


def message_parsetree(message):
	def build(builder):
		builder.start(PARAGRAPH)
		builder.append(EMPHASIS, {}, message)
		builder.text('\n')
		builder.end(PARAGRAPH)

	return _build_tree(build)


def heading_link_parsetree(path, level=2):
	def build(builder):
		builder.start(HEADING, {'level': level})
		builder.append(LINK, {'href': ':' + path.name}, path.basename)
		builder.text('\n')
		builder.end(HEADING)

	return _build_tree(build)


def dump_nested(dumper, tree):
	'''Dump a parse tree with a new dumper of the same class and linker

	Used to format included content in the format being exported. Ensures
	the output ends with an empty line, to separate it from what follows.
	'''
	nested = dumper.__class__(linker=dumper.linker, template_options=dumper.template_options)
	text = ''.join(nested.dump(tree))
	if text and not text.endswith('\n\n'):
		text += '\n' if text.endswith('\n') else '\n\n'
	return [text]
