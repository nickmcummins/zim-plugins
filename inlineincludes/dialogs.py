# Copyright 2026 nickmcummins
# License: GPL v2 or later, see the LICENSE file

'''Dialog to insert or edit an included file'''

from zim.gui.widgets import Dialog

from .includes import GtkSource, KIND_TABLE, KIND_CODE, is_valid_lines


AUTO = 'auto' # choice key for automatic detection, must not be empty for InputForm


def _language_choices(current=None):
	choices = []
	if GtkSource is not None:
		manager = GtkSource.LanguageManager.get_default()
		for id in manager.get_language_ids():
			language = manager.get_language(id)
			if not language.get_hidden():
				choices.append((id, language.get_name()))
	choices.sort(key=lambda c: c[1].lower())
	if current and current not in [c[0] for c in choices]:
		choices.append((current, current)) # keep a value set in the page source
	return [(AUTO, _('Automatic'))] + choices # T: choice for syntax of included file


class IncludeFileDialog(Dialog):
	'''Dialog to choose a file to include, and how to show it

	The result is a dict with attributes for the "include" object. It does
	not contain "lang" when GtkSourceView is not available.
	'''

	def __init__(self, parent, notebook, page, attrib=None):
		if attrib is None:
			title = _('Insert Included File') # T: dialog title
		else:
			title = _('Edit Included File') # T: dialog title
		Dialog.__init__(self, parent, title)
		self.notebook = notebook
		self.page = page
		attrib = attrib or {}

		inputs = [
			('src', 'file', _('File')), # T: input in "include file" dialog
			('as', 'choice', _('Show as'), ( # T: input in "include file" dialog
				(AUTO, _('Automatic')), # T: choice in "include file" dialog
				(KIND_TABLE, _('Table')), # T: choice in "include file" dialog
				(KIND_CODE, _('Code block')), # T: choice in "include file" dialog
			)),
		]
		if GtkSource is not None:
			inputs.append(('lang', 'choice', _('Syntax'), _language_choices(attrib.get('lang')))) # T: input in "include file" dialog
		inputs.append(('lines', 'string', _('Lines'), lambda text: not text or is_valid_lines(text))) # T: input in "include file" dialog

		self.add_form(inputs, {
			'src': attrib.get('src') or '',
			'as': attrib.get('as') if attrib.get('as') in (KIND_TABLE, KIND_CODE) else AUTO,
			'lang': attrib.get('lang') or AUTO,
			'lines': attrib.get('lines') or '',
		}, notebook=notebook)
		self.form.widgets['src'].set_use_relative_paths(notebook, page)
		self.form.widgets['lines'].set_tooltip_text(
			_('Optional line range for code, e.g. "10-20", "10-" or "-20"')) # T: tooltip in "include file" dialog

	def do_response_ok(self):
		file = self.form['src']
		lines = (self.form['lines'] or '').strip()
		if file is None or (lines and not is_valid_lines(lines)):
			return False

		kind = self.form['as']
		self.result = {
			'src': self.notebook.relative_filepath(file, self.page) or file.uri,
			'as': None if kind in (None, AUTO) else kind,
			'lines': lines or None,
		}
		if 'lang' in self.form: # else keep the value in the page source
			lang = self.form['lang']
			self.result['lang'] = None if lang in (None, AUTO) else lang
		return True
