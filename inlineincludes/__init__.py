# Copyright 2026 nickmcummins
# License: GPL v2 or later, see the LICENSE file

'''Zim plugin to show the content of other files and of subpages inline

Defines two object types for the page source, for example in markdown::

	~~~ {.include src="./data.csv"}
	~~~

	~~~ {.subpages}
	~~~

And a "View > Show Subpages Inline" toggle. See README.md for details.
'''

import logging

from gi.repository import Gtk, GLib

from zim.plugins import PluginClass, InsertedObjectTypeExtension
from zim.actions import toggle_action
from zim.config import String, Boolean, Integer
from zim.signals import SIGNAL_AFTER

from zim.gui.pageview import PageViewExtension
from zim.gui.pageview.objectanchors import PluginInsertedObjectAnchor

from .includes import GtkSource, IncludeModel, IncludeError, KIND_TABLE, MAX_DEPTH, \
	non_default_attrib, file_extension, guess_kind, guess_language, read_file, \
	parse_delimiter, read_table, read_code, list_subpages, render_context, \
	current_ancestry, table_parsetree, code_parsetree, message_parsetree, \
	heading_link_parsetree, dump_nested
from .widgets import IncludeFileWidget, SubpagesObjectWidget, SubpagesFooter
from .dialogs import IncludeFileDialog


logger = logging.getLogger(__name__)


class InlineIncludesPlugin(PluginClass):

	plugin_info = {
		'name': _('Inline Includes'), # T: plugin name
		'description': _('''\
This plugin shows the content of other files and of subpages inline in a page.

Use "Insert > Included File..." to show a CSV file as a table or a source file
as a code block. Use "Insert > Subpages" to list the subpages of a page with
buttons to show or hide their content. Or use "View > Show Subpages Inline" to
show the subpages below any page without changing the page.

Included content is read-only and is not stored in the page. It is read again
when the page is shown or exported.
'''), # T: plugin description
		'author': 'nickmcummins',
	}

	plugin_preferences = (
		# key, type, label, default
		('expand_subpages', 'bool', _('Show the content of subpages by default'), True), # T: plugin preference
		('max_table_rows', 'int', _('Maximum number of table rows to show'), 500, (1, 100000)), # T: plugin preference
		('max_code_lines', 'int', _('Maximum number of code lines to show'), 2000, (1, 100000)), # T: plugin preference
	)

	@classmethod
	def check_dependencies(klass):
		return True, [('GtkSourceView', GtkSource is not None, False)]


class _IncludedContentMixin(object):
	'''Shared logic for the object types of this plugin

	This is a mixin, not a sub-class of L{InsertedObjectTypeExtension},
	because the plugin manager loads all sub-classes defined in the plugin.
	'''

	def __init__(self, plugin, objmap):
		self.preferences = plugin.preferences
		InsertedObjectTypeExtension.__init__(self, plugin, objmap)

	def model_from_data(self, notebook, page, attrib, data):
		return IncludeModel(notebook, page, attrib)

	def data_from_model(self, model):
		# Only the directive is stored in the page, never the included content
		return non_default_attrib(self.name, self.object_attr, model.attrib), ''

	def format(self, format, dumper, attrib, data):
		if dumper.linker is None:
			# No linker: page is stored in the notebook, raising ValueError
			# makes the dumper write the directive itself
			raise ValueError('Keep the directive in the page source')

		# Export or copy to another application: insert the content
		try:
			return self.format_included_content(dumper, attrib)
		except IncludeError as error:
			return dump_nested(dumper, message_parsetree(str(error)))
		except NotImplementedError:
			raise ValueError('Linker can not resolve included content')
		except Exception as error:
			logger.exception('Could not export "%s" object', self.name)
			return dump_nested(dumper, message_parsetree(
				_('Could not include content: %s') % error)) # T: error for included content in export

	def format_included_content(self, dumper, attrib):
		raise NotImplementedError


