# Copyright 2026 nickmcummins
# License: GPL v2 or later, see the LICENSE file

'''Read-only widgets showing included files and subpages in the page view'''

import logging
import weakref

from gi.repository import Gtk, Gdk, Gio, GLib, Pango

from zim.config import ConfigManager
from zim.notebook import HRef
from zim.parse.links import link_type
from zim.plugins import PluginManager

from zim.gui.widgets import ScrolledWindow, widget_set_css
from zim.gui.insertedobjects import InsertedObjectWidget
from zim.gui.pageview.textbuffer import TextBuffer
from zim.gui.pageview.textview import TextView

from .includes import GtkSource, IncludeError, KIND_TABLE, MAX_DEPTH, \
	file_extension, guess_kind, guess_language, read_file, parse_delimiter, \
	read_table, read_code, list_subpages, render_context, current_ancestry, \
	auto_expand_budget, take_auto_expand
from .dialogs import IncludeFileDialog


logger = logging.getLogger(__name__)

LINK_SIGNALS = ('link-clicked', 'link-enter', 'link-leave')


def connect_weakly(emitter, signal, method):
	'''Connect a signal to a bound method without keeping its object alive'''
	ref = weakref.WeakMethod(method)

	def handler(*args):
		func = ref()
		if func is not None:
			func(*args)

	return emitter.connect(signal, handler)


def rebase_link(notebook, page, href):
	'''Make a link found in the content of C{page} independent of that page,
	so it can be opened from the page that shows the content inline
	'''
	try:
		if href.startswith('#'):
			return ':' + page.name + href
		type = link_type(href)
		if type == 'page':
			ref = HRef.new_from_wiki_link(href)
			path = notebook.pages.resolve_link(page, ref)
			return ':' + path.name + ('#' + ref.anchor if ref.anchor else '')
		elif type == 'file':
			return notebook.resolve_file(href, page).uri
	except Exception:
		logger.debug('Could not resolve link "%s" in %s', href, page, exc_info=True)
	return href


def message_label(text):
	label = Gtk.Label(label=text, xalign=0)
	label.set_line_wrap(True)
	label.get_style_context().add_class(Gtk.STYLE_CLASS_DIM_LABEL)
	label.set_margin_start(6)
	label.set_margin_end(6)
	label.set_margin_top(3)
	label.set_margin_bottom(3)
	return label


def link_label(text, href, callback):
	label = Gtk.Label(xalign=0)
	label.set_markup('<a href="%s">%s</a>' % (
		GLib.markup_escape_text(href), GLib.markup_escape_text(text)))
	label.set_track_visited_links(False)
	label.connect('activate-link', lambda o, uri: callback(uri) or True)
	return label


def add_menu_item(menu, label, callback, sensitive=True):
	item = Gtk.MenuItem.new_with_mnemonic(label)
	item.set_sensitive(sensitive)
	item.connect('activate', lambda o: callback())
	menu.append(item)


def apply_page_text_style(textview):
	'''Apply font and spacing configured for the page view to a nested view'''
	try:
		style = ConfigManager.get_config_dict('style.conf')['TextView']
		if style.get('font'):
			textview.modify_font(Pango.FontDescription(style['font']))
		if style.get('linespacing'):
			textview.set_pixels_below_lines(style['linespacing'])
		if style.get('wrapped-lines-linespacing'):
			textview.set_pixels_inside_wrap(style['wrapped-lines-linespacing'])
	except Exception:
		logger.debug('Could not apply text style', exc_info=True)


class NestedTextView(TextView):
	'''Read-only zim C{TextView} that is placed inside another text view

	The text view sets the width of embedded objects to its own width, which
	for a nested view without scrolled window would mean it can never get
	narrower. So report a small minimum width and let the parent decide.
	'''

	def do_get_preferred_width(self):
		minimum, natural = TextView.do_get_preferred_width(self)
		return min(minimum, 50), natural


