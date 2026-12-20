/**
 * Помилка фонової задачі — «Повторити»: та сама задача з тими самими
 * аргументами (grunt/tasks/retry.py). System Manager може їх змінити.
 */

const RETRY = 'grunt.tasks.retry.retry_failed_task'
const _isSystemManager = () => (grunt.session.roles || []).includes('System Manager')
const _isTask = (f) => f.doc.context === 'Background Task' && !!f.doc.method

/**
 * @param {FormProxy} frm
 * @param {string | undefined} [arguments_]
 */
async function _retry(frm, arguments_) {
    const res = await grunt.call(RETRY, { error_log: frm.doc.name, arguments: arguments_ })
    grunt.show_alert(__('Sent again as task {id}', { id: res.task_id }), 'success')
}

/** @param {FormProxy} frm */
export function on_load(frm) {
    frm.actions.add({
        id: 'retry_task',
        label: __('Retry'),
        icon: 'rotate-ccw',
        placement: 'primary',
        visible: (f) => _isTask(f) && !!f.doc.task_arguments,
        action: (f) => _retry(f),
    })
    frm.actions.add({
        id: 'retry_task_with_arguments',
        label: __('Retry with other arguments'),
        icon: 'square-pen',
        visible: (f) => _isTask(f) && _isSystemManager(),
        action: async (f) => {
            const value = await grunt.prompt({
                title: __('Retry with other arguments'),
                label: __('Task arguments (JSON: args and kwargs)'),
                fieldtype: 'Code',
                options: 'json',
                default: f.doc.task_arguments || '{"args": [], "kwargs": {}}',
                required: true,
            })
            if (value === null) return
            await _retry(f, value)
        },
    })
}
