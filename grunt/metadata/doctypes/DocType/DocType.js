/**
 * Client Script for DocType
 */

// Colour palette cycled through when auto-seeding status indicators.
const STATUS_COLORS = ['secondary', 'success', 'info', 'warn', 'danger', 'contrast', 'primary', 'default']

/**
 * When `status_field` points at a Select field and the indicators table is
 * still empty, pre-fill one row per option so the common case needs no typing.
 * Never clobbers a table the user has already edited.
 */
function _seed_status_indicators(frm) {
    if ((frm.doc.status_indicators || []).length) return

    const fname = frm.get_value('status_field')
    if (!fname) return

    const fld = (frm.doc.fields || []).find(f => f.fieldname === fname)
    if (!fld || fld.fieldtype !== 'Select' || !fld.options) return

    const values = String(fld.options).split('\n').map(s => s.trim()).filter(Boolean)
    if (!values.length) return

    frm.set_value('status_indicators', values.map((value, i) => ({
        value,
        color: STATUS_COLORS[i % STATUS_COLORS.length],
        icon: null,
        label: null,
    })))
}

// Views a DocType can open in: [value, icon, is it usable with these fields?]
// Mirrors each view's resolveField in frontend/src/components/views/*/index.ts.
const VIEWS = [
    ['list', 'LayoutList', () => true],
    ['report', 'Table2', () => true],
    ['gallery', 'Image', () => true],
    ['explorer', 'FolderOpen', ({ doc }) => {
        if (doc.default_view === 'explorer') return true
        return (doc.fields || []).some(f => f.fieldtype === 'Link' && f.options === 'FileFolder')
    }],
    ['kanban', 'LayoutGrid', ({ selects }) => selects.length > 0],
    ['calendar', 'CalendarDays', ({ dates }) => dates.length > 0],
    ['gantt', 'ChartGantt', ({ dates }) => dates.length > 1],
    ['tree', 'GitBranch', ({ doc }) => !!doc.is_tree],
    ['map', 'Map', ({ geo }) => geo.length > 0],
]

// Field-type groups offered by the field pickers below.
const LAYOUT_TYPES = ['Tab', 'Section', 'Column', 'HTML', 'Heading']
const GROUPS = {
    image: ['Image', 'Attach', 'AttachImage'],
    select: ['Select'],
    link: ['Link'],
    date: ['Date', 'Datetime'],
    day: ['Date'],
    number: ['Float', 'Int', 'Percent'],
    text: ['Data', 'LongText', 'Select', 'Link', 'Code', 'JSON'],
    check: ['Check'],
    geo: ['Geolocation'],
}

// Picker field -> group of fields it may point at ('all' = any non-layout field).
const PICKERS = {
    title_field: 'all',
    search_fields: 'text',
    image_field: 'image',
    status_field: 'all',
    kanban_column_field: 'select',
    tree_parent_field: 'link',
    tree_title_field: 'all',
    tree_as_of_date_field: 'date',
    tree_sort_by: 'all',
    gantt_start_field: 'date',
    gantt_end_field: 'date',
    gantt_title_field: 'all',
    gantt_progress_field: 'number',
    gantt_color_field: 'select',
    gantt_dependencies_field: 'all',
    gantt_group_field: 'all',
    calendar_date_field: 'date',
    calendar_end_date_field: 'date',
    calendar_title_field: 'all',
    is_published_field: 'check',
    retention_date_field: 'date',
    naming_date_field: 'date',
    number_field: 'text',
    number_date_field: 'day',
    sender_field: 'text',
    subject_field: 'text',
}

const opt = names => '\n' + names.join('\n')

/** Refresh the options of every field picker (and default_view) from the fields table. */
function _refresh_field_selects(frm) {
    const named = (frm.doc.fields || []).filter(f => f.fieldname)
    const pick = types => named.filter(f => types.includes(f.fieldtype)).map(f => f.fieldname)

    const by = { all: named.filter(f => !LAYOUT_TYPES.includes(f.fieldtype)).map(f => f.fieldname) }
    for (const [group, types] of Object.entries(GROUPS)) by[group] = pick(types)

    for (const [picker, group] of Object.entries(PICKERS)) {
        frm.set_df_property(picker, 'options', opt(by[group]))
    }
    frm.set_df_property('sort_field', 'options', opt([...by.all, 'name', 'created_at', 'modified_at']))

    const available = { doc: frm.doc, selects: by.select, dates: by.date, geo: by.geo }
    const views = VIEWS.filter(([, , usable]) => usable(available))
    frm.set_df_property('default_view', 'options', opt(views.map(([value, icon]) => `${value}|${icon}`)))
}

/**
 * Installed apps with their modules. The script is re-evaluated on every event,
 * so the cache lives on window to survive between on_load and on_change.
 */
async function _get_apps() {
    if (!window._dtAppsCache?.length) {
        const result = await grunt.api.get('/api/v1/docs/GruntInstalledApp')
        window._dtAppsCache = result?.data || []
    }
    return window._dtAppsCache
}

