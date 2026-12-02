import client from './client'
import type { Colleague, UserDisplay, UserPublic } from '@/types'

export const authApi = {
  /** Active users - for share / assign / @mention pickers (any signed-in user). */
  listColleagues: (): Promise<Colleague[]> =>
    client.get('/api/v1/method/grunt.auth.user_api.list_colleagues_api').then(r => r.data.data),

  /** How users are shown: ``id -> {id, name, email, avatar}`` (inactive accounts too). */
  usersDisplay: (ids: string[]): Promise<Record<string, UserDisplay>> =>
    client.post('/api/v1/method/grunt.auth.user_api.users_display_api', { ids }).then(r => r.data.data),

  forgotPassword: (email: string): Promise<{ success: boolean }> =>
    client.post('/api/v1/method/grunt.auth.user_api.forgot_password_api', { email }).then(r => r.data),

  resetPassword: (token: string, newPassword: string): Promise<{ success: boolean }> =>
    client.post('/api/v1/method/grunt.auth.user_api.reset_password_api', { token, new_password: newPassword }).then(r => r.data),

  /** Follow the link from the "confirm your new email" letter (no sign-in needed). */
  confirmEmailChange: (token: string): Promise<{ email: string }> =>
    client.post('/api/v1/method/grunt.auth.user_api.confirm_email_change_api', { token }).then(r => r.data.data),
}

export const authAdminApi = {
  listUsers: (): Promise<UserPublic[]> =>
    client.get('/api/v1/method/grunt.auth.user_api.list_users_detailed_api').then(r => r.data.data),

  /** System Manager: open a short-lived session as another user. */
  startImpersonation: (userId: string): Promise<{
    access_token: string
    expires_in_minutes: number
    user: UserPublic
    impersonated_by: { id: string; email: string; full_name: string }
  }> =>
    client.post('/api/v1/method/grunt.auth.user_api.start_impersonation_api', { user_id: userId }).then(r => r.data.data),

  stopImpersonation: (): Promise<{ success: boolean }> =>
    client.post('/api/v1/method/grunt.auth.user_api.stop_impersonation_api').then(r => r.data),
}
