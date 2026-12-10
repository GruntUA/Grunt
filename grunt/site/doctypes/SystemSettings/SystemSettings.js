/**
 * SystemSettings
 * - «Compress existing images» queues the background task
 *   (grunt.storage.images.start_compression); its progress shows in the task panel.
 *   The task uses the saved settings.
 * - «Maintenance mode» turns the site's read-only mode on (with a message for
 *   users) or off (grunt.site.maintenance_api.set_mode).
 */

const MAINTENANCE = 'grunt.site.maintenance_api'

/** @param {FormProxy} frm */
export async function on_load(frm) {
    await showMaintenanceState(frm)
}

/**
 * @param {FormProxy} frm
 * @param {string} fieldname
 */
export async function on_change(frm, fieldname) {
    if (fieldname === 'maintenance_mode') return toggleMaintenance(frm)
    if (fieldname !== 'compress_existing_images') return
    const ok = await grunt.confirm(
        __('Images uploaded before compression was on will be re-encoded in the background with the saved settings. The originals are not kept. Continue?'),
    );
    if (!ok) return
    try {
        await grunt.call('grunt.storage.images.start_compression')
        grunt.show_alert(__('Image compression started - follow it in the task panel.'), 'success')
    } catch (e) {
        console.error('[SystemSettings] start_compression failed', e)
        grunt.msgprint({ message: e && e.message ? e.message : __('Could not start the task'), indicator: 'red' })
    }
}

async function showMaintenanceState(frm) {
    try {
        const status = await grunt.call(`${MAINTENANCE}.get_status`)
        frm.set_df_property(
            'maintenance_mode',
            'label',
            status.active ? __('Turn maintenance mode off') : __('Turn maintenance mode on'),
        )
        return status
    } catch (e) {
        console.error('[SystemSettings] maintenance status failed', e)
        return null
    }
}

async function toggleMaintenance(frm) {
    const status = await showMaintenanceState(frm)
    if (!status) return
    try {
        if (status.active) {
            const ok = await grunt.confirm(__('Turn maintenance mode off? Users will be able to save changes again.'))
            if (!ok) return
            await grunt.call(`${MAINTENANCE}.set_mode`, { active: false })
            grunt.show_alert(__('Maintenance mode is off'), 'success')
        } else {
            const message = await grunt.prompt({
                label: __('Message for users (optional)'),
                title: __('Turn maintenance mode on'),
            })
            if (message === null) return
            await grunt.call(`${MAINTENANCE}.set_mode`, { active: true, message })
            grunt.show_alert(__('Maintenance mode is on: the site is read-only'), 'warning')
        }
    } catch (e) {
        console.error('[SystemSettings] set_mode failed', e)
        grunt.msgprint({ message: e && e.message ? e.message : __('Error'), indicator: 'red' })
    }
    await showMaintenanceState(frm)
}
