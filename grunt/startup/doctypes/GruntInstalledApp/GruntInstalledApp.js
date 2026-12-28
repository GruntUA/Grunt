/**
 * Installed apps: rows come from `grunt app install`, so there is no «Add»;
 * deleting one also erases the app's directory from disk (after_delete).
 */

const _confirmErase = () =>
    grunt.warn(
        __('Delete the app files too?'),
        __('Deleting an app here also erases its directory under apps/ from the server disk, with any uncommitted changes. To remove only its data from the site, use «grunt app uninstall».'),
        __('Continue'),
    )

/** @param {ListViewProxy} listview */
export function setup_list(listview) {
    listview.actions.remove('add')
    listview.actions.update('bulk_delete', {
        action: async (lv) => {
            if (await _confirmErase()) lv.bulk_delete()
        },
    })
}

/** @param {FormProxy} frm */
export function on_load(frm) {
    frm.actions.remove('duplicate')
    frm.actions.update('delete', {
        action: async (f) => {
            if (await _confirmErase()) f.delete()
        },
    })
}