function _set_module_options(frm, app) {
    frm.set_df_property('module', 'options', (app?.modules || []).join('\n'))
    frm.set_df_property('module', 'description', '')
}

// Access settings that probably don't do what was meant (grunt.permissions.warnings).
async function _show_permission_warnings(frm) {
    if (frm.is_new || !grunt.has_perm('grunt.manage_permissions')) return
    try {
        const warnings = await grunt.call('grunt.api.v1.permission_warnings.for_doctype', {
            doctype: frm.doc.name,
        })
        for (const w of warnings || []) frm.dashboard.add_comment(_escape(w.message), 'orange')
        const layered = (warnings || []).some((w) =>
            ['permissions_customized', 'permissions_outdated'].includes(w.code),
        )
        if (layered) _add_app_rules_actions(frm)
    } catch (e) {
        // A hint, not a requirement - the form works without it.
    }
}

// The site's rules against the app's (grunt.metadata.permission_layers).
function _add_app_rules_actions(frm) {
    frm.actions.add({
        id: 'app_rules_diff',
        label: __('Difference from the app rules'),
        icon: 'git-compare',
        placement: 'menu',
        group: 'doctype',
        order: 280,
        action: async (f) => {
            const d = await grunt.call('grunt.api.v1.permission_layers.app_rules_diff', {
                doctype: f.doc.name,
            })
            const lines = (d.summary || '').split('\n').filter(Boolean)
            await grunt.msgprint({
                title: __('Difference from the app rules'),
                message:
                    `<p>${_escape(__('+ - rules of this site, − - rules of the app this site does not have.'))}</p>` +
                    `<pre class="whitespace-pre-wrap text-xs">${_escape(lines.join('\n') || __('No difference'))}</pre>`,
            })
        },
    })
    frm.actions.add({
        id: 'restore_app_rules',
        label: __('Restore the app rules'),
        icon: 'undo-2',
        placement: 'menu',
        group: 'doctype',
        order: 281,
        action: async (f) => {
            const ok = await grunt.confirm(
                __('Replace the rules of this site with the app rules? The change is recorded in the Permission Log.'),
                __('Restore the app rules'),
            )
            if (!ok) return
            await grunt.call('grunt.api.v1.permission_layers.restore_app_rules', { doctype: f.doc.name })
            grunt.show_alert(__('The app rules are back'), 'success')
            await f.reload()
        },
    })
}

const LAYERS = 'grunt.api.v1.doctype_layers'

const LOCAL_INDICATOR = 'local-changes'

function _get_local_changes(frm) {
    return grunt.call(`${LAYERS}.get_changes`, { doctype: frm.doc.name })
}

// What this site changed, compared with the app's files (grunt.metadata.local_changes).
// Runs again after every save: the badge and the actions follow the stored DocType.
async function _show_local_changes(frm) {
    if (frm.is_new || !grunt.has_perm('grunt.manage_doctypes')) return
    let local
    try {
        local = await _get_local_changes(frm)
    } catch (e) {
        return // A hint, not a requirement - the form works without it.
    }
    const state = frm.dashboard.state
    state.indicators = state.indicators.filter((i) => i.key !== LOCAL_INDICATOR)
    frm.actions.remove('write_to_app')
    frm.actions.remove('discard_local_changes')
    if (!local || !(local.is_new || local.changes.length)) return

    state.indicators.push({
        key: LOCAL_INDICATOR,
        label: local.is_new
            ? __('Not in the app files')
            : __('Local changes: {n}', { n: local.changes.length }),
        color: local.conflicts.length ? 'orange' : 'blue',
    })
    frm.actions.add({
        id: 'write_to_app',
        label: __('Write to app files…'),
        icon: 'file-down',
        placement: 'menu',
        group: 'doctype',
        order: 270,
        action: _write_to_app,
    })
    if (local.is_new) return
    frm.actions.add({
        id: 'discard_local_changes',
        label: __('Discard local changes'),
        icon: 'undo-2',
        placement: 'menu',
        group: 'doctype',
        order: 271,
        action: _discard_local_changes,
    })
}

function _is_unsaved(frm) {
    if (!frm.is_dirty) return false
    grunt.show_alert(__('Save the DocType first'), 'warning')
    return true
}

async function _write_to_app(frm) {
    if (_is_unsaved(frm)) return
    const local = await _get_local_changes(frm) // as stored now, not when the form opened
    const commit = __('Commit the files afterwards: `grunt update` stops at uncommitted changes.')
    let paths = null
    if (local.is_new) {
        if (!(await grunt.confirm(commit, __('Write to app files')))) return
    } else {
        const kinds = { added: __('added'), removed: __('removed') }
        const rows = local.changes.map((c) => ({
            path: c.path,
            chosen: c.chosen,
            label: [
                c.label,
                c.conflict && `(${__('changed in the app too')})`,
                c.unsure && `(${__('origin unknown')})`,
            ].filter(Boolean).join(' '),
            before: c.before,
            after: c.kind === 'changed' ? c.after : kinds[c.kind],
        }))
        const chosen = await grunt.select({
            title: __('Write to app files'),
            description: commit,
            columns: [
                { key: 'label', label: __('Change') },
                { key: 'before', label: __('Was'), width: '28%' },
                { key: 'after', label: __('Now'), width: '28%' },
            ],
            rows,
            rowKey: 'path',
            selected: rows.filter((r) => r.chosen).map((r) => r.path),
            primaryLabel: __('Write'),
        })
        if (!chosen || !chosen.length) return
        paths = chosen.map((r) => r.path)
    }
    const { path } = await grunt.call(`${LAYERS}.write_to_app`, { doctype: frm.doc.name, paths })
    grunt.show_alert(__('Written to {path}', { path }), 'success')
    await frm.reload()
    await _show_local_changes(frm)
}

