/**
 * Change suggestions list: integrations make them, people only act on them -
 * accept or reject the selected ones (rights are checked on each document).
 */

const API = 'grunt.integrations.suggestions'

/**
 * @param {ListViewProxy} lv
 * @param {'accept' | 'reject'} what
 */
async function act(lv, what) {
    try {
        const result = await grunt.call({ method: `${API}.${what}`, args: { names: lv.selected } })
        if (what === 'accept') {
            const errors = Object.values(result.errors || {})
            grunt.show_alert(
                __('Accepted: {n}', { n: result.accepted.length }) +
                    (errors.length ? ` · ${__('Not accepted: {n}', { n: errors.length })}` : ''),
                errors.length ? 'warning' : 'success',
            )
            for (const message of errors.slice(0, 3)) grunt.show_alert(message, 'error')
            if (result.stale?.length) {
                grunt.show_alert(
                    __('The document had changed since the suggestion was made') + ` (${result.stale.length})`,
                    'warning',
                )
            }
        } else {
            grunt.show_alert(__('Rejected: {n}', { n: result }), 'success')
        }
    } catch (e) {
        grunt.show_alert(__('Error') + ': ' + e.message, 'error')
    }
    lv.refresh()
}

/** @param {ListViewProxy} listview */
export function setup_list(listview) {
    listview.actions.remove('add')
    listview.actions.add({
        id: 'suggestion_accept',
        label: __('Accept'),
        icon: 'check',
        placement: 'bulk',
        order: 10,
        action: (lv) => act(lv, 'accept'),
    })
    listview.actions.add({
        id: 'suggestion_reject',
        label: __('Reject'),
        icon: 'x',
        placement: 'bulk',
        order: 20,
        action: (lv) => act(lv, 'reject'),
    })
}
