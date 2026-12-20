/**
 * «Запустити зараз» — та сама задача за розкладом, не чекаючи наступного
 * слоту (grunt/tasks/retry.py → run_scheduled_job); запуск журналюється як завжди.
 */

/** @param {FormProxy} frm */
export function on_load(frm) {
    frm.actions.add({
        id: 'run_scheduled_job',
        label: __('Run now'),
        icon: 'play',
        placement: 'primary',
        visible: (f) => !!f.doc.job_name,
        action: async (f) => {
            await grunt.call('grunt.tasks.retry.run_scheduled_job', { job_name: f.doc.job_name })
            grunt.show_alert(__('Started: the result will be in Scheduled Job State'), 'success')
        },
    })
}
