import { call, callWithHeaders } from '@/core/api/call'
import type { Colleague, UserDisplay, UserPublic } from '@/types'

export const authApi = {
  /** Active users - for share / assign / @mention pickers (any signed-in user). */
  listColleagues: (): Promise<Colleague[]> =>
    call('grunt.auth.user_api.list_colleagues_api'),

  /** How users are shown: ``id -> {id, name, email, avatar}`` (inactive accounts too). */
  usersDisplay: (ids: string[]): Promise<Record<string, UserDisplay>> =>
    call('grunt.auth.user_api.users_display_api', { ids }),

  forgotPassword: (email: string, headers: Record<string, string> = {}): Promise<{ success: boolean }> =>
    callWithHeaders(headers, 'grunt.auth.user_api.forgot_password_api', { email }).then(() => ({ success: true })),

  resetPassword: (token: string, newPassword: string): Promise<{ success: boolean }> =>
    call('grunt.auth.user_api.reset_password_api', { token, new_password: newPassword }).then(() => ({ success: true })),

  /** Follow the link from the "confirm your new email" letter (no sign-in needed). */
  confirmEmailChange: (token: string): Promise<{ email: string }> =>
    call('grunt.auth.user_api.confirm_email_change_api', { token }),
}

export const authAdminApi = {
  listUsers: (): Promise<UserPublic[]> =>
    call('grunt.auth.user_api.list_users_detailed_api'),

  /** System Manager: open a short-lived session as another user. */
  startImpersonation: (userId: string): Promise<{
    access_token: string
    expires_in_minutes: number
    user: UserPublic
    impersonated_by: { id: string; email: string; full_name: string }
  }> =>
    call('grunt.auth.user_api.start_impersonation_api', { user_id: userId }),

  stopImpersonation: (): Promise<{ success: boolean }> =>
    call('grunt.auth.user_api.stop_impersonation_api').then(() => ({ success: true })),
}
