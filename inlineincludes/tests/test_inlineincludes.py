# Copyright 2026 nickmcummins
# License: GPL v2 or later, see the LICENSE file

'''Test suite for the "Inline Includes" plugin

The tests use the test framework of zim, so they need a zim source checkout.
By default "../zim-desktop-wiki" next to this repository is used, set the
ZIM_SOURCE_DIR environment variable to use another location.

The tests need a display, run them headless with:

	xvfb-run -a python3 tests/test_inlineincludes.py

Arguments are passed on to unittest, e.g. to run a single test class:

	xvfb-run -a python3 tests/test_inlineincludes.py TestFooter
'''

import gc
import os
import sys
import time
import importlib.util

PLUGIN_NAME = 'inlineincludes'
PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZIM_SOURCE_DIR = os.path.abspath(
	os.environ.get('ZIM_SOURCE_DIR') or os.path.join(PLUGIN_DIR, '..', 'zim-desktop-wiki'))

if not os.path.isfile(os.path.join(ZIM_SOURCE_DIR, 'zim', '__init__.py')):
	sys.exit('Could not find zim source code in "%s", please set ZIM_SOURCE_DIR' % ZIM_SOURCE_DIR)

os.chdir(ZIM_SOURCE_DIR)
sys.path.insert(0, ZIM_SOURCE_DIR)
sys.argv[0] = os.path.join(ZIM_SOURCE_DIR, 'test.py') # zim finds its data folder based on this path

import tests # zim test framework, sets up an isolated environment in <zim>/tests/tmp

import zim.plugins


def _load_plugin_module():
	# Make this repository importable as "zim.plugins.inlineincludes", like
	# it would be when installed in the plugin folder
	name = 'zim.plugins.' + PLUGIN_NAME
	spec = importlib.util.spec_from_file_location(
		name, os.path.join(PLUGIN_DIR, '__init__.py'), submodule_search_locations=[PLUGIN_DIR])
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	setattr(zim.plugins, PLUGIN_NAME, module)
	return module


_load_plugin_module()

import unittest

from gi.repository import Gtk

from zim.plugins import PluginManager, find_action, find_extension
from zim.notebook import Path
from zim.formats import get_format
from zim.export import build_page_exporter
from zim.export.linker import StaticExportLinker
from zim.export.selections import SinglePage
from zim.gui.insertedobjects import UnkownObjectWidget

from tests.mainwindow import setUpMainWindow

from zim.plugins.inlineincludes import InlineIncludesPlugin, SubpagesPageViewExtension
from zim.plugins.inlineincludes.includes import GtkSource, IncludeError, MAX_DEPTH, MAX_AUTO_EXPAND, \
	guess_kind, parse_lines, parse_delimiter, read_table, read_code, non_default_attrib
from zim.plugins.inlineincludes.widgets import IncludeFileWidget, SubpagesObjectWidget, \
	SubpagesFooter, NestedTextView, rebase_link
from zim.plugins.inlineincludes import dialogs
from zim.plugins.inlineincludes.dialogs import IncludeFileDialog


MD_HEADER = '---\nWiki-Format: "zim markdown 0.7"\nCreation-Date: "2026-12-10T10:00:00"\n...\n\n'

PARENT_TEXT = '''\
# Parent page

Intro with a link to [[+Missing]], a page that does not exist.

~~~ {.include src="./data.csv"}
~~~

~~~ {.include lines="4-5" src="./script.py"}
~~~

~~~ {.subpages}
~~~

End of parent.
'''

PAGES = {
	'Parent': PARENT_TEXT,
	'Parent:Child One': '''\
## Child one heading {#top}

- [ ] an open task

Links: [[+Grandchild]], [[Child Two]], [[#top]], [doc](./doc.txt) and <https://zim-wiki.org>.
''',
	'Parent:Child Two': '''\
Child two has a code block:

```python
print("hello from child two")
```
''',
	'Parent:Child One:Grandchild': 'Grandchild content.\n',
	'Other': 'A page without subpages.\n',
}

FILES = {
	'Parent/data.csv': 'Name,Qty,Price\nApple,3,1.20\n"Banana, ripe",12,0.25\n<b>Cherry</b> & co,100,9.99\n',
	'Parent/other.csv': 'a;b\n1;2\n',
	'Parent/script.py': 'import sys\n\n\ndef greet(name):\n\treturn "Hello " + name\n\nprint(greet(sys.argv[1]))\n',
	'Parent/Child_One/doc.txt': 'some document\n',
}


def write_pages(notebook, pages, files=None):
	for name, text in pages.items():
		file, folder = notebook.layout.map_page(Path(name))
		file.write(MD_HEADER + text)
	for relpath, content in (files or {}).items():
		file = notebook.layout.root.file(relpath)
		if isinstance(content, bytes):
			file.write_binary(content)
		else:
			file.write(content)
	notebook.index.check_and_update()


def pump(seconds=0.2):
	'''Process GTK events for some time'''
	end = time.time() + seconds
	while True:
		while Gtk.events_pending():
			Gtk.main_iteration_do(False)
		if time.time() >= end:
			break
		time.sleep(0.01)