def create_page_view(notebook, page, tree, ancestry, emit_link):
	'''Create a read-only zim text view showing a page parse tree

	@param tree: the parse tree, will be modified, so pass a copy
	@param ancestry: list of page names being rendered, see L{render_context}
	@param emit_link: function C{emit_link(signal, href)} called for the
	"link-clicked", "link-enter" and "link-leave" signals with links that
	are resolved relative to C{page}
	'''
	textview = NestedTextView(preferences=ConfigManager.preferences['PageView'])
	apply_page_text_style(textview)
	with render_context(ancestry):
		# objects in the content, like nested subpages, are created here
		textview.set_buffer(TextBuffer(notebook, page, parsetree=tree))
	textview.set_editable(False)
	textview.set_cursor_visible(False)
	for signal in LINK_SIGNALS:
		textview.connect(signal,
			lambda o, link, signal=signal: emit_link(signal, rebase_link(notebook, page, link['href'])))
	return textview


def create_table_view(table):
	'''Create a read-only C{Gtk.TreeView} for a L{TableData} object'''
	store = Gtk.ListStore(*([str] * len(table.headers)))
	for row in table.rows:
		store.append(row)

	view = Gtk.TreeView(model=store)
	view.set_headers_visible(table.has_header)
	view.set_grid_lines(Gtk.TreeViewGridLines.BOTH)
	view.set_enable_search(False)
	view.get_selection().set_mode(Gtk.SelectionMode.NONE)
	for i, (title, align) in enumerate(zip(table.headers, table.get_aligns())):
		xalign = 1.0 if align == 'right' else 0.0
		renderer = Gtk.CellRendererText(xalign=xalign)
		column = Gtk.TreeViewColumn(title, renderer, text=i) # "text", not "markup": content is not escaped
		column.set_alignment(xalign)
		column.set_resizable(True)
		view.append_column(column)
	return view


def _sourceview_style_scheme():
	# Use the theme of the "Source View" plugin, if that plugin is enabled
	try:
		theme = PluginManager['sourceview'].preferences['theme']
		from zim.plugins.sourceview import ssm
		return ssm.get_scheme(theme)
	except Exception:
		return None


if GtkSource is not None:

	class OffsetLineNumberRenderer(GtkSource.GutterRendererText):
		'''Line numbers starting at C{first_line}, when showing part of a file'''

		def __init__(self, first_line, last_line):
			GtkSource.GutterRendererText.__init__(self)
			self.first_line = first_line
			self.last_line = last_line
			self.set_alignment(1.0, 0.5)
			self.set_padding(4, -1)

		def update_size(self):
			# Can only measure text once the renderer is added to a view
			width, height = self.measure(str(self.last_line))
			self.set_size(width)

		def do_query_data(self, start, end, state):
			self.set_text(str(self.first_line + start.get_line()), -1)


def create_code_view(code, lang, linenumbers):
	'''Create a read-only text view for a L{CodeData} object
	Uses GtkSourceView for syntax highlighting if available.
	'''
	text = code.text[:-1] if code.text.endswith('\n') else code.text
	if GtkSource is not None:
		buffer = GtkSource.Buffer()
		buffer.set_highlight_matching_brackets(False)
		language = GtkSource.LanguageManager.get_default().get_language(lang) if lang else None
		if language is not None:
			buffer.set_language(language)
		scheme = _sourceview_style_scheme()
		if scheme is not None:
			buffer.set_style_scheme(scheme)
		buffer.begin_not_undoable_action()
		buffer.set_text(text)
		buffer.end_not_undoable_action()

		view = GtkSource.View.new_with_buffer(buffer)
		view.set_tab_width(4)
		if linenumbers and code.first_line == 1:
			view.set_show_line_numbers(True)
		elif linenumbers:
			renderer = OffsetLineNumberRenderer(code.first_line, code.last_line)
			view.get_gutter(Gtk.TextWindowType.LEFT).insert(renderer, -30)
			renderer.update_size()
	else:
		buffer = Gtk.TextBuffer()
		buffer.set_text(text)
		view = Gtk.TextView.new_with_buffer(buffer)

	view.set_editable(False)
	view.set_cursor_visible(False)
	view.set_monospace(True)
	view.set_wrap_mode(Gtk.WrapMode.NONE)
	view.set_left_margin(4)
	view.set_top_margin(2)
	view.set_bottom_margin(2)
	try:
		family = ConfigManager.get_config_dict('style.conf')['Tag code']['family']
	except KeyError:
		pass
	else:
		if family: # same font as the "Source View" plugin uses
			view.modify_font(Pango.FontDescription(family))
	return view


