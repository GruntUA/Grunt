import { call } from '@/core/api/call'
import client from './client'

export interface GruntApp {
    id: string
    name: string
    title: string
    version: string
    modules: string[]
    installed_at?: string
}

export const appsApi = {
    list: async (): Promise<GruntApp[]> => {
        const response = await client.get('/api/v1/docs/GruntInstalledApp')
        return response.data.data || []
    },

    addModule: async (appName: string, moduleName: string): Promise<GruntApp> => {
        const response = await call('grunt.startup.doctypes.GruntInstalledApp.GruntInstalledApp.add_module', {
            name: appName,
            module: moduleName
        })
        return response
    },
}
