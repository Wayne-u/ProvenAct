export type ThemeMode = 'auto' | 'light' | 'dark'

export interface Theme {
  accent: string | undefined
  accentStrong: string | undefined
  success: string | undefined
  warning: string | undefined
  danger: string | undefined
  secondary: string | undefined
  info: string | undefined
  mode: string | undefined
  shell: string | undefined
  inputBackground: string | undefined
  colorEnabled: boolean
}

export function createTheme(mode: ThemeMode, environment = process.env): Theme {
  if ('NO_COLOR' in environment) {
    return {
      accent: undefined,
      accentStrong: undefined,
      success: undefined,
      warning: undefined,
      danger: undefined,
      secondary: undefined,
      info: undefined,
      mode: undefined,
      shell: undefined,
      inputBackground: undefined,
      colorEnabled: false,
    }
  }
  const dark = mode !== 'light'
  return {
    accent: dark ? '#D97757' : '#B85C3D',
    accentStrong: dark ? '#F08A68' : '#8F422E',
    success: dark ? '#7FA68E' : '#526A64',
    warning: dark ? '#D8A84E' : '#956417',
    danger: dark ? '#E27A61' : '#A64F35',
    secondary: dark ? '#A9B6B0' : '#63846D',
    info: dark ? '#7AA2D6' : '#315E91',
    mode: dark ? '#C792EA' : '#7B3FA1',
    shell: dark ? '#F38BC8' : '#B83F82',
    inputBackground: dark ? '#2B2B2B' : '#E8E5E1',
    colorEnabled: true,
  }
}

export function inkColor(value: string | undefined): {color: string} | Record<never, never> {
  return value ? {color: value} : {}
}
