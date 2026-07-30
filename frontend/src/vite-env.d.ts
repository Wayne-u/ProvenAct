/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_GLASS_BLUR?: string
  readonly VITE_GLASS_FILL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
