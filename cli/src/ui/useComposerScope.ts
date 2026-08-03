import {useMemo, useState} from 'react'

import type {RunReference} from '../domain/chat.js'
import {droppedFilePaths, type ResourceItem} from '../domain/resources.js'
import {composerContextItems, type ComposerContextItem} from './Composer.js'

export function useComposerScope(resources: ResourceItem[], setNotice: (notice: string) => void) {
  const [files, setFiles] = useState<string[]>([])
  const [references, setReferences] = useState<RunReference[]>([])
  const [selectedSkill, setSelectedSkill] = useState<string>()
  const contextItems = useMemo(
    () => composerContextItems(selectedSkill, files, references, resources),
    [selectedSkill, files, references, resources],
  )

  const addResource = (resource: ResourceItem, fileLimit = 10) => {
    if (resource.kind === 'file') {
      if (files.includes(resource.path)) return setNotice('该文件已添加')
      if (files.length >= fileLimit) return setNotice('每条消息最多添加 10 个文件')
      setFiles((current) => [...current, resource.path])
    } else {
      const key = JSON.stringify(resource.reference)
      if (references.some((item) => JSON.stringify(item) === key)) return setNotice('该引用已添加')
      setReferences((current) => [...current, resource.reference])
    }
    setNotice('')
  }

  const addPastedFiles = async (text: string, fileLimit = 10) => {
    const paths = await droppedFilePaths(text)
    if (!paths.length) return false
    const next = paths.filter((path) => !files.includes(path))
    if (files.length + next.length > fileLimit) {
      setNotice('每条消息最多添加 10 个文件')
      return true
    }
    setFiles((current) => [...current, ...next])
    setNotice('')
    return true
  }

  const removeContextItem = (item: ComposerContextItem) => {
    if (item.kind === 'skill') setSelectedSkill(undefined)
    else if (item.kind === 'file') setFiles((current) => current.filter((path) => `file:${path}` !== item.id))
    else setReferences((current) => current.filter((reference) => `reference:${JSON.stringify(reference)}` !== item.id))
    setNotice('')
  }

  const clear = () => {
    setFiles([])
    setReferences([])
    setSelectedSkill(undefined)
  }

  return {
    files, references, selectedSkill, contextItems,
    setFiles, setReferences, setSelectedSkill,
    addResource, addPastedFiles, removeContextItem, clear,
  }
}
