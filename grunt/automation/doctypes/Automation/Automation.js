// Automation — Client Script
// "Trial run": run the saved automation on a chosen document and see what each
// step would do - nothing is kept (grunt.automation.api.trial_run).

export function on_load(frm) {
  frm.actions.add({
    id: 'trial_run',
    label: 'Trial run',
    icon: 'flask-conical',
    variant: 'outline',
    visible: (f) => !f.is_new,
    action: (f) => _trial(f),
  })
}

async function _trial(frm) {
  if (frm.is_dirty) {
    grunt.show_alert(__('Save the automation first: the trial runs the saved one.'), 'warning')
    return
  }
  const scheduled = frm.get_value('trigger') === 'Schedule'
  await grunt.open_dialog('grunt/AutomationTrial', {
    title: __('Trial run'),
    size: 'large',
    props: {
      automation: frm.doc_id || frm.get_value('name'),
      doctype: scheduled ? null : frm.get_value('ref_doctype') || null,
    },
  })
}