def find_widgets(root, klass):
	'''Find widgets of a class, also inside text views and revealers'''
	found = []
	def walk(widget):
		if isinstance(widget, klass):
			found.append(widget)
		if isinstance(widget, Gtk.Container):
			for child in widget.get_children():
				walk(child)
	walk(root)
	return found


def buffer_text(buffer):
	return buffer.get_text(*buffer.get_bounds(), False)


def label_texts(root):
	return [label.get_text() for label in find_widgets(root, Gtk.Label)]


def _zim_supports_objects_without_content():
	# Older zim versions fail to load a page with an unknown object without
	# content, which is what our objects look like when the plugin is disabled
	from zim.gui.insertedobjects import UnkownObjectBuffer
	try:
		UnkownObjectBuffer({}, None)
	except TypeError:
		return False
	else:
		return True


class PluginTestCase(tests.TestCase):

	def setUp(self):
		PluginManager.load_plugin(PLUGIN_NAME)

	def setUpMarkdownNotebook(self, pages=PAGES, files=FILES, name='notebook'):
		notebook = self.setUpNotebook(name=name, mock=tests.MOCK_ALWAYS_REAL)
		notebook.layout.set_format('markdown', '.md')
		write_pages(notebook, pages, files)
		return notebook

	def setUpWindow(self, notebook, path='Parent'):
		window = setUpMainWindow(notebook, path=path)
		window.resize(900, 1000)
		Gtk.Window.show_all(window) # zim's show_all() does nothing in test mode, we want real widgets
		pump(0.5)
		self.addCleanup(gc.collect) # runs after destroy, removes extensions of the destroyed window
		self.addCleanup(window.destroy)
		return window

	def objects(self, page):
		'''Returns attributes of the objects in the page, without private attributes'''
		return [
			{k: v for k, v in e.attrib.items() if not k.startswith('_')}
				for e in page.get_parsetree()._etree.getroot().iter('object')
		]


class TestPluginInfo(tests.TestCase):

	def runTest(self):
		for key in ('name', 'description', 'author'):
			self.assertTrue(InlineIncludesPlugin.plugin_info.get(key))

		check, dependencies = InlineIncludesPlugin.check_dependencies()
		self.assertIsInstance(check, bool)
		for name, ok, required in dependencies:
			self.assertIsInstance(name, str)
			self.assertIsInstance(ok, bool)
			self.assertIsInstance(required, bool)

		plugin = PluginManager.load_plugin(PLUGIN_NAME)
		self.assertEqual(plugin.preferences['max_table_rows'], 500)
		self.assertEqual(plugin.preferences['max_code_lines'], 2000)
		self.assertTrue(plugin.preferences['expand_subpages'])
		self.assertIn('include', PluginManager.insertedobjects)
		self.assertIn('subpages', PluginManager.insertedobjects)

		PluginManager.remove_plugin(PLUGIN_NAME)
		self.assertNotIn('include', PluginManager.insertedobjects)
		self.assertNotIn('subpages', PluginManager.insertedobjects)