class _ReadOnlyObjectWidget(InsertedObjectWidget):
	'''Base class for the object widgets of this plugin'''

	def __init__(self, model):
		InsertedObjectWidget.__init__(self)
		self.model = model
		self._content = None
		self.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
		connect_weakly(model, 'changed', self.on_model_changed)

	def set_content(self, widget):
		if self._content is not None:
			self.remove(self._content)
			self._content.destroy()
		self._content = widget
		self.add(widget)
		widget.show_all()

	def render(self):
		raise NotImplementedError

	def on_model_changed(self, model):
		self.render()

	def emit_link(self, signal, href):
		self.emit(signal, {'href': href})

	def page_is_editable(self):
		parent = self.get_parent()
		return isinstance(parent, Gtk.TextView) and parent.get_editable()

	def do_motion_notify_event(self, event):
		# Do not let the page text view handle motion events from inside this
		# widget, it would interpret the coordinates as being in the page text
		return True


class IncludeFileWidget(_ReadOnlyObjectWidget):
	'''Widget for the "include" object, shows a file as table or code block

	The file is read again when it changes on disk.
	'''

	def __init__(self, model, preferences):
		_ReadOnlyObjectWidget.__init__(self, model)
		self.preferences = preferences
		self.file = None
		self.kind = None
		self._table_window = None
		self._wrap_width = -1
		self._monitor = None
		self._timeout = None

		self.header_link = Gtk.Label(xalign=0)
		self.header_link.connect('activate-link', self.on_activate_header_link)
		self.header_info = Gtk.Label(xalign=0)
		self.header_info.get_style_context().add_class(Gtk.STYLE_CLASS_DIM_LABEL)
		header = Gtk.Box(spacing=12)
		header.set_margin_start(4)
		header.set_margin_end(4)
		header.pack_start(self.header_link, False, False, 0)
		header.pack_start(self.header_info, False, False, 0)
		self.add_header(header)

		self.render()

	def render(self):
		attrib = self.model.attrib
		self.file, self.kind, self._table_window = None, None, None
		info = ''
		try:
			self.file = self.model.resolve_file()
			self.kind = guess_kind(attrib['as'], self.file.basename)
			text = read_file(self.file)
			if self.kind == KIND_TABLE:
				content, info = self._render_table(text)
			else:
				content, info = self._render_code(text)
		except IncludeError as error:
			content = message_label(str(error))
		except Exception as error:
			# Never let an error prevent the page from loading
			logger.exception('Error showing included file: %s', attrib['src'])
			content = message_label(_('Could not show this file: %s') % error) # T: error for included file

		self._set_header(attrib['src'] or '', info)
		self.set_content(content)
		self.set_textview_wrap_width(self._wrap_width)
		if self.get_realized():
			self._start_monitor()

	def _set_header(self, src, info):
		if self.file is not None:
			self.header_link.set_markup('<a href="%s">%s</a>' % (
				GLib.markup_escape_text(self.file.uri), GLib.markup_escape_text(src)))
		else:
			self.header_link.set_text(src)
		self.header_info.set_text(info)

	def _render_table(self, text):
		attrib = self.model.attrib
		table = read_table(text,
			delimiter=parse_delimiter(attrib['delimiter']),
			header=attrib['header'],
			maxrows=attrib['maxrows'] or self.preferences['max_table_rows'],
			extension=file_extension(self.file.basename),
		)
		view = create_table_view(table)
		view.connect('button-press-event', self.on_table_button_press_event)
		window = Gtk.ScrolledWindow()
		window.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
		window.add(view)
		self._table_window = window
		if table.truncated:
			info = _('first %(shown)i of %(total)i rows') % {'shown': len(table.rows), 'total': table.n_rows} # T: info for included table
		else:
			info = ''
		return window, info

	def _render_code(self, text):
		attrib = self.model.attrib
		code = read_code(text, attrib['lines'], self.preferences['max_code_lines'])
		lang = guess_language(self.file.basename, attrib['lang'])
		view = create_code_view(code, lang, attrib['linenumbers'])
		view.connect('populate-popup', self.on_populate_view_popup)
		info = []
		if attrib['lines']:
			info.append(_('lines %(first)i-%(last)i') % {'first': code.first_line, 'last': code.last_line}) # T: info for included code
		if code.truncated:
			info.append(_('first %(shown)i of %(total)i lines') % {'shown': code.n_lines, 'total': code.total_lines}) # T: info for included code
		window = ScrolledWindow(view, Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER, Gtk.ShadowType.NONE)
		return window, ', '.join(info)

	def set_textview_wrap_width(self, width):
		self._wrap_width = width
		if width is None or width <= 0:
			return
		elif self._table_window is not None:
			# Tables use their natural width, but scroll when wider than the page
			natural = self._table_window.get_child().get_preferred_width()[1]
			self._table_window.set_min_content_width(min(natural, max(width - 12, 50)))
			self.set_size_request(-1, -1)
		else:
			self.set_size_request(width, -1)

	def on_activate_header_link(self, label, uri):
		self.emit_link('link-clicked', uri)
		return True

	def populate_popup(self, menu):
		add_menu_item(menu, _('_Edit Included File...'), self.edit_object, self.page_is_editable()) # T: context menu item
		add_menu_item(menu, _('_Open File'), self.open_file, self.file is not None and self.file.exists()) # T: context menu item
		add_menu_item(menu, _('_Reload'), self.render) # T: context menu item

	def on_populate_view_popup(self, view, menu):
		menu.append(Gtk.SeparatorMenuItem())
		self.populate_popup(menu)
		menu.show_all()

	def on_table_button_press_event(self, view, event):
		if Gdk.Event.triggers_context_menu(event) and event.type == Gdk.EventType.BUTTON_PRESS:
			self._do_popup_menu(event)
			return True
		return False

	def open_file(self):
		if self.file is not None:
			self.emit_link('link-clicked', self.file.uri)

	def edit_object(self):
		if not self.page_is_editable():
			return
		attrib = IncludeFileDialog(self, self.model.notebook, self.model.page, self.model.attrib).run()
		if attrib is not None:
			self.model.update(**attrib) # triggers render() and marks page modified

	def do_realize(self):
		InsertedObjectWidget.do_realize(self)
		self._start_monitor()

	def do_unrealize(self):
		self._stop_monitor()
		InsertedObjectWidget.do_unrealize(self)

	def _start_monitor(self):
		self._stop_monitor()
		if self.file is None:
			return
		try:
			self._monitor = Gio.File.new_for_path(self.file.path).monitor_file(Gio.FileMonitorFlags.NONE, None)
		except GLib.Error:
			logger.debug('Could not monitor file: %s', self.file, exc_info=True)
		else:
			self._monitor.connect('changed', self.on_file_changed)

	def _stop_monitor(self):
		if self._monitor is not None:
			self._monitor.cancel()
			self._monitor = None
		if self._timeout is not None:
			GLib.source_remove(self._timeout)
			self._timeout = None

	def on_file_changed(self, monitor, file, other_file, event_type):
		if event_type != Gio.FileMonitorEvent.ATTRIBUTE_CHANGED:
			# Wait for writing to finish before reading the file again
			if self._timeout is not None:
				GLib.source_remove(self._timeout)
			self._timeout = GLib.timeout_add(300, self._on_timeout)

	def _on_timeout(self):
		self._timeout = None
		self.render()
		return False


