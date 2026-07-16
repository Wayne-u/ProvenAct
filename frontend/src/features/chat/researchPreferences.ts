export interface ResearchPreferences {
  parallel: number
  tools: number
}

export function storedResearchPreferences(): ResearchPreferences {
  try {
    const value = JSON.parse(localStorage.getItem('research-preferences') || '{}')
    return {
      parallel: [1, 2, 3].includes(value.parallel) ? value.parallel : 3,
      tools: Number.isInteger(value.tools) && value.tools >= 16 && value.tools <= 64 ? value.tools : 24,
    }
  } catch {
    return { parallel: 3, tools: 24 }
  }
}
