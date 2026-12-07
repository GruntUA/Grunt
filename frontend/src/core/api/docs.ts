import client from './client'
import type { ActiveFilter, GruntDocument, StandardListResponse } from '@/types'
import { filterKey } from '@/core/filterOps'

export interface WorkflowTransitionItem {
  action: string
  to_state: string
  prompt_fields: string[]
  /** Ask for a comment (sent as `values.__comment`) before applying. */
  require_comment?: boolean
}

export interface CommentItem {
  id: string
  content: string
  comment_type: string
  user: string
  created_at: string | null
}

export interface DocVersionChange {
  field: string
  old: unknown
  new: unknown
  /** Link fields only: the referenced record's display title, resolved server-side. */
  old_label?: string | null
  new_label?: string | null
}

export interface TimelineItem {
  type: 'activity' | 'comment' | 'version' | 'email'
  id: string
  action?: string
  content?: string
  comment_type?: string
  /** comment items only: the root comment this one replies to. */
  parent_comment?: string | null
  /** version items only: the version number and its field-level diff. */
  version?: number
  changes?: DocVersionChange[] | null
  /** version items only: the app the change was made on behalf of (an integration). */
  source?: string | null
  /** The source's app title («айДок»), for showing; ``source`` is the app name. */
  source_title?: string | null
  user: string
  /** Author's full name / avatar, resolved server-side. */
  user_name?: string | null
  user_avatar?: string | null
  details?: Record<string, unknown> | null
  created_at: string | null
  /** comment items only: emoji reactions, in the order of the configured choices. */
  reactions?: CommentReaction[]
  /** email items only (the document's correspondence, EmailMessage). */
  direction?: 'Incoming' | 'Outgoing'
  status?: string
  subject?: string
  sender?: string
  recipients?: string
  cc?: string | null
  is_auto_reply?: boolean
  error_message?: string | null
  attachments?: { filename: string; file: string | null }[]
  message_date?: string | null
}

/** What the "Write an email" dialog starts with (grunt.api.v1.email.compose_context). */
export interface EmailComposeContext {
  accounts: { name: string; email_address: string }[]
  /** mailbox -> its signature (HTML) */
  signatures: Record<string, string>
  account: string | null
  to: string
  cc: string
  subject: string
  files: { name: string; file_name: string; file_size: number | null }[]
  templates: { name: string; label: string | null }[]
  /** The default template (EmailTemplate.is_default), preselected. */
  template?: string | null
  can_print: boolean
}

export interface SendEmailParams {
  to: string
  subject: string
  content: string
  cc?: string
  bcc?: string
  email_account?: string | null
  /** The EmailMessage this letter answers. */
  reply_to?: string | null
  attach_print?: boolean
  files?: string[]
  /** ISO date-time to send it at (empty - now). */
  send_after?: string | null
}

export interface CommentReaction {
  emoji: string
  count: number
  /** The current user is among those who reacted. */
  mine: boolean
  /** Display names of those who reacted. */
  users: string[]
}

export interface BacklinkItem {
  source_doctype: string
  source_id: string
  link_fieldname: string
  /** Source document's title_field value, or its id when it has none */
  title: string
}

export interface DeleteImpactGroup {
  doctype: string | null
  label: string
  field: string | null
  field_label: string | null
  count: number
  in_child: boolean
  parent_doctype: string | null
}
export interface DeleteImpact {
  total: number
  groups: DeleteImpactGroup[]
}

export interface SidebarAssignee {
  name: string
  assigned_to: string
  description: string | null
  created_at: string | null
  status: string | null
  priority: string | null
  due_date: string | null
  is_overdue: boolean
}
/** A SharedWith row: to one of a user, a role or everyone. */
export interface SidebarShare {
  name: string
  user: string | null
  role: string | null
  user_group: string | null
  everyone: boolean
  permission: 'Read' | 'Write'
  can_reshare: boolean
  /** Inclusive end date (YYYY-MM-DD), null - no end. */
  valid_to: string | null
}

