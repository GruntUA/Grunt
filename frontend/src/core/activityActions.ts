/** Icon and name of each `ActivityLog.action`, for the activity feeds. */
import type { Component } from 'vue'
import { FileText, GitBranch, History, MessageSquare, Plus, RefreshCcw, Share2, Trash2 } from '@lucide/vue'
import { N_ } from '@/plugins/i18n'

const ACTIONS: Record<string, { icon: Component; label: string }> = {
  Create: { icon: Plus, label: N_('Created') },
  Update: { icon: RefreshCcw, label: N_('Updated') },
  Delete: { icon: Trash2, label: N_('Deleted') },
  Restore: { icon: History, label: N_('Restored') },
  Share: { icon: Share2, label: N_('Shared') },
  Comment: { icon: MessageSquare, label: N_('Commented') },
  Workflow: { icon: GitBranch, label: N_('Moved') },
}

export const activityIcon = (action: string): Component => ACTIONS[action]?.icon ?? FileText

/** What the user did, untranslated: pass it to `t()`. */
export const activityLabel = (action: string): string => ACTIONS[action]?.label ?? action