class TestHelpers(tests.TestCase):

	def testGuessKind(self):
		self.assertEqual(guess_kind(None, 'data.csv'), 'table')
		self.assertEqual(guess_kind(None, 'DATA.TSV'), 'table')
		self.assertEqual(guess_kind(None, 'script.py'), 'code')
		self.assertEqual(guess_kind(None, 'Makefile'), 'code')
		self.assertEqual(guess_kind('code', 'data.csv'), 'code')
		self.assertEqual(guess_kind('table', 'data.txt'), 'table')
		self.assertEqual(guess_kind('foo', 'data.csv'), 'table') # unknown value ignored

	def testParseLines(self):
		self.assertEqual(parse_lines('10-20'), (10, 20))
		self.assertEqual(parse_lines(' 10 - 20 '), (10, 20))
		self.assertEqual(parse_lines('10-'), (10, None))
		self.assertEqual(parse_lines('-20'), (1, 20))
		self.assertEqual(parse_lines('7'), (7, 7))
		for spec in ('', '-', 'abc', '20-10', '0-5', '1-2-3', '1,2', '10 20'):
			self.assertRaises(IncludeError, parse_lines, spec)

	def testReadCode(self):
		text = ''.join('line %i\n' % i for i in range(1, 11))
		code = read_code(text)
		self.assertEqual((code.first_line, code.n_lines, code.total_lines), (1, 10, 10))
		self.assertEqual(code.text, text)

		code = read_code(text, '3-4')
		self.assertEqual(code.text, 'line 3\nline 4\n')
		self.assertEqual((code.first_line, code.last_line), (3, 4))

		code = read_code(text, '8-')
		self.assertEqual(code.text, 'line 8\nline 9\nline 10\n')

		code = read_code(text, '9-100') # range beyond end is cut off
		self.assertEqual((code.first_line, code.last_line), (9, 10))

		code = read_code(text, maxlines=3)
		self.assertEqual((code.n_lines, code.total_lines, code.truncated), (3, 10, True))

		self.assertRaises(IncludeError, read_code, text, '11-12')
		self.assertEqual(read_code('no newline').text, 'no newline\n')

		# Only newlines start a new line, not e.g. form feed or unicode line separator
		self.assertEqual(read_code('line1\n\x0c\nline3\nline4\n', '3').text, 'line3\n')
		self.assertEqual(read_code('a\u2028b\nline2\n', '2').text, 'line2\n')
		self.assertEqual(read_code('a\n\n').n_lines, 2)

	def testReadTable(self):
		table = read_table('Name,Qty\n"Banana, ripe",12\nApple,3\n')
		self.assertEqual(table.headers, ['Name', 'Qty'])
		self.assertEqual(table.rows, [['Banana, ripe', '12'], ['Apple', '3']])
		self.assertEqual(table.get_aligns(), ['normal', 'right'])
		self.assertFalse(table.truncated)

		table = read_table('a;b;c\n1;2;3\n') # delimiter detected
		self.assertEqual(table.rows, [['1', '2', '3']])

		table = read_table('a\tb\n1\t2\n', extension='tsv')
		self.assertEqual(table.rows, [['1', '2']])

		table = read_table('a|b\n1|2\n', delimiter='|')
		self.assertEqual(table.rows, [['1', '2']])

		table = read_table('a,b,c\n1\n1,2,3,4\n\n') # ragged rows and empty lines
		self.assertEqual(table.headers, ['a', 'b', 'c', ''])
		self.assertEqual(table.rows, [['1', '', '', ''], ['1', '2', '3', '4']])

		table = read_table('1,2\n3,4\n', header=False)
		self.assertEqual(table.headers, ['', ''])
		self.assertEqual(table.rows, [['1', '2'], ['3', '4']])
		self.assertFalse(table.has_header)

		table = read_table('h\n1\n2\n3\n', maxrows=2)
		self.assertEqual(table.rows, [['1'], ['2']])
		self.assertEqual((table.n_rows, table.truncated), (3, True))

		table = read_table('single column\nvalue\n')
		self.assertEqual(table.rows, [['value']])

		self.assertRaises(IncludeError, read_table, '')
		self.assertRaises(IncludeError, read_table, '\n  \n')
		self.assertRaises(IncludeError, read_table, 'a,b\n1,2\n', delimiter='"')

	def testParseDelimiter(self):
		self.assertIsNone(parse_delimiter(None))
		self.assertEqual(parse_delimiter('tab'), '\t')
		self.assertEqual(parse_delimiter('\\t'), '\t')
		self.assertEqual(parse_delimiter(';'), ';')
		self.assertRaises(IncludeError, parse_delimiter, ';;')

	def testNonDefaultAttrib(self):
		otype = PluginManager.load_plugin(PLUGIN_NAME) and PluginManager.insertedobjects['include']
		attrib = otype.parse_attrib({'type': 'include', 'src': './a.py', 'linenumbers': 'false', 'header': 'true'})
		self.assertEqual(
			non_default_attrib('include', otype.object_attr, attrib),
			{'type': 'include', 'src': './a.py', 'linenumbers': False}
		)


class TestPageSource(PluginTestCase):
	'''The page source only contains the directives, in any page format'''

	def testMarkdownRoundTrip(self):
		notebook = self.setUpMarkdownNotebook()
		page = notebook.get_page(Path('Parent'))
		self.assertEqual(self.objects(page), [
			{'type': 'include', 'src': './data.csv'},
			{'type': 'include', 'src': './script.py', 'lines': '4-5'},
			{'type': 'subpages'},
		])

		text = ''.join(get_format('markdown').Dumper().dump(page.get_parsetree()))
		self.assertEqual(text, PARENT_TEXT)

	def testWikiRoundTrip(self):
		wiki = get_format('wiki')
		text = '{{{include: linenumbers="False" lines="1-2" src="./a.py"\n}}}\n{{{subpages: expanded="True"\n}}}\n'
		tree = wiki.Parser().parse(text)
		self.assertEqual(''.join(wiki.Dumper().dump(tree)), text)

	def testSaveFromPageView(self):
		notebook = self.setUpMarkdownNotebook()
		window = self.setUpWindow(notebook)
		self.assertFalse(window.pageview.textview.get_buffer().get_modified())
		window.pageview.save_changes(write_if_not_modified=True)
		source = notebook.get_page(Path('Parent')).source_file.read()
		self.assertTrue(source.endswith(PARENT_TEXT), source)
		self.assertNotIn('Banana', source)
		self.assertNotIn('greet', source)
		self.assertNotIn('Child one heading', source)


class TestPageSourceWithoutPlugin(PluginTestCase):
	'''When the plugin is disabled, the directives are kept unchanged'''

	# Separate class: unloading the plugin notifies all page views created in
	# the same test class, including destroyed ones, which zim does not expect

	@unittest.skipUnless(_zim_supports_objects_without_content(), 'zim version can not show unknown objects without content')
	def runTest(self):
		notebook = self.setUpMarkdownNotebook()
		window = self.setUpWindow(notebook)
		PluginManager.remove_plugin(PLUGIN_NAME) # page view reloads the page
		pump()
		widgets = window.pageview.textview.get_inserted_object_widgets()
		self.assertEqual(len(widgets), 3)
		self.assertTrue(all(isinstance(w, UnkownObjectWidget) for w in widgets))
		window.pageview.save_changes(write_if_not_modified=True)
		source = notebook.get_page(Path('Parent')).source_file.read()
		self.assertTrue(source.endswith(PARENT_TEXT), source)