/** Whom and how to share with (POST /docs/SharedWith). */
export interface ShareTarget {
  user?: string
  role?: string
  user_group?: string
  everyone?: boolean
  permission: 'Read' | 'Write'
  can_reshare?: boolean
  valid_to?: string | null
}
export interface SidebarTag { name: string; tag: string }

export interface SidebarPerson { name: string; email?: string | null; avatar: string | null }

/** Link hover card payload (Document.get_preview). */
export interface DocPreview {
  name: string
  title: string
  image: string | null
  row: Record<string, unknown>
  fields: { fieldname: string; label: string; fieldtype: string; options?: string | null }[]
}

/** The current user's pending "remind me" about this document. */
export interface SidebarReminder {
  name: string
  remind_at: string | null
  description: string | null
}

/** One stay of the document in a value of a tracked field (MilestoneTracker). */
export interface SidebarMilestone {
  name: string
  field: string
  value: string
  entered_at: string | null
  /** Null while the document is still in this value. */
  left_at: string | null
  duration_hours: number | null
  /** Seeded when tracking started - the entry time is only an estimate. */
  approximate: boolean
}

export interface SidebarBundle {
  assignees: SidebarAssignee[]
  shares: SidebarShare[]
  tags: SidebarTag[]
  bookmark: GruntDocument | null
  /** The current user's DocFollow row for this document, if they follow it */
  follow: { name: string } | null
  /** email -> display name + avatar, for everyone referenced above */
  people: Record<string, SidebarPerson>
  /** The current user's unsent reminders about this document, soonest first. */
  reminders?: SidebarReminder[]
  /** Time-in-status history, oldest first (empty unless a field is tracked). */
  milestones?: SidebarMilestone[]
  /** What the current user may add here - the checks the add endpoints enforce. */
  perms?: { assign: boolean; share: boolean; share_write?: boolean; tag: boolean }
  /** `sidebar_sections` rows with placement "properties" - the list at the top (core: status, ID, web page). */
  properties?: SidebarRow[]
  /** `sidebar_sections` with placement "section" that apply to this document and have rows. */
  sections?: SidebarSection[]
}

/** One label -> value row of the sidebar (grunt.document.sidebar). */
export interface SidebarRow {
  label: string
  value?: string | number
  /** Desk path (`/app/...`) or a full URL. */
  link?: string
  /** Open a `/` path in a new tab - a website page, not a desk route. */
  external?: boolean
  /** Status colour (green, red, orange, success, danger, ...) - the value shows as a badge. */
  indicator?: string
  /** Show a copy-to-clipboard button. */
  copy?: boolean
  /** Monospace value (ids, paths, codes). */
  mono?: boolean
  tooltip?: string
  /** A moment (ISO) shown after the value, relative - «за 3 год», «2 дні тому»; exact in the tooltip. */
  datetime?: string
}

export interface SidebarSection {
  name: string
  label: string
  rows: SidebarRow[]
}

// Maps FilterBar display operators to backend query suffixes
/**
 * A ToDo created without a task note carries auto-generated boilerplate as its
 * description: `assign()` below writes "Assigned to <email>"; backend auto-rules
 * write "Призначено: <doctype> <id>". Either should read as "no note".
 */
export const assignmentPlaceholder = (user: string): string => `Assigned to ${user}`

const ASSIGNMENT_PLACEHOLDER_RE = /^(Assigned to \S+|Призначено:.*)$/

export function isAssignmentPlaceholder(description: string | null | undefined): boolean {
  return ASSIGNMENT_PLACEHOLDER_RE.test((description ?? '').trim())
}

/** A node from the tree RPCs: `name`, the parent/title columns, `has_children` (children lists only). */
export interface TreeNode {
  name: string
  has_children?: boolean
  [field: string]: unknown
}

