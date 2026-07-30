const blur = Number(import.meta.env.VITE_GLASS_BLUR ?? 18)
const fill = Number(import.meta.env.VITE_GLASS_FILL ?? 42) / 100

export function initializeGlassConfig() {
  const root = document.documentElement
  root.style.setProperty('--glass-blur', `${blur}px`)
  root.style.setProperty('--glass-fill-alpha', String(fill))
}