class TestExport(PluginTestCase):

	def export(self, notebook, format, path='Parent'):
		folder = self.setUpFolder('export-' + format, mock=tests.MOCK_ALWAYS_REAL)
		file = folder.file('output.' + format)
		exporter = build_page_exporter(file, format, 'Default', Path(path))
		exporter.export(SinglePage(notebook, Path(path)))
		return file.read()

	def testExportHTML(self):
		notebook = self.setUpMarkdownNotebook()
		html = self.export(notebook, 'html')
		self.assertIn('Banana, ripe', html)
		self.assertIn('&lt;b&gt;Cherry&lt;/b&gt; &amp; co', html) # escaped, not interpreted
		self.assertIn('def greet(name)', html)
		self.assertNotIn('import sys', html) # lines="4-5"
		self.assertIn('Child one heading', html)
		self.assertIn('hello from child two', html)
		self.assertIn('Grandchild', html)
		self.assertNotIn('{.include', html)
		self.assertNotIn('Missing</a></h2>', html) # placeholder pages are skipped

	def testExportMarkdown(self):
		notebook = self.setUpMarkdownNotebook()
		text = self.export(notebook, 'markdown')
		self.assertIn('| Banana, ripe       |  12 |  0.25 |', text) # numbers right aligned
		self.assertIn('``` python', text)
		self.assertIn('def greet(name):\n\treturn "Hello " + name\n```', text)
		self.assertIn('## [Child One]', text)
		self.assertIn('## Child one heading', text)
		self.assertIn('Child_One/Grandchild', text) # link relative to the subpage
		self.assertIn('Child_One/doc.txt', text) # file link relative to the subpage
		self.assertNotIn('{.subpages', text)
		self.assertNotIn('\n## [Child Two]', text.replace('\n\n## [Child Two]', '')) # blank line before heading

	def testExportErrors(self):
		# Note: the export templates only include the body of pages with a heading
		notebook = self.setUpMarkdownNotebook(pages={'Page': '''\
# Page

~~~ {.include src="./missing.csv"}
~~~

~~~ {.include lines="10-20" src="./short.py"}
~~~

~~~ {.include src="foo/.."}
~~~

~~~ {.include delimiter="&quot;" src="./short.csv"}
~~~
'''}, files={'Page/short.py': 'print(1)\n', 'Page/short.csv': 'a,b\n'})
		html = self.export(notebook, 'html', path='Page')
		self.assertIn('File not found', html)
		self.assertIn('Line range 10-20 is outside the file', html)
		self.assertIn('Invalid file path: foo/..', html)
		self.assertIn('Could not parse CSV file', html)

	def testExportDepthLimit(self):
		pages = {}
		path = 'L0'
		for level in range(5):
			pages[path] = '# Level %i\n\nContent of level %i\n\n~~~ {.subpages}\n~~~\n' % (level, level)
			path += ':L%i' % (level + 1)
		notebook = self.setUpMarkdownNotebook(pages=pages, files={})
		html = self.export(notebook, 'html', path='L0')
		for level in range(1, MAX_DEPTH + 1):
			self.assertIn('Content of level %i' % level, html)
		self.assertIn('>L%i</a>' % (MAX_DEPTH + 1), html) # heading with link is still there
		self.assertNotIn('Content of level %i' % (MAX_DEPTH + 1), html)

	def testCopyToClipboardFormats(self):
		notebook = self.setUpMarkdownNotebook()
		page = notebook.get_page(Path('Parent'))
		tree = page.get_parsetree()

		# Copy as HTML (e.g. to paste in an email) includes the content
		html = ''.join(get_format('html').Dumper(linker=StaticExportLinker(notebook, source=page)).dump(tree))
		self.assertIn('Banana, ripe', html)

		# Copy in a page format, to paste in another page, keeps the directive
		text = ''.join(get_format('markdown').Dumper().dump(tree))
		self.assertIn('~~~ {.include src="./data.csv"}', text)
		self.assertNotIn('Banana', text)