class SubpageRow(Gtk.Box):
	'''Row with a link to a subpage and a button to show or hide its content

	The content is created the first time the row is expanded.
	'''

	def __init__(self, notebook, path, ancestry, emit_link):
		Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
		self.notebook = notebook
		self.path = path
		self.ancestry = ancestry
		self.emit_link = emit_link
		self.content = None

		self.arrow = Gtk.Image.new_from_icon_name('pan-end-symbolic', Gtk.IconSize.BUTTON)
		self.toggle = Gtk.ToggleButton()
		self.toggle.add(self.arrow)
		self.toggle.set_relief(Gtk.ReliefStyle.NONE)
		self.toggle.set_focus_on_click(False)
		self.toggle.set_tooltip_text(_('Show or hide the content of this page')) # T: tooltip for subpage toggle
		self.toggle.connect('toggled', self.on_toggled)

		header = Gtk.Box(spacing=2)
		header.pack_start(self.toggle, False, False, 0)
		header.pack_start(link_label(path.basename, ':' + path.name,
			lambda href: emit_link('link-clicked', href)), False, False, 0)
		self.pack_start(header, False, False, 0)

		self.revealer = Gtk.Revealer()
		self.revealer.set_transition_type(Gtk.RevealerTransitionType.NONE)
		self.pack_start(self.revealer, False, False, 0)

	def get_expanded(self):
		return self.toggle.get_active()

	def set_expanded(self, expanded):
		self.toggle.set_active(expanded)

	def on_toggled(self, toggle):
		expanded = toggle.get_active()
		self.arrow.set_from_icon_name(
			'pan-down-symbolic' if expanded else 'pan-end-symbolic', Gtk.IconSize.BUTTON)
		if expanded and self.content is None:
			self.content = self._create_content()
			self.content.set_margin_start(24)
			self.revealer.add(self.content)
			self.content.show_all()
		self.revealer.set_reveal_child(expanded)

	def _create_content(self):
		ancestry = self.ancestry + [self.path.name]
		if len(ancestry) > MAX_DEPTH:
			return message_label(_('Not shown, subpages are nested too deeply')) # T: message for subpage content
		try:
			page = self.notebook.get_page(self.path)
			tree = page.get_parsetree()
			if tree is None or not tree.hascontent:
				return message_label(_('This page has no content')) # T: message for subpage content
			return create_page_view(self.notebook, page, tree.copy(), ancestry, self.emit_link)
		except Exception as error:
			# Never let an error prevent the page from loading
			logger.exception('Error showing content of page: %s', self.path)
			return message_label(_('Could not show this page: %s') % error) # T: message for subpage content