export interface ListParams {
  page?: number
  per_page?: number
  sort?: string
  order?: 'asc' | 'desc'
  search?: string
  fields?: string
  filters?: ActiveFilter[]
  /** Raw backend filters - keys may already contain __op suffixes (e.g. { 'date__lte': '2024-01-31' }) */
  rawFilters?: Record<string, string>
  /**
   * Fast filter values in backend format { 'field__op': 'value' }.
   * Sent as quick_filter[...] params; explicit filter[...] take precedence on the backend.
   */
  quickFilters?: Record<string, string>
  /** Opaque cursor for keyset pagination (replaces page-based OFFSET) */
  cursor?: string
}

export interface LinkSearchFieldValue {
  fieldname: string
  label: string
  value: string
}

export interface LinkSearchItem {
  id: string
  name: string
  title: string
  subtitle: string | null
  /** Every configured `search_field` (label + value), minus the one shown as the title. */
  fields?: LinkSearchFieldValue[]
}

/** Per-row counters shown next to the age in list views. */
export interface ListBadge {
  comments: number
  likes: number
  liked: boolean
}

export const docsApi = {
  linkSearch: async (
    doctype: string,
    search: string,
    filters: Record<string, string | string[]> = {},
    perPage = 10,
  ): Promise<LinkSearchItem[]> => {
    const r = await client.get('/api/v1/method/grunt.api.v1.document.links.link_search', {
      params: { doctype, search, filters: JSON.stringify(filters), per_page: perPage },
    })
    return r.data.data ?? []
  },

  list: async (doctype: string, params: ListParams = {}): Promise<StandardListResponse<GruntDocument>> => {
    const { filters = [], rawFilters = {}, quickFilters = {}, sort, order, ...rest } = params
    const filterParams: Record<string, string> = {}
    // Fast filters have lower precedence - sent first so backend override logic applies
    for (const [k, v] of Object.entries(quickFilters)) {
      filterParams[`quick_filter[${k}]`] = v
    }
    for (const f of filters) {
      filterParams[`filter[${filterKey(f.fieldname, f.op)}]`] = f.value
    }
    for (const [k, v] of Object.entries(rawFilters)) {
      filterParams[`filter[${k}]`] = v
    }
    const r = await client.get(`/api/v1/docs/${encodeURIComponent(doctype)}`, {
      params: {
        ...rest,
        ...(sort ? { sort_by: sort } : {}),
        ...(order ? { sort_order: order } : {}),
        ...filterParams,
      },
    })
    return r.data
  },

  get: <T extends GruntDocument = GruntDocument>(
    doctype: string,
    id: string,
    options?: { expand?: string[] | string },
  ): Promise<T> =>
    client.get(`/api/v1/docs/${encodeURIComponent(doctype)}/${encodeURIComponent(id)}`, {
      params: options?.expand
        ? {
          expand: Array.isArray(options.expand)
            ? options.expand.join(',')
            : options.expand,
        }
        : undefined,
    })
      .then(r => r.data.data as T),

  create: <T extends GruntDocument = GruntDocument>(
    doctype: string,
    data: Record<string, unknown>,
  ): Promise<T> =>
    client.post(`/api/v1/docs/${encodeURIComponent(doctype)}`, data)
      .then(r => r.data.data as T),

  update: <T extends GruntDocument = GruntDocument>(
    doctype: string,
    id: string,
    data: Record<string, unknown>,
  ): Promise<T> =>
    client.put(`/api/v1/docs/${encodeURIComponent(doctype)}/${encodeURIComponent(id)}`, data)
      .then(r => r.data.data as T),

  delete: (doctype: string, id: string, replaceWith?: string) =>
    client.delete(`/api/v1/docs/${encodeURIComponent(doctype)}/${encodeURIComponent(id)}`, {
      params: replaceWith ? { replace_with: replaceWith } : undefined,
    }),

  bulkDelete: (
    doctype: string,
    ids: string[],
    options?: { deleteAll?: boolean; rawFilters?: Record<string, string>; search?: string; fast?: boolean; replaceWith?: string }
  ): Promise<{ started: boolean; total: number }> => {
    const body = options?.deleteAll
      ? { doctype, delete_all: true, filters: options.rawFilters ?? {}, search: options.search ?? null, fast: options.fast ?? false }
      : { doctype, ids, replace_with: options?.replaceWith ?? null }
    return client.post('/api/v1/method/grunt.api.v1.docs.crud.bulk_delete', body)
      .then(r => r.data.data)
  },

  /** What still references these documents - the impact of deleting them. */
  getDeleteImpact: (doctype: string, ids: string[]): Promise<DeleteImpact> =>
    client.post('/api/v1/method/grunt.api.v1.document.meta.get_delete_impact', {
      doctype, doc_ids: ids,
    }).then(r => r.data.data),

  /** The values a duplicate starts with - standard, `no_copy` and workflow fields left out. */
  getCopy: (doctype: string, id: string): Promise<Record<string, unknown>> =>
    client.get('/api/v1/method/grunt.api.v1.document.meta.get_copy', {
      params: { doctype, doc_id: id },
    }).then(r => r.data.data),

  getTransitions: (doctype: string, id: string): Promise<{ data: WorkflowTransitionItem[] }> =>
    client.get('/api/v1/method/grunt.api.v1.document.workflow.get_workflow_transitions', {
      params: { doctype, doc_id: id },
    }).then(r => r.data),

  applyTransition: (doctype: string, id: string, action: string, values?: Record<string, unknown>): Promise<{ success: boolean; data: GruntDocument }> =>
    client.post('/api/v1/method/grunt.api.v1.document.workflow.apply_workflow_transition', {
      doctype, doc_id: id, action, values,
    }).then(r => r.data),

  /** Years present in a Date/Datetime field, newest first - options of a year quick filter. */
  getFieldYears: (doctype: string, fieldname: string): Promise<number[]> =>
    client.get('/api/v1/method/grunt.api.v1.document.meta.get_field_years', {
      params: { doctype, fieldname },
    }).then(r => r.data.data ?? []),

  getLinks: (doctype: string, id: string): Promise<BacklinkItem[]> =>
    client.get('/api/v1/method/grunt.api.v1.document.meta.get_backlinks', {
      params: { doctype, doc_id: id },
    }).then(r => r.data.data ?? []),

  getPreview: (doctype: string, id: string): Promise<DocPreview | null> =>
    client.get('/api/v1/method/grunt.api.v1.document.meta.get_preview', {
      params: { doctype, doc_id: id },
    }).then(r => r.data.data ?? null),

  getSidebar: (doctype: string, id: string): Promise<SidebarBundle> =>
    client.get('/api/v1/method/grunt.api.v1.document.meta.get_sidebar', {
      params: { doctype, doc_id: id },
    }).then(r => r.data.data),

  getTree: async (
    doctype: string,
    params?: {
      as_of?: string
      quickFilters?: Record<string, string>
      filters?: ActiveFilter[]
      search?: string
      sort_by?: string
      sort_order?: 'asc' | 'desc'
    },
  ): Promise<any[]> => {
    // quick_filter[...] takes lower precedence than an explicit filter[...] for
    // the same key - merge fast filters first so filters can override them.
    const merged: Record<string, string> = { ...(params?.quickFilters ?? {}) }
    for (const f of params?.filters ?? []) {
      merged[filterKey(f.fieldname, f.op)] = f.value
    }
    const queryParams: Record<string, string> = { doctype }
    if (params?.as_of) queryParams.as_of = params.as_of
    if (params?.search?.trim()) queryParams.search = params.search.trim()
    if (params?.sort_by) queryParams.sort_by = params.sort_by
    if (params?.sort_order) queryParams.sort_order = params.sort_order
    if (Object.keys(merged).length) queryParams.filters = JSON.stringify(merged)

    const r = await client.get('/api/v1/method/grunt.api.v1.document.tree.get_tree', {
      params: queryParams,
    })
    return r.data.data ?? []
  },

  /** Direct children of a tree node (roots when `nodeId` is omitted), with `has_children`. */
  getTreeChildren: (
    doctype: string,
    nodeId?: string | null,
    params?: { sort_by?: string; sort_order?: 'asc' | 'desc' },
  ): Promise<TreeNode[]> =>
    client.get('/api/v1/method/grunt.api.v1.document.tree.get_tree_children', {
      params: { doctype, ...(nodeId ? { node_id: nodeId } : {}), ...params },
    }).then(r => r.data.data ?? []),

  /** Path from the root down to the node's parent (closest ancestor last). */
  getTreeAncestors: (doctype: string, nodeId: string): Promise<TreeNode[]> =>
    client.get('/api/v1/method/grunt.api.v1.document.tree.get_tree_ancestors', {
      params: { doctype, node_id: nodeId },
    }).then(r => r.data.data ?? []),

  /** Re-parent a tree node (`null` -> root). 409 when it would create a cycle. */
  moveTreeNode: (doctype: string, nodeId: string, newParentId: string | null): Promise<GruntDocument> =>
    client.post('/api/v1/method/grunt.api.v1.document.tree.move_tree_node', {
      doctype,
      node_id: nodeId,
      new_parent_id: newParentId,
    }).then(r => r.data.data),

  assign: (doctype: string, id: string, user: string, description?: string): Promise<GruntDocument> =>
    client.post(`/api/v1/docs/ToDo`, {
      reference_doctype: doctype,
      reference_id: id,
      assigned_to: user,
      status: 'Open',
      description: description?.trim() || assignmentPlaceholder(user),
    }).then(r => r.data.data),

  /** A ToDo for every active member of *group* not openly assigned yet. */
  assignToGroup: (doctype: string, id: string, group: string, description?: string): Promise<{ assigned: string[] }> =>
    client.post('/api/v1/method/grunt.api.v1.document.collaboration.assign_to_group', {
      doctype,
      doc_id: id,
      group,
      description: description?.trim() ?? '',
    }).then(r => r.data.data),

  share: (doctype: string, id: string, target: ShareTarget): Promise<GruntDocument> =>
    client.post(`/api/v1/docs/SharedWith`, {
      reference_doctype: doctype,
      reference_id: id,
      ...target,
    }).then(r => r.data.data),

  unshare: (shareId: string): Promise<void> =>
    client.delete(`/api/v1/docs/SharedWith/${encodeURIComponent(shareId)}`).then(() => undefined),

  unassign: (todoId: string): Promise<void> =>
    client.delete(`/api/v1/docs/ToDo/${encodeURIComponent(todoId)}`).then(() => undefined),

  addTag: (doctype: string, id: string, tag: string): Promise<GruntDocument> =>
    client.post(`/api/v1/docs/DocTag`, {
      reference_doctype: doctype,
      reference_id: id,
      tag,
    }).then(r => r.data.data),

  removeTag: (tagId: string): Promise<void> =>
    client.delete(`/api/v1/docs/DocTag/${encodeURIComponent(tagId)}`).then(() => undefined),

  // Comments

  addComment: (doctype: string, id: string, content: string, parentComment?: string): Promise<CommentItem> =>
    client.post('/api/v1/method/grunt.api.v1.document.collaboration.add_comment', {
      doctype, doc_id: id, content, parent_comment: parentComment ?? null,
    }).then(r => r.data.data),

  deleteComment: (doctype: string, id: string, commentId: string): Promise<void> =>
    client.post('/api/v1/method/grunt.api.v1.document.collaboration.delete_comment', {
      doctype, doc_id: id, comment_id: commentId,
    }).then(() => undefined),

  // Reminders

  addReminder: (doctype: string, id: string, remindAt: string, description = ''): Promise<SidebarReminder> =>
    client.post('/api/v1/method/grunt.api.v1.document.collaboration.add_reminder', {
      doctype, doc_id: id, remind_at: remindAt, description,
    }).then(r => r.data.data),

  // Bookmarks

  addBookmark: (doctype: string, id: string, title?: string): Promise<GruntDocument> =>
    client.post('/api/v1/method/grunt.api.v1.document.collaboration.add_bookmark', {
      doctype, doc_id: id, title: title ?? '',
    }).then(r => r.data.data),

  removeBookmark: (doctype: string, id: string): Promise<void> =>
    client.post('/api/v1/method/grunt.api.v1.document.collaboration.remove_bookmark', {
      doctype, doc_id: id,
    }).then(() => undefined),

  // Timeline

  getTimeline: (doctype: string, id: string): Promise<TimelineItem[]> =>
    client.get('/api/v1/method/grunt.api.v1.document.history.get_timeline', {
      params: { doctype, doc_id: id },
    }).then(r => r.data.data ?? []),

  // Letters on a document

  emailComposeContext: (doctype: string, id: string, replyTo?: string | null): Promise<EmailComposeContext> =>
    client.get('/api/v1/method/grunt.api.v1.email.compose_context', {
      params: { doctype, doc_id: id, ...(replyTo ? { reply_to: replyTo } : {}) },
    }).then(r => r.data.data),

  renderEmailTemplate: (doctype: string, id: string, template: string): Promise<{ subject: string; body: string }> =>
    client.post('/api/v1/method/grunt.api.v1.email.render_email_template', {
      doctype, doc_id: id, template,
    }).then(r => r.data.data),

  sendEmail: (doctype: string, id: string, params: SendEmailParams): Promise<{ message: string | null }> =>
    client.post('/api/v1/method/grunt.api.v1.email.send_email', {
      doctype, doc_id: id, ...params,
    }).then(r => r.data.data),

  restoreVersion: (doctype: string, id: string, versionId: string): Promise<{ document: GruntDocument; restored_to_version: number }> =>
    client.post('/api/v1/method/grunt.api.v1.document.history.restore_version', {
      doctype, doc_id: id, version_id: versionId,
    }).then(r => r.data.data),

  // Seen / views (track_seen / track_views)

  getViewInfo: (doctype: string, id: string): Promise<{ seen: string[]; views: number; viewers: number }> =>
    client.get('/api/v1/method/grunt.activity.get_view_info', {
      params: { doctype, doc_id: id },
    }).then(r => r.data.data ?? { seen: [], views: 0, viewers: 0 }),

  // List row badges (comments / likes) and likes

  getListBadges: (doctype: string, ids: string[]): Promise<Record<string, ListBadge>> =>
    client.post('/api/v1/method/grunt.activity.likes.get_list_badges', { doctype, ids })
      .then(r => r.data.data ?? {}),

  getReactionChoices: (): Promise<string[]> =>
    client.get('/api/v1/method/grunt.activity.reactions.get_reaction_choices')
      .then(r => r.data.data ?? []),

  toggleReaction: (comment: string, emoji: string): Promise<CommentReaction[]> =>
    client.post('/api/v1/method/grunt.activity.reactions.toggle_reaction', { comment, emoji })
      .then(r => r.data.data ?? []),

  toggleLike: (doctype: string, id: string): Promise<{ liked: boolean; likes: number }> =>
    client.post('/api/v1/method/grunt.activity.likes.toggle_like', { doctype, doc_id: id })
      .then(r => r.data.data),

  // Bulk update

  rename: <T extends GruntDocument = GruntDocument>(doctype: string, id: string, newId: string): Promise<T> =>
    client.post('/api/v1/method/grunt.api.v1.docs.crud.rename', {
      doctype, doc_id: id, new_name: newId,
    }).then(r => r.data.data as T),

  bulkUpdate: (doctype: string, ids: string[], field: string, value: unknown): Promise<{ updated: number; errors: string[] }> =>
    client.post('/api/v1/method/grunt.api.v1.docs.crud.bulk_update', {
      doctype, ids, field, value,
    }).then(r => r.data.data),
}