class IncludeObjectType(_IncludedContentMixin, InsertedObjectTypeExtension):
	'''Object showing a file as table (CSV) or as code block (other files)'''

	name = 'include'

	label = _('Included File...') # T: menu item in "Insert" menu

	object_attr = {
		'src': String(None),
		'as': String(None), # "table" or "code", default based on file extension
		'lang': String(None), # code: syntax, default based on file name
		'lines': String(None), # code: line range like "10-20"
		'linenumbers': Boolean(True), # code: show line numbers
		'delimiter': String(None), # table: delimiter, default detected
		'header': Boolean(True), # table: first row is the header
		'maxrows': Integer(None), # table: maximum number of rows
	}

	def new_model_interactive(self, parent, notebook, page):
		attrib = IncludeFileDialog(parent, notebook, page).run()
		if attrib is None:
			raise ValueError('Dialog cancelled')
		return self.model_from_data(notebook, page, attrib, '')

	def create_widget(self, model):
		return IncludeFileWidget(model, self.preferences)

	def format_included_content(self, dumper, attrib):
		if not attrib['src']:
			raise IncludeError(_('No file given')) # T: error for included file
		try:
			file = dumper.linker.resolve_source_file(attrib['src'])
		except ValueError:
			raise IncludeError(_('Invalid file path: %s') % attrib['src']) # T: error for included file
		if file is None:
			raise IncludeError(_('File not found: %s') % attrib['src']) # T: error for included file

		text = read_file(file)
		if guess_kind(attrib['as'], file.basename) == KIND_TABLE:
			table = read_table(text,
				delimiter=parse_delimiter(attrib['delimiter']),
				header=attrib['header'],
				maxrows=attrib['maxrows'],
				extension=file_extension(file.basename),
			)
			tree = table_parsetree(table)
		else:
			code = read_code(text, attrib['lines'])
			lang = guess_language(file.basename, attrib['lang'])
			tree = code_parsetree(code, lang, attrib['linenumbers'])
		return dump_nested(dumper, tree)


class SubpagesObjectType(_IncludedContentMixin, InsertedObjectTypeExtension):
	'''Object listing the subpages of the page, with toggles to show their content'''

	name = 'subpages'

	label = _('Subpages') # T: menu item in "Insert" menu

	object_attr = {
		'expanded': Boolean(None), # default from plugin preferences
	}

	def create_widget(self, model):
		return SubpagesObjectWidget(model, self.preferences)

	def format_included_content(self, dumper, attrib):
		linker = dumper.linker
		notebook = getattr(linker, 'notebook', None)
		parent = getattr(linker, 'source', None)
		if notebook is None or parent is None:
			raise NotImplementedError

		ancestry = current_ancestry()
		output = []
		for path in list_subpages(notebook, parent):
			output.extend(dump_nested(dumper, heading_link_parsetree(path)))
			if len(ancestry) >= MAX_DEPTH:
				continue

			page = notebook.get_page(path)
			tree = page.get_parsetree()
			if tree is None or not tree.hascontent:
				continue

			linker.source = page # links and images in the subpage are relative to it
			try:
				with render_context(ancestry + [page.name]):
					output.extend(dump_nested(dumper, tree))
			finally:
				linker.source = parent
		return output


FOOTER_SPACING = 12
FOOTER_CHECK_DELAY = 300 # ms after the last edit to check whether to show the footer


