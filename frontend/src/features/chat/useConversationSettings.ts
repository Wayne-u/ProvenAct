import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { api } from '../../shared/api'
import type { Conversation, ModelProfile, PermissionMode } from '../../shared/types'
import type { ThinkingEffort } from './ComposerModelPanel'

const disabledProfileMessage = '当前会话使用的模型已被禁用，请重新选择模型。'
type SettingKey = 'profile' | 'thinking' | 'permission'

export function useConversationSettings(
  conversation: Conversation | null,
  profiles: ModelProfile[],
  setFeedback: Dispatch<SetStateAction<string>>,
) {
  const [profileId, setProfileId] = useState('')
  const [thinking, setThinking] = useState<ThinkingEffort>('off')
  const [permissionMode, setPermissionMode] = useState<PermissionMode>('auto')
  const conversationId = conversation?.id
  const currentConversation = useRef(conversationId)
  const loadedConversation = useRef<string | undefined>(undefined)
  const initialized = useRef(false)
  const confirmed = useRef({ profile: '', thinking: 'off' as ThinkingEffort, permission: 'auto' as PermissionMode })
  const sequences = useRef({ profile: 0, thinking: 0, permission: 0 })
  const requests = useRef<Record<SettingKey, Promise<unknown>>>({
    profile: Promise.resolve(), thinking: Promise.resolve(), permission: Promise.resolve(),
  })

  useEffect(() => {
    currentConversation.current = conversationId
    const savedProfile = profiles.find((item) => item.id === conversation?.chat_profile_id)
    if (initialized.current && loadedConversation.current === conversationId) {
      if (profileId && !profiles.some((item) => item.id === profileId)) {
        setProfileId('')
        confirmed.current.profile = ''
      } else if (!profileId && savedProfile && sequences.current.profile === 0) {
        setProfileId(savedProfile.id)
        confirmed.current.profile = savedProfile.id
      }
      setFeedback((current) => conversation?.chat_profile_id && !savedProfile
        ? disabledProfileMessage
        : current === disabledProfileMessage ? '' : current)
      return
    }
    initialized.current = true
    loadedConversation.current = conversationId
    sequences.current = { profile: 0, thinking: 0, permission: 0 }
    requests.current = { profile: Promise.resolve(), thinking: Promise.resolve(), permission: Promise.resolve() }
    if (!conversation) {
      const defaultProfile = profiles.find((item) => item.is_default)?.id || profiles[0]?.id || ''
      setProfileId(defaultProfile)
      setThinking('off')
      setPermissionMode('auto')
      confirmed.current = { profile: defaultProfile, thinking: 'off', permission: 'auto' }
      return
    }
    const nextProfile = savedProfile?.id || ''
    const nextThinking = conversation.thinking_enabled ? conversation.thinking_effort : 'off'
    setProfileId(nextProfile)
    setThinking(nextThinking)
    setPermissionMode(conversation.permission_mode)
    confirmed.current = { profile: nextProfile, thinking: nextThinking, permission: conversation.permission_mode }
    setFeedback((current) => conversation.chat_profile_id && !savedProfile
      ? disabledProfileMessage
      : current === disabledProfileMessage ? '' : current)
  }, [conversation, conversationId, profileId, profiles, setFeedback])

  const persist = async (
    key: SettingKey,
    changes: Record<string, unknown>,
    commit: () => void,
    rollback: () => void,
    label: string,
  ) => {
    if (!conversationId) return
    const sequence = ++sequences.current[key]
    const request = requests.current[key]
      .catch(() => undefined)
      .then(() => api(`/conversations/${conversationId}`, { method: 'PATCH', body: JSON.stringify(changes) }))
    requests.current[key] = request
    try {
      await request
      if (currentConversation.current === conversationId) commit()
    } catch (error) {
      if (currentConversation.current !== conversationId) return
      if (sequence === sequences.current[key]) rollback()
      setFeedback(`${label}失败：${(error as Error).message}`)
    }
  }

  const changeProfile = async (value: string) => {
    setProfileId(value)
    await persist('profile', { chat_profile_id: value }, () => { confirmed.current.profile = value }, () => setProfileId(confirmed.current.profile), '更新模型')
  }
  const changeThinking = async (value: ThinkingEffort) => {
    setThinking(value)
    await persist('thinking', {
      thinking_enabled: value !== 'off',
      ...(value === 'off' ? {} : { thinking_effort: value }),
    }, () => { confirmed.current.thinking = value }, () => setThinking(confirmed.current.thinking), '更新 Thinking')
  }
  const changePermissionMode = async (value: PermissionMode) => {
    setPermissionMode(value)
    await persist('permission', { permission_mode: value }, () => { confirmed.current.permission = value }, () => setPermissionMode(confirmed.current.permission), '更新权限模式')
  }

  return { profileId, thinking, permissionMode, changeProfile, changeThinking, changePermissionMode }
}