class TestIncludeWidgets(PluginTestCase):

	def setUp(self):
		PluginTestCase.setUp(self)
		self.notebook = self.setUpMarkdownNotebook()
		self.window = self.setUpWindow(self.notebook)
		self.pageview = self.window.pageview

	def include_widgets(self):
		widgets = [w for w in self.pageview.textview.get_inserted_object_widgets() if isinstance(w, IncludeFileWidget)]
		return sorted(widgets, key=lambda w: w.model.attrib['src'] or '')

	def testTable(self):
		table, code = self.include_widgets()
		self.assertEqual(table.kind, 'table')
		view = find_widgets(table, Gtk.TreeView)[0]
		self.assertEqual([c.get_title() for c in view.get_columns()], ['Name', 'Qty', 'Price'])
		self.assertEqual([list(row) for row in view.get_model()], [
			['Apple', '3', '1.20'],
			['Banana, ripe', '12', '0.25'],
			['<b>Cherry</b> & co', '100', '9.99'],
		])
		self.assertEqual(view.get_columns()[1].get_alignment(), 1.0) # numbers right aligned
		self.assertIn('./data.csv', table.header_link.get_text())
		self.assertFalse(self.pageview.textview.get_buffer().get_modified())

	def testCode(self):
		table, code = self.include_widgets()
		self.assertEqual(code.kind, 'code')
		view = find_widgets(code, Gtk.TextView)[0]
		self.assertEqual(buffer_text(view.get_buffer()), 'def greet(name):\n\treturn "Hello " + name')
		self.assertFalse(view.get_editable())
		if hasattr(view.get_buffer(), 'get_language'):
			self.assertIn('python', view.get_buffer().get_language().get_id())
		self.assertEqual(code.header_info.get_text(), 'lines 4-5')

	@unittest.skipIf(GtkSource is None, 'GtkSourceView not available')
	def testLineNumbersForRange(self):
		from zim.plugins.inlineincludes.widgets import OffsetLineNumberRenderer
		buffer = GtkSource.Buffer()
		buffer.set_text('def greet(name):\n\treturn "Hello " + name')
		renderer = OffsetLineNumberRenderer(4, 5) # lines="4-5"
		for line, number in ((0, '4'), (1, '5')):
			iter = buffer.get_iter_at_line(line)
			renderer.do_query_data(iter, iter, GtkSource.GutterRendererState.NORMAL)
			self.assertEqual(renderer.props.text, number)

	def testErrors(self):
		write_pages(self.notebook, {'Errors': '''\
~~~ {.include src="./missing.csv"}
~~~

~~~ {.include src="./binary.dat"}
~~~

~~~ {.include}
~~~

~~~ {.include src="foo/.."}
~~~

~~~ {.include delimiter="&quot;" src="./data.csv"}
~~~
'''}, {'Errors/binary.dat': b'\xff\xfe\x81\x00 not utf-8', 'Errors/data.csv': 'a,b\n1,2\n'})
		self.window.open_page(Path('Errors'))
		pump()
		self.assertTrue(self.pageview.get_sensitive()) # page loaded without error
		self.assertFalse(self.pageview.readonly)
		messages = [label_texts(w) for w in self.include_widgets()]
		self.assertEqual(len(messages), 5)
		self.assertTrue(any('File not found: missing.csv' in texts for texts in messages), messages)
		self.assertTrue(any('Not a UTF-8 text file: binary.dat' in texts for texts in messages), messages)
		self.assertTrue(any('No file given' in texts for texts in messages), messages)
		self.assertTrue(any('Invalid file path: foo/..' in texts for texts in messages), messages)
		self.assertTrue(any(t.startswith('Could not parse CSV file') for texts in messages for t in texts), messages)

	def testUnexpectedErrorDoesNotBreakPage(self):
		from zim.plugins.inlineincludes import widgets

		def broken(*a, **kwa):
			raise RuntimeError('broken')

		original = widgets.read_table
		widgets.read_table = broken
		try:
			with tests.LoggingFilter('zim.plugins.inlineincludes.widgets', 'Error showing included file'):
				self.pageview.reload_page()
				pump()
		finally:
			widgets.read_table = original

		self.assertTrue(self.pageview.get_sensitive())
		self.assertFalse(self.pageview.readonly)
		table, code = self.include_widgets()
		self.assertIn('Could not show this file: broken', label_texts(table))
		self.assertEqual(code.kind, 'code') # other objects are fine

	def testTruncation(self):
		rows = ''.join('%i,x\n' % i for i in range(20))
		write_pages(self.notebook, {'Big': '~~~ {.include maxrows="5" src="./big.csv"}\n~~~\n'}, {'Big/big.csv': 'n,v\n' + rows})
		self.window.open_page(Path('Big'))
		pump()
		widget, = self.include_widgets()
		self.assertEqual(len(find_widgets(widget, Gtk.TreeView)[0].get_model()), 5)
		self.assertEqual(widget.header_info.get_text(), 'first 5 of 20 rows')

	def testWideTableScrolls(self):
		header = ','.join('column %i with a long title' % i for i in range(30))
		write_pages(self.notebook, {'Wide': '~~~ {.include src="./wide.csv"}\n~~~\n'}, {'Wide/wide.csv': header + '\n' + ','.join('x' * 30) + '\n'})
		self.window.open_page(Path('Wide'))
		pump()
		widget, = self.include_widgets()
		textview = self.pageview.textview
		self.assertLess(widget.get_allocated_width(), textview.get_allocated_width())
		self.assertGreater(widget.get_allocated_width(), 100)

	def testReloadWhenFileChanges(self):
		file = self.notebook.layout.root.file('Parent/data.csv')
		file.write('Name,Qty\nKiwi,7\n')
		pump(1.5)
		table, code = self.include_widgets()
		view = find_widgets(table, Gtk.TreeView)[0]
		self.assertEqual([list(row) for row in view.get_model()], [['Kiwi', '7']])
		self.assertFalse(self.pageview.textview.get_buffer().get_modified())

	def testContextMenu(self):
		table, code = self.include_widgets()
		menu = Gtk.Menu()
		table.populate_popup(menu)
		items = [item.get_label() for item in menu.get_children()]
		self.assertEqual(items, ['_Edit Included File...', '_Open File', '_Reload'])
		self.assertTrue(all(item.get_sensitive() for item in menu.get_children()))

		self.pageview.set_readonly(True)
		menu = Gtk.Menu()
		table.populate_popup(menu)
		self.assertFalse(menu.get_children()[0].get_sensitive())

	def testOpenFile(self):
		table, code = self.include_widgets()
		links = []
		def on_activate_link(o, link, hints):
			links.append(link)
			return True # stop the link from being opened
		self.pageview.connect('activate-link', on_activate_link)
		table.open_file()
		self.assertEqual(links, [self.notebook.layout.root.file('Parent/data.csv').uri])

	def testEditObject(self):
		table, code = self.include_widgets()

		def edit(dialog):
			self.assertIsInstance(dialog, IncludeFileDialog)
			self.assertEqual(dialog.form.widgets['src'].get_text(), './data.csv')
			dialog.form['src'] = './other.csv'
			dialog.assert_response_ok()

		with tests.DialogContext(edit):
			table.edit_object()

		self.assertTrue(self.pageview.textview.get_buffer().get_modified())
		view = find_widgets(table, Gtk.TreeView)[0]
		self.assertEqual([list(row) for row in view.get_model()], [['1', '2']])
		self.pageview.save_changes()
		self.assertEqual(self.objects(self.pageview.page)[0], {'type': 'include', 'src': './other.csv'})

	def testInsertAction(self):
		buffer = self.pageview.textview.get_buffer()
		buffer.place_cursor(buffer.get_end_iter())

		def insert(dialog):
			self.assertIsInstance(dialog, IncludeFileDialog)
			dialog.form['src'] = './script.py'
			dialog.form['as'] = 'code'
			dialog.form['lines'] = '1-2'
			dialog.assert_response_ok()

		with tests.DialogContext(insert):
			find_action(self.pageview, 'insert_include')()

		find_action(self.pageview, 'insert_subpages')()
		self.pageview.save_changes()
		self.assertEqual(self.objects(self.pageview.page)[-2:], [
			{'type': 'include', 'src': './script.py', 'as': 'code', 'lines': '1-2'},
			{'type': 'subpages'},
		])

	def testInsertDialogValidation(self):
		def insert(dialog):
			dialog.form['src'] = './script.py'
			dialog.form['lines'] = 'not a range'
			self.assertFalse(dialog.do_response_ok())
			dialog.form['lines'] = ''
			dialog.assert_response_ok()
			self.assertEqual(dialog.result, {'src': './script.py', 'as': None, 'lang': None, 'lines': None})

		with tests.DialogContext(insert):
			IncludeFileDialog(self.window, self.notebook, Path('Parent')).run()

	def testEditDialogUnknownValues(self):
		def edit(dialog):
			self.assertEqual(dialog.form['as'], 'auto') # unknown value is shown as automatic
			dialog.assert_response_ok()

		with tests.DialogContext(edit):
			IncludeFileDialog(self.window, self.notebook, Path('Parent'), {'src': './data.csv', 'as': 'csv'}).run()

	def testEditDialogWithoutGtkSource(self):
		# Without GtkSourceView there is no "Syntax" input, "lang" is kept as it is
		table, code = self.include_widgets()
		code.model.update(lang='python')

		def edit(dialog):
			self.assertNotIn('lang', dialog.form)
			dialog.form['lines'] = '1-2'
			dialog.assert_response_ok()
			self.assertNotIn('lang', dialog.result)

		original = dialogs.GtkSource
		dialogs.GtkSource = None
		try:
			with tests.DialogContext(edit):
				code.edit_object()
		finally:
			dialogs.GtkSource = original

		self.assertEqual(code.model.attrib['lang'], 'python')
		self.assertEqual(code.model.attrib['lines'], '1-2')