class SubpagesPageViewExtension(PageViewExtension):
	'''Adds "View > Show Subpages Inline" to show subpages below the page text

	The subpages are shown in a widget placed below the text, it is not part
	of the page content. So it is not saved, exported, printed or searched.
	'''

	def __init__(self, plugin, pageview):
		PageViewExtension.__init__(self, plugin, pageview)
		self.footer = None
		self._footer_page = None
		self._footer_position = None
		self._buffer = None
		self._buffer_handlers = ()
		self._idle = None
		self._check_timeout = None
		self._pageview_destroyed = False

		self.uistate.setdefault('show_subpages', False)
		self.connectto(pageview, 'page-changed', self.on_page_changed)
		self.connectto(pageview, 'destroy', self.on_pageview_destroy)
		self.connectto(pageview.textview, 'size-allocate', self.on_size_allocate, order=SIGNAL_AFTER)
		for signal in ('stored-page', 'deleted-page', 'moved-page'):
			self.connectto(pageview.notebook, signal, self.on_notebook_changed)
		self._connect_buffer()
		self.toggle_show_subpages(self.uistate['show_subpages'])

	@toggle_action(_('Show Subpages Inline'), menuhints='view') # T: menu item in "View" menu
	def toggle_show_subpages(self, active):
		self.uistate['show_subpages'] = active
		self.update_footer()

	def on_pageview_destroy(self, pageview):
		# The notebook and the page buffer outlive the page view, e.g. when
		# a secondary window is closed. Disconnect from them, so this
		# extension does not stay alive and keep responding to signals.
		self._pageview_destroyed = True
		self.footer = None
		self._release_connections()

	def teardown(self):
		if not self._pageview_destroyed:
			self._remove_footer()
		self._release_connections()

	def _release_connections(self):
		if self._idle is not None:
			GLib.source_remove(self._idle)
			self._idle = None
		if self._check_timeout is not None:
			GLib.source_remove(self._check_timeout)
			self._check_timeout = None
		self._disconnect_buffer()
		self.disconnect_from(self.pageview.notebook)

	def _connect_buffer(self):
		self._disconnect_buffer()
		self._buffer = self.pageview.textview.get_buffer()
		self._buffer_handlers = (
			self._buffer.connect('changed', self.on_buffer_changed),
			self._buffer.connect('end-insert-tree', self.on_buffer_tree_inserted),
		)

	def _disconnect_buffer(self):
		for handler in self._buffer_handlers:
			self._buffer.disconnect(handler)
		self._buffer, self._buffer_handlers = None, ()

	def on_page_changed(self, pageview, page):
		self._connect_buffer()
		self.update_footer(rebuild=True)

	def on_buffer_tree_inserted(self, buffer):
		# E.g. page reloaded or content pasted
		self.update_footer()

	def on_buffer_changed(self, buffer):
		self.schedule_place_footer()
		if self.uistate['show_subpages']:
			# A subpages object may have been inserted or removed, checking
			# requires scanning the page, so wait until editing pauses
			if self._check_timeout is not None:
				GLib.source_remove(self._check_timeout)
			self._check_timeout = GLib.timeout_add(FOOTER_CHECK_DELAY, self._on_check_timeout)

	def _on_check_timeout(self):
		self._check_timeout = None
		self.update_footer()
		return False

	def on_size_allocate(self, *a):
		self.schedule_place_footer()

	def on_notebook_changed(self, notebook, *paths):
		page = self.pageview.page
		if page is not None and any(path is not None and path.parent == page for path in paths):
			self.update_footer() # e.g. first subpage was created or last one deleted

	def _page_has_subpages_object(self):
		buffer = self.pageview.textview.get_buffer()
		return any(
			isinstance(anchor, PluginInsertedObjectAnchor) and anchor.objecttype.name == SubpagesObjectType.name
				for iter, anchor in buffer.list_objectanchors()
		)

	def update_footer(self, rebuild=False):
		'''Show or hide the subpages below the page text'''
		page = self.pageview.page
		show = bool(
			self.uistate['show_subpages']
			and page is not None
			and list_subpages(self.pageview.notebook, page)
			and not self._page_has_subpages_object() # page shows subpages already
		)
		if not show:
			self._remove_footer()
		elif rebuild or self.footer is None or self._footer_page != page.name:
			self._remove_footer()
			self._add_footer(page)

	def _add_footer(self, page):
		textview = self.pageview.textview
		emit_link = lambda signal, href: textview.emit(signal, {'href': href})
		expanded = self.plugin.preferences['expand_subpages']
		self.footer = SubpagesFooter(self.pageview.notebook, page, expanded, emit_link)
		self.footer.connect('size-allocate', lambda *a: self.schedule_place_footer())
		self._footer_page = page.name
		self._footer_position = None
		textview.add_child_in_window(self.footer, Gtk.TextWindowType.TEXT, 0, 0)
		self.footer.show_all()
		self.place_footer()

	def _remove_footer(self):
		if self.footer is not None:
			textview = self.pageview.textview
			if self.footer.get_parent() is textview:
				textview.remove(self.footer)
			self.footer.destroy()
			self.footer = None
			self._footer_page = None
			textview.set_bottom_margin(0)

	def schedule_place_footer(self):
		if self.footer is not None and self._idle is None:
			self._idle = GLib.idle_add(self._on_idle)

	def _on_idle(self):
		self._idle = None
		self.place_footer()
		return False

	def place_footer(self):
		'''Position the footer below the last line of text, and reserve space
		for it by setting the bottom margin of the text view
		'''
		textview = self.pageview.textview
		window = textview.get_window(Gtk.TextWindowType.TEXT)
		if self.footer is None or window is None:
			return

		end = textview.get_iter_location(textview.get_buffer().get_end_iter())
		x = textview.get_left_margin()
		y = end.y + end.height + FOOTER_SPACING
		width = max(window.get_width() - textview.get_left_margin() - textview.get_right_margin() - 5, 50)
		if self.footer.get_size_request()[0] != width:
			self.footer.set_size_request(width, -1)
		if self._footer_position != (x, y):
			textview.move_child(self.footer, x, y)
			self._footer_position = (x, y)

		margin = self.footer.get_preferred_height_for_width(width)[1] + 2 * FOOTER_SPACING
		if textview.get_bottom_margin() != margin:
			textview.set_bottom_margin(margin)
