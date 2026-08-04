const timezoneSuffix = /(?:Z|[+-]\d{2}:\d{2})$/i

export function apiTimestamp(value: string) {
  return Date.parse(timezoneSuffix.test(value) ? value : `${value}Z`)
}
