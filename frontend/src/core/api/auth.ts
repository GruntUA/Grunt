import { call, callWithHeaders } from '@/core/api/call'
import client from './client'

export interface MfaSetupInfo {
    secret: string
    qr_svg: string
}

export interface AuthMethod {
    name: string
    label: string
    kind: 'redirect' | 'challenge'
    icon: string | null
    requires_identifier: boolean
    supports_enrollment: boolean
}

export interface Passkey {
    name: string
    label: string
    last_used_at: string | null
    backed_up: boolean
    transports: string[]
    created_at: string | null
}


export const authApi = {
    async setupMfa(): Promise<MfaSetupInfo> {
        const data = await call('grunt.auth.user_api.setup_mfa')
        return data
    },

    async confirmMfa(code: string): Promise<string[]> {
        const data = await call('grunt.auth.user_api.confirm_mfa', { code })
        return data.backup_codes
    },

    async disableMfa(): Promise<void> {
        await call('grunt.auth.user_api.disable_mfa')
    },

    async register(
        email: string,
        password: string,
        fullName: string,
        headers: Record<string, string> = {},
    ): Promise<{ approval_pending: boolean }> {
        const data = await callWithHeaders(headers, 'grunt.auth.user_api.register_full_name_api', {
            email,
            password,
            full_name: fullName,
        })
        return { approval_pending: !!data.approval_pending }
    },

    /** Login-time MFA enrollment (role requires 2FA): fresh secret + QR. */
    async mfaEnrollBegin(mfaToken: string): Promise<MfaSetupInfo> {
        const data = await call('grunt.auth.user_api.mfa_enroll_begin', { mfa_token: mfaToken })
        return data
    },

    /** Confirm the enrollment code - returns the login payload + `backup_codes`. */
    async mfaEnrollComplete(mfaToken: string, code: string) {
        const data = await call('grunt.auth.user_api.mfa_enroll_complete', {
            mfa_token: mfaToken,
            code,
        })
        return data
    },

    async verifyMfaLogin(mfaToken: string, code: string) {
        const data = await call('grunt.auth.user_api.mfa_login_api', {
            mfa_token: mfaToken,
            code
        })
        return data
    },

    // Pluggable auth providers

    async listMethods(): Promise<AuthMethod[]> {
        const { data } = await client.get('/api/v1/auth/methods')
        return data.data
    },

    async begin(provider: string, payload: Record<string, unknown> = {}, headers: Record<string, string> = {}) {
        const { data } = await client.post(`/api/v1/auth/${provider}/begin`, payload, { headers })
        return data.data
    },

    async complete(provider: string, payload: Record<string, unknown>) {
        const { data } = await client.post(`/api/v1/auth/${provider}/complete`, payload)
        return data.data
    },

    async enrollBegin(provider: string, payload: Record<string, unknown> = {}) {
        const { data } = await client.post(`/api/v1/auth/${provider}/enroll/begin`, payload)
        return data.data
    },

    async enrollComplete(provider: string, payload: Record<string, unknown>) {
        const { data } = await client.post(`/api/v1/auth/${provider}/enroll/complete`, payload)
        return data.data
    },

    // Passkey management (signed-in user)

    async listPasskeys(): Promise<Passkey[]> {
        const data = await call('grunt.auth.doctypes.WebAuthnCredential.web_authn_credential.list_my_passkeys')
        return data
    },

    async renamePasskey(name: string, label: string): Promise<void> {
        await call('grunt.auth.doctypes.WebAuthnCredential.web_authn_credential.rename_passkey', { name, label })
    },

    async deletePasskey(name: string): Promise<void> {
        await call('grunt.auth.doctypes.WebAuthnCredential.web_authn_credential.delete_passkey', { name })
    }
}
