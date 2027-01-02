/**
 * Standard form actions — registered for every DocType before its own script.
 *
 * A DocType's `<Name>.js` (or a ClientScript) changes or removes them by id:
 *
 *   frm.actions.update('save', { label: 'Провести' })
 *   frm.actions.remove('duplicate')
 *
 * Ids: save · refresh · print, print_xlsx, print_pdf, print_html · open_new_tab, web_view ·
 * edit_doctype, configure_print, check_access · duplicate, discard, activity, links, files, share, tour ·
 * rename, delete. Labels are translation keys (English source strings).
 *
 * Orders: primary 100; toolbar — yours by default (500), refresh 900;
 * menu — print 100…, navigation 200…, DocType 250…, document 300…, danger 900….
 *
 * @param {FormProxy} frm
 */

const _isSystemManager = () => (grunt.session.roles || []).includes('System Manager')
const _saved = (frm) => !frm.is_new

/** An official number not given yet: say when it comes (grunt/naming/numbers.py). */
function _hint_number(frm) {
    const { number_field: field, number_on_state: state } = frm.meta || {}
    if (!field || frm.doc?.[field]) return
    const hint = state ? __('Assigned when the status becomes “{state}”', { state: __(state) }) : __('Assigned on save')
    const own = frm.meta.fields?.find((f) => f.fieldname === field)?.description
    // A read-only field shows no placeholder.
    frm.set_df_property(field, 'description', own ? `${own}\n${hint}` : hint)
}

export function on_load(frm) {
    _hint_number(frm)
    const actions = frm.actions

    // ── Primary ────────────────────────────────────────────────────────────
    actions.add({
        id: 'save',
        label: __('Save'),
        placement: 'primary',
        order: 100,
        shortcut: 'Mod+S',
        visible: (f) => f.perm.write && f.has_editable_fields,
        enabled: (f) => !f.is_saving,
        busy: (f) => f.is_saving,
        action: (f) => f.save(),
    })

    // ── Toolbar ────────────────────────────────────────────────────────────
    actions.add({
        id: 'refresh',
        label: __('Refresh'),
        icon: 'refresh-cw',
        icon_only: true,
        order: 900,
        visible: _saved,
        enabled: (f) => !f.is_dirty && !f.is_loading,
        busy: (f) => f.is_loading,
        // The document and the DocType definition, fresh from the server.
        action: (f) => f.reload({ meta: true }),
    })

    // ── Menu: print ────────────────────────────────────────────────────────
    const print = [
        ['print', __('Print'), 'printer', () => frm.print('html', { autoprint: true })],
        ['print_xlsx', __('Excel (.xlsx)'), 'file-spreadsheet', () => frm.print('xlsx')],
        ['print_pdf', __('PDF'), 'file-text', () => frm.print('pdf')],
        ['print_html', __('HTML'), 'globe', () => frm.print('html')],
    ]
    print.forEach(([id, label, icon, action], i) =>
        actions.add({
            id, label, icon, placement: 'menu', group: 'print', order: 100 + i,
            visible: (f) => _saved(f) && f.perm.print,
            action,
        }),
    )

    // ── Menu: navigation / DocType ─────────────────────────────────────────
    actions.add({
        id: 'open_new_tab',
        label: __('Open in new tab'),
        icon: 'external-link',
        placement: 'menu',
        group: 'print',
        order: 200,
        visible: _saved,
        action: (f) => grunt.open_route('Form', f.doctype, f.name),
    })
    // `__web_url` — set by the server while the document is a public page
    // (DocType web view, grunt.website.generator).
    actions.add({
        id: 'web_view',
        label: __('View on website'),
        icon: 'globe',
        placement: 'menu',
        group: 'print',
        order: 210,
        visible: (f) => _saved(f) && !!f.doc.__web_url,
        action: (f) => window.open(f.doc.__web_url, '_blank', 'noopener'),
    })
    // Who approved the document and when (grunt.workflow.approvals).
    actions.add({
        id: 'approval_sheet',
        label: __('Approval sheet'),
        icon: 'clipboard-check',
        placement: 'menu',
        group: 'print',
        order: 120,
        visible: (f) => _saved(f) && f.perm.print && !!f.meta?.workflow_approvals,
        action: (f) => f.print('html', { print_format: 'approval_sheet' }),
    })
    // `__preview_url` — instead, while the document is a draft of such a page
    // (grunt.website.preview).
    actions.add({
        id: 'web_preview',
        label: __('Preview on website'),
        icon: 'eye',
        placement: 'menu',
        group: 'print',
        order: 211,
        visible: (f) => _saved(f) && !!f.doc.__preview_url,
        action: (f) => window.open(f.doc.__preview_url, '_blank', 'noopener'),
    })
    actions.add({
        id: 'edit_doctype',
        label: __('Edit DocType'),
        icon: 'settings',
        placement: 'menu',
        group: 'doctype',
        order: 250,
        visible: _isSystemManager,
        action: (f) => grunt.open_route('Form', 'DocType', f.doctype),
    })
    actions.add({
        id: 'configure_print',
        label: __('Configure print'),
        icon: 'sliders-horizontal',
        placement: 'menu',
        group: 'doctype',
        order: 260,
        visible: _isSystemManager,
        action: (f) => grunt.open_route('List', 'PrintFormat', { doctype: f.doctype }),
    })

    actions.add({
        id: 'check_access',
        label: __('Check access'),
        icon: 'shield-question',
        placement: 'menu',
        group: 'doctype',
        order: 270,
        visible: (f) => _saved(f) && grunt.has_perm('grunt.manage_permissions'),
        action: (f) => grunt.check_access(f.doctype, f.doc.name),
    })

    // ── Menu: the document ─────────────────────────────────────────────────
    actions.add({
        id: 'duplicate',
        label: __('Duplicate'),
        icon: 'copy',
        placement: 'menu',
        group: 'document',
        order: 300,
        shortcut: 'Mod+Shift+D',
        // DocType "Allow duplicating" off -> no Duplicate.
        visible: (f) => _saved(f) && f.perm.create && f.meta?.allow_duplicate !== false,
        action: (f) => f.duplicate(),
    })
    actions.add({
        id: 'discard',
        label: __('Discard changes'),
        icon: 'undo',
        placement: 'menu',
        group: 'document',
        order: 310,
        visible: (f) => _saved(f) && f.is_dirty,
        action: (f) => f.discard(),
    })
    actions.add({
        id: 'activity',
        label: __('Activity log'),
        icon: 'history',
        placement: 'menu',
        group: 'document',
        order: 320,
        visible: _saved,
        action: (f) => f.toggle_activity(),
    })
    actions.add({
        id: 'links',
        label: __('Links'),
        icon: 'link-2',
        placement: 'menu',
        group: 'document',
        order: 330,
        visible: _saved,
        action: (f) => f.show_links(),
    })
    actions.add({
        id: 'files',
        label: __('Files'),
        icon: 'paperclip',
        placement: 'menu',
        group: 'document',
        order: 335,
        visible: _saved,
        action: (f) => f.show_files(),
    })
    actions.add({
        id: 'share',
        label: __('Share link'),
        icon: 'share-2',
        placement: 'menu',
        group: 'document',
        order: 340,
        visible: (f) => _saved(f) && f.perm.share,
        action: (f) => f.share(),
    })
    actions.add({
        id: 'tour',
        label: __('Take a tour'),
        icon: 'map',
        placement: 'menu',
        group: 'document',
        order: 350,
        visible: (f) => f.has_tours,
        action: (f) => f.start_tour(),
    })

    // ── Menu: rename / delete ──────────────────────────────────────────────
    actions.add({
        id: 'rename',
        label: __('Rename'),
        icon: 'pencil',
        placement: 'menu',
        group: 'danger',
        order: 900,
        visible: (f) => _saved(f) && f.perm.write,
        action: (f) => f.rename(),
    })
    actions.add({
        id: 'delete',
        label: __('Delete'),
        icon: 'trash-2',
        placement: 'menu',
        group: 'danger',
        order: 910,
        variant: 'destructive',
        visible: (f) => _saved(f) && f.perm.delete,
        action: (f) => f.delete(),
    })
}