class TestSubpagesWidget(PluginTestCase):

	def setUp(self):
		PluginTestCase.setUp(self)
		self.notebook = self.setUpMarkdownNotebook()
		self.window = self.setUpWindow(self.notebook)
		self.pageview = self.window.pageview

	def subpages_widget(self):
		widget, = [w for w in self.pageview.textview.get_inserted_object_widgets() if isinstance(w, SubpagesObjectWidget)]
		return widget

	def testRows(self):
		names = [p.name for p in self.notebook.pages.list_pages(Path('Parent'))]
		self.assertIn('Parent:Missing', names) # placeholder for the link in the page
		widget = self.subpages_widget()
		rows = widget.box.get_rows()
		self.assertEqual([row.path.name for row in rows], ['Parent:Child One', 'Parent:Child Two'])
		self.assertTrue(all(row.get_expanded() for row in rows)) # preference default
		text = buffer_text(rows[0].content.get_buffer())
		self.assertIn('Child one heading', text)
		self.assertFalse(rows[0].content.get_editable())
		nested = find_widgets(rows[1].content, Gtk.TextView)
		self.assertEqual(len(nested), 2) # page view and code block of the subpage

		# Objects in subpage content (here the code block) do not keep it
		# wider than the page when the window gets narrower
		self.window.resize(700, 1000)
		pump(0.5)
		self.assertLess(self.pageview.textview.get_allocated_width(), 800)
		self.assertLessEqual(widget.get_allocated_width(), self.pageview.textview.get_allocated_width())
		code_block, = rows[1].content.get_inserted_object_widgets()
		self.assertLessEqual(code_block.get_allocated_width(), rows[1].content.get_allocated_width())
		self.assertFalse(self.pageview.textview.get_buffer().get_modified())

	def testCollapsedAndLazy(self):
		write_pages(self.notebook, {'Parent': '~~~ {.subpages expanded="false"}\n~~~\n'})
		self.pageview.reload_page()
		pump()
		rows = self.subpages_widget().box.get_rows()
		self.assertEqual(len(rows), 2)
		self.assertTrue(all(row.content is None for row in rows)) # not rendered until expanded
		rows[0].set_expanded(True)
		self.assertIn('Child one heading', buffer_text(rows[0].content.get_buffer()))
		self.assertTrue(rows[0].revealer.get_reveal_child())
		rows[0].set_expanded(False)
		self.assertFalse(rows[0].revealer.get_reveal_child())

		widget = self.subpages_widget()
		menu = Gtk.Menu()
		widget.populate_popup(menu)
		menu.get_children()[0].activate() # Expand All
		self.assertTrue(all(row.get_expanded() for row in widget.box.get_rows()))

	def testLinksAreRelativeToSubpage(self):
		clicked = []
		def on_activate_link(o, link, hints):
			clicked.append(link['href'] if isinstance(link, dict) else link)
			return True # stop navigation
		self.pageview.connect('activate-link', on_activate_link)
		entered = []
		self.pageview.textview.connect('link-enter', lambda o, link: entered.append(link['href']))

		row = self.subpages_widget().box.get_rows()[0]
		for href in ('+Grandchild', 'Child Two', '#top', './doc.txt', 'https://zim-wiki.org'):
			row.content.emit('link-clicked', {'href': href})
		row.content.emit('link-enter', {'href': '+Grandchild'})

		doc = self.notebook.layout.root.file('Parent/Child_One/doc.txt')
		self.assertEqual(clicked, [
			':Parent:Child One:Grandchild',
			':Parent:Child Two',
			':Parent:Child One#top',
			doc.uri,
			'https://zim-wiki.org',
		])
		self.assertEqual(entered, [':Parent:Child One:Grandchild'])

	def testRebaseLink(self):
		page = Path('Parent:Child One')
		self.assertEqual(rebase_link(self.notebook, page, '+Grandchild'), ':Parent:Child One:Grandchild')
		self.assertEqual(rebase_link(self.notebook, page, ':Other'), ':Other')
		self.assertEqual(rebase_link(self.notebook, page, 'mailto:foo@bar.org'), 'mailto:foo@bar.org')

	def testRefreshWhenSubpageAdded(self):
		widget = self.subpages_widget()
		page = self.notebook.get_page(Path('Parent:Child Three'))
		page.parse('wiki', 'New subpage\n')
		self.notebook.store_page(page)
		pump(0.6)
		self.assertEqual(
			[row.path.name for row in widget.box.get_rows()],
			['Parent:Child One', 'Parent:Child Three', 'Parent:Child Two']
		)

	def testDepthLimit(self):
		pages = {}
		path = 'L0'
		for level in range(5):
			pages[path] = '# Level %i\n\nContent of level %i\n\n~~~ {.subpages}\n~~~\n' % (level, level)
			path += ':L%i' % (level + 1)
		write_pages(self.notebook, pages)
		self.window.open_page(Path('L0'))
		pump()
		views = find_widgets(self.pageview.textview, Gtk.TextView)
		texts = [buffer_text(v.get_buffer()) for v in views]
		for level in range(1, MAX_DEPTH + 1):
			self.assertTrue(any('Content of level %i' % level in t for t in texts), texts)
		self.assertFalse(any('Content of level %i' % (MAX_DEPTH + 1) in t for t in texts))
		self.assertIn('Not shown, subpages are nested too deeply', label_texts(self.pageview.textview))

	def testAutoExpandBudget(self):
		# Each subpage has its own subpages, the budget is shared by all levels
		pages = {'Tree': '# Tree\n\n~~~ {.subpages}\n~~~\n'}
		for i in range(1, 6):
			pages['Tree:T%i' % i] = '# T%i\n\n~~~ {.subpages}\n~~~\n' % i
			for j in range(1, 6):
				pages['Tree:T%i:G%i' % (i, j)] = 'Content %i.%i\n' % (i, j)
		write_pages(self.notebook, pages)
		self.window.open_page(Path('Tree'))
		pump()
		views = find_widgets(self.pageview.textview, NestedTextView)
		self.assertEqual(len(views), MAX_AUTO_EXPAND)
		rows = self.subpages_widget().box.get_rows()
		self.assertEqual(len(rows), 5)
		self.assertTrue(rows[0].get_expanded())
		self.assertFalse(rows[4].get_expanded()) # beyond the budget

		rows[4].set_expanded(True) # user action gets a new budget
		self.assertEqual(len(find_widgets(rows[4].content, NestedTextView)), 6)

	def testNoSubpages(self):
		write_pages(self.notebook, {'Other': '~~~ {.subpages}\n~~~\n'})
		self.window.open_page(Path('Other'))
		pump()
		self.assertIn('No subpages', label_texts(self.subpages_widget()))