async function _discard_local_changes(frm) {
    if (_is_unsaved(frm)) return
    const ok = await grunt.confirm(
        __('Put back the app definition of this DocType? The data in its columns stays.'),
        __('Discard local changes'),
    )
    if (!ok) return
    await grunt.call(`${LAYERS}.discard`, { doctype: frm.doc.name })
    grunt.show_alert(__('The app definition is back'), 'success')
    await frm.reload()
    await _show_local_changes(frm)
}

const NAMING = 'grunt.api.v1.naming'

// The next name a new document would get (grunt.naming.service.preview).
async function _show_next_name(frm) {
    if (frm.is_new || frm.doc.is_child || frm.doc.is_singleton) return
    try {
        const p = await grunt.call(`${NAMING}.preview`, { doctype: frm.doc.name })
        if (p && p.next) frm.dashboard.add_indicator(`${__('Next name')}: ${p.next}`, 'blue')
    } catch (e) {
        // A hint, not a requirement - the form works without it.
    }
}

// «Series counter…»: the last number given out under the series' prefix.
/** The counter of this year's (month's) official numbers - number_key() of grunt/naming/numbers.py. */
function _number_series(doc) {
    const today = new Date()
    const year = String(today.getFullYear())
    const span = { Never: '', Monthly: `${year}-${String(today.getMonth() + 1).padStart(2, '0')}` }[doc.number_period] ?? year
    const prefix = String(doc.number_pattern || '').split(/\.#|\{#/)[0]
    return `${doc.name}.${doc.number_field}:${span}:${prefix}`
}

async function _edit_counter(frm, series) {
    const p = series ? null : await grunt.call(`${NAMING}.preview`, { doctype: frm.doc.name })
    let prefix = p && p.prefix
    if (!prefix) {
        prefix = await grunt.prompt({
            title: __('Series counter'),
            label: __('Series prefix — the name up to the number, e.g. ВХ-2026-'),
            default: series,
        })
        if (!prefix) return
    }
    const now = prefix === (p && p.prefix) ? p.current : await grunt.call(`${NAMING}.counter`, { prefix })
    const value = await grunt.prompt({
        title: __('Series counter'),
        label: __('Last number given out in “{prefix}” (now {current}). The next document gets the one after it.')
            .replace('{prefix}', prefix)
            .replace('{current}', String(now ?? 0)),
        fieldtype: 'Int',
    })
    if (value === null || value === undefined || String(value).trim() === '') return
    await grunt.call(`${NAMING}.set_counter`, { prefix, current: Number(value) })
    grunt.show_alert(__('Counter updated'), 'success')
}

function _escape(text) {
    return String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)
}

export async function on_load(frm) {
    _refresh_field_selects(frm)
    _show_permission_warnings(frm)
    _show_local_changes(frm)
    _show_next_name(frm)

    let apps
    try {
        apps = await _get_apps()
    } catch (e) {
        grunt.show_alert(__('Could not load the list of apps'), 'error')
        return
    }
    frm.set_df_property('app', 'options', apps.map(a => a.name).join('\n'))

    // Existing doc: reverse-lookup the app from its module
    const module = frm.get_value('module')
    const app = module && apps.find(a => (a.modules || []).includes(module))
    if (app) {
        frm.set_value('app', app.name)
        _set_module_options(frm, app)
    }

    if (frm.is_new) {
        frm.toggle_reqd('app', true)
        frm.toggle_reqd('module', true)
    }
}

export function after_save(frm) {
    return _show_local_changes(frm)
}

export async function on_change(frm, fieldname) {
    if (fieldname === 'fields' || fieldname === 'is_tree') return _refresh_field_selects(frm)
    if (fieldname === 'status_field') return _seed_status_indicators(frm)
    if (fieldname === 'naming_counter') return _edit_counter(frm)
    if (fieldname === 'number_counter') return _edit_counter(frm, _number_series(frm.doc))
    if (fieldname !== 'app') return

    const selected = frm.get_value('app')
    if (!selected) {
        frm.set_df_property('module', 'options', '')
        frm.set_value('module', '')
        return
    }

    let apps
    try {
        apps = await _get_apps()
    } catch (e) {
        return
    }
    const app = apps.find(a => a.name === selected)
    if (app) {
        frm.set_value('module', '')
        _set_module_options(frm, app)
    }
}

/** @param {ListViewProxy} listview */
export function setup_list(listview) {
  listview.actions.update('add', { label: __('New DocType') })
}
