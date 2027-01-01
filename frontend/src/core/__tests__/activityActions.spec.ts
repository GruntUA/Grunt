import { describe, expect, it } from 'vitest'
import { FileText } from '@lucide/vue'
import activityLog from '../../../../grunt/activity/doctypes/ActivityLog/ActivityLog.json'
import { activityIcon, activityLabel } from '../activityActions'

const options = activityLog.fields.find((f) => f.fieldname === 'action')!.options!.split('\n')

describe('activity actions', () => {
  it.each(options)('%s has an icon and a name of its own', (action) => {
    expect(activityIcon(action)).not.toBe(FileText)
    expect(activityLabel(action)).not.toBe(action)
  })

  it('shows an unknown action as is', () => {
    expect(activityIcon('Other')).toBe(FileText)
    expect(activityLabel('Other')).toBe('Other')
  })
})