/**
 * Workflow transitions allowed now → `workflow:<action>` actions in the form
 * header (next to Save). Runs again whenever they reload (a transition changes the state), so the
 * previous state's transitions are dropped first. A DocType's own
 * `on_transitions` runs after this one and may change or hide them:
 *
 *   function on_transitions(frm) {
 *       frm.actions.update('workflow:Відхилити', { variant: 'destructive', confirm: 'Відхилити документ?' })
 *   }
 *
 * @param {FormProxy} frm
 */
export function on_transitions(frm) {
    frm.actions
        .list()
        .filter((a) => a.id.startsWith('workflow:'))
        .forEach((a) => frm.actions.remove(a.id))

    frm.transitions.forEach((t, i) =>
        frm.actions.add({
            id: `workflow:${t.action}`,
            label: t.action,
            placement: 'workflow',
            order: 100 + i,
            // No variant/icon: the button takes the colour & icon of the state it
            // leads to (`status_indicators`) — set them here to override.
            enabled: (f) => !f.is_saving && !f.is_dirty,
            // A transition marked "Ask for confirmation" (archiving, rejecting…).
            confirm: t.confirm ? __('“{action}”: are you sure?', { action: t.action }) : undefined,
            action: (f) => f.apply_transition(t.action),
        }),
    )
    _workflow_state_message(frm)
}

// Marks the banner as the state's, so the next state (without a message) clears
// it - a transition reloads the transitions, not on_load (which resets the dashboard).
const _STATE_MESSAGE = 'data-workflow-state-message'

/** The current workflow state's `message` as a banner over the form. */
function _workflow_state_message(frm) {
    const field = frm.meta?.workflow_state_field
    const state = field ? frm.doc?.[field] : null
    const found = state != null ? frm.meta?.workflow_state_messages?.[state] : null
    const current = frm.dashboard.state.headline
    // A DocType script's own headline wins - set or cleared, it is left alone.
    if (current && !String(current.html ?? '').includes(_STATE_MESSAGE)) return
    if (found?.message) {
        frm.dashboard.set_headline(`<span ${_STATE_MESSAGE}>${_escape(found.message)}</span>`, found.color)
    } else if (current) {
        frm.dashboard.clear_headline()
    }
}

function _escape(text) {
    return String(text)
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
}