class SubpagesBox(Gtk.Box):
	'''List of subpages of a page with buttons to show their content

	The list is updated when subpages are stored, deleted or moved while the
	widget is shown.
	'''

	def __init__(self, notebook, page, ancestry, expanded, emit_link):
		Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL, spacing=2)
		self.set_border_width(2)
		self.notebook = notebook
		self.page = page
		self.ancestry = ancestry
		self.default_expanded = expanded
		self.emit_link = emit_link
		self._expanded = {} # keep state of rows when refreshing
		self._signals = []
		self._timeout = None
		self.refresh()

	def get_rows(self):
		return [child for child in self.get_children() if isinstance(child, SubpageRow)]

	def refresh(self):
		for child in self.get_children():
			if isinstance(child, SubpageRow):
				self._expanded[child.path.name] = child.get_expanded()
			self.remove(child)
			child.destroy()

		paths = list_subpages(self.notebook, self.page)
		if not paths:
			self.pack_start(message_label(_('No subpages')), False, False, 0) # T: message for subpages object
		with auto_expand_budget():
			for path in paths:
				row = SubpageRow(self.notebook, path, self.ancestry, self.emit_link)
				self.pack_start(row, False, False, 0)
				expanded = self._expanded.get(path.name) # keep state chosen by the user
				if expanded is None:
					expanded = self.default_expanded and take_auto_expand()
				row.set_expanded(expanded)
		self.show_all()

	def set_all_expanded(self, expanded):
		for row in self.get_rows():
			row.set_expanded(expanded)

	def populate_popup(self, menu):
		add_menu_item(menu, _('E_xpand All'), lambda: self.set_all_expanded(True)) # T: context menu item
		add_menu_item(menu, _('_Collapse All'), lambda: self.set_all_expanded(False)) # T: context menu item
		add_menu_item(menu, _('_Reload'), self.refresh) # T: context menu item

	def do_realize(self):
		Gtk.Box.do_realize(self)
		for signal in ('stored-page', 'deleted-page', 'moved-page'):
			self._signals.append(self.notebook.connect(signal, self.on_notebook_changed))

	def do_unrealize(self):
		for handler in self._signals:
			self.notebook.disconnect(handler)
		self._signals = []
		if self._timeout is not None:
			GLib.source_remove(self._timeout)
			self._timeout = None
		Gtk.Box.do_unrealize(self)

	def on_notebook_changed(self, notebook, *paths):
		if any(path is not None and path.parent == self.page for path in paths):
			if self._timeout is not None:
				GLib.source_remove(self._timeout)
			self._timeout = GLib.timeout_add(250, self._on_timeout)

	def _on_timeout(self):
		self._timeout = None
		self.refresh()
		return False