class FooterTestCase(PluginTestCase):

	def setUp(self):
		PluginTestCase.setUp(self)
		pages = dict(PAGES)
		pages['Parent'] = 'Parent without subpages object.\n' # footer is not shown when the page has one
		self.notebook = self.setUpMarkdownNotebook(pages=pages)
		self.window = self.setUpWindow(self.notebook)
		self.pageview = self.window.pageview
		self.extension = find_extension(self.pageview, SubpagesPageViewExtension)


class TestFooter(FooterTestCase):

	def testToggle(self):
		self.assertIsNone(self.extension.footer)
		self.extension.toggle_show_subpages(True)
		pump()
		footer = self.extension.footer
		self.assertIsInstance(footer, SubpagesFooter)
		self.assertTrue(footer.get_mapped())
		self.assertTrue(self.extension.uistate['show_subpages'])
		self.assertEqual([r.path.name for r in footer.box.get_rows()], ['Parent:Child One', 'Parent:Child Two'])

		# placed below the text, and space reserved for it
		textview = self.pageview.textview
		buffer = textview.get_buffer()
		end = textview.get_iter_location(buffer.get_end_iter())
		x, end_y = textview.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, end.y + end.height)
		self.assertGreater(footer.get_allocation().y, end_y)
		self.assertGreaterEqual(textview.get_bottom_margin(), footer.get_allocation().height)

		# page not changed
		self.assertFalse(buffer.get_modified())
		self.pageview.save_changes(write_if_not_modified=True)
		self.assertNotIn('Child one heading', self.pageview.page.source_file.read())

		# moves down when typing
		y = self.extension._footer_position[1]
		buffer.insert(buffer.get_end_iter(), 'line 1\nline 2\n')
		pump()
		self.assertGreater(self.extension._footer_position[1], y)

		self.extension.toggle_show_subpages(False)
		pump()
		self.assertIsNone(self.extension.footer)
		self.assertEqual(textview.get_bottom_margin(), 0)
		self.assertFalse(self.extension.uistate['show_subpages'])

	def testLinks(self):
		self.extension.toggle_show_subpages(True)
		pump()
		clicked = []
		def on_activate_link(o, link, hints):
			clicked.append(link['href'] if isinstance(link, dict) else link)
			return True
		self.pageview.connect('activate-link', on_activate_link)
		row = self.extension.footer.box.get_rows()[0]
		row.content.emit('link-clicked', {'href': '+Grandchild'})
		self.assertEqual(clicked, [':Parent:Child One:Grandchild'])

	def testFollowsPage(self):
		self.extension.toggle_show_subpages(True)
		pump()
		self.window.open_page(Path('Parent:Child One'))
		pump()
		self.assertEqual([r.path.name for r in self.extension.footer.box.get_rows()], ['Parent:Child One:Grandchild'])

		self.window.open_page(Path('Other'))
		pump()
		self.assertIsNone(self.extension.footer) # no subpages
		self.assertEqual(self.pageview.textview.get_bottom_margin(), 0)

		page = self.notebook.get_page(Path('Other:New'))
		page.parse('wiki', 'New subpage\n')
		self.notebook.store_page(page)
		pump()
		self.assertIsNotNone(self.extension.footer) # first subpage created

	def testHiddenWhenPageHasSubpagesObject(self):
		self.extension.toggle_show_subpages(True)
		pump()
		self.assertIsNotNone(self.extension.footer)
		buffer = self.pageview.textview.get_buffer()
		buffer.place_cursor(buffer.get_end_iter())
		find_action(self.pageview, 'insert_subpages')()
		pump(0.6)
		self.assertIsNone(self.extension.footer)

		# Footer comes back when the object is deleted again
		(iter, anchor), = list(buffer.list_objectanchors())
		end = iter.copy()
		end.forward_char()
		buffer.delete(iter, end)
		pump(0.6)
		self.assertIsNotNone(self.extension.footer)

	def testReloadPageWithSubpagesObject(self):
		write_pages(self.notebook, {'Parent': '''\
~~~ {.include src="./data.csv"}
~~~

~~~ {.subpages}
~~~
'''})
		self.pageview.reload_page()
		self.extension.toggle_show_subpages(True)
		pump(0.6)
		self.assertIsNone(self.extension.footer)

		added = []
		original = self.extension._add_footer
		self.extension._add_footer = lambda page: (added.append(page), original(page))
		self.pageview.reload_page()
		pump(0.6)
		self.assertEqual(added, []) # also no footer while loading the page
		self.assertIsNone(self.extension.footer)


class TestFooterRemovedWithPlugin(FooterTestCase):
	'''Footer is removed when the plugin is disabled'''

	# Separate class, see TestPageSourceWithoutPlugin

	def runTest(self):
		self.extension.toggle_show_subpages(True)
		pump()
		footer = self.extension.footer
		self.assertIs(footer.get_parent(), self.pageview.textview)
		PluginManager.remove_plugin(PLUGIN_NAME)
		pump()
		self.assertIsNone(footer.get_parent())
		self.assertEqual(self.pageview.textview.get_bottom_margin(), 0)


if __name__ == '__main__':
	unittest.main(verbosity=2)
