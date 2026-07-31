import {z} from 'zod'

export const healthSchema = z.object({
  app_version: z.string().min(1),
  api_protocol_version: z.number().int().positive(),
  status: z.string(),
  database: z.boolean(),
  chat_model: z.string(),
  rag_state: z.string(),
  rag_error: z.string(),
})

export const authUserSchema = z.object({
  username: z.string(),
  is_admin: z.boolean(),
  must_change_password: z.boolean(),
})

export const sessionCookiesSchema = z.object({
  rag_session: z.string().min(1),
  rag_csrf: z.string().min(1),
})

export type Health = z.infer<typeof healthSchema>
export type AuthUser = z.infer<typeof authUserSchema>
export type SessionCookies = z.infer<typeof sessionCookiesSchema>