class SubpagesObjectWidget(_ReadOnlyObjectWidget):
	'''Widget for the "subpages" object'''

	def __init__(self, model, preferences):
		_ReadOnlyObjectWidget.__init__(self, model)
		self.preferences = preferences
		self.ancestry = current_ancestry() # non-empty when nested in subpage content
		self.box = None
		label = Gtk.Label(label=_('Subpages'), xalign=0) # T: header for subpages object
		label.set_margin_start(4)
		self.add_header(label)
		self.render()

	def render(self):
		expanded = self.model.attrib['expanded']
		if expanded is None:
			expanded = self.preferences['expand_subpages']
		self.box = SubpagesBox(self.model.notebook, self.model.page, self.ancestry, expanded, self.emit_link)
		self.set_content(self.box)

	def populate_popup(self, menu):
		self.box.populate_popup(menu)


class SubpagesFooter(Gtk.EventBox):
	'''Shows the subpages of a page below the page text, used for the
	"Show Subpages Inline" toggle. This widget is not part of the page content.
	'''

	def __init__(self, notebook, page, expanded, emit_link):
		Gtk.EventBox.__init__(self)
		self.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
		vbox = Gtk.VBox()
		widget_set_css(vbox, 'zim-inserted-object', '#zim-inserted-object {border: 1px solid #ccc}')
		header = Gtk.Label(label=_('Subpages'), xalign=0) # T: header for subpages below the page
		header.set_margin_start(4)
		header.get_style_context().add_class(Gtk.STYLE_CLASS_BACKGROUND)
		widget_set_css(header, 'zim-inserted-object-head', 'border-bottom: 1px solid #ccc')
		vbox.pack_start(header, False, False, 0)
		self.box = SubpagesBox(notebook, page, [], expanded, emit_link)
		vbox.pack_start(self.box, False, False, 0)
		self.add(vbox)

	def do_realize(self):
		Gtk.EventBox.do_realize(self)
		self.get_window().set_cursor(Gdk.Cursor.new_from_name(self.get_display(), 'default'))

	def do_button_press_event(self, event):
		if Gdk.Event.triggers_context_menu(event) and event.type == Gdk.EventType.BUTTON_PRESS:
			menu = Gtk.Menu()
			self.box.populate_popup(menu)
			menu.show_all()
			menu.attach_to_widget(self)
			menu.popup_at_pointer(event)
		return True # Do not let the page text view handle clicks

	def do_button_release_event(self, event):
		return True

	def do_motion_notify_event(self, event):
		return True # See _ReadOnlyObjectWidget.do_motion_notify_event()
